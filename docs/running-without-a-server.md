# Running Ops Brain without a server

Ops Brain normally runs as one long-lived process: FastAPI, the Procrastinate worker and the Slack
Socket Mode connection, all started together by `core/app.py`. Two of those three have to be alive
when nothing is calling them, which is exactly what no serverless platform does.

This document covers the alternative: `scripts/tick.py` run from somewhere that has no process of
its own. **Read "What you give up" first** — the trade is real and it is not about latency.

---

## What you give up

**The Slack buttons stop working. All of them.**

Slack interactivity needs a URL that answers Slack's verification handshake and returns within three
seconds. A scheduled run is not listening when somebody clicks, and nothing queues the click.

| Gone | Where it lives today |
| --- | --- |
| **Done · On track · Slipping** on every task | `core/slack/blocks.py:43`, attached to every alert, follow-up and digest item |
| The **Slipping** modal (date picker + reason) | `core/slack/app.py:166` |
| **Approve / Reject** a date change | `core/slack/app.py:159` |
| **Approve / Reject / Approve all** meeting proposals | `core/slack/app.py:161` |
| `/ops plan` and `/ops why` | `core/slack/app.py:178` |

This matters more than it sounds. Ops Brain reads Notion and ranks work; **the buttons are the only
way anything gets back in.** Without them it can tell people things and never hear anything back,
and Notion only stays accurate if people go and update it by hand — which is the problem the tool
exists to solve.

Outgoing messages are unaffected: the digest, slip alerts and follow-ups all still arrive, because
posting is an outbound API call. It is only the replies that are lost.

So the honest version of this setup is: **Ops Brain becomes a reporting tool, and Notion becomes the
place people act.** If that is not acceptable, host the process instead — it is one container, no
public URL, and roughly $5/month.

---

## Option A — GitHub Actions (recommended if you do this)

Free, runs real CPython with the real dependencies, proper encrypted secrets, and `scripts/tick.py`
is the same code path the hosted service uses.

### 1. Push the repo

The workflows live in `.github/workflows/`. They do nothing until the branch is on GitHub.

### 2. Add the secrets

**Settings → Secrets and variables → Actions → New repository secret.** Names must match exactly:

| Secret | Notes |
| --- | --- |
| `DATABASE_URL` | Neon **pooled** |
| `DATABASE_URL_UNPOOLED` | Neon **direct** |
| `NOTION_PAT` | |
| `SLACK_OAUTH_TOKEN` | `xoxb-…`. The app token is **not** needed — no Socket Mode here |
| `SLACK_ALERTS_CHANNEL` | `C…` |
| `GROQ_API_KEY` | only if you want meeting extraction |

Founder lane, if configured — **all seven or none**, since a partly configured lane is not built
(`core/runtime.py`): `FOUNDER_DATABASE_URL`, `FOUNDER_DATABASE_URL_UNPOOLED`, `NOTION_FOUNDER_PAT`,
`NOTION_FOUNDER_TASKS_DS`, `NOTION_FOUNDER_PROJECTS_DS`, `NOTION_FOUNDER_MEETINGS_DS`,
`FOUNDER_SLACK_IDS`.

### 3. Migrate, once

Actions never migrates — that is deliberate, since a schema change racing a scheduled run is how you
get a half-applied migration. Run it yourself from a machine with the `.env`:

```bash
python scripts/migrate_all.py
```

### 4. Check it before trusting it

Actions tab → **digest** → **Run workflow** → tick **dry** → Run. It prints every digest it would
send, and sends nothing. This is where owner-name mismatches surface: `tasks.owner` is matched
against `people.name` and their aliases, so anyone whose Notion name has no match routes to their
lead instead. Fix those in Notion, or add an alias, before the first real send.

Then run it again without `dry`.

### Three limits that will bite you

**Free minutes decide your real cadence.** A private repo on the Free plan gets **2,000 minutes a
month**, and GitHub bills every run as a whole minute even when it takes 40 seconds. At `*/30` that
is 48 runs a day, about 1,440 minutes, leaving headroom for the digest and manual runs. Going to
`*/5` would need **8,640 minutes a month** — four times the allowance. A **public** repo has
unlimited minutes and can run `*/5`; that is the only thing standing in the way.

**Scheduled workflows are best-effort.** GitHub queues them and runs them late under load — commonly
5–20 minutes, occasionally not at all. For a morning digest this is irrelevant (hence 08:57 rather
than 09:00). For slip alerts it means the real figure is "within the hour, usually", not 30 minutes.

**GitHub disables cron workflows after 60 days of repository inactivity.** Silently, with no alert.
If nobody pushes for two months, Ops Brain stops and nothing says so. Put a reminder somewhere, or
accept that you will find out from a user.

---

## Option B — Claude cloud scheduled tasks

Workable, with one strong caveat and one sharp edge.

**The hourly minimum applies to the Schedule trigger, not the API trigger.** A task fired by
`POST /v1/claude_code/routines/{trig_…}/fire` has no interval floor — it is bounded by a
**per-task fire rate limit** (30/hour at the time of writing, shared with "Run now"). So an external
pinger or a Notion automation can drive it at roughly two-minute granularity.

The sharp edge: **every fire is a full Claude session** — a fresh container, a complete git clone,
the setup script, and an LLM session you prompt to run a four-second script. At two-minute
granularity that is ~700 agent sessions a day, billed against your Claude usage, to run a cron job.
Once a day for the digest is sensible. As a polling loop it is not.

If you do it:

- **Network access defaults to Limited.** Allowlist `*.neon.tech`, `api.notion.com`, `slack.com` and
  `api.groq.com`, or the run fails with a 403 or a DNS error rather than anything informative.
- **Environment variables are readable** by anyone with access to the environment — Anthropic's docs
  say so explicitly. Decide that consciously before putting `NOTION_FOUNDER_PAT` in one.
- **Schedule a few minutes past the hour.** Runs scheduled exactly on the hour start several minutes
  late.
- **A failed fire pauses a Notion automation** until a person resumes it. Combined with the fire
  cap, a busy editing afternoon can silently kill the pipeline. Keep a slower scheduled run as the
  backstop so the doorbell makes it *fast* and the sweep makes it *correct*.

Verify the current fire-rate limit and the `/fire` headers before building on them — the feature is
a research preview and the docs say the API surface may change.

---

## What `scripts/tick.py` does

One process, one job, then exit. No worker, no socket.

```bash
python scripts/tick.py              # sync, alert, extract meetings, follow-ups, sweep (all lanes)
python scripts/tick.py --digest     # the morning message; skips weekends and holidays
python scripts/tick.py --digest --dry   # print what would be sent, send nothing
python scripts/tick.py --sweep      # outbox only; cheap, safe to call very often
```

It is safe to run concurrently with itself, or with a hosted worker: the poll takes a per-lane
advisory lock, the outbox claims rows with `FOR UPDATE SKIP LOCKED`, and the digest checks
`db.digest_recipients_since`. An overlapping run skips rather than double-sends.

Exit codes: `0` success, `1` a lane failed or a delivery failed, `2` configuration error. It prints a
JSON summary and never prints a credential — so a red Action means something is genuinely wrong,
and a green one means the work was done.

The Procrastinate periodic jobs in `core/jobs.py` are inert in this mode: nothing runs them without
a worker. They stay for the hosted path.
