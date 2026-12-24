# AI research agent

A personal research agent. It searches the web for developments on chosen topics, uses Claude to rank them, and posts the best to Discord. It runs on GitHub Actions. Claude is called through the Claude Code CLI (`claude -p`) and signs in with a Claude subscription, not an API key.

**Status: Milestones 2 and 3 (analysis and Discord delivery), first version.** `python main.py run` researches each enabled topic in [config/topics.yaml](config/topics.yaml) and posts one report per topic to Discord.

## Posting news to Discord

On GitHub: go to **Actions → Research run → Run workflow**.
- Tick **dry_run** for the first try. The report then appears on the run's summary page and nothing is posted.
- Untick it to post to your Discord channel.
- Leave **topic** empty to run all enabled topics, or enter a slug such as `ai`.

Each topic can post to its own channel: `webhook` in [config/topics.yaml](config/topics.yaml) names the GitHub secret that holds that channel's webhook URL. A topic whose secret isn't set posts to the main channel (`DISCORD_WEBHOOK_URL`). See [Separate channels](CREDENTIALS.md#separate-channels-for-topics-optional). The usage-limit notice always goes to the main channel.

Each run does the following for each topic:
1. **Plan:** builds the topic's searches (`searches_per_topic`, 3 Tavily credits by default).
2. **Collect:** runs the searches on Tavily, covering the last 7 days.
3. **Filter in code:** drops duplicate URLs, URLs already reported, blocked sites and excluded words.
4. **Extract:** fetches each page (public addresses only, with time and size limits) and pulls out the text with Trafilatura. If that fails it tries Agent-Reach, then the publisher's own summary (the blurb a site shares for link previews), and failing that keeps the search snippet. Findings backed only by summaries or snippets get lower confidence. Broken links are dropped.
   - **Paywalls:** pages marked paywalled (`isAccessibleForFree: false`) get only the publisher's summary and are never sent to Agent-Reach; the agent doesn't try to get around paywalls. When a free source covers the same story, it becomes the main link and is listed first; a finding with only paywalled sources is marked "paywalled".
5. **Analyse:** one Claude call (Sonnet) groups the sources into distinct developments and scores relevance, significance and trending evidence. Claude cites source IDs and the code fills in the URLs.
6. **Rank in code:** works out recency with gradual decay and counts independent publishers, then applies the category weights from the brief. Findings below the topic's `min_score`, and headlines too similar to ones already posted, are dropped. Up to `max_findings` remain.
7. **Store and post:** saves to SQLite, then posts one message per topic to Discord: a single card listing every finding with its picture, dates and sources. Discord allows 4,000 characters per message, link addresses included, so a long report first drops the links on its extra sources (their names stay), then carries on in a second message. Category, score and confidence appear only in the run summary and dry runs. Mentions are disabled and rate-limited posts are retried. A report is recorded once posted, so the same report is never posted twice.

**Hakuba Snow** (`hakuba-snow`) starts with yesterday's snowfall, which [research/snow.py](research/snow.py) reads by code, with no Tavily credits and no Claude. The village figures are measured by Japan Meteorological Agency stations, midnight to midnight Japan time. The mountain figures are each resort's own latest report on hakubavalley.com: new snow, depth and season total in a table, with the snow surface under it. Reports older than yesterday are left out. Every report has the table, and says so if the figures can't be read. With no new articles, the snowfall is still posted once a day, even if the search or Claude fails; running again that day posts nothing unless there is news. The latest AUD to JPY rate comes next ([research/exchange.py](research/exchange.py), set by `exchange_rate` in topics.yaml); the European Central Bank publishes it each working day, so weekend and holiday reports show the last one, with its date. Up to two snow news articles follow, using one search and one call to the smaller Claude model.

The database lives on the **`state` branch**. It is restored before each run and saved afterwards, even if the run failed, so anything already posted is never posted again. Don't merge or delete that branch.

If Claude's usage limit, or the per-run call cap, is reached, the run stops calling Claude, keeps what it has, posts a short notice, and the next run carries on.

Locally: `python main.py run --dry-run` (needs `TAVILY_API_KEY` in `.env`).

## Connection check

`python main.py check` runs one Tavily search, sends the results to Claude through stdin, and validates Claude's structured JSON answer with Pydantic. It also confirms that Claude Code is signed in with the subscription.

## Setup

### 1. Credentials
Follow **[CREDENTIALS.md](CREDENTIALS.md)** to set up the three GitHub secrets: `CLAUDE_CODE_OAUTH_TOKEN`, `TAVILY_API_KEY` and `DISCORD_WEBHOOK_URL`. It includes step-by-step Discord webhook setup.

Every run of the connection check shows a **Credentials** table on its summary page with each secret marked as set or missing. If a secret needed for that run is missing, the job stops with an error saying where to add it. If only the Discord webhook is missing, the run shows a warning and carries on.

There's no browser login on a runner. Claude Code reads `CLAUDE_CODE_OAUTH_TOKEN` and uses it to sign in to your subscription. The **Log in to Claude Code** step runs `claude auth status`, which shows the sign-in in the log and stops the job if the token is invalid or has expired.

Do **not** add `ANTHROPIC_API_KEY`. If it is set, Claude Code uses it instead of the subscription and bills per token. The agent strips it from Claude's environment anyway.

### 2. Run the check
Open **Actions → Connection check → Run workflow**. A passing run prints `auth method: oauth_token (subscription)`, an Agent-Reach page read, the Tavily results, and Claude's summaries with their source links. It also prints a Discord line for each topic, showing which webhook and channel it posts to: `[ok]` if it works, `[needed]` if none is set, or `[fail]` if Discord rejects it. Webhooks are checked with a read-only request, so nothing is posted.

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
| **Japan Meteorological Agency and hakubavalley.com** ([research/snow.py](research/snow.py)) | Yesterday's measured snowfall for the Hakuba Snow topic | free, no key | in use |
| **Frankfurter** ([research/exchange.py](research/exchange.py)) | The European Central Bank's AUD to JPY rate for the Hakuba Snow topic | free, no key | in use |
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
