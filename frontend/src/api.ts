export type Session = { authenticated: true; csrf_token: string }
export const capabilityIds = ['live_video', 'audio', 'ptz', 'manual_recording', 'motion_events', 'auto_tracking', 'snapshot'] as const
export type CapabilityId = typeof capabilityIds[number]
export type Capability = { id: CapabilityId; name: string; state: 'unknown'; reason: string }
export type Camera = {
  name: string; mode: 'demo'; connection: 'not_configured'; hardware_verified: false
  model: string | null; hardware_version: string | null; firmware: string | null
  capabilities: Capability[]; message: string
}
export type Recordings = { items: never[]; source: 'server' }
export type Events = { items: never[]; subscription: 'not_configured' }
export type System = {
  mode: 'demo'; camera_configured: false; recording_armed: false
  storage: { configured: false }; version: string
}
export type Health = { status: 'ok'; mode: 'demo' }

export class ApiError extends Error {
  constructor(message: string, public status?: number) { super(message) }
}

type Check<T> = (value: unknown) => value is T
const object = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const nullableString = (v: unknown) => v === null || typeof v === 'string'
const sessionCheck: Check<Session> = (v): v is Session => object(v) && v.authenticated === true && typeof v.csrf_token === 'string' && v.csrf_token.length > 0
const cameraCheck: Check<Camera> = (v): v is Camera => object(v) && typeof v.name === 'string' && v.mode === 'demo' && v.connection === 'not_configured' && v.hardware_verified === false && nullableString(v.model) && nullableString(v.hardware_version) && nullableString(v.firmware) && typeof v.message === 'string' && Array.isArray(v.capabilities) && v.capabilities.every(c => object(c) && capabilityIds.includes(c.id as CapabilityId) && typeof c.name === 'string' && c.state === 'unknown' && typeof c.reason === 'string')
const recordingsCheck: Check<Recordings> = (v): v is Recordings => object(v) && Array.isArray(v.items) && v.items.length === 0 && v.source === 'server'
const eventsCheck: Check<Events> = (v): v is Events => object(v) && Array.isArray(v.items) && v.items.length === 0 && v.subscription === 'not_configured'
const systemCheck: Check<System> = (v): v is System => object(v) && v.mode === 'demo' && v.camera_configured === false && v.recording_armed === false && object(v.storage) && v.storage.configured === false && typeof v.version === 'string'
const healthCheck: Check<Health> = (v): v is Health => object(v) && v.status === 'ok' && v.mode === 'demo'

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`/api/${path}`, {
      ...init,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.any([AbortSignal.timeout(12000), ...(init.signal ? [init.signal] : [])]),
      headers: { Accept: 'application/json', ...init.headers },
    })
  } catch (error) {
    if (init.signal?.aborted) throw error
    throw new ApiError('Cannot reach the server. Check your connection and try again.')
  }
  if (!response.ok) {
    if (response.status === 401) throw new ApiError('Your session has ended. Please sign in again.', 401)
    if (response.status === 403) throw new ApiError('Request denied. Refresh your session and try again.', 403)
    if (response.status === 429) throw new ApiError('Too many requests. Please wait before trying again.', 429)
    throw new ApiError(`Server request failed (${response.status}). Please try again.`, response.status)
  }
  return response
}

async function json<T>(path: string, check: Check<T>, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  let value: unknown
  try { value = await response.json() } catch { throw new ApiError('The server returned an invalid response. Please try again.') }
  if (!check(value)) throw new ApiError('The server response does not match this demo console. No camera state has been assumed.')
  return value
}

export const api = {
  session: (signal?: AbortSignal) => json('session', sessionCheck, { signal }),
  // Browsers attach Origin on same-origin POSTs; it must not be spoofed in JS.
  login: (username: string, password: string) => json('login', sessionCheck, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }) }),
  logout: async (csrfToken: string) => { await request('logout', { method: 'POST', headers: { 'X-CSRF-Token': csrfToken } }) },
  camera: (signal?: AbortSignal) => json('camera', cameraCheck, { signal }),
  recordings: (signal?: AbortSignal) => json('recordings', recordingsCheck, { signal }),
  events: (signal?: AbortSignal) => json('events', eventsCheck, { signal }),
  system: (signal?: AbortSignal) => json('system', systemCheck, { signal }),
  health: (signal?: AbortSignal) => json('health', healthCheck, { signal }),
}
