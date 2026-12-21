/**
 * Notion's door.
 *
 * Two things here are worth more than the rest. The first delivery of a subscription's life is
 * UNSIGNED -- it carries the verification_token and there is no secret to check it against yet --
 * so refusing it would leave the subscription permanently unverifiable. And every delivery after
 * that is signed with a scheme that fails silently: get the prefix or the encoding wrong and
 * every event 401s, with nothing in Notion to say why.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'

const queued: any[] = []

vi.mock('@neondatabase/serverless', () => ({
  neon: (url: string) => async (strings: TemplateStringsArray, ...values: unknown[]) => {
    queued.push({ url, values })
    return []
  },
}))

const { default: worker } = await import('../src/index')

const TOKEN = 'secret_verification_token'
const ENV = {
  SLACK_SIGNING_SECRET: 'shh',
  SLACK_BOT_TOKEN: 'xoxb-test',
  DATABASE_URL: 'postgres://team',
  NOTION_WEBHOOK_SECRET: TOKEN,
  CLAUDE_ROUTINE_TRIGGER_ID: 'trig_1',
  CLAUDE_ROUTINE_TOKEN: 'tok_1',
}
const fired: string[] = []
const CTX = { waitUntil: (p: Promise<unknown>) => { if (p) void p }, passThroughOnException: () => {} } as any

/** Exactly what core/app.py:verify_notion_signature builds: sha256= plus a hex digest. */
async function sign(body: string, secret = TOKEN): Promise<string> {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(body))
  return 'sha256=' + [...new Uint8Array(mac)].map((b) => b.toString(16).padStart(2, '0')).join('')
}

async function post(payload: unknown, opts: { signature?: string } = {}) {
  const body = JSON.stringify(payload)
  const headers: Record<string, string> = { 'content-type': 'application/json' }
  const sig = opts.signature ?? (await sign(body))
  if (sig) headers['x-notion-signature'] = sig
  return worker.fetch(new Request('https://doorbell/notion', { method: 'POST', headers, body }), ENV as any, CTX)
}

const EVENT = { id: 'evt-1', type: 'page.properties_updated', entity: { id: 'page-1', type: 'page' } }

beforeEach(() => {
  queued.length = 0
  fired.length = 0
  vi.stubGlobal('fetch', async (url: string) => {
    fired.push(String(url))
    return new Response('{}', { status: 200 })
  })
})

describe('the one-time handshake', () => {
  it('accepts the unsigned verification_token, because there is no secret yet', async () => {
    const r = await worker.fetch(new Request('https://doorbell/notion', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ verification_token: 'abc123' }),
    }), ENV as any, CTX)
    expect(r.status).toBe(200)
  })

  it('does not queue the handshake as if it were an event', async () => {
    await worker.fetch(new Request('https://doorbell/notion', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ verification_token: 'abc123' }),
    }), ENV as any, CTX)
    expect(queued).toHaveLength(0)
  })

  it('logs the token itself, not merely that one arrived', async () => {
    // The bug this exists to stop: the log line announced the handshake without the value. Notion
    // sends the token once, in this body, and never shows it again; the Worker does not queue it
    // and Workers Logs are off. A notice without the value loses the subscription's signing key
    // for good, and the only way back is to delete the subscription in Notion and remake it.
    const log = vi.spyOn(console, 'log').mockImplementation(() => {})
    try {
      await worker.fetch(new Request('https://doorbell/notion', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ verification_token: 'tok_abc123' }),
      }), ENV as any, CTX)
      const printed = log.mock.calls.map((c) => c.join(' ')).join('\n')
      expect(printed).toContain('tok_abc123')
    } finally {
      log.mockRestore()
    }
  })
})

describe('authenticity', () => {
  it('accepts a correctly signed event', async () => {
    expect((await post(EVENT)).status).toBe(200)
    expect(queued).toHaveLength(1)
  })

  it('refuses a wrong secret', async () => {
    const bad = await sign(JSON.stringify(EVENT), 'not-the-token')
    const r = await post(EVENT, { signature: bad })
    expect(r.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it('refuses an unsigned event once past the handshake', async () => {
    const r = await post(EVENT, { signature: '' })
    expect(r.status).toBe(401)
    expect(queued).toHaveLength(0)
  })

  it("refuses Recall's signature format, which is a different scheme entirely", async () => {
    const r = await post(EVENT, { signature: 'v1,abcdef' })
    expect(r.status).toBe(401)
  })

  it('refuses a body that is not JSON', async () => {
    const r = await worker.fetch(new Request('https://doorbell/notion', {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: 'not json',
    }), ENV as any, CTX)
    expect(r.status).toBe(400)
  })
})

describe('what reaches the queue', () => {
  it('records the event id, so a retry is a no-op', async () => {
    await post(EVENT)
    expect(queued[0].values).toContain('notion')
    expect(queued[0].values).toContain('evt-1')
    expect(queued[0].values).toContain('page.properties_updated')
  })

  it('writes to the team database', async () => {
    await post(EVENT)
    expect(queued[0].url).toBe('postgres://team')
  })
})

describe('waking the reader', () => {
  it('wakes on a property change, which is how somebody approves a task', async () => {
    await post(EVENT)
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(true)
  })

  it('stays quiet for chatter, because every fire is a whole cloud session', async () => {
    await post({ ...EVENT, id: 'evt-2', type: 'page.content_updated' })
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(false)
    expect(queued).toHaveLength(1)      // still recorded, just not worth waking for
  })
})

/**
 * Who edited the page decides whether it is news.
 *
 * Pressing Done or Approve in Slack ends as update_page in core/slack/actions.py, so most property
 * writes here are our own and Notion reports them as a bot. Waking for those pays twice for one
 * button press, and a run that writes a property would produce the event that starts the next run.
 */
describe('our own writes coming back', () => {
  const byBot = { authors: [{ id: 'bot-1', type: 'bot' }] }
  const byPerson = { authors: [{ id: 'user-1', type: 'person' }] }

  it('does not wake a session for a change this system made itself', async () => {
    await post({ ...EVENT, id: 'evt-bot', ...byBot })
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(false)
  })

  it('still records a change this system made itself, so the trail is complete', async () => {
    await post({ ...EVENT, id: 'evt-bot-2', ...byBot })
    expect(queued).toHaveLength(1)
    expect(queued[0].values).toContain('evt-bot-2')
  })

  it('wakes for a person editing in the Notion UI, which is the whole point', async () => {
    await post({ ...EVENT, id: 'evt-person', ...byPerson })
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(true)
  })

  it('wakes when a person and a bot both edited, because the person still decided something', async () => {
    await post({ ...EVENT, id: 'evt-both', authors: [...byBot.authors, ...byPerson.authors] })
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(true)
  })

  it('wakes when Notion sends no authors at all, because unknown is not evidence of a bot', async () => {
    // Fail open on purpose. A redundant session costs money; a missed approval leaves a task in
    // Draft with somebody waiting on it, and nothing says why.
    await post({ ...EVENT, id: 'evt-none', authors: [] })
    await new Promise((r) => setTimeout(r, 0))
    expect(fired.some((u) => u.includes('/fire'))).toBe(true)
  })
})
