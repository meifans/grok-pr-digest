"""OpenAI-compatible xAI Grok API client and deterministic dry-run renderer."""

from __future__ import annotations

import json
import os
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from grok_pr_digest.git_source import DigestSource

DEFAULT_BASE_URL = "https://api.x.ai/v1"
DEFAULT_MODEL = "grok-4.7"
VALID_MODES = ("release-notes", "review")


class GrokAPIError(RuntimeError):
    """Raised when xAI Grok API configuration or HTTP execution fails."""


def build_digest_messages(
    source: DigestSource,
    mode: str = "release-notes",
) -> list[dict[str, str]]:
    """Build chat completion messages for release notes or PR review summaries."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}'. Choose from {', '.join(VALID_MODES)}.")

    item_lines = "\n".join(
        f"- [{item.ref}] {item.title} (by {item.author})"
        + (f" — {item.summary}" if item.summary else "")
        for item in source.items
    )

    if mode == "release-notes":
        system_prompt = (
            "You are a senior software engineer writing concise, accurate release notes. "
            "Group changes into Breaking Changes (only if present), Features, Fixes, and "
            "Maintenance. Cite commit/PR refs when available. Do not invent changes not "
            "present in the provided diff or commit list."
        )
        task_instruction = "Generate clean Markdown release notes for the changes below."
    else:
        system_prompt = (
            "You are a staff engineer performing a focused pre-merge / pre-release review. "
            "Highlight behavioral changes, potential edge cases or regressions, missing tests, "
            "and follow-up checks. Be concise and grounded strictly in the diff."
        )
        task_instruction = "Generate a concise Markdown PR review digest for the changes below."

    truncation_note = (
        "\nNote: The diff was truncated to stay within the configured character budget."
        if source.truncated
        else ""
    )
    user_prompt = (
        f"{task_instruction}\n\n"
        f"Repository: {source.repo_label}\n"
        f"Range: {source.range_label}\n"
        f"{truncation_note}\n"
        f"Changes:\n{item_lines}\n\n"
        f"Diff / Context:\n```diff\n{source.combined_diff or '(no diff text)'}\n```"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def render_dry_run_digest(
    source: DigestSource,
    *,
    mode: str = "release-notes",
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
) -> str:
    """Render a deterministic local Markdown preview without calling the Grok API."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode '{mode}'. Choose from {', '.join(VALID_MODES)}.")

    heading = "Release Notes" if mode == "release-notes" else "PR Review Digest"
    features: list[str] = []
    fixes: list[str] = []
    other: list[str] = []

    for item in source.items:
        lowered = item.title.lower()
        line = f"- {item.title} (`{item.ref}`, @{item.author})"
        if lowered.startswith("feat"):
            features.append(line)
        elif lowered.startswith("fix"):
            fixes.append(line)
        else:
            other.append(line)

    lines = [
        f"<!-- DRY RUN: no network call made; target={base_url.rstrip('/')}/chat/completions model={model} -->",
        f"## {heading} — {source.repo_label} ({source.range_label})",
        "",
    ]

    if mode == "release-notes":
        if features:
            lines.extend(["### Features", *features, ""])
        if fixes:
            lines.extend(["### Fixes", *fixes, ""])
        if other:
            lines.extend(["### Maintenance & Other", *other, ""])
    else:
        lines.extend(
            [
                "### Changed Items",
                *(features + fixes + other),
                "",
                "### Review Focus",
                f"- Diff payload inspected: {len(source.combined_diff)} chars"
                + (
                    f" (truncated from {source.original_diff_chars} chars)"
                    if source.truncated
                    else ""
                ),
                "- Verify error handling, retry boundaries, and unit test coverage for modified paths.",
                "",
            ]
        )

    return "\n".join(lines).rstrip() + "\n"


def request_grok_digest(
    source: DigestSource,
    *,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    mode: str = "release-notes",
    timeout_seconds: float = 60.0,
    opener: Callable[..., object] | None = None,
) -> str:
    """Call xAI's OpenAI-compatible chat completions endpoint to summarize changes."""
    resolved_key = (api_key or os.environ.get("XAI_API_KEY") or "").strip()
    if not resolved_key:
        raise GrokAPIError(
            "XAI_API_KEY is not set. Export XAI_API_KEY or pass --dry-run to preview locally."
        )

    resolved_model = (model or os.environ.get("GROK_MODEL") or DEFAULT_MODEL).strip()
    resolved_base = (base_url or os.environ.get("XAI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    endpoint = f"{resolved_base}/chat/completions"

    payload = {
        "model": resolved_model,
        "messages": build_digest_messages(source, mode=mode),
        "temperature": 0.2,
    }
    request = Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {resolved_key}",
            "Content-Type": "application/json",
            "User-Agent": "grok-pr-digest/0.1.0",
        },
        method="POST",
    )

    open_fn = opener or urlopen
    try:
        with open_fn(request, timeout=timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        err_text = ""
        try:
            err_text = exc.read().decode("utf-8", errors="replace").strip()[:300]
        except Exception:
            err_text = exc.reason or ""
        raise GrokAPIError(
            f"xAI API returned HTTP {exc.code}: {err_text or 'request failed'}"
        ) from exc
    except URLError as exc:
        raise GrokAPIError(f"Failed to connect to xAI API: {exc.reason}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GrokAPIError("Received malformed JSON from xAI API.") from exc

    choices = body.get("choices") if isinstance(body, dict) else None
    if not choices or not isinstance(choices, list):
        raise GrokAPIError("xAI API response did not include any choices.")

    content = (choices[0].get("message") or {}).get("content")
    if not isinstance(content, str) or not content.strip():
        raise GrokAPIError("xAI API returned an empty completion.")

    return content.strip() + "\n"
