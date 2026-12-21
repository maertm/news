# AI research agent

A personal research agent. It searches the web for developments on chosen topics, uses Claude to rank them, and posts the best to Discord. It runs on GitHub Actions. Claude is called through the Claude Code CLI (`claude -p`) and signs in with a Claude subscription, not an API key.

**Status: Milestone 1 (proof of connection).** `python main.py check` runs one Tavily search, sends the results to Claude through stdin, and validates Claude's structured JSON answer with Pydantic. It also confirms that Claude Code is signed in with the subscription.

## Setup

### 1. Credentials
Follow **[CREDENTIALS.md](CREDENTIALS.md)** to set up the three GitHub secrets: `CLAUDE_CODE_OAUTH_TOKEN`, `TAVILY_API_KEY` and `DISCORD_WEBHOOK_URL`. It includes step-by-step Discord webhook setup.

Every run of the connection check shows a **Credentials** table on its summary page with each secret marked as set or missing. If a secret needed for that run is missing, the job stops with an error saying where to add it. If only the Discord webhook is missing, the run shows a warning and carries on.

There's no browser login on a runner. Claude Code reads `CLAUDE_CODE_OAUTH_TOKEN` and uses it to sign in to your subscription. The **Log in to Claude Code** step runs `claude auth status`, which shows the sign-in in the log and stops the job if the token is invalid or has expired.

Do **not** add `ANTHROPIC_API_KEY`. If it is set, Claude Code uses it instead of the subscription and bills per token. The agent strips it from Claude's environment anyway.

### 2. Run the check
Open **Actions → Connection check → Run workflow**. A passing run prints `auth method: oauth_token (subscription)`, an Agent-Reach page read, the Tavily results, and Claude's summaries with their source links. It also prints a Discord line: `[needed]` if the webhook isn't set yet, or `[ok]` if it is. The webhook is checked with a read-only request, so nothing is posted.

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

## Where information comes from

The code decides what is searched and fetched. Claude only analyses the text it is given, and has no tools of its own, except for capped follow-up searches from Milestone 5.

| Source | Role | Cost | Status |
|---|---|---|---|
| **Tavily** ([research/search.py](research/search.py)) | Main planned searches, with date windows, domain filters and result counts set in code | 1 credit per basic search; 1,000 free a month | connection check |
| **Agent-Reach** ([research/agent_reach.py](research/agent_reach.py)) | Free extra source: page reading (Jina Reader) as the fallback when Trafilatura fails, plus Exa web search, GitHub and YouTube. Only channels that need no login are used. | free, no key | connection check |
| **Trafilatura** | First choice for extracting article text from pages | free, local | Milestone 2 |
| **RSS feeds and official calendars** | Feeds and upcoming events | free | Milestone 2 and 5 |
| **Claude WebSearch** | Follow-up searches to fill gaps, capped per run, with no WebFetch | your subscription limits | Milestone 5 |
| Firecrawl | Not used: Agent-Reach covers page reading for free | (would need a key) | — |

Agent-Reach is a third-party tool. It runs in a subprocess that doesn't receive this project's secrets, it is installed in a workflow step that has no secrets in its environment, and its output is treated as untrusted web content.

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
