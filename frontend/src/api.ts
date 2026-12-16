export type Session = { authenticated: true; csrf_token: string; auth_disabled?: boolean }
export const capabilityIds = ['live_video', 'audio', 'ptz', 'manual_recording', 'motion_events', 'auto_tracking', 'snapshot'] as const
export type CapabilityId = typeof capabilityIds[number]
export type Capability = { id: CapabilityId; name: string; state: 'unknown' | 'supported' | 'unsupported' | 'temporarily_unavailable'; reason: string }
export type Camera = {
  name: string; mode: 'demo' | 'live'; connection: 'not_configured' | 'configured' | 'online' | 'temporarily_unavailable'; hardware_verified: false
  model: string | null; hardware_version: string | null; firmware: string | null
  capabilities: Capability[]; message: string
}
export type Recordings = { items: never[]; source: 'server' }
export type Events = { items: never[]; subscription: 'not_configured' }
export type System = {
  mode: 'demo' | 'live'; camera_configured: boolean; recording_armed: false
  storage: { configured: false }; version: string
}
export type Health = { status: 'ok'; mode: 'demo' | 'live' }
export type PtzAction = 'left' | 'right' | 'up' | 'down' | 'stop'
export type PtzRequest = { action: PtzAction; duration_ms?: number }
export type PtzResponse = { status: 'accepted'; action: PtzAction; message: string }
export type CameraInternetStatus = {
  configured: boolean
  access: 'blocked' | 'allowed' | 'unknown'
  mode: 'blocked' | 'temporary' | 'persistent' | 'unmanaged' | 'unknown' | 'not_configured'
  restore_at: number | null
  message: string
}
export type CameraInternetAction =
  | { action: 'allow_temporary'; duration_seconds: number; confirm: true }
  | { action: 'allow_persistent'; confirm: true }
  | { action: 'block'; confirm?: boolean }


export class ApiError extends Error {
  constructor(message: string, public status?: number) { super(message) }
}

type Check<T> = (value: unknown) => value is T
const object = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const nullableString = (v: unknown) => v === null || typeof v === 'string'
const sessionCheck: Check<Session> = (v): v is Session => object(v) && v.authenticated === true && typeof v.csrf_token === 'string' && v.csrf_token.length > 0 && (v.auth_disabled === undefined || typeof v.auth_disabled === 'boolean')
const cameraCheck: Check<Camera> = (v): v is Camera => object(v) && typeof v.name === 'string' &&
  (v.mode === 'demo' || v.mode === 'live') &&
  (v.mode === 'demo' ? v.connection === 'not_configured' : ['not_configured', 'configured', 'online', 'temporarily_unavailable'].includes(v.connection as string)) &&
  v.hardware_verified === false && nullableString(v.model) && nullableString(v.hardware_version) && nullableString(v.firmware) &&
  typeof v.message === 'string' && Array.isArray(v.capabilities) && v.capabilities.every(c => object(c) &&
    capabilityIds.includes(c.id as CapabilityId) && typeof c.name === 'string' && typeof c.reason === 'string' &&
    (v.mode === 'demo' ? c.state === 'unknown' : ['unknown', 'supported', 'unsupported', 'temporarily_unavailable'].includes(c.state as string)))
const recordingsCheck: Check<Recordings> = (v): v is Recordings => object(v) && Array.isArray(v.items) && v.items.length === 0 && v.source === 'server'
const eventsCheck: Check<Events> = (v): v is Events => object(v) && Array.isArray(v.items) && v.items.length === 0 && v.subscription === 'not_configured'
const systemCheck: Check<System> = (v): v is System => object(v) && (v.mode === 'demo' || v.mode === 'live') && v.camera_configured === (v.mode === 'live') && v.recording_armed === false && object(v.storage) && v.storage.configured === false && typeof v.version === 'string'
const healthCheck: Check<Health> = (v): v is Health => object(v) && v.status === 'ok' && (v.mode === 'demo' || v.mode === 'live')

const exactKeys = (v: Record<string, unknown>, keys: string[]) => Object.keys(v).length === keys.length && keys.every(key => Object.hasOwn(v, key))
const cameraInternetCheck: Check<CameraInternetStatus> = (v): v is CameraInternetStatus =>
  object(v) && exactKeys(v, ['configured', 'access', 'mode', 'restore_at', 'message']) &&
  typeof v.configured === 'boolean' && ['blocked', 'allowed', 'unknown'].includes(v.access as string) &&
  ['blocked', 'temporary', 'persistent', 'unmanaged', 'unknown', 'not_configured'].includes(v.mode as string) &&
  (v.restore_at === null || (typeof v.restore_at === 'number' && Number.isSafeInteger(v.restore_at) && v.restore_at >= 0)) &&
  typeof v.message === 'string'

function checkCameraInternetAction(value: unknown): asserts value is CameraInternetAction {
  if (!object(value) || !(
    (value.action === 'block' && (exactKeys(value, ['action']) || (typeof value.confirm === 'boolean' && exactKeys(value, ['action', 'confirm'])))) ||
    (value.action === 'allow_persistent' && value.confirm === true && exactKeys(value, ['action', 'confirm'])) ||
    (value.action === 'allow_temporary' && value.confirm === true && exactKeys(value, ['action', 'confirm', 'duration_seconds']) &&
      typeof value.duration_seconds === 'number' && Number.isInteger(value.duration_seconds) && value.duration_seconds >= 30 && value.duration_seconds <= 3600)
  )) throw new ApiError('Invalid camera Internet action. Enabling requires acknowledgement and a valid duration for temporary access.')
}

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
  if (!check(value)) throw new ApiError('The server response does not match this console. No camera state has been assumed.')
  return value
}

export const api = {
  session: (signal?: AbortSignal) => json('session', sessionCheck, { method: 'POST', signal }),
  // Browsers attach Origin on same-origin POSTs; it must not be spoofed in JS.
  login: (username: string, password: string) => json('login', sessionCheck, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username, password }) }),
  logout: async (csrfToken: string) => { await request('logout', { method: 'POST', headers: { 'X-CSRF-Token': csrfToken } }) },
  camera: (signal?: AbortSignal) => json('camera', cameraCheck, { signal }),
  recordings: (signal?: AbortSignal) => json('recordings', recordingsCheck, { signal }),
  events: (signal?: AbortSignal) => json('events', eventsCheck, { signal }),
  system: (signal?: AbortSignal) => json('system', systemCheck, { signal }),
  health: (signal?: AbortSignal) => json('health', healthCheck, { signal }),
  ptz: async (action: PtzRequest, csrfToken: string, signal?: AbortSignal) => {
    if (!object(action) || !['left', 'right', 'up', 'down', 'stop'].includes(action.action) ||
      !Object.keys(action).every(key => key === 'action' || key === 'duration_ms') ||
      (action.duration_ms !== undefined && (!Number.isInteger(action.duration_ms) || action.duration_ms < 100 || action.duration_ms > 500))) {
      throw new ApiError('Invalid PTZ action or step duration.')
    }
    if (typeof csrfToken !== 'string' || !csrfToken.trim()) throw new ApiError('A session CSRF token is required.')
    const check: Check<PtzResponse> = (v): v is PtzResponse => object(v) && v.status === 'accepted' && v.action === action.action && typeof v.message === 'string'
    return json('ptz', check, {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken }, body: JSON.stringify(action),
    })
  },
  cameraInternet: (signal?: AbortSignal) => json('camera-internet', cameraInternetCheck, { signal }),
  setCameraInternet: async (action: CameraInternetAction, csrfToken: string, signal?: AbortSignal) => {
    checkCameraInternetAction(action)
    if (typeof csrfToken !== 'string' || !csrfToken.trim()) throw new ApiError('A session CSRF token is required.')
    return json('camera-internet', cameraInternetCheck, {
      method: 'POST', signal,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      body: JSON.stringify(action),
    })
  },
}
