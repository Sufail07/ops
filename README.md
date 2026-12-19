# Ops Brain

Records a meeting, turns what was agreed into owned, dated, dependency-linked work in Notion, ranks that work against company goals, and warns the right people in Slack the moment something slips — before it breaks a deadline.

- **Notion** is the task system and the interface. No custom front-end.
- **Slack** is how people hear about things. Approval happens on the Notion board.
- **The thinking is plain, tested code.** Dates, rankings, risk and dependencies are arithmetic and graph traversal. A language model is used for exactly one thing: reading a transcript.
- **The system proposes, a person decides.** Every task arrives as a draft and is invisible to everything until somebody promotes it.

> **Status:** built and running, with **314 automated tests**. There is no server: a Cloudflare Worker takes the incoming messages, a Claude routine does the reading, and a scheduled job does the rest. See [How it runs](#how-it-runs).

## What it does

1. **Meeting → transcript.** A notetaker bot joins the call (Recall.ai, transcribed by Soniox), or somebody drops a phone recording into Slack. Speaker names come from the meeting platform, not guesswork.
2. **Transcript → a meeting page.** Summary, decisions, and the full transcript in a collapsed toggle, on one Notion row.
3. **Transcript → draft tasks.** English, Hindi and Gujarati mixed inside single sentences. Each task quotes the sentence it came from. Owners, dates and goals are resolved where they were said and left blank where they were not — never guessed.
4. **Approval in Notion.** Tasks arrive as `Draft`, related back to their meeting so they appear under its **Action items**. Move one out of Draft and it becomes real work; move it to `Rejected` and it is ignored.
5. **Slip detection.** When a due date moves, the dependency graph is recomputed and every downstream owner gets one Slack message naming the cause and the goal at risk.
6. **Priorities with a reason**, follow-ups inside working hours, and goal health written back to Notion.

## How it works

```
  meeting ──► Recall.ai ──► Soniox ──► transcript
                   │
                   ▼ webhook
       ┌───────────────────────────┐
       │  DOORBELL  (Cloudflare)   │  verifies the signature, writes ONE row,
       │  /  /recall  /soniox      │  wakes the reader. Holds a Postgres role
       └───────────┬───────────────┘  that can INSERT into two tables and
                   │ fire             READ NOTHING AT ALL.
                   ▼
       ┌───────────────────────────┐
       │  READER  (Claude routine) │  the only step that needs a model
       └───────────┬───────────────┘
                   ▼
       Notion: meeting page + draft tasks      Slack: "ready to review" + link
                   │
                   ▼  a person moves a task out of Draft
       ┌───────────────────────────┐
       │  WATCHER  (every 30 min)  │  sync → dependency graph → priority →
       │  scripts/tick.py          │  slip alerts → follow-ups → outbox sweep
       └───────────────────────────┘  ZERO model calls
```

Design rules that matter when you change the code:

- **Notion is the truth; Postgres is a cache, a queue and a log.** The cache is rebuilt from Notion on every sync.
- **Property names are configuration, not code.** `config/notion_properties.yaml` names every column as that workspace spells it; `null` means the column does not exist and is then neither read nor written. `core/notion/mapping.py` holds the reference schema, not the live one.
- **Drafts are invisible.** A task in an ignored status (`Draft`, `Rejected`) never becomes a `Task` object, so it is never ranked, chased, alerted on, counted toward a goal, or written back to. One skip in `map_task` instead of a special case in every consumer — and the same test decides which ids a dependency may point at, so an approved task cannot keep an edge to a draft.
- **`Rejected` is not `Archived`.** Archived maps to `done`; rejecting by archiving would report the work finished and count it toward goal health as a success.
- **Alerts survive crashes.** An alert is written to `alert_outbox` in the *same atomic write* as the change that caused it. A sweep sends anything unsent, once.
- **A printed notice is not a sent one.** A notifier declares whether it reaches a person (`delivers`). Without that, a run with no Slack token marks its notice delivered and the sweep that exists to retry it can never find it again.
- **Everything is idempotent.** Unique keys (`followups.dedupe_key`, `proposals(meeting_id, local_id)`, `meeting_events(source, event_id)`) and a per-lane lock stop duplicates.
- **The event log is append-only**, enforced by a trigger. A meeting read once cannot be read twice.
- **Writes are batched.** Neon is far away, so related reads and writes are pipelined into one round trip (`core/db.py`). Don't add per-row queries in loops.

## Quick start

**You need:** Python 3.12, a [Neon](https://neon.tech) Postgres project, a Notion workspace and an integration token, a Slack workspace, and a [Recall.ai](https://recall.ai) key if you want meetings recorded.

### 1. Install

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .                                      # pip install -e ".[dev]" for tests
```

### 2. Configure

```bash
cp .env.example .env                    # then fill it in; never commit .env
```

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | Neon **pooled** URL |
| `DATABASE_URL_UNPOOLED` | Neon **direct** URL, for migrations (falls back to the pooled one) |
| `TEST_DATABASE_URL`, `TEST_DATABASE_URL_UNPOOLED` | A **throwaway** Neon branch for tests. See [Testing](#testing). |
| `NOTION_PAT` | Notion token |
| `NOTION_TASKS_DS`, `NOTION_PROJECTS_DS`, `NOTION_MEETINGS_DS` | **Data-source ids** of your three databases. The defaults in `core/settings.py` belong to an older workspace — always set these. |
| `SLACK_OAUTH_TOKEN`, `SLACK_ALERTS_CHANNEL` | Bot token and alerts channel id |
| `RECALL_API_KEY`, `RECALL_REGION` | The notetaker. Regions are isolated; a key is valid in exactly one. |
| `RECALL_WEBHOOK_SECRET` | The **workspace** verification secret, not the per-endpoint one |
| `PUBLIC_BASE_URL` | The doorbell's URL; webhooks are sent here |
| `RECALL_TEAM_CALENDAR_ID`, `RECALL_FOUNDER_CALENDAR_ID` | Which calendar belongs to which lane. A calendar nobody mapped is **skipped**, never defaulted. |
| `GROQ_API_KEY` | Optional. Only needed if a model, rather than the routine, should read transcripts. |
| `ADMIN_TOKEN` | Bearer token for `/admin/*`; unset disables the admin API |
| `FOUNDER_*`, `NOTION_FOUNDER_*` | The founder lane. **All seven or none.** See [Lanes](#lanes). |
| `TIMEZONE`, `WORK_START`, `WORK_END`, `WORK_DAYS` | Working hours (default Asia/Kolkata, 09:30–18:30, Mon–Sat) |

List-valued settings accept `a,b,c` or a JSON array, and an **empty value means none**. That matters: a scheduled run substitutes an unset secret as an empty string, and an empty list used to be a parse error that killed the process before it did any work.

### 3. Notion

Three databases. Name every column in `config/notion_properties.yaml` as your workspace spells it — nothing is assumed, and `null` means the column is absent.

| Database | Read | Written back |
| --- | --- | --- |
| **Tasks** | title, status, due, assignee, owner text, goal relation, depends-on relation, meeting relation | projected finish, agreed date, and priority / risk / reason **if you add columns for them** |
| **Projects** (= goals) | title, target date, weight | health, health reason |
| **Meeting Notes** | title, **date** | the page itself: summary, decisions, transcript |

The meeting **Date** is load-bearing: the pipeline queries Meeting Notes with a `Date on_or_after` filter, so a page written without it is invisible for good.

```bash
python scripts/prepare_notion.py        # adds Draft, Rejected and an owner-text column
```

That script cannot do one thing — Notion's API has no way to create or edit a **view**, so filtering `Draft` out of the board's default view is a manual step.

### 4. Slack

Create an app **From a manifest** using [`slack-manifest.yaml`](slack-manifest.yaml). Install it, then point **Interactivity**, **Slash Commands** and **Event Subscriptions** at the doorbell's URL and turn **Socket Mode off**. Create the alerts channel and `/invite` the bot.

Event Subscriptions is the one screen that verifies the URL on the spot — do it first, and a green tick there proves the signing secret matches before anything else depends on it.

### 5. Database

```bash
python scripts/migrate_all.py           # every lane; never run alembic directly
```

## How it runs

Nothing of ours is hosted. Three pieces, and only one of them needs intelligence.

**The doorbell** — `edge/slack-doorbell/`, a Cloudflare Worker. It verifies a signature, writes one row, and wakes the reader. Its Postgres role can `INSERT` into two tables and read nothing, so a compromised Worker cannot see a single task.

```bash
cd edge/slack-doorbell && npm install && npx wrangler deploy
```

Secrets go in with `wrangler secret put`: `SLACK_SIGNING_SECRET`, `SLACK_BOT_TOKEN`, `DATABASE_URL` (as the INSERT-only role), `RECALL_WEBHOOK_SECRET`, `SONIOX_CALLBACK_SECRET`, `CLAUDE_ROUTINE_TRIGGER_ID`, `CLAUDE_ROUTINE_TOKEN`.

```sql
CREATE ROLE doorbell LOGIN PASSWORD '…';
GRANT INSERT ON slack_clicks, meeting_events TO doorbell;
GRANT USAGE ON SEQUENCE slack_clicks_id_seq, meeting_events_id_seq TO doorbell;
```

**The reader** — a Claude routine running [`config/routines/extract.md`](config/routines/extract.md). Woken by the doorbell, it carries out queued clicks, drains finished meetings into Notion, reads each new transcript, and saves the summary, decisions and draft tasks.

**The watcher** — `scripts/tick.py`, on a schedule. It makes **no model calls at all**: sync, dependency graph, ranking, slip alerts, follow-ups, outbox sweep.

```bash
python scripts/tick.py              # the full cycle, every lane
python scripts/tick.py --digest     # the morning message (skips non-working days)
python scripts/tick.py --drain      # carry out queued Slack clicks
python scripts/tick.py --meetings   # drain finished meetings into Notion
python scripts/tick.py --sweep      # redeliver the outbox only
```

`.github/workflows/` runs `tick` every 30 minutes and `digest` each morning. Read **[docs/running-without-a-server.md](docs/running-without-a-server.md)** for the secrets it needs and the limits that bite — a private repository gets 2,000 Actions minutes a month, and GitHub bills every run as a whole minute.

## Meetings

From Slack, in the channel the meeting belongs to:

```
/notetaker https://meet.google.com/abc-defg-hij   Monday standup
```

or from a checkout:

```bash
python scripts/record_meeting.py --url https://meet.google.com/abc-defg-hij
python scripts/connect_calendar.py --lane team --client-id … --client-secret …
```

The first two send the notetaker into a call happening now — the same bot, the same recording config, the same `meeting_bots` row, so nothing downstream can tell them apart (`core/meetings/invite.py`). The last connects a mailbox's calendar once, so the bot joins whatever that address is invited to — which makes inviting it the signal that a meeting should be recorded.

`/notetaker` takes its lane from the channel it was typed in, the same rule a dropped recording follows. It is also the one place with a default: a channel nobody mapped falls back to `team` rather than refusing, because otherwise the command does nothing until the channel lists are filled in. Every reply names the lane it chose, so a founder who runs it somewhere unmapped sees where the notes are going while the call is still running. `/ops notetaker <link>` is the same command, and the fallback worth knowing: slash command names are first-come across the whole workspace, so a name that works today can be taken tomorrow. `/invite` is a Slack built-in no app may claim, and `/join` is refused as well.

Two things that cost an afternoon if missed: Google's consent screen must be **Published or Internal**, or refresh tokens expire after seven days and recordings silently stop; and the lane is decided from the calendar an event arrived on, **before anybody speaks**, so each lane needs its own mailbox.

## Approval

Every proposed task is created in Notion as `Draft`, related to its meeting.

| You do | Then |
| --- | --- |
| Move it out of `Draft` | It becomes real work — ranked, watched, chased if it slips |
| Move it to `Rejected` | Ignored entirely; not chased, and not counted as done |
| Leave it | Nothing happens. A draft costs nothing. |

The watcher notices within half an hour and records who decided what. Two consequences worth knowing: **anyone who can edit the board can approve** — Notion will not police a status change the way a Slack button could — and approval is noticed on the next sweep rather than instantly, because Notion cannot call us back.

`python scripts/decide.py --approve --as <name>` does the same thing from a terminal, through the same permission checks.

## Lanes

Ops Brain runs the same engine over two populations that never meet.

| | `team` | `founder` |
| --- | --- | --- |
| Notion | the three shared databases | three separate ones, a separate integration |
| Postgres | `DATABASE_URL` | `FOUNDER_DATABASE_URL` — a different database |
| Slack | DMs, with the alerts channel as a fallback | DMs to founders only; **never** a channel |
| Approval | any linked person | only `FOUNDER_SLACK_IDS`; `is_lead` grants nothing |

Pay, hiring, performance and fundraising cannot be allowed into the shared databases, and Notion has no row-level permissions — an integration granted a database can read every row in it. So the boundary is not a column or a filter: it is a second key and a second database, and the team path holds neither. The graph engine, the priority engine and `core/digest.py` know nothing about lanes.

The founder lane is built only when **all seven** settings are present. An empty approver list does not mean "anyone": `is_approver` falls open when no lead exists, so a lane without approvers would hand founder approval to every linked user. It is refused instead.

```bash
python scripts/prove_lane_isolation.py   # Notion must REFUSE the team key on founder pages
```

Run it before any real founder meeting is recorded, and again whenever the Notion connections change.

## Project layout

```
core/
  app.py            FastAPI app: health, webhook, admin (the hosted path; optional)
  lane.py           a lane: one Notion key, one database, one Slack audience
  poll.py           one cycle: drain clicks, then sync/alert/follow-up/sweep per lane
  services.py       slip alerts, outbox delivery and sweep, follow-up tick
  db.py             all SQL (batched, pipelined)
  http_sql.py       the same SQL over HTTPS, for sandboxes with no socket
  graph/            dependency graph: projected finish, slack, risk, goal health
  priority/         scoring, stable bands, "why" text
  followups/        working hours and follow-up rules
  extractor/        transcript → proposals, then deterministic validation
  meetings/         Recall and Soniox clients, transcripts, speakers, ingest, drain
  notion/           REST client, property mapping, sync, task creation
  slack/            Block Kit, button logic, click drain, notifier, user linking
  gateway.py        the single path to every model (LiteLLM), when one is used
config/             notion_properties.yaml, routines/, prompts/, routing.yaml
edge/slack-doorbell/  the Cloudflare Worker: verify, queue, wake
migrations/         Alembic 0001–0008
scripts/            tick, decide, record_meeting, connect_calendar, prepare_notion,
                    migrate_all, prove_lane_isolation, set_lead, demo, PDF builders
tests/              314 tests
```

## Testing

```bash
pip install -e ".[dev]"
pytest -q                                # about 6 minutes: every query is a real call to Neon
```

- Tests need `TEST_DATABASE_URL` (and `_UNPOOLED`) pointing at a **disposable Neon branch**.
- **The fixture drops and recreates the `public` schema on that database.** It refuses to run if the URL equals `DATABASE_URL`, but never point it at anything you care about.
- Don't run two sessions against the same test branch at once; they will drop each other's schema.
- Slack, Notion and Recall are faked. The doorbell has its own 31 tests covering signature verification for three different services.

## When things go wrong

| Failure | What happens |
| --- | --- |
| A Notion change is missed | The next sweep re-reads everything |
| Same event or click twice | Unique keys make it a no-op; one alert per cause per hour |
| Bad Notion data | Dependency cycles are rejected with a plain alert and the write refused; odd values become warnings |
| A Notion write fails mid-approval | Every task not created is reopened — nothing is half-applied |
| Slack can't DM someone | Goes to the alerts channel (never in a confidential lane — it is dropped instead) |
| Slack is down | Alerts wait in the outbox and retry with back-off, arriving marked "delayed" |
| A transcript never arrives | The event stays queued and is retried; a failed one alerts the lane |
| No Slack token on a run | Notices stay claimable rather than being marked delivered to nobody |

## Known limits

- **Approval is not instant.** Notion cannot call us back without a webhook on the integration, so a status change is noticed on the next sweep — up to half an hour.
- **Anyone who can edit the board can approve.** Moving to Notion traded the Slack approver gate away deliberately.
- **People must be linked to Slack** by email, then exact name. An unlinked owner's alerts go to their lead instead.
- **Only columns that exist get written.** Priority, risk and the "why" are computed for every task and discarded unless the board has somewhere to put them.
- **Extraction quality is unmeasured against a labelled set.** It has been checked on real meetings, not a corpus.
- **People must be told they are being recorded.** A bot in the participant list is visible; that is not consent. Agree the line that goes in every invite, and the rule for which meetings are never recorded.

## More

- [`docs/ops-brain-capabilities.pdf`](docs/ops-brain-capabilities.pdf): how it works today, for somebody who was not in the conversations
- [`docs/ops-brain-parts.pdf`](docs/ops-brain-parts.pdf): what each moving part is and owns
- [`docs/ops-brain-status.pdf`](docs/ops-brain-status.pdf): progress against the original plan
- [`docs/running-without-a-server.md`](docs/running-without-a-server.md): the no-host path and its limits
