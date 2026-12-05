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
  GITHUB_TOKEN?: string
  GITHUB_REPO?: string           // "owner/name"
  DISPATCH_KV?: KVNamespace
}

const REPLAY_WINDOW_S = 60 * 5
const DISPATCH_EVERY_S = 300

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
 * Ask GitHub Actions to drain, at most once every few minutes.
 *
 * Every dispatch is a billed Actions minute, so firing per click would make a busy afternoon cost
 * more than hosting would have. The debounce is a cost control, not a correctness one: if KV fails
 * or the dispatch is skipped, the scheduled tick still drains. Clicks arrive late, never lost.
 */
async function requestDrain(env: Env): Promise<void> {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return
  if (env.DISPATCH_KV) {
    if (await env.DISPATCH_KV.get('last-dispatch')) return
    await env.DISPATCH_KV.put('last-dispatch', '1', { expirationTtl: DISPATCH_EVERY_S })
  }
  await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/dispatches`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: 'application/vnd.github+json',
      'User-Agent': 'ops-brain-doorbell',
    },
    body: JSON.stringify({ event_type: 'slack-click' }),
  })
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

    const raw = await req.text()
    const bad = await verify(req, raw, env.SLACK_SIGNING_SECRET)
    if (bad) return new Response(bad, { status: 401 })

    const ct = req.headers.get('content-type') || ''
    let body: any
    if (ct.includes('application/json')) {
      body = JSON.parse(raw)
      if (body.type === 'url_verification') return Response.json({ challenge: body.challenge })
    } else {
      const form = new URLSearchParams(raw)
      const payload = form.get('payload')
      if (payload) {
        body = JSON.parse(payload)
      } else {
        // A slash command: no payload envelope, just form fields.
        await queue(env, 'team', {
          kind: 'command', user: form.get('user_id') || '', actionId: form.get('command'),
          payload: Object.fromEntries(form), responseUrl: form.get('response_url'),
          channel: form.get('channel_id'),
        })
        ctx.waitUntil(requestDrain(env))
        return ACK('Working on it…')
      }
    }

    if (body.type === 'view_submission') {
      await queue(env, body.view?.private_metadata_lane || 'team', {
        kind: 'view_submission', user: body.user.id, actionId: null, payload: body,
      })
      ctx.waitUntil(requestDrain(env))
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
      ctx.waitUntil(requestDrain(env))
      return ACK('✓ Recording…')
    }

    return new Response('', { status: 200 })
  }
