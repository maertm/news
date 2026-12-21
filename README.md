# AI research agent

A personal research agent. It searches the web for developments on chosen topics, uses Claude to rank them, and posts the best to Discord. It runs on GitHub Actions. Claude is called through the Claude Code CLI (`claude -p`) and signs in with a Claude subscription, not an API key.

**Status: Milestone 1 (proof of connection).** `python main.py check` runs one Tavily search, sends the results to Claude through stdin, and validates Claude's structured JSON answer with Pydantic. It also confirms that Claude Code is signed in with the subscription.

## Setup

### 1. Tavily
Create a free key at <https://app.tavily.com>. The free plan gives 1,000 credits a month: a basic search costs 1 credit and an advanced search costs 2.

### 2. Claude token for GitHub Actions
Run this on your own machine (needs a Pro, Max, Ultra, Team or Enterprise plan):

```
claude setup-token
```

It prints a token that is valid for one year. Copy it straight away, because it isn't saved anywhere. Put a reminder in your calendar to renew it.

### 3. GitHub secrets
Under **Settings → Secrets and variables → Actions**, add:

| Secret | Value |
|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | the token from step 2 |
| `TAVILY_API_KEY` | the key from step 1 |
| `DISCORD_WEBHOOK_URL` | needed from Milestone 3. In Discord: **Server Settings → Integrations → Webhooks → New Webhook**, choose the channel, then **Copy Webhook URL**. Treat it like a password: anyone who has it can post to the channel. |

Every run of the connection check shows a **Credentials** table on its summary page with each secret marked as set or missing. If a secret needed for that run is missing, the job stops with an error saying where to add it. If only the Discord webhook is missing, the run shows a warning and carries on.

There's no browser login on a runner. Claude Code reads `CLAUDE_CODE_OAUTH_TOKEN` and uses it to sign in to your subscription. The **Log in to Claude Code** step runs `claude auth status`, which shows the sign-in in the log and stops the job if the token is invalid or has expired.

Do **not** add `ANTHROPIC_API_KEY`. If it is set, Claude Code uses it instead of the subscription and bills per token. The agent strips it from Claude's environment anyway.

### 4. Run the check
Open **Actions → Connection check → Run workflow**. A passing run prints `auth method: oauth_token (subscription)`, the search results, and Claude's summaries with their source links. It also prints a Discord line: `[needed]` if the webhook isn't set yet, or `[ok]` if it is. The webhook is checked with a read-only request, so nothing is posted.

## Running locally

```
python -m venv .venv
.venv\Scripts\activate            # Windows
pip install -r requirements-dev.txt
copy .env.example .env            # then fill in TAVILY_API_KEY
pytest -q
python main.py check              # or --claude-only / --search-only
```

Locally, Claude Code uses your interactive sign-in. If `claude` isn't on PATH, set `CLAUDE_BIN` in `.env` to the full path of `claude.exe`.

## How Claude is called

All model calls go through [ai/claude_cli.py](ai/claude_cli.py):

- `claude -p --output-format json --json-schema <schema>`. The schema comes from a Pydantic model, and the answer is validated against that model. An invalid answer is retried once.
- Article text is sent through stdin. Each source has an ID; Claude cites the IDs and the code fills in the URLs.
- Isolation flags: `--tools ""`, `--strict-mcp-config`, `--disable-slash-commands`, `--no-session-persistence`, and a replacement `--system-prompt` that says web content is untrusted data. Claude runs in an empty temporary folder. With a token, `CLAUDE_CONFIG_DIR` also points at an empty folder, so no personal settings, hooks or memory load.
- `--bare` is never used, because bare mode ignores subscription sign-in and `CLAUDE_CODE_OAUTH_TOKEN`.
- Before each run, `claude auth status` must report `claude.ai` or `oauth_token`. Anything else stops the run.
- `max_calls_per_run` in [config/config.yaml](config/config.yaml) caps the number of calls, retries included.

## Subscription terms (checked 21 Dec 2026)

- `claude -p` signed in with a plan draws from the plan's normal usage limits. A planned move to a separate Agent SDK credit pool was paused on 15 June 2026. Re-check this at <https://support.claude.com/en/articles/15036540>.
- OAuth sign-in is for the subscriber's own ordinary use. This project is personal use, under your own token. Don't share the token or run it for other people.
- Usage limits are shared with your other Claude use, so schedule runs for hours you are not using Claude.
