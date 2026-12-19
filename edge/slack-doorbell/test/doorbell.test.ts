/**
 * The doorbell's job is to be trustworthy about three things: that a request really came from
 * Slack, that a founder click never reaches the team database, and that the modal opens inside the
 * three seconds a trigger_id lives. Everything else it does is queue a row.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'

const queued: any[] = []
const sqlCalls: string[] = []

// Capture which connection string the Worker reaches for -- that is the lane boundary.
vi.mock('@neondatabase/serverless', () => ({
  neon: (url: string) => {
    sqlCalls.push(url)
    return async (strings: TemplateStringsArray, ...values: unknown[]) => {
      queued.push({ url, values })
      return []
    }
  },
}))

const { default: worker } = await import('../src/index')

const ENV = {
  SLACK_SIGNING_SECRET: 'shh',
  SLACK_BOT_TOKEN: 'xoxb-test',
  DATABASE_URL: 'postgres://team',
  FOUNDER_DATABASE_URL: 'postgres://founder',
}
const CTX = { waitUntil: () => {}, passThroughOnException: () => {} } as any

async function sign(body: string, ts: number, secret = 'shh'): Promise<string> {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`v0:${ts}:${body}`))
  return 'v0=' + [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, '0')).join('')
}

async function post(payload: unknown, opts: { ts?: number; secret?: string } = {}) {
  const body = 'payload=' + encodeURIComponent(JSON.stringify(payload))
  const ts = opts.ts ?? Math.floor(Date.now() / 1000)
  return worker.fetch(new Request('https://doorbell/', {
    method: 'POST',
    headers: {
      'content-type': 'application/x-www-form-urlencoded',
      'x-slack-request-timestamp': String(ts),
      'x-slack-signature': await sign(body, ts, opts.secret),
    },
    body,
  }), ENV as any, CTX)
}

const click = (actionId: string) => ({
  type: 'block_actions',
  user: { id: 'U-RAHUL' },
  actions: [{ action_id: actionId, value: 'x' }],
  response_url: 'https://hooks.slack.test/r',
  channel: { id: 'C1' },
  message: { ts: '1.0' },
  trigger_id: 'trig-1',
})

beforeEach(() => {
  queued.length = 0
  sqlCalls.length = 0
  vi.restoreAllMocks()
})

describe('authenticity', () => {
  it('rejects a request that is not signed with our secret', async () => {
    const res = await post(click('ops_done:team:t1'), { secret: 'wrong' })
    expect(res.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it('rejects a captured request replayed later', async () => {
    const res = await post(click('ops_done:team:t1'), { ts: Math.floor(Date.now() / 1000) - 3600 })
    expect(res.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it('rejects a request with no signature headers at all', async () => {
    const res = await worker.fetch(new Request('https://doorbell/', { method: 'POST', body: 'x' }),
      ENV as any, CTX)
    expect(res.status).toBe(401)
  })
})

describe('lane routing', () => {
  it('sends a founder click to the founder database and nowhere else', async () => {
    await post(click('ops_done:founder:task-9'))
    expect(sqlCalls).toEqual(['postgres://founder'])
  })

  it('sends a team click to the team database', async () => {
    await post(click('ops_done:team:task-9'))
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('treats a pre-lane action id as team', async () => {
    await post(click('ops_done:task-9'))
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('sends a slash command typed in a founder channel to the founder database', async () => {
    await postCommand({ ...NOTETAKER, channel_id: 'C-PAY' },
      { ...ENV, FOUNDER_UPLOAD_CHANNELS: 'C-PAY,C-HIRING', TEAM_UPLOAD_CHANNELS: 'C-STANDUP' })
    expect(sqlCalls).toEqual(['postgres://founder'])
    expect(queued[0].values).toContain('C-PAY')   // the drain needs the channel to reply in it
  })

  it('sends a slash command typed in a team channel to the team database', async () => {
    await postCommand({ ...NOTETAKER, channel_id: 'C-STANDUP' },
      { ...ENV, FOUNDER_UPLOAD_CHANNELS: 'C-PAY', TEAM_UPLOAD_CHANNELS: 'C-STANDUP' })
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  // The one default lane in the system, and it is meant to be here: with the channel lists unset
  // -- which is how they ship -- the alternative is a command that silently does nothing. The
  // reply Python posts names the lane, so a founder in an unmapped channel sees it in time.
  it('deliberately falls back to the team database for a slash command from an unmapped channel', async () => {
    await postCommand({ ...NOTETAKER, channel_id: 'C-NOBODY-MAPPED-THIS' },
      { ...ENV, FOUNDER_UPLOAD_CHANNELS: 'C-PAY', TEAM_UPLOAD_CHANNELS: 'C-STANDUP' })
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('deliberately falls back to the team database for a slash command sent in a DM', async () => {
    await postCommand({ ...NOTETAKER, channel_id: 'D-RAHUL' })   // no channel lists configured at all
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('refuses a founder click when no founder database is configured', async () => {
    const res = await worker.fetch(await signedRequest(click('ops_done:founder:t1')),
      { ...ENV, FOUNDER_DATABASE_URL: undefined } as any, CTX)
    expect(res.status).toBeGreaterThanOrEqual(500)
    expect(queued).toHaveLength(0)
  })
})

describe('the modal', () => {
  it('opens inside the trigger_id window instead of queueing', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{"ok":true}'))
    await post(click('ops_slipping:team:task-9'))
    expect(fetchSpy).toHaveBeenCalledWith('https://slack.com/api/views.open', expect.anything())
    const sent = JSON.parse((fetchSpy.mock.calls[0][1] as RequestInit).body as string)
    expect(sent.trigger_id).toBe('trig-1')
    expect(sent.view.private_metadata).toBe('task-9')   // the drain reads the task id from here
    expect(queued).toHaveLength(0)                       // nothing queued: the submission comes later
  })

  it('does not call views.open for any other button', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{"ok":true}'))
    await post(click('ops_done:team:task-9'))
    expect(fetchSpy).not.toHaveBeenCalledWith('https://slack.com/api/views.open', expect.anything())
    expect(queued).toHaveLength(1)
  })
})

describe('acking', () => {
  it('answers a button press immediately with a placeholder', async () => {
    const res = await post(click('ops_done:team:task-9'))
    expect(res.status).toBe(200)
    expect(await res.json()).toMatchObject({ text: expect.stringContaining('Recording') })
  })

  it('echoes the url_verification challenge', async () => {
    const body = JSON.stringify({ type: 'url_verification', challenge: 'abc' })
    const ts = Math.floor(Date.now() / 1000)
    const res = await worker.fetch(new Request('https://doorbell/', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'x-slack-request-timestamp': String(ts),
        'x-slack-signature': await sign(body, ts),
      },
      body,
    }), ENV as any, CTX)
    expect(await res.json()).toEqual({ challenge: 'abc' })
  })
})

const NOTETAKER = {
  command: '/notetaker',
  user_id: 'U-RAHUL',
  response_url: 'https://hooks.slack.test/r',
  text: 'https://meet.google.test/abc-defg-hij',
}

/** A slash command arrives as bare form fields with no `payload` envelope -- that absence is how
 *  the Worker tells it apart from a button press, so these cannot go through post(). */
async function postCommand(fields: Record<string, string>, env: unknown = ENV) {
  const body = new URLSearchParams(fields).toString()
  const ts = Math.floor(Date.now() / 1000)
  return worker.fetch(new Request('https://doorbell/', {
    method: 'POST',
    headers: {
      'content-type': 'application/x-www-form-urlencoded',
      'x-slack-request-timestamp': String(ts),
      'x-slack-signature': await sign(body, ts),
    },
    body,
  }), env as any, CTX)
}

async function signedRequest(payload: unknown): Promise<Request> {
  const body = 'payload=' + encodeURIComponent(JSON.stringify(payload))
  const ts = Math.floor(Date.now() / 1000)
  return new Request('https://doorbell/', {
    method: 'POST',
    headers: {
      'content-type': 'application/x-www-form-urlencoded',
      'x-slack-request-timestamp': String(ts),
      'x-slack-signature': await sign(body, ts),
    },
    body,
  })
}
