# grok-pr-digest

A lightweight, zero-dependency Python CLI that reads recent local git commits/diffs or public GitHub pull requests and turns them into crisp Markdown release notes or pre-release review digests using the xAI Grok API.

## What it does

- **Local git or GitHub PR input**: Reads commit logs and unified diffs from any local repository (`--repo`, `--since`) or recent pull requests from a public GitHub repo (`--github owner/repo`).
- **Two focused output modes**: Generates grouped `release-notes` (Features, Fixes, Maintenance) or a `review` digest calling out changed items and areas to double-check.
- **Safe diff budgeting**: Caps prompt size cleanly on line boundaries (`--max-chars`) and flags truncated context instead of silently overflowing or failing mid-run.
- **Offline dry-run & sample mode**: Includes `--dry-run` and `--sample` so you can inspect output formatting and test workflows locally with zero API tokens.
- **Zero third-party runtime dependencies**: Built purely on the Python 3.10+ standard library (`urllib.request`, `subprocess`, `argparse`), calling xAI's OpenAI-compatible `/v1/chat/completions` endpoint directly.

## Quickstart

Requires Python 3.10+ and `git` (for local repository mode).

```bash
git clone https://github.com/meifans/grok-pr-digest.git
cd grok-pr-digest
python -m pip install -e ".[dev]"
```

### 1. Preview locally without an API key

```bash
grok-pr-digest --dry-run --sample
grok-pr-digest --dry-run --sample --mode review
```

### 2. Summarize a local git repository with Grok

```bash
export XAI_API_KEY="your-xai-api-key"

# Last 10 commits in the current repository
grok-pr-digest --limit 10

# Changes since a specific git tag, written to a file
grok-pr-digest --repo /path/to/repo --since v0.2.0 --output RELEASE_NOTES.md
```

### 3. Summarize recent merged PRs from GitHub

```bash
export XAI_API_KEY="your-xai-api-key"
grok-pr-digest --github owner/repo --limit 8 --mode release-notes
```

Optional environment overrides:

- `GROK_MODEL`: override the default model (`grok-4.7`)
- `XAI_BASE_URL`: override the API base URL (default: `https://api.x.ai/v1`)
- `GITHUB_TOKEN`: optional token to raise GitHub REST API rate limits

## Example output

Running `grok-pr-digest --dry-run --sample`:

```markdown
<!-- DRY RUN: no network call made; target=https://api.x.ai/v1/chat/completions model=grok-4.7 -->
## Release Notes — sample-cli-toolkit (v0.3.0..HEAD)

### Features
- feat(retry): add jittered exponential backoff for 429 responses (`#142`, @alex-dev)

### Fixes
- fix(auth): refresh expiring session tokens before streaming requests (`#141`, @sam-ops)

### Maintenance & Other
- chore(cli): normalize --output flag handling across subcommands (`#140`, @alex-dev)
```

With a live `XAI_API_KEY`, Grok reads the unified diff and PR descriptions behind those entries to group user-facing changes, flag breaking behavior, and call out edge cases when `--mode review` is selected.

## Why Grok

- **Large diff context without brittle chunking**: Release windows often span dozens of files. Grok models (`grok-4.7` by default) handle substantial unified diffs in a single pass, keeping cross-file context intact.
- **Drop-in OpenAI-compatible HTTP surface**: Using `https://api.x.ai/v1/chat/completions` keeps the client portable, easy to audit, and trivial to run inside CI runners without heavy SDK trees.
- **Fast iteration for maintainer chores**: Turning noisy commit histories into readable changelogs or spotting untested edge cases before cutting a tag takes seconds instead of manual diff archaeology.

## Roadmap / Next with Grok Ultra

- **Cross-PR diff fetching for GitHub mode**: Pull per-PR patch hunks selectively (skipping lockfiles and generated snapshots) before synthesis.
- **Stacked-PR & multi-repo release rollups**: Feed multiple service repos into one coordinated release digest for CLI + SDK monorepos.
- **Optional `xai-sdk` structured output mode**: Emit typed JSON alongside Markdown for automated changelog checks and GitHub Release creation.
- **Pre-release CI GitHub Action**: Post a compact `review` digest on release-candidate PRs when migrations, auth paths, or public CLI flags change.

## Development

```bash
pytest
```

## License

[MIT](LICENSE)
