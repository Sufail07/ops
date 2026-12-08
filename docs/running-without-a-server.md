# Running Ops Brain without a server

Ops Brain normally runs as one long-lived process: FastAPI, the Procrastinate worker and the Slack
Socket Mode connection, all started together by `core/app.py`. Two of those three have to be alive
when nothing is calling them, which is exactly what no serverless platform does.

This document covers the alternative: `scripts/tick.py` run from somewhere that has no process of
its own. **Read "What you give up" first** — the trade is real and it is not about latency.

---

## What you give up

**Less than this document used to say.** The Slack buttons survive, via an edge doorbell
(`edge/slack-doorbell/`): a Cloudflare Worker that verifies Slack's signature, opens the Slipping
modal inside the three seconds a `trigger_id` lives, queues the interaction, and acks. The real work
happens on the next drain, in Python, with every permission check unchanged.

What that costs:

| | |
| --- | --- |
| **Delay** | A click shows "✓ Recording…" at once; the real result lands a few minutes later, when the drain runs |
| **Late rejections** | Press Done on somebody else's task and the refusal arrives with that delay, not instantly |
| **Local testing** | Socket Mode and a Request URL are mutually exclusive per Slack app, so once this is on, clicks go to the Worker from any workspace. Keeping local button testing needs a second Slack app |
| **One more surface** | Cloudflare, with the two database URLs in its secrets |

What it does **not** cost: no button is lost, no approval moves to Notion, and no business logic is
duplicated outside Python. The Worker holds a Postgres role that can `INSERT` into one table and
nothing else — it records intent and never grants it.

Outgoing messages were never at risk: the digest, slip alerts and follow-ups are outbound API calls.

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

**The 60-day auto-disable does not apply here, but read the condition before relying on that.**
GitHub's rule is scoped to public repositories: *"In a public repository, scheduled workflows are
automatically disabled when no repository activity has occurred in 60 days."* This repo is private,
so the schedule keeps running however quiet the repo goes. The catch is that this is the one
sentence that flips if the repo is ever made public to get unlimited minutes — the change that buys
`*/5` is the same change that introduces the silent stop.

**Running out of minutes is the silent stop that does apply.** The default Actions spending limit
is $0, and on a private repository that makes the end of the allowance a hard stop until the next
billing cycle rather than a slow accrual. The tick alone is ~1,460 of the 2,000, so the drain is
what decides whether a busy month fits. Either keep headroom or set a spending limit; a few hundred
extra minutes costs single-digit dollars and removes the failure mode entirely.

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
python scripts/tick.py --drain      # run the Slack clicks the doorbell queued
python scripts/tick.py --notes-pending  # meeting notes waiting to be read (for the routine agent)
python scripts/tick.py --notes-save F   # store what the agent extracted; non-zero exit if invalid
```

It is safe to run concurrently with itself, or with a hosted worker: the poll takes a per-lane
advisory lock, the outbox claims rows with `FOR UPDATE SKIP LOCKED`, and the digest checks
`db.digest_recipients_since`. An overlapping run skips rather than double-sends.

Exit codes: `0` success, `1` a lane failed or a delivery failed, `2` configuration error. It prints a
JSON summary and never prints a credential — so a red Action means something is genuinely wrong,
and a green one means the work was done.

The Procrastinate periodic jobs in `core/jobs.py` are inert in this mode: nothing runs them without
a worker. They stay for the hosted path.

---

## The edge doorbell

`edge/slack-doorbell/` — a Cloudflare Worker. Free tier is ample: ~0.3% of the daily request
allowance for a team clicking a few hundred times, and the 10ms CPU budget is generous because
waiting on the network does not count against it. The Worker does an HMAC and one `INSERT`.

```bash
cd edge/slack-doorbell && npm install
npx wrangler kv namespace create DISPATCH_KV   # paste the id into wrangler.toml
npx wrangler secret put SLACK_SIGNING_SECRET   # Basic Information -> App Credentials
npx wrangler secret put SLACK_BOT_TOKEN        # only used to open the Slipping modal
npx wrangler secret put DATABASE_URL           # as the INSERT-only doorbell role
npx wrangler secret put FOUNDER_DATABASE_URL
npx wrangler secret put GITHUB_TOKEN           # fine-grained PAT, this repo only
npx wrangler deploy
```

Then in the Slack app: **turn Socket Mode off**, and set the Request URL, the Interactivity URL and
the `/ops` command URL to the Worker's `https://…workers.dev` address.

**Give the Worker its own Postgres role**, in both lane databases, so a compromised Worker cannot
read a single task:

```sql
CREATE ROLE doorbell LOGIN PASSWORD '…';
GRANT INSERT ON slack_clicks TO doorbell;
GRANT USAGE ON SEQUENCE slack_clicks_id_seq TO doorbell;
```

### Why the debounce matters

The Worker asks GitHub to drain by `repository_dispatch`, at most once per five minutes, tracked in
KV. Every dispatch is a **billed Actions minute**, so firing on every click would make a busy
afternoon cost more than hosting. Without the KV namespace the Worker still works — it just
dispatches every time.

The debounce is a cost control, not a correctness one. The scheduled tick drains as well
(`tick.yml`, `if: always()`), so a dispatch that was debounced away, dropped, or never sent because
Cloudflare was down means clicks arrive **late, not lost**.
