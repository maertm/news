# Credentials setup

The agent needs **three secrets**. Each one goes in the same place on GitHub:

> https://github.com/maertm/news/settings/secrets/actions → **New repository secret**

| # | Secret name | What it is | Needed from | Expires |
|---|---|---|---|---|
| 1 | `CLAUDE_CODE_OAUTH_TOKEN` | Lets GitHub Actions sign in to Claude Code on your subscription | now | 1 year after you create it |
| 2 | `TAVILY_API_KEY` | Web search (free plan: 1,000 credits a month) | now | no |
| 3 | `DISCORD_WEBHOOK_URL` | Lets the agent post reports to one Discord channel | Milestone 3 (fine to add now) | no, until you delete the webhook |

Treat all three like passwords. Never paste them into code, issues, commit messages or chat. GitHub hides secret values in run logs automatically.

---

## 1. Claude: `CLAUDE_CODE_OAUTH_TOKEN`

A GitHub runner can't open a browser to log in, so it uses a long-lived OAuth token instead. The token is tied to your Claude subscription (Pro, Max, Ultra, Team or Enterprise).

1. On your PC, open **PowerShell** and install the Claude Code command line, if `claude --version` doesn't already work:
   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```
   Then open a new PowerShell window.
2. Run:
   ```powershell
   claude setup-token
   ```
3. A browser window opens. Sign in to your Claude account and approve access.
4. The terminal prints a token. **Copy it now**, because it isn't saved anywhere.
5. On GitHub, create a secret named `CLAUDE_CODE_OAUTH_TOKEN` and paste the token as its value.
6. Put a reminder in your calendar for about 11 months from now to repeat these steps. The token stops working after one year.

**Important:** don't create a secret called `ANTHROPIC_API_KEY`. If Claude Code finds one, it uses it instead of your subscription and bills per token.

## 2. Tavily: `TAVILY_API_KEY`

You already have this key. It starts with `tvly-`.

1. On GitHub, create a secret named `TAVILY_API_KEY` and paste the key as its value.
2. Leave pay-as-you-go **off** in the Tavily dashboard (https://app.tavily.com), so searches stop at the free 1,000 credits instead of charging you. The dashboard also shows how many credits each month's runs have used.

## 3. Discord: `DISCORD_WEBHOOK_URL`

A webhook is a special address that lets the agent post into **one channel**. It's a "write-only" link: it can't read your messages, and it can't post anywhere else.

### a. Choose or create a server
You need a server where you have the **Manage Webhooks** permission. Your own server always qualifies. To create one: in Discord, click **+** (Add a Server) at the bottom of the server list, then **Create My Own**, then **For me and my friends**, and give it a name.

### b. Create a channel for the reports (recommended)
Next to **Text Channels**, click **+**, name the channel something like `research-reports`, then click **Create Channel**.

### c. Create the webhook
1. Hover over the channel and click the **gear icon** (Edit Channel).
2. Open **Integrations**, then **Webhooks**. Click **New Webhook**, or **Create Webhook** if this is the channel's first one.
3. Click the new webhook to expand it:
   - **Name:** `Research Agent`. This is the name shown on each post.
   - **Channel:** check it is `#research-reports`.
   - Optionally, upload an avatar picture.
4. Click **Save Changes**, then **Copy Webhook URL**. The URL looks like `https://discord.com/api/webhooks/1234567890/AbC...`.

### d. Add it to GitHub
Create a secret named `DISCORD_WEBHOOK_URL` and paste the URL as its value.

### e. Check it
Run **Actions → Connection check**. The log should show:
```
[ok] Discord: webhook 'Research Agent' found (channel …); nothing was posted
```
If the secret isn't set, the run summary marks it as **missing** and the log shows `[needed] Discord: …`.

### If the URL ever leaks
Anyone with the URL can post into that channel. In **Edit Channel → Integrations → Webhooks**, delete the webhook. The old URL stops working immediately. Then create a new webhook and update the GitHub secret.

---

## Things that need **no** credentials

| Tool | Why no credential is needed |
|---|---|
| **Agent-Reach** | Only its channels that need no login are used: web reading and search (Jina Reader, Exa), GitHub and YouTube. Don't run `agent-reach login` with your accounts for this project. Reddit, X and the other login channels borrow browser cookies, which don't belong on a GitHub runner. |
| **Claude WebSearch** (follow-up searches, Milestone 5) | It uses the same Claude token as step 1. |
| **Firecrawl** | Not used. It would need a `FIRECRAWL_API_KEY` if added later. |

## Running on your own PC (optional)

For local runs, copy `.env.example` to `.env` and fill in the same values. `.env` is listed in `.gitignore`, so it is never committed. Locally, `CLAUDE_CODE_OAUTH_TOKEN` can stay empty if you're signed in to `claude` in your terminal.

## Checklist

- [ ] `CLAUDE_CODE_OAUTH_TOKEN` added, with a calendar reminder to renew it in about 11 months
- [ ] `TAVILY_API_KEY` added, with pay-as-you-go left off
- [ ] `DISCORD_WEBHOOK_URL` added
- [ ] No `ANTHROPIC_API_KEY` secret exists
- [ ] The repository is **private** (Settings → General)
- [ ] **Actions → Connection check → Run workflow (full)** passes
