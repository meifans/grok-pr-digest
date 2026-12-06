"""Tests for grok-pr-digest CLI, git/GitHub sources, truncation, and Grok API client."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError

import pytest

from grok_pr_digest.cli import main
from grok_pr_digest.git_source import (
    SourceError,
    collect_local_git_changes,
    fetch_github_prs,
    truncate_diff_text,
)
from grok_pr_digest.grok_client import GrokAPIError, request_grok_digest


class _FakeHTTPResponse:
    """Minimal context-manager HTTP response stub for urllib mocking."""

    def __init__(self, payload: dict | list, status: int = 200) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_cli_help_shows_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "grok-pr-digest" in captured.out
    assert "--dry-run" in captured.out
    assert "--github" in captured.out


def test_dry_run_sample_works_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    exit_code = main(["--dry-run", "--sample"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "DRY RUN" in captured.out
    assert "Release Notes" in captured.out
    assert "sample-cli-toolkit" in captured.out


def test_dry_run_review_mode_outputs_review_checklist(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    exit_code = main(["--dry-run", "--sample", "--mode", "review"])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "PR Review Digest" in captured.out
    assert "Changed Items" in captured.out


def test_missing_api_key_returns_clear_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    exit_code = main(["--sample"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "XAI_API_KEY" in captured.err
    assert "--dry-run" in captured.err


def test_truncate_diff_text_caps_output_and_marks_truncated() -> None:
    lines = [f"+line {i}: some diff content here" for i in range(50)]
    raw_diff = "\n".join(lines)

    truncated, was_truncated = truncate_diff_text(raw_diff, max_chars=200)

    assert was_truncated is True
    assert len(truncated) <= 260
    assert "truncated" in truncated.lower()

    short_text, short_truncated = truncate_diff_text("small diff", max_chars=200)
    assert short_truncated is False
    assert short_text == "small diff"


def test_local_git_collection_and_truncation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.name", "Test Engineer")
    _run_git(repo, "config", "user.email", "test@example.com")

    target_file = repo / "app.py"
    target_file.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    _run_git(repo, "add", "app.py")
    _run_git(repo, "commit", "-m", "feat: initial greet helper")

    long_lines = "\n".join(f"    value_{i} = {i}" for i in range(40))
    target_file.write_text(f"def greet():\n{long_lines}\n    return 'hello'\n", encoding="utf-8")
    _run_git(repo, "add", "app.py")
    _run_git(repo, "commit", "-m", "fix: expand greeting payload")

    source = collect_local_git_changes(repo_path=str(repo), limit=5, max_diff_chars=180)
    assert source.repo_label == "demo-repo"
    assert len(source.items) == 2
    assert source.truncated is True
    assert "truncated" in source.combined_diff.lower()

    exit_code = main(["--repo", str(repo), "--dry-run", "--max-chars", "180"])
    assert exit_code == 0
    captured = capsys.readouterr()
    assert "fix: expand greeting payload" in captured.out


def test_local_git_non_repo_raises_source_error(tmp_path: Path) -> None:
    plain_dir = tmp_path / "not-a-repo"
    plain_dir.mkdir()

    with pytest.raises(SourceError):
        collect_local_git_changes(repo_path=str(plain_dir))


def test_request_grok_digest_sends_expected_openai_compatible_request(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured_requests: list[dict] = []

    def fake_urlopen(req, timeout=60.0):  # noqa: ANN001
        captured_requests.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "headers": {k.lower(): v for k, v in req.header_items()},
                "body": json.loads(req.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        return _FakeHTTPResponse(
            {
                "choices": [
                    {
                        "message": {
                            "content": "## Release Notes\n\n### Fixes\n- Handle token expiry cleanly."
                        }
                    }
                ]
            }
        )

    monkeypatch.setenv("XAI_API_KEY", "xai-test-key-12345")
    monkeypatch.setattr("grok_pr_digest.grok_client.urlopen", fake_urlopen)

    out_file = tmp_path / "RELEASE_NOTES.md"
    exit_code = main(["--sample", "--model", "grok-4.7", "--output", str(out_file)])

    assert exit_code == 0
    assert len(captured_requests) == 1
    sent = captured_requests[0]
    assert sent["url"] == "https://api.x.ai/v1/chat/completions"
    assert sent["method"] == "POST"
    assert sent["headers"]["authorization"] == "Bearer xai-test-key-12345"
    assert sent["body"]["model"] == "grok-4.7"
    assert len(sent["body"]["messages"]) == 2

    captured = capsys.readouterr()
    assert "Handle token expiry cleanly." in captured.out
    assert out_file.read_text(encoding="utf-8").strip().endswith("Handle token expiry cleanly.")


def test_request_grok_digest_handles_http_error_without_leaking_key() -> None:
    secret_key = "xai-super-secret-value"

    def failing_urlopen(req, timeout=60.0):  # noqa: ANN001
        raise HTTPError(
            url=req.full_url,
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=io.BytesIO(b'{"error":"invalid api key"}'),
        )

    from grok_pr_digest.git_source import load_sample_changes

    with pytest.raises(GrokAPIError) as exc_info:
        request_grok_digest(
            load_sample_changes(),
            api_key=secret_key,
            opener=failing_urlopen,
        )

    message = str(exc_info.value)
    assert "401" in message
    assert secret_key not in message


def test_fetch_github_prs_parses_public_json_and_handles_errors() -> None:
    def fake_github_open(req, timeout=30.0):  # noqa: ANN001
        assert "/repos/octocat/hello-world/pulls" in req.full_url
        return _FakeHTTPResponse(
            [
                {
                    "number": 42,
                    "title": "feat: add streaming retry backoff",
                    "html_url": "https://github.com/octocat/hello-world/pull/42",
                    "user": {"login": "octocat"},
                    "merged_at": "2026-03-01T10:00:00Z",
                    "body": "Adds exponential backoff with jitter on 429 responses.",
                },
                {
                    "number": 41,
                    "title": "wip: closed without merge",
                    "html_url": "https://github.com/octocat/hello-world/pull/41",
                    "user": {"login": "dev2"},
                    "merged_at": None,
                    "body": "Abandoned experiment.",
                },
            ]
        )

    source = fetch_github_prs(
        "octocat/hello-world",
        state="closed",
        limit=5,
        opener=fake_github_open,
    )
    assert source.repo_label == "octocat/hello-world"
    assert len(source.items) == 1
    assert source.items[0].ref == "#42"
    assert "streaming retry backoff" in source.items[0].title

    with pytest.raises(SourceError):
        fetch_github_prs("invalid-repo-slug", opener=fake_github_open)
