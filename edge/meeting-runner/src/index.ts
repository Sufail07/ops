/**
 * Does a Cloudflare Container get real TCP egress?
 *
 * Everything the meeting pipeline needs already exists and is tested; what has twice gone missing
 * is a place to run it. The Worker runtime cannot execute this Python at all, and the Claude
 * routine's sandbox accepts a connection to port 5432 and then closes it, because that path only
 * carries HTTP.
 *
 * A container runs a real image, so psycopg and libpq work. The open question is the network, and
 * it is cheaper to answer with one socket than with a finished Dockerfile.
 */
import { Container, getContainer } from '@cloudflare/containers'

export class MeetingRunner extends Container {
  defaultPort = 8080
  sleepAfter = '2m'
  // enableInternet defaults to true. Setting it false restricts the container to ports 80, 443
  // and DNS -- which is exactly the restriction that killed the routine, so it stays on.
  envVars = { DATABASE_URL: '' }
}

export interface Env {
  RUNNER: DurableObjectNamespace<MeetingRunner>
  DATABASE_URL: string
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const container = getContainer(env.RUNNER, 'probe')
    const started = Date.now()
    try {
      const res = await container.fetch(new Request('http://container/', { method: 'GET' }))
      const body = await res.text()
      return new Response(
        JSON.stringify({ cold_start_ms: Date.now() - started, container: JSON.parse(body) }, null, 2),
        { headers: { 'Content-Type': 'application/json' } },
      )
    } catch (e) {
      return new Response(
        JSON.stringify({ cold_start_ms: Date.now() - started, worker_error: String(e) }, null, 2),
        { status: 500, headers: { 'Content-Type': 'application/json' } },
      )
    }
  },
}
