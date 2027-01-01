# AI research agent

A personal agent that searches the web for news on chosen topics, has Claude pick out what matters, and posts a short report on each topic to Discord. It runs on GitHub Actions and uses a Claude subscription, not an API key.

## Run it

1. Follow [CREDENTIALS.md](CREDENTIALS.md) to add the three secrets (Claude, Tavily and Discord).
2. **Actions → Connection check** confirms they work. It posts nothing.
3. **Actions → Research run** posts the reports. Leave **topic** empty for all topics, or enter one such as `ai`. Tick **dry_run** to see the report on the run's summary page without posting it.

**Hakuba Snow** also runs by itself every day at about 10:17 Japan time (12:17 in Sydney, or 11:17 in winter), once the resorts have posted their morning reports. The other topics only run when you start them. To change this, edit `schedule` and `TOPIC` in [research.yml](.github/workflows/research.yml).

## How it works

1. **Search:** runs each topic's searches on Tavily.
2. **Filter:** drops blocked sites, excluded words and anything already reported. Hakuba Snow also drops articles more than 36 hours old (`max_article_age_hours`).
3. **Read:** gets each article's text with Trafilatura, or Agent-Reach if that fails. Paywalled or unreadable pages use the publisher's summary or the search snippet.
4. **Analyse:** one Claude call per topic groups the articles into stories and scores them. Claude has no tools and treats web pages as untrusted.
5. **Rank:** adds how recent each story is and how many publishers cover it, then keeps the best.
6. **Post:** sends one Discord message per topic, or more if it is too long. The same report is never posted twice.

If Claude's usage limit is reached, the run stops, posts a notice, and the next run carries on.

**Hakuba Snow** also shows yesterday's snowfall and the AUD to JPY rate, read directly from their sources without Tavily or Claude. With no new articles, the snowfall still posts once a day.

## Change it

- [config/topics.yaml](config/topics.yaml): topics, searches, preferred and blocked sites, number of articles, and the Discord channel. Preferred sites only count if the topic sets `preferred_domains_mode`.
- [config/config.yaml](config/config.yaml): Claude models, limits, and the name and picture style used in Discord.

## Services

| Service | Used for | Cost |
|---|---|---|
| Tavily | Searching | 1,000 free credits a month; a run of all four topics uses about 13 |
| Claude Code | Analysis | Your subscription's usage limits |
| Agent-Reach | Backup page reader | Free |
| Japan Meteorological Agency, hakubavalley.com | Snowfall | Free |
| Frankfurter | European Central Bank exchange rate | Free |

RSS feeds and event calendars are not built.

## Run it on your PC

Needs Python 3.11, and Claude Code signed in.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
```

Add your Tavily key to `.env`, then:

```
pytest -q
python main.py check
python main.py run --dry-run --topic ai
```

## Keep in mind

- Don't merge or delete the `state` branch. It holds the history that prevents repeats.
- Never add `ANTHROPIC_API_KEY`. It would be billed per use instead of using your subscription.
- The Claude token expires after a year. It is for your own use only, so don't share it.
