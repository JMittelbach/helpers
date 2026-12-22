<p><img src="docs/assets/tokens-icon.svg" alt="tokens pixel icon: a terminal window with two quota bars and a token chart" width="96"></p>

# helpers

**`tokens`: your weekly Codex and Claude Code quotas in the terminal**

Type `tokens` to see how much of each weekly allowance is left, when it resets,
and how many tokens you used each day this week. It is one Python file with no
dependencies.

![Schematic of the tokens report: a Codex panel and a Claude Code panel, each with the weekly allowance left, the time until reset, token totals and a line chart of tokens per day](docs/assets/preview.svg)

## Install

You need Python 3.9 or newer, plus a logged-in Codex CLI, Claude Code or both.

```bash
git clone https://github.com/JMittelbach/helpers.git
cd helpers/codex
make install-alias   # adds  alias tokens=…/codex_usage.py  to ~/.zshrc or ~/.bashrc
```

Open a new terminal and run `tokens`.

## Usage

```text
tokens                      show quotas, totals and the 7-day charts
tokens --credits-total N    show used Codex credits as a share of N
tokens --version
NO_COLOR=1 tokens           show the report without colors
```

At 74 columns or more the two panels sit side by side.

## Where the numbers come from

| | Source |
|---|---|
| Codex quota | ChatGPT usage endpoint, using the login in `~/.codex/auth.json` |
| Claude quota | `get_usage` request to the local `claude` binary, which sends no prompt; falls back to Claude Code's saved reading, marked `Cache` |
| Codex tokens | token counts in `~/.codex/sessions` |
| Claude tokens | assistant messages in `~/.claude/projects` (input, output and cache tokens), each message counted once |

Quotas are percentages reported by the providers. The charts cover today and
the six days before it in local time, so they need not match the reset
windows. Totals for unchanged log files are cached in `~/.cache/codex-usage`,
so only the first run reads every log. Set `CLAUDE_CONFIG_DIR` for a custom
Claude profile.

The Codex credit bar compares your balance with the highest balance seen for
the account, saved under a hashed account ID. `--credits-total` sets the total
for one run.

## Development

```bash
cd codex
make test    # offline tests, standard library only
```

MIT License.
