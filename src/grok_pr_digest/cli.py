"""Command-line interface for grok-pr-digest."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from grok_pr_digest import __version__
from grok_pr_digest.git_source import (
    SourceError,
    collect_local_git_changes,
    fetch_github_prs,
    load_sample_changes,
)
from grok_pr_digest.grok_client import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    GrokAPIError,
    VALID_MODES,
    render_dry_run_digest,
    request_grok_digest,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the argument parser for the grok-pr-digest CLI."""
    parser = argparse.ArgumentParser(
        prog="grok-pr-digest",
        description=(
            "Summarize recent local git commits or public GitHub PRs into release notes "
            "or review digests via the xAI Grok API."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--repo",
        default=".",
        help="Path to a local git repository (default: current directory).",
    )
    parser.add_argument(
        "--since",
        default=None,
        help="Git ref/tag to diff from (e.g. v0.1.0 or HEAD~5).",
    )
    parser.add_argument(
        "--github",
        default=None,
        metavar="OWNER/REPO",
        help="Read recent PRs from a public GitHub repository instead of local git.",
    )
    parser.add_argument(
        "--state",
        choices=("closed", "open", "all"),
        default="closed",
        help="Pull request state to fetch when --github is set (default: closed).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum commits or PRs to include (default: 10).",
    )
    parser.add_argument(
        "--max-chars",
        type=int,
        default=24000,
        help="Maximum diff/context characters sent to Grok (default: 24000).",
    )
    parser.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="release-notes",
        help="Output style: release-notes or review (default: release-notes).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"xAI Grok model ID (default: GROK_MODEL env or {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=f"OpenAI-compatible API base URL (default: XAI_BASE_URL env or {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--sample",
        action="store_true",
        help="Use built-in sample PRs/diffs instead of reading git or GitHub.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Render a local preview without calling the xAI Grok API or requiring XAI_API_KEY.",
    )
    parser.add_argument(
        "--output",
        default=None,
        metavar="PATH",
        help="Write the generated Markdown digest to PATH as well as stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning an OS exit status code."""
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        if args.sample:
            source = load_sample_changes()
        elif args.github:
            source = fetch_github_prs(
                args.github,
                state=args.state,
                limit=args.limit,
                max_diff_chars=args.max_chars,
            )
        else:
            source = collect_local_git_changes(
                repo_path=args.repo,
                since_ref=args.since,
                limit=args.limit,
                max_diff_chars=args.max_chars,
            )

        resolved_model = args.model or os.environ.get("GROK_MODEL") or DEFAULT_MODEL
        resolved_base = args.base_url or os.environ.get("XAI_BASE_URL") or DEFAULT_BASE_URL

        if args.dry_run:
            digest = render_dry_run_digest(
                source,
                mode=args.mode,
                model=resolved_model,
                base_url=resolved_base,
            )
        else:
            digest = request_grok_digest(
                source,
                model=resolved_model,
                base_url=resolved_base,
                mode=args.mode,
            )

        if args.output:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(digest, encoding="utf-8")

        sys.stdout.write(digest)
        return 0
    except (SourceError, GrokAPIError, ValueError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
