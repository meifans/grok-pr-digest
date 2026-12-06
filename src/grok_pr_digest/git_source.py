"""Collect change context from local git history, public GitHub PRs, or sample data."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class SourceError(RuntimeError):
    """Raised when git or GitHub change data cannot be collected."""


@dataclass(frozen=True)
class ChangeItem:
    """Single commit or pull request included in a digest."""

    ref: str
    title: str
    author: str
    url: str = ""
    summary: str = ""


@dataclass(frozen=True)
class DigestSource:
    """Normalized set of changes and diff text ready for summarization."""

    repo_label: str
    range_label: str
    items: list[ChangeItem] = field(default_factory=list)
    combined_diff: str = ""
    truncated: bool = False
    original_diff_chars: int = 0


def truncate_diff_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Cap diff text to max_chars on a clean line boundary and report truncation."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False

    marker = f"\n... [diff truncated at {max_chars} chars]"
    budget = max(0, max_chars - len(marker))
    head = text[:budget]
    last_newline = head.rfind("\n")
    if last_newline > budget // 2:
        head = head[:last_newline]
    return f"{head}{marker}", True


def _run_git(repo_path: str, args: list[str]) -> str:
    """Execute a read-only git command inside repo_path and return stdout."""
    try:
        completed = subprocess.run(
            ["git", "-C", repo_path, *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise SourceError("git executable not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip()
        raise SourceError(f"git command failed: {detail}") from exc
    return completed.stdout


def collect_local_git_changes(
    repo_path: str = ".",
    since_ref: str | None = None,
    limit: int = 10,
    max_diff_chars: int = 24000,
) -> DigestSource:
    """Collect recent commits and unified diff from a local git repository."""
    if limit <= 0:
        raise SourceError("--limit must be a positive integer.")

    resolved = Path(repo_path).resolve()
    if not resolved.exists():
        raise SourceError(f"Repository path does not exist: {repo_path}")

    inside = _run_git(str(resolved), ["rev-parse", "--is-inside-work-tree"]).strip()
    if inside != "true":
        raise SourceError(f"Not inside a git work tree: {repo_path}")

    rev_range = f"{since_ref}..HEAD" if since_ref else "HEAD"
    log_raw = _run_git(
        str(resolved),
        ["log", "-n", str(limit), "--pretty=format:%H%x1f%h%x1f%an%x1f%s", rev_range],
    ).strip()

    if not log_raw:
        raise SourceError(f"No commits found in range {rev_range}.")

    items: list[ChangeItem] = []
    full_shas: list[str] = []
    for line in log_raw.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 4:
            continue
        full_sha, short_sha, author, subject = parts
        full_shas.append(full_sha)
        items.append(ChangeItem(ref=short_sha, title=subject, author=author))

    if not items:
        raise SourceError(f"Unable to parse commit history for range {rev_range}.")

    if since_ref:
        diff_range = f"{since_ref}..HEAD"
        range_label = diff_range
    else:
        oldest_sha = full_shas[-1]
        try:
            _run_git(str(resolved), ["rev-parse", "--verify", f"{oldest_sha}^"])
            diff_range = f"{oldest_sha}^..HEAD"
        except SourceError:
            diff_range = f"{EMPTY_TREE_SHA}..HEAD"
        range_label = f"last {len(items)} commit(s)"

    raw_diff = _run_git(str(resolved), ["diff", "--no-color", diff_range])
    truncated_diff, was_truncated = truncate_diff_text(raw_diff, max_diff_chars)

    return DigestSource(
        repo_label=resolved.name,
        range_label=range_label,
        items=items,
        combined_diff=truncated_diff,
        truncated=was_truncated,
        original_diff_chars=len(raw_diff),
    )


def fetch_github_prs(
    repo_slug: str,
    *,
    state: str = "closed",
    limit: int = 10,
    token: str | None = None,
    max_diff_chars: int = 24000,
    timeout_seconds: float = 30.0,
    opener: Callable[..., object] | None = None,
) -> DigestSource:
    """Fetch recent pull requests from the public GitHub REST API."""
    if not _REPO_SLUG_RE.match(repo_slug):
        raise SourceError(
            f"Invalid GitHub repository '{repo_slug}'. Expected 'owner/repo' format."
        )
    if limit <= 0:
        raise SourceError("--limit must be a positive integer.")

    query = urlencode(
        {
            "state": state,
            "sort": "updated",
            "direction": "desc",
            "per_page": min(limit, 100),
        }
    )
    url = f"https://api.github.com/repos/{repo_slug}/pulls?{query}"

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "grok-pr-digest/0.1.0",
    }
    resolved_token = token or os.environ.get("GITHUB_TOKEN")
    if resolved_token:
        headers["Authorization"] = f"Bearer {resolved_token}"

    request = Request(url, headers=headers, method="GET")
    open_fn = opener or urlopen
    try:
        with open_fn(request, timeout=timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise SourceError(
            f"GitHub API returned HTTP {exc.code} for {repo_slug}."
        ) from exc
    except URLError as exc:
        raise SourceError(f"Failed to reach GitHub API: {exc.reason}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SourceError("Received invalid JSON from GitHub API.") from exc

    if not isinstance(payload, list):
        raise SourceError("Unexpected response shape from GitHub pulls API.")

    items: list[ChangeItem] = []
    context_sections: list[str] = []
    for pr in payload:
        if state == "closed" and not pr.get("merged_at"):
            continue
        number = pr.get("number")
        title = (pr.get("title") or "").strip()
        user = (pr.get("user") or {}).get("login") or "unknown"
        html_url = pr.get("html_url") or ""
        body = (pr.get("body") or "").strip()
        body_excerpt = body[:1200] + ("..." if len(body) > 1200 else "")

        items.append(
            ChangeItem(
                ref=f"#{number}",
                title=title,
                author=user,
                url=html_url,
                summary=body_excerpt,
            )
        )
        section = f"PR #{number}: {title} (@{user})\nURL: {html_url}"
        if body_excerpt:
            section += f"\nDescription:\n{body_excerpt}"
        context_sections.append(section)
        if len(items) >= limit:
            break

    if not items:
        raise SourceError(f"No matching pull requests found for {repo_slug} (state={state}).")

    raw_context = "\n\n---\n\n".join(context_sections)
    truncated_context, was_truncated = truncate_diff_text(raw_context, max_diff_chars)

    return DigestSource(
        repo_label=repo_slug,
        range_label=f"recent {len(items)} {state} PR(s)",
        items=items,
        combined_diff=truncated_context,
        truncated=was_truncated,
        original_diff_chars=len(raw_context),
    )


def load_sample_changes() -> DigestSource:
    """Return built-in sample PRs and diffs for offline --dry-run testing."""
    items = [
        ChangeItem(
            ref="#142",
            title="feat(retry): add jittered exponential backoff for 429 responses",
            author="alex-dev",
            summary="Retries rate-limited API calls up to 3 times honoring Retry-After.",
        ),
        ChangeItem(
            ref="#141",
            title="fix(auth): refresh expiring session tokens before streaming requests",
            author="sam-ops",
            summary="Prevents mid-stream 401 failures when tokens expire under 60s.",
        ),
        ChangeItem(
            ref="#140",
            title="chore(cli): normalize --output flag handling across subcommands",
            author="alex-dev",
            summary="Ensures UTF-8 output and consistent parent directory checks.",
        ),
    ]
    sample_diff = (
        "diff --git a/src/client/retry.py b/src/client/retry.py\n"
        "--- a/src/client/retry.py\n"
        "+++ b/src/client/retry.py\n"
        "@@ -12,6 +12,14 @@ def compute_delay(attempt: int, retry_after: float | None) -> float:\n"
        "+    if retry_after is not None and retry_after > 0:\n"
        "+        return min(retry_after, 30.0)\n"
        "+    base = min(2 ** attempt, 16)\n"
        "+    return base * 0.85\n\n"
        "diff --git a/src/client/auth.py b/src/client/auth.py\n"
        "--- a/src/client/auth.py\n"
        "+++ b/src/client/auth.py\n"
        "@@ -41,4 +41,7 @@ def ensure_valid_token(session: Session) -> str:\n"
        "-    if session.is_expired():\n"
        "+    if session.expires_within(seconds=60):\n"
        "         session.refresh()\n"
        "     return session.access_token\n"
    )
    return DigestSource(
        repo_label="sample-cli-toolkit",
        range_label="v0.3.0..HEAD",
        items=items,
        combined_diff=sample_diff,
        truncated=False,
        original_diff_chars=len(sample_diff),
    )
