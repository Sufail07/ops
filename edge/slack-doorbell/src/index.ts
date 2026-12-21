/**
 * The Slack doorbell.
 *
 * Slack gives a Request URL three seconds to respond, and nothing that runs Ops Brain can be that
 * URL: the graph engine, the ranking and the Notion writes all live in Python on a host that only
 * exists when a cron says so. This Worker closes that gap and does nothing else.
 *
 * It verifies the signature, opens the Slipping modal (the one thing that genuinely cannot wait --
 * a trigger_id is valid for three seconds), writes the interaction to `slack_clicks`, and acks with
 * a placeholder. `python scripts/tick.py --drain` does the real work on the next run.
 *
 * It records intent; it never grants it. There is no permission check here on purpose -- every one
 * of them runs in Python at drain time, against the lane that actually holds the row. A row written
 * here cannot cause anything a genuine click could not.
 *
 * Deliberately absent: Notion, ranking, task state, any read of the database. The Postgres role it
 * uses can INSERT into one table and nothing else.
 */
import { neon } from '@neondatabase/serverless'

export interface Env {
  SLACK_SIGNING_SECRET: string
  SLACK_BOT_TOKEN: string
  DATABASE_URL: string           // team lane, INSERT-only role
  FOUNDER_DATABASE_URL?: string  // founder lane, same
  RECALL_WEBHOOK_SECRET?: string // whsec_..., the WORKSPACE verification secret
  SONIOX_CALLBACK_SECRET?: string
  // The one-time verification_token Notion posts when a subscription is created. It is
  // both the proof we own this endpoint and the key every later delivery is signed with.
  NOTION_WEBHOOK_SECRET?: string
  // Channel -> lane for dropped recordings, comma separated. Channel ids are not secrets, so these
  // are plain vars; Python re-derives the same mapping and refuses a row that disagrees.
  TEAM_UPLOAD_CHANNELS?: string
  FOUNDER_UPLOAD_CHANNELS?: string
  FOUNDER_CALENDAR_ID?: string
  // The Claude routine that does the work. The Worker cannot run Python; this is how a meeting
  // that just ended becomes a Notion page without anybody typing a command.
  CLAUDE_ROUTINE_TRIGGER_ID?: string
  CLAUDE_ROUTINE_TOKEN?: string
  DISPATCH_KV?: KVNamespace
}

const REPLAY_WINDOW_S = 60 * 5

// Events whose arrival means there is something for the routine to do. Everything else is still
// queued -- the drain records it -- but does not justify waking a session.
const NEEDS_WORK = new Set([
  'recording.done',       // -> ask for a transcript
  'transcript.done',      // -> write the Notion page
  'recording.failed',     // -> tell somebody the meeting was lost
  'transcript.failed',
  'bot.fatal',
  'calendar.sync_events', // -> schedule or unschedule bots
])

/** Constant-time compare: a `===` on a signature leaks timing. */
function sameSignature(a: string, b: string): boolean {
  if (a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return diff === 0
}

async function verify(req: Request, raw: string, secret: string): Promise<string | null> {
  const ts = req.headers.get('x-slack-request-timestamp')
  const sig = req.headers.get('x-slack-signature')
  if (!ts || !sig) return 'missing signature headers'
  // Without the window a captured request could be replayed forever.
  if (Math.abs(Date.now() / 1000 - Number(ts)) > REPLAY_WINDOW_S) return 'timestamp outside the replay window'

  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`v0:${ts}:${raw}`))
  const expected = 'v0=' + [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, '0')).join('')
  return sameSignature(expected, sig) ? null : 'signature mismatch'
}

const b64ToBytes = (b64: string): Uint8Array =>
  Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))

const bytesToB64 = (bytes: Uint8Array): string =>
  btoa(String.fromCharCode(...bytes))

/**
 * Recall signs nothing like Slack does, so this cannot reuse verify() above.
 *
 *   headers    webhook-id / webhook-timestamp / webhook-signature  (svix-* on legacy accounts)
 *   signed     `{id}.{timestamp}.{body}`        -- dots, where Slack uses `v0:` and colons
 *   key        the whsec_ secret base64-DECODED -- Slack's is used as raw UTF-8
 *   compared   base64                           -- Slack compares hex
 *
 * Use the WORKSPACE verification secret. The webhooks dashboard also shows a per-endpoint secret,
 * and for accounts created on or after 2025-12-15 that one is simply the wrong key: every
 * signature fails and the meetings never arrive.
 *
 * The header can carry several space-separated signatures for 24 hours after a secret rotation,
 * so any match is a pass rather than only the first.
 */
async function verifyRecall(raw: string, h: Headers, secret: string | undefined): Promise<string | null> {
  const id = h.get('webhook-id') ?? h.get('svix-id')
  const ts = h.get('webhook-timestamp') ?? h.get('svix-timestamp')
  const sig = h.get('webhook-signature') ?? h.get('svix-signature')
  if (!secret) return 'no Recall verification secret is configured'
  if (!secret.startsWith('whsec_')) return 'the verification secret is not a whsec_ value'
  if (!id || !ts || !sig) return 'missing webhook signature headers'
  if (Math.abs(Date.now() / 1000 - Number(ts)) > REPLAY_WINDOW_S) return 'timestamp outside the replay window'

  const key = await crypto.subtle.importKey('raw', b64ToBytes(secret.slice('whsec_'.length)),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`${id}.${ts}.${raw}`))
  const expected = bytesToB64(new Uint8Array(mac))
  for (const versioned of sig.split(' ')) {
    const [version, value] = versioned.split(',')
    if (version === 'v1' && sameSignature(expected, value ?? '')) return null
  }
  return 'signature mismatch'
}

const csv = (v: string | undefined): string[] =>
  (v ?? '').split(',').map((x) => x.trim()).filter(Boolean)

/** Founder first, so a channel listed in both resolves to the lane that keeps it quieter. */
function laneForChannel(env: Env, channel: string | undefined): string | null {
  if (!channel) return null
  if (csv(env.FOUNDER_UPLOAD_CHANNELS).includes(channel)) return 'founder'
  if (csv(env.TEAM_UPLOAD_CHANNELS).includes(channel)) return 'team'
  return null
}

async function queueMeeting(env: Env, lane: string, row: {
  source: string; event: string; eventId: string; payload: unknown
}): Promise<void> {
  const sql = neon(laneUrl(env, lane))
  // Both vendors retry a delivery they believe failed; the unique index on (source, event_id)
  // makes the retry a no-op rather than a second Notion page full of duplicate proposals.
  await sql`
    INSERT INTO meeting_events (source, event, event_id, payload)
    VALUES (${row.source}, ${row.event}, ${row.eventId}, ${JSON.stringify(row.payload)})
    ON CONFLICT DO NOTHING`
}

/**
 * Recall's door. The lane stamped on the bot decides which queue this lands in -- but that is a
 * hint, not a grant: Python resolves the meeting through its own `meeting_bots` row and refuses
 * anything it cannot place.
 */
async function recallDoor(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const raw = await req.text()
  const bad = await verifyRecall(raw, req.headers, env.RECALL_WEBHOOK_SECRET)
  if (bad) return new Response(bad, { status: 401 })

  const body: any = JSON.parse(raw || '{}')
  const data = body.data ?? {}
  const stamped = data.bot?.metadata?.lane ?? data.recording?.metadata?.lane
  const founderCal = env.FOUNDER_CALENDAR_ID && data.calendar_id === env.FOUNDER_CALENDAR_ID
  const lane = stamped === 'founder' || founderCal ? 'founder' : 'team'

  const event = String(body.event ?? 'unknown')
  await queueMeeting(env, lane, {
    source: 'recall',
    event,
    eventId: req.headers.get('webhook-id') ?? req.headers.get('svix-id') ?? crypto.randomUUID(),
    payload: body,
  })
  // bot.done and the other lifecycle chatter are recorded but need no work, and every fire is a
  // whole cloud session. Waking one to be told there is nothing to do is pure cost.
  if (NEEDS_WORK.has(event)) ctx.waitUntil(fireRoutine(env, `A ${event} webhook arrived.`))
  return new Response('', { status: 200 })
}

/**
 * Notion signs the raw body with the verification token it handed us at subscription time:
 * X-Notion-Signature = "sha256=" + HMAC-SHA256(body, verification_token).
 *
 * Mirrors verify_notion_signature in core/app.py, which is where this scheme was first written
 * and is covered by tests. If the two ever disagree, the Python one is right.
 */
async function verifyNotion(raw: string, headers: Headers, secret: string | undefined): Promise<string | null> {
  const offered = headers.get('x-notion-signature')
  if (!secret) return 'no Notion verification token is configured'
  if (!offered) return 'missing signature header'

  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(raw))
  const hex = [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, '0')).join('')
  return sameSignature(`sha256=${hex}`, offered) ? null : 'signature mismatch'
}

// Notion events worth waking a session for. A property changing is how somebody approves a task
// -- moving it out of Draft -- and noticing that in seconds rather than on the next half-hourly
// sweep is the entire reason this endpoint exists.
//
// Everything else Notion sends is still queued and still recorded; it just does not justify a
// whole cloud session. Somebody fixing a typo in a meeting note is not news.
const NOTION_NEEDS_WORK = new Set(['page.properties_updated'])

/**
 * Did a person do this, or did we?
 *
 * Notion reports the editor of every change, and most property writes in this system are our own:
 * pressing Done or Approve in Slack ends as `lane.notion.update_page(...)` in core/slack/actions.py,
 * authenticated with NOTION_PAT. Notion sees an integration, not the person who tapped the button,
 * and -- Notion does not document whether it suppresses an integration's own edits -- may well
 * hand that change straight back to us.
 *
 * Firing a session for it is at best paying twice for one button press: the Slack doorbell already
 * woke the routine, and it was that very run which wrote the property. At worst it sustains
 * itself, because a run that writes a property produces the event that starts the next run.
 *
 * Nothing is lost by ignoring these. An event we authored carries no news -- the code made that
 * change and already acted on it. Only a person editing in the Notion UI tells us something the
 * database does not already know.
 *
 * Unknown means fire. An empty or missing `authors` is not evidence of a bot, and missing a real
 * approval is far worse than one redundant session: the task sits in Draft and somebody waits.
 */
function authoredOnlyByBots(body: any): boolean {
  const authors = Array.isArray(body?.authors) ? body.authors : []
  return authors.length > 0 && authors.every((a: any) => a?.type === 'bot')
}

/**
 * Notion's door.
 *
 * The first request is special and unsigned: on creating a subscription Notion posts a
 * verification_token once, to prove it can reach us. There is no secret to check it against yet,
 * so it is answered 200 and logged -- the token then has to be set as NOTION_WEBHOOK_SECRET by
 * hand. Refusing it would leave the subscription permanently unverifiable.
 */
async function notionDoor(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const raw = await req.text()
  let body: any
  try {
    body = JSON.parse(raw || '{}')
  } catch {
    return new Response('body is not JSON', { status: 400 })
  }

  if (body.verification_token) {
    // Printed, never stored: this runs once, by a person watching `wrangler tail` for it.
    //
    // The token MUST be in the log line. Notion sends it exactly once, in this body, and shows it
    // nowhere in its UI afterwards; the Worker does not queue this request, and Workers Logs are
    // off. So a line that announces the arrival without the value -- which is what this was --
    // loses the token for good, and the only way back is to delete the subscription in Notion and
    // create it again. It is a signing key, so it belongs in a tail somebody is watching and in
    // `wrangler secret put NOTION_WEBHOOK_SECRET`, not anywhere it is retained.
    console.log(`notion verification_token=${body.verification_token} -- set it as NOTION_WEBHOOK_SECRET`)
    return new Response('', { status: 200 })
  }

  const bad = await verifyNotion(raw, req.headers, env.NOTION_WEBHOOK_SECRET)
  if (bad) return new Response(bad, { status: 401 })

  const event = String(body.type ?? 'unknown')
  // Notion has no lane stamp -- a page belongs to whichever workspace the subscription is on, and
  // a confidential workspace has its own integration and so its own subscription. Team is the
  // only thing this Worker can honestly say; Python resolves the page against its own database
  // and refuses anything it cannot place, exactly as it does for a Recall bot.
  await queueMeeting(env, 'team', {
    source: 'notion',
    event,
    eventId: String(body.id ?? crypto.randomUUID()),
    payload: body,
  })
  // Queued above either way, so the record is complete and a bot-authored change is still
  // auditable. Only the decision to spend a session on it is filtered.
  if (NOTION_NEEDS_WORK.has(event) && !authoredOnlyByBots(body)) {
    ctx.waitUntil(fireRoutine(env, `A Notion ${event} event arrived.`))
  }
  return new Response('', { status: 200 })
}

/**
 * Soniox's door. Nothing is read out of the body on purpose: Soniox does not publish the shape of
 * what it posts, and a transcript that is finished and paid for must not be stranded because we
 * could not parse a callback. The drain polls for finished jobs regardless; this endpoint exists
 * so the callback has somewhere to succeed rather than being retried into the void.
 */
async function sonioxDoor(req: Request, env: Env): Promise<Response> {
  const offered = req.headers.get('authorization')
  if (!env.SONIOX_CALLBACK_SECRET || offered !== env.SONIOX_CALLBACK_SECRET) {
    return new Response('bad callback secret', { status: 401 })
  }
  return new Response('', { status: 200 })
}

/** `ops_done:founder:<task_id>` -> ['done', 'founder', '<task_id>']. Mirrors blocks.parse_action_id,
 *  including tolerance for the pre-lane form still sitting in Slack history. */
function parseActionId(raw: string): [string, string, string] {
  const [head, ...rest] = raw.split(':')
  const verb = head.replace(/^ops_/, '')
  const tail = rest.join(':')
  const [maybeLane, ...target] = tail.split(':')
  if (target.length && (maybeLane === 'team' || maybeLane === 'founder')) {
    return [verb, maybeLane, target.join(':')]
  }
  return [verb, 'team', tail]
}

function laneUrl(env: Env, lane: string): string {
  if (lane === 'founder') {
    if (!env.FOUNDER_DATABASE_URL) throw new Error('a founder click arrived but no founder database is configured')
    return env.FOUNDER_DATABASE_URL
  }
  return env.DATABASE_URL
}

async function queue(env: Env, lane: string, row: {
  kind: string; user: string; actionId: string | null; payload: unknown
  responseUrl?: string | null; channel?: string | null; ts?: string | null
}): Promise<void> {
  const sql = neon(laneUrl(env, lane))
  // ON CONFLICT DO NOTHING: Slack retries a delivery it believes failed, and the unique index on
  // the payload's trigger_id makes the retry a no-op rather than a second Done.
  await sql`
    INSERT INTO slack_clicks (kind, slack_user_id, action_id, payload, response_url, channel_id, message_ts)
    VALUES (${row.kind}, ${row.user}, ${row.actionId}, ${JSON.stringify(row.payload)},
            ${row.responseUrl ?? null}, ${row.channel ?? null}, ${row.ts ?? null})
    ON CONFLICT DO NOTHING`
}

/**
 * Wake the Claude routine that does the actual work.
 *
 * The Worker verifies and queues; it cannot run the Python that talks to Recall, Notion and
 * Postgres. Firing the routine is what closes that gap, so a meeting that ended a minute ago
 * becomes a Notion page without anybody running a command.
 *
 * Deliberately NOT debounced. Recall's post-meeting flow is two events a minute apart --
 * recording.done asks for a transcript, transcript.done writes the page -- and a debounce wide
 * enough to be useful would swallow the second one, leaving the transcript finished and never
 * collected. These events are two per meeting, not a stream.
 *
 * A failure here is logged and swallowed. The row is already queued, so the next fire (or a
 * scheduled run) still picks it up: the meeting is delayed, never lost.
 */
async function fireRoutine(env: Env, reason: string): Promise<void> {
  if (!env.CLAUDE_ROUTINE_TRIGGER_ID || !env.CLAUDE_ROUTINE_TOKEN) return
  try {
    const res = await fetch(
      `https://api.anthropic.com/v1/claude_code/routines/${env.CLAUDE_ROUTINE_TRIGGER_ID}/fire`,
      {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${env.CLAUDE_ROUTINE_TOKEN}`,
          'anthropic-beta': 'experimental-cc-routine-2026-04-01',
          'anthropic-version': '2023-06-01',
          'Content-Type': 'application/json',
        },
        // Only the event name, which came from a signature-verified payload. No ids and nothing
        // a participant said: the routine reads `text` as untrusted input, and it does the same
        // work regardless, so there is nothing to gain by widening what travels here.
        body: JSON.stringify({ text: `${reason} Run the flow.` }),
      },
    )
    if (!res.ok) console.error('routine fire failed', res.status, (await res.text()).slice(0, 200))
  } catch (e) {
    console.error('routine fire failed', e)
  }
}

/** The Slipping form. Static on purpose: building it needs no database, which is what lets it open
 *  inside the three seconds a trigger_id lives. The task id rides in private_metadata. */
function slipModal(taskId: string, lane: string) {
  return {
    type: 'modal',
    callback_id: 'ops_slip_submit',
    private_metadata: taskId,
    title: { type: 'plain_text', text: 'Propose a new date' },
    submit: { type: 'plain_text', text: 'Send for approval' },
    blocks: [
      { type: 'context', elements: [{ type: 'mrkdwn', text: `Nothing changes until this is approved · _${lane}_` }] },
      { type: 'input', block_id: 'due', label: { type: 'plain_text', text: 'New due date' },
        element: { type: 'datepicker', action_id: 'new_due' } },
      { type: 'input', block_id: 'reason', optional: true,
        label: { type: 'plain_text', text: 'Why?' },
        element: { type: 'plain_text_input', action_id: 'text', multiline: true, max_length: 500 } },
    ],
  }
}

const ACK = (text: string) => Response.json({ replace_original: false, response_type: 'ephemeral', text })

export default {
  async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    try {
      return await handle(req, env, ctx)
    } catch (e) {
      // 500 on purpose rather than a cheerful ack: Slack retries a 5xx, so a transient database
      // blip resolves itself. Returning 200 here would lose the click silently, and that is worse
      // than a button that visibly did nothing.
      console.error('doorbell failed', e)
      return new Response(String(e), { status: 500 })
    }
  },
}

async function handle(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    if (req.method !== 'POST') return new Response('ops-brain doorbell', { status: 200 })

    // Route on the path BEFORE verifying anything. verify() below demands Slack's signature
    // headers, so without this branch every Recall delivery is rejected at the door.
    const path = new URL(req.url).pathname
    if (path === '/recall') return await recallDoor(req, env, ctx)
    if (path === '/soniox') return await sonioxDoor(req, env)
    if (path === '/notion') return await notionDoor(req, env, ctx)

    const raw = await req.text()
    const bad = await verify(req, raw, env.SLACK_SIGNING_SECRET)
    if (bad) return new Response(bad, { status: 401 })

    const ct = req.headers.get('content-type') || ''
    let body: any
    if (ct.includes('application/json')) {
      body = JSON.parse(raw)
      if (body.type === 'url_verification') return Response.json({ challenge: body.challenge })
      if (body.type === 'event_callback') {
        const ev = body.event ?? {}
        // The channel decides the lane, exactly as the invited address does for a call. A
        // recording dropped anywhere else is ignored rather than filed somewhere plausible.
        const lane = ev.type === 'file_shared' ? laneForChannel(env, ev.channel_id ?? ev.channel) : null
        if (lane) {
          await queueMeeting(env, lane, {
            source: 'slack', event: 'file_shared',
            eventId: body.event_id ?? `${ev.file_id}:${ev.event_ts}`, payload: body,
          })
            }
        return new Response('', { status: 200 })
      }
    } else {
      const form = new URLSearchParams(raw)
      const payload = form.get('payload')
      if (payload) {
        body = JSON.parse(payload)
      } else {
        // A slash command: no payload envelope, just form fields.
        //
        // The channel decides the lane, exactly as it does for a dropped recording above. A
        // `/notetaker` typed in a founder channel has to queue into the founder database or the
        // founder drain never sees the row, and the notetaker never joins the call it was sent
        // to. Hardcoding 'team' here put every founder meeting request in the shared workspace.
        //
        // The `?? 'team'` is the only default lane in this system and it is deliberate.
        // Everywhere else an unmapped channel or calendar means stop -- see the file_shared
        // comment above, and Settings.lane_for_calendar in core/settings.py, which says in so
        // many words that there is no default. Stopping here would mean `/notetaker` silently does
        // nothing until somebody fills in TEAM_UPLOAD_CHANNELS and FOUNDER_UPLOAD_CHANNELS, and
        // today both are unset: the command would be dead on arrival for everybody. The cost is
        // real and accepted -- a founder who runs `/notetaker` from a channel nobody mapped gets that
        // meeting filed in the team lane. What makes it survivable is that the reply Python
        // posts names the lane it chose, so they see where the notes are going while the call is
        // still running and can map the channel. Do not "correct" this back to returning nothing.
        const channel = form.get('channel_id')
        const lane = laneForChannel(env, channel ?? undefined) ?? 'team'
        await queue(env, lane, {
          kind: 'command', user: form.get('user_id') || '', actionId: form.get('command'),
          payload: Object.fromEntries(form), responseUrl: form.get('response_url'),
          channel,
        })
        ctx.waitUntil(fireRoutine(env, 'A slash command was used and is queued.'))
        return ACK('Working on it…')
      }
    }

    if (body.type === 'view_submission') {
      await queue(env, body.view?.private_metadata_lane || 'team', {
        kind: 'view_submission', user: body.user.id, actionId: null, payload: body,
      })
      ctx.waitUntil(fireRoutine(env, 'A Slack form was submitted and is queued.'))
      return new Response('', { status: 200 })   // closes the modal
    }

    if (body.type === 'block_actions') {
      const action = body.actions?.[0]
      const [verb, lane, target] = parseActionId(action?.action_id || '')

      if (verb === 'slipping') {
        // The only thing that cannot be queued: a trigger_id is valid for three seconds.
        await fetch('https://slack.com/api/views.open', {
          method: 'POST',
          headers: { Authorization: `Bearer ${env.SLACK_BOT_TOKEN}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({ trigger_id: body.trigger_id, view: slipModal(target, lane) }),
        })
        return new Response('', { status: 200 })
      }

      await queue(env, lane, {
        kind: 'block_actions', user: body.user.id, actionId: action?.action_id, payload: body,
        responseUrl: body.response_url, channel: body.channel?.id, ts: body.message?.ts,
      })
      ctx.waitUntil(fireRoutine(env, 'A Slack button was pressed and is queued.'))
      return ACK('✓ Recording…')
    }

    return new Response('', { status: 200 })
  }
