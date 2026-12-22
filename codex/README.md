# Weekly usage for Codex and Claude Code

Run `tokens` to see the percentage left in each account's weekly allowance,
the time until reset, and two line charts of local token usage. The charts
use separate scales so a quiet week in one tool stays readable alongside
a busy week in the other. Each point has a weekday and a compact token count.

## Getting started

Run from the repository root with Python 3 and the standard library.

```bash
cd codex
make run
```

To add the optional `tokens` alias, run `make install-alias` in this directory.
Open a new shell or reload `~/.zshrc` or `~/.bashrc`. At 74 columns or more
the two reports sit side by side. Set `NO_COLOR=1` to disable ANSI colors.

## Account quotas

- Codex uses the ChatGPT account in `~/.codex/auth.json`. Check the login with
  `codex login status` and sign in with `codex login` if needed.
- Claude Code handles its own login. The helper uses `claude` on PATH or the
  binary bundled with the local VS Code extension. It sends a `get_usage`
  control request without a prompt. The helper reads the overall `seven_day`
  window. A timestamp marked `Cache` identifies Claude Code's saved reading
  for the same account if the live lookup fails. Check `/usage` in Claude
  Code if no weekly reading is available. Custom profiles can use
  `CLAUDE_CONFIG_DIR`.
- Weekly quotas come from the providers as percentages. Exact remaining token
  counts cannot be inferred from local token totals.

## Local history

The charts cover today and the six preceding calendar days in local time.
The totals cover all sessions in the local directories, including other
accounts that share those directories. These dates can differ from the
account reset windows.

- Codex totals use cumulative token deltas from `~/.codex/sessions`.
  The first scan can take a while. Daily counts and file metadata for
  unchanged logs are reused from `~/.cache/codex-usage/daily-v1.json`.
- Claude totals use assistant messages from `~/.claude/projects`, including
  input, output, cache reads and cache writes. Repeated content blocks
  for one message count once.

## Codex credits

The separate credit balance uses the highest observed balance per account
as a reference for the percentage used. The first positive reading starts
at 0% used and a top-up can raise the reference. The helper saves balances
by hashed account identifier in `~/.cache/codex-usage/credits.json`.

Use `tokens --credits-total 100000` to supply a known total for one run
without updating the reference. If there is no positive reference, only
the balance is available.

## Offline tests

From the repository root run `python3 -B -m unittest discover -s codex -p 'test_*.py'`.
