/**
 * The meeting doors.
 *
 * Recall signs nothing like Slack does, and the ways to get it wrong all look like silence: the
 * wrong secret, the wrong string to sign, the wrong encoding to compare. None of them raise an
 * error anybody sees -- meetings are recorded, billed, and simply never arrive. So the signature
 * is tested against a signature built the way Recall's own documented verifier builds it, and
 * against the Slack format, which is the mistake you make by reusing the function next door.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'

const queued: any[] = []
const sqlCalls: string[] = []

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

// A real whsec_ value is base64 after the prefix, and must be DECODED before use as a key.
const SECRET = 'whsec_c2VjcmV0LWtleS1mb3ItdGVzdGluZy1vbmx5'
const ENV = {
  SLACK_SIGNING_SECRET: 'shh',
  SLACK_BOT_TOKEN: 'xoxb-test',
  DATABASE_URL: 'postgres://team',
  FOUNDER_DATABASE_URL: 'postgres://founder',
  RECALL_WEBHOOK_SECRET: SECRET,
  SONIOX_CALLBACK_SECRET: 'soniox-shared',
  TEAM_UPLOAD_CHANNELS: 'C-TEAM, C-STANDUP',
  FOUNDER_UPLOAD_CHANNELS: 'C-FOUNDER',
}
const fired: any[] = []
const CTX = {
  // waitUntil gets the fire promise; await it so the assertion sees the call
  waitUntil: (p: Promise<unknown>) => { if (p) void p },
  passThroughOnException: () => {},
} as any

/** Exactly the construction in Recall's docs: HMAC over `{id}.{ts}.{body}`, base64 both ends. */
async function recallSign(id: string, ts: number, body: string, secret = SECRET): Promise<string> {
  const raw = Uint8Array.from(atob(secret.slice('whsec_'.length)), (c) => c.charCodeAt(0))
  const key = await crypto.subtle.importKey('raw', raw, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`${id}.${ts}.${body}`))
  return 'v1,' + btoa(String.fromCharCode(...new Uint8Array(mac)))
}

async function recall(payload: unknown, opts: { signature?: string; ts?: number; id?: string } = {}) {
  const body = JSON.stringify(payload)
  const ts = opts.ts ?? Math.floor(Date.now() / 1000)
  const id = opts.id ?? 'msg_1'
  return worker.fetch(new Request('https://doorbell/recall', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      'webhook-id': id,
      'webhook-timestamp': String(ts),
      'webhook-signature': opts.signature ?? (await recallSign(id, ts, body)),
    },
    body,
  }), ENV as any, CTX)
}

const recordingDone = (lane?: string) => ({
  event: 'recording.done',
  data: {
    recording: { id: 'rec-1', metadata: {} },
    bot: { id: 'bot-1', metadata: lane ? { lane } : {} },
  },
})

beforeEach(() => {
  queued.length = 0
  sqlCalls.length = 0
  fired.length = 0
  vi.restoreAllMocks()
  vi.stubGlobal('fetch', async (url: any, init: any) => {
    fired.push({ url: String(url), init })
    return new Response('{}', { status: 200 })
  })
})

describe('recall authenticity', () => {
  it('accepts a webhook signed the way Recall signs it', async () => {
    const res = await recall(recordingDone())
    expect(res.status).toBe(200)
    expect(queued).toHaveLength(1)
  })

  it('rejects a webhook signed with a different secret', async () => {
    const other = 'whsec_' + btoa('a different key entirely')
    const body = JSON.stringify(recordingDone())
    const ts = Math.floor(Date.now() / 1000)
    const res = await recall(recordingDone(), { signature: await recallSign('msg_1', ts, body, other), ts })
    expect(res.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it('rejects a Slack-format signature', async () => {
    // The mistake worth guarding: reusing the verifier next door. Slack signs `v0:{ts}:{body}`
    // with a raw-UTF8 key and compares hex; none of that is what Recall does.
    const res = await recall(recordingDone(), { signature: 'v0=deadbeef' })
    expect(res.status).toBe(401)
  })

  it('rejects a replayed delivery from outside the window', async () => {
    const old = Math.floor(Date.now() / 1000) - 60 * 60
    expect((await recall(recordingDone(), { ts: old })).status).toBe(401)
  })

  it('rejects a delivery with no signature headers at all', async () => {
    const res = await worker.fetch(new Request('https://doorbell/recall', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
    }), ENV as any, CTX)
    expect(res.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it('accepts a delivery carrying several signatures after a secret rotation', async () => {
    // For 24 hours after rotating, Recall sends one signature per live secret. Only checking the
    // first would reject half of them, intermittently, for exactly one day.
    const body = JSON.stringify(recordingDone())
    const ts = Math.floor(Date.now() / 1000)
    const mine = await recallSign('msg_1', ts, body)
    const stale = await recallSign('msg_1', ts, body, 'whsec_' + btoa('the previous secret'))
    const res = await recall(recordingDone(), { signature: `${stale} ${mine}`, ts })
    expect(res.status).toBe(200)
  })

  it('refuses everything when no verification secret is configured', async () => {
    const res = await worker.fetch(new Request('https://doorbell/recall', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}',
    }), { ...ENV, RECALL_WEBHOOK_SECRET: undefined } as any, CTX)
    expect(res.status).toBe(401)
  })
})

describe('recall lane routing', () => {
  it('sends a founder meeting to the founder database', async () => {
    await recall(recordingDone('founder'))
    expect(sqlCalls).toEqual(['postgres://founder'])
  })

  it('sends an ordinary meeting to the team database', async () => {
    await recall(recordingDone('team'))
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('queues the vendor delivery id so a retry cannot become a second page', async () => {
    await recall(recordingDone(), { id: 'msg_abc' })
    expect(queued[0].values).toContain('msg_abc')
    expect(queued[0].values).toContain('recording.done')
  })
})

describe('waking the routine', () => {
  const ENV_WITH_ROUTINE = { ...ENV, CLAUDE_ROUTINE_TRIGGER_ID: 'trig_abc', CLAUDE_ROUTINE_TOKEN: 'sk-ant-oat01-x' }

  async function recallWith(payload: unknown, env: any = ENV_WITH_ROUTINE) {
    const body = JSON.stringify(payload)
    const ts = Math.floor(Date.now() / 1000)
    return worker.fetch(new Request('https://doorbell/recall', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'webhook-id': 'msg_1',
        'webhook-timestamp': String(ts),
        'webhook-signature': await recallSign('msg_1', ts, body),
      },
      body,
    }), env as any, CTX)
  }

  const fires = () => fired.filter((f) => f.url.includes('/routines/'))

  it('wakes the routine when a recording is ready to transcribe', async () => {
    await recallWith(recordingDone())
    const [f] = fires()
    expect(f.url).toBe('https://api.anthropic.com/v1/claude_code/routines/trig_abc/fire')
    expect(f.init.headers.Authorization).toBe('Bearer sk-ant-oat01-x')
    expect(f.init.headers['anthropic-beta']).toBe('experimental-cc-routine-2026-04-01')
  })

  it('wakes it again for the transcript, rather than debouncing it away', async () => {
    // The failure this guards: Recall's async flow is two events about a minute apart. A
    // debounce wide enough to be useful would swallow transcript.done, leaving the transcript
    // finished, paid for, and never collected.
    await recallWith({ event: 'transcript.done', data: { transcript: { id: 'tr-1' }, bot: { id: 'bot-1' } } })
    expect(fires()).toHaveLength(1)
  })

  it('does not wake it for lifecycle chatter', async () => {
    // Every fire is a whole cloud session. bot.done needs no work.
    await recallWith({ event: 'bot.done', data: { bot: { id: 'bot-1' } } })
    expect(fires()).toHaveLength(0)
    expect(queued).toHaveLength(1)        // still recorded
  })

  it('queues the event even when no routine is configured', async () => {
    await recallWith(recordingDone(), ENV)
    expect(fires()).toHaveLength(0)
    expect(queued).toHaveLength(1)
  })
})

describe('the slack upload door', () => {
  const fileShared = (channel: string) => ({
    type: 'event_callback',
    event_id: 'Ev1',
    event: { type: 'file_shared', file_id: 'F1', channel_id: channel, event_ts: '1.0' },
  })

  async function slackEvent(payload: unknown) {
    const body = JSON.stringify(payload)
    const ts = Math.floor(Date.now() / 1000)
    const key = await crypto.subtle.importKey('raw', new TextEncoder().encode('shh'),
      { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
    const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(`v0:${ts}:${body}`))
    const sig = 'v0=' + [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, '0')).join('')
    return worker.fetch(new Request('https://doorbell/', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        'x-slack-request-timestamp': String(ts),
        'x-slack-signature': sig,
      },
      body,
    }), ENV as any, CTX)
  }

  it('sends a recording dropped in the founder channel to the founder database', async () => {
    await slackEvent(fileShared('C-FOUNDER'))
    expect(sqlCalls).toEqual(['postgres://founder'])
  })

  it('sends a recording dropped in a team channel to the team database', async () => {
    await slackEvent(fileShared('C-STANDUP'))
    expect(sqlCalls).toEqual(['postgres://team'])
  })

  it('ignores a recording dropped anywhere else', async () => {
    // Not an error: people share files in every channel. Transcribing one nobody asked us to
    // would mean paying to transcribe it and guessing which lane it belonged to.
    const res = await slackEvent(fileShared('C-RANDOM'))
    expect(res.status).toBe(200)
    expect(queued).toHaveLength(0)
  })

  it('ignores other kinds of slack event', async () => {
    await slackEvent({ type: 'event_callback', event: { type: 'message', channel_id: 'C-TEAM' } })
    expect(queued).toHaveLength(0)
  })
})

describe('the soniox door', () => {
  const ping = (auth?: string) =>
    worker.fetch(new Request('https://doorbell/soniox', {
      method: 'POST',
      headers: auth ? { authorization: auth } : {},
      body: '{"anything": true}',
    }), ENV as any, CTX)

  it('accepts a callback carrying the shared secret', async () => {
    expect((await ping('soniox-shared')).status).toBe(200)
  })

  it('rejects one that does not', async () => {
    expect((await ping('wrong')).status).toBe(401)
    expect((await ping()).status).toBe(401)
  })
})
