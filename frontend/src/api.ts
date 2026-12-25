export type Session = { authenticated: true; csrf_token: string; auth_disabled?: boolean }
export const capabilityIds = ['live_video', 'audio', 'ptz', 'manual_recording', 'motion_events', 'auto_tracking', 'snapshot'] as const
export type CapabilityId = typeof capabilityIds[number]
export type Capability = { id: CapabilityId; name: string; state: 'unknown' | 'supported' | 'unsupported' | 'temporarily_unavailable'; reason: string }
export type Camera = {
  name: string; mode: 'demo' | 'live'; connection: 'not_configured' | 'configured' | 'online' | 'temporarily_unavailable'; hardware_verified: false
  model: string | null; hardware_version: string | null; firmware: string | null
  clock?: 'ok' | 'wrong' | 'refused' | null
  capabilities: Capability[]; message: string
}
export type Recording = {
  id: string; state: 'starting' | 'recording' | 'finalizing' | 'ready' | 'interrupted' | 'failed'; reason: 'manual' | 'motion'
  started_at: number; ended_at: number | null; duration_seconds: number | null; size_bytes: number; error: string | null
}
export type Recordings = { items: Recording[]; source: 'server' }
export type RecordingStatus = {
  configured: boolean; available: boolean; state: 'disabled' | 'idle' | 'starting' | 'recording' | 'finalizing' | 'unavailable'
  active: Recording | null; message: string; max_duration_seconds: number
  storage: { configured: boolean; used_bytes: number; max_bytes: number; free_bytes: number | null; min_free_bytes: number; retention_days: number }
}
export type CameraEvent = {
  id: string; kind: 'motion' | 'other'; state: 'active' | 'inactive' | 'unknown'
  topic: string; received_at: number; device_at: string | null
}
export type Events = {
  items: CameraEvent[]; subscription: 'not_configured' | 'connecting' | 'subscribed' | 'unavailable'
  message?: string; last_event_at?: number | null
  motion_recording?: { enabled: boolean; listening: boolean; last_result: 'started' | 'busy' | 'disabled' | 'unavailable' | null }
  slack?: { last_error: SlackProblem | null }
}
const slackProblems = ['not_in_channel', 'channel_not_found', 'missing_scope', 'invalid_auth', 'unreachable', 'rejected', 'no_snapshot', 'no_video'] as const
export type SlackProblem = typeof slackProblems[number]
export type System = {
  mode: 'demo' | 'live'; camera_configured: boolean; recording_armed: boolean
  storage: { configured: boolean }; version: string
}
export type FeatureValues = {
  recording_enabled: boolean; onvif_events_enabled: boolean; motion_recording_enabled: boolean
  slack_notifications_enabled: boolean; slack_pictures_enabled: boolean; slack_videos_enabled: boolean
  ptz_velocity: number; recording_max_seconds: number; recording_storage_max_bytes: number
  recording_min_free_bytes: number; recording_retention_days: number
}
/** Turns off every option whose requirements are off; the server refuses such combinations. */
export function withoutOrphans(values: FeatureValues): FeatureValues {
  const motion_recording_enabled = values.motion_recording_enabled && values.recording_enabled && values.onvif_events_enabled
  const slack_notifications_enabled = values.slack_notifications_enabled && values.onvif_events_enabled
  return { ...values, motion_recording_enabled, slack_notifications_enabled,
    slack_pictures_enabled: values.slack_pictures_enabled && slack_notifications_enabled,
    slack_videos_enabled: values.slack_videos_enabled && slack_notifications_enabled && motion_recording_enabled }
}
export type FeatureSettings = { values: FeatureValues; revision: number; availability: { recording: boolean; events: boolean; ptz: boolean; slack: boolean } }
// Public saved configuration only. Secrets are write-only and never part of a response.
export type ConnectionValues = {
  router_url: string; camera_ipv4: string; camera_mode: 'demo' | 'live'
  rtsp_url: string; onvif_url: string; camera_username: string
  transcode_audio: boolean; onvif_events_origin: string
}
export type ConnectionSettings = {
  values: ConnectionValues; router_password_set: boolean; camera_password_set: boolean
  revision: number; restart_required: boolean
  router_transport?: { hostname: string; router_url: string }
}
export type ConnectionCheck = {
  id: 'configuration' | 'discovery' | 'credentials' | 'video' | 'control'
  status: 'ok' | 'error' | 'waiting' | 'unknown' | 'optional'
  title: string; detail: string; fields: string[]
}
export type DiscoveredConnections = Pick<ConnectionValues, 'camera_ipv4' | 'rtsp_url' | 'onvif_url' | 'onvif_events_origin'>
export type ConnectionStatus = { checks: ConnectionCheck[]; discovered?: DiscoveredConnections }
// Flat PUT body: null preserves a secret; an explicit empty string clears it.
export type ConnectRequest = {
  router_url: string; router_password: string | null; camera_username: string; camera_password: string | null
  camera_ipv4: string; transcode_audio: boolean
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
  // Present while the server moves the camera's router rules to a new router address.
  destination_migration?: { source: string; target: string; rule_count: number }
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
  (v.clock === undefined || v.clock === null || ['ok', 'wrong', 'refused'].includes(v.clock as string)) &&
  typeof v.message === 'string' && Array.isArray(v.capabilities) && v.capabilities.every(c => object(c) &&
    capabilityIds.includes(c.id as CapabilityId) && typeof c.name === 'string' && typeof c.reason === 'string' &&
    (v.mode === 'demo' ? c.state === 'unknown' : ['unknown', 'supported', 'unsupported', 'temporarily_unavailable'].includes(c.state as string)))
const nonnegative = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v) && v >= 0
const bytes = (v: unknown) => nonnegative(v) && Number.isSafeInteger(v)
const timestamp = (v: unknown): v is number => nonnegative(v) && v <= 8640000000000
export const recordingIdValid = (v: unknown): v is string => typeof v === 'string' && /^[a-f0-9]{32}$/.test(v)
const recordingCheck: Check<Recording> = (v): v is Recording => object(v) && recordingIdValid(v.id) &&
  ['starting', 'recording', 'finalizing', 'ready', 'interrupted', 'failed'].includes(v.state as string) && (v.reason === 'manual' || v.reason === 'motion') &&
  timestamp(v.started_at) && (v.ended_at === null || (timestamp(v.ended_at) && v.ended_at >= (v.started_at as number))) &&
  (v.duration_seconds === null || nonnegative(v.duration_seconds)) && bytes(v.size_bytes) && nullableString(v.error)
const recordingsCheck: Check<Recordings> = (v): v is Recordings => object(v) && Array.isArray(v.items) &&
  v.items.every(recordingCheck) && new Set(v.items.map(item => item.id)).size === v.items.length && v.source === 'server'
const recordingStatusCheck: Check<RecordingStatus> = (v): v is RecordingStatus => object(v) &&
  typeof v.configured === 'boolean' && typeof v.available === 'boolean' &&
  ['disabled', 'idle', 'starting', 'recording', 'finalizing', 'unavailable'].includes(v.state as string) &&
  (v.active === null || recordingCheck(v.active)) && typeof v.message === 'string' &&
  nonnegative(v.max_duration_seconds) && object(v.storage) && typeof v.storage.configured === 'boolean' &&
  bytes(v.storage.used_bytes) && bytes(v.storage.max_bytes) && (v.storage.free_bytes === null || bytes(v.storage.free_bytes)) &&
  bytes(v.storage.min_free_bytes) && nonnegative(v.storage.retention_days)

export function recordingUrl(id: string, kind: 'media' | 'download') {
  if (!recordingIdValid(id) || !['media', 'download'].includes(kind)) throw new ApiError('Invalid recording reference.')
  return `/api/recordings/${id}/${kind}`
}
const eventCheck: Check<CameraEvent> = (v): v is CameraEvent => object(v) && recordingIdValid(v.id) &&
  ['motion', 'other'].includes(v.kind as string) && ['active', 'inactive', 'unknown'].includes(v.state as string) &&
  typeof v.topic === 'string' && v.topic.length <= 512 && !/[\u0000-\u001f\u007f]/.test(v.topic) && timestamp(v.received_at) &&
  (v.device_at === null || (typeof v.device_at === 'string' && v.device_at.length <= 64 && Number.isFinite(Date.parse(v.device_at))))
const eventsCheck: Check<Events> = (v): v is Events => object(v) && Array.isArray(v.items) && v.items.every(eventCheck) &&
  new Set(v.items.map(item => item.id)).size === v.items.length &&
  ['not_configured', 'connecting', 'subscribed', 'unavailable'].includes(v.subscription as string) &&
  (v.message === undefined || typeof v.message === 'string') && (v.last_event_at === undefined || v.last_event_at === null || timestamp(v.last_event_at)) &&
  (v.motion_recording === undefined || (object(v.motion_recording) && typeof v.motion_recording.enabled === 'boolean' &&
    typeof v.motion_recording.listening === 'boolean' && (!v.motion_recording.listening || (v.motion_recording.enabled && v.subscription === 'subscribed')) &&
    (v.motion_recording.last_result === null || ['started', 'busy', 'disabled', 'unavailable'].includes(v.motion_recording.last_result as string)))) &&
  (v.slack === undefined || (object(v.slack) && (v.slack.last_error === null || (slackProblems as readonly unknown[]).includes(v.slack.last_error))))
// TEMPORARY: remove with the Slack test button.
const slackTestCheck: Check<{ error: SlackProblem | null }> = (v): v is { error: SlackProblem | null } => object(v) &&
  (v.error === null || (slackProblems as readonly unknown[]).includes(v.error))
const systemCheck: Check<System> = (v): v is System => object(v) && (v.mode === 'demo' || v.mode === 'live') && v.camera_configured === (v.mode === 'live') && typeof v.recording_armed === 'boolean' && (v.mode === 'live' || v.recording_armed === false) && object(v.storage) && typeof v.storage.configured === 'boolean' && typeof v.version === 'string'
const featureValuesCheck: Check<FeatureValues> = (v): v is FeatureValues => object(v) &&
  ['recording_enabled', 'onvif_events_enabled', 'motion_recording_enabled', 'slack_notifications_enabled', 'slack_pictures_enabled', 'slack_videos_enabled'].every(k => typeof v[k] === 'boolean') &&
  typeof v.ptz_velocity === 'number' && Number.isFinite(v.ptz_velocity) && v.ptz_velocity >= 0.1 && v.ptz_velocity <= 1 &&
  [['recording_max_seconds', 1, 86400], ['recording_storage_max_bytes', 1048576, 1024 ** 5],
    ['recording_min_free_bytes', 0, 1024 ** 5], ['recording_retention_days', 1, 3650]].every(([key, low, high]) =>
    typeof v[key] === 'number' && Number.isSafeInteger(v[key]) && (v[key] as number) >= (low as number) && (v[key] as number) <= (high as number)) &&
  (!v.motion_recording_enabled || (v.recording_enabled === true && v.onvif_events_enabled === true)) &&
  (!v.slack_notifications_enabled || v.onvif_events_enabled === true) &&
  (!v.slack_pictures_enabled || v.slack_notifications_enabled === true) &&
  (!v.slack_videos_enabled || (v.slack_notifications_enabled === true && v.motion_recording_enabled === true))
const featureSettingsCheck: Check<FeatureSettings> = (v): v is FeatureSettings => object(v) && featureValuesCheck(v.values) && bytes(v.revision) &&
  object(v.availability) && ['recording', 'events', 'ptz', 'slack'].every(k => typeof (v.availability as Record<string, unknown>)[k] === 'boolean')
const healthCheck: Check<Health> = (v): v is Health => object(v) && v.status === 'ok' && (v.mode === 'demo' || v.mode === 'live')

const exactKeys = (v: Record<string, unknown>, keys: string[]) => Object.keys(v).length === keys.length && keys.every(key => Object.hasOwn(v, key))
const connectionValueKeys = ['router_url', 'camera_ipv4', 'camera_mode', 'rtsp_url', 'onvif_url', 'camera_username', 'transcode_audio', 'onvif_events_origin']
const connectionFieldsCheck = (v: Record<string, unknown>) =>
  ['router_url', 'camera_ipv4', 'rtsp_url', 'onvif_url', 'camera_username', 'onvif_events_origin'].every(key => typeof v[key] === 'string') &&
  (v.camera_mode === 'demo' || v.camera_mode === 'live') && typeof v.transcode_audio === 'boolean'
const connectionSettingsCheck: Check<ConnectionSettings> = (v): v is ConnectionSettings =>
  object(v) && exactKeys(v, ['values', 'router_password_set', 'camera_password_set', 'revision', 'restart_required', ...(v.router_transport === undefined ? [] : ['router_transport'])]) &&
  (v.router_transport === undefined || (object(v.router_transport) && exactKeys(v.router_transport, ['hostname', 'router_url']) &&
    typeof v.router_transport.hostname === 'string' && /^[a-z0-9][a-z0-9-]*\.local$/.test(v.router_transport.hostname) && typeof v.router_transport.router_url === 'string')) &&
  object(v.values) && exactKeys(v.values, connectionValueKeys) && connectionFieldsCheck(v.values) &&
  typeof v.router_password_set === 'boolean' && typeof v.camera_password_set === 'boolean' &&
  bytes(v.revision) && typeof v.restart_required === 'boolean'
const discoveredConnectionsCheck = (v: unknown): v is DiscoveredConnections => object(v) &&
  exactKeys(v, ['camera_ipv4', 'rtsp_url', 'onvif_url', 'onvif_events_origin']) &&
  typeof v.camera_ipv4 === 'string' && /^\d{1,3}(\.\d{1,3}){3}$/.test(v.camera_ipv4) && v.camera_ipv4.split('.').every(n => Number(n) <= 255) &&
  (['rtsp_url', 'onvif_url', 'onvif_events_origin'] as const).every(key => {
    if (v[key] === '' && key !== 'rtsp_url') return true
    if (typeof v[key] !== 'string') return false
    try { const url = new URL(v[key]); return !!url.hostname && !url.username && !url.password && (key === 'rtsp_url' ? url.protocol === 'rtsp:' : ['http:', 'https:'].includes(url.protocol)) } catch { return false }
  })
const connectionStatusCheck: Check<ConnectionStatus> = (v): v is ConnectionStatus => object(v) &&
  exactKeys(v, ['checks', ...(v.discovered === undefined ? [] : ['discovered'])]) &&
  (v.discovered === undefined || discoveredConnectionsCheck(v.discovered)) && Array.isArray(v.checks) &&
  v.checks.length === 5 && new Set(v.checks.map(c => object(c) ? c.id : null)).size === 5 &&
  v.checks.every(c => object(c) && exactKeys(c, ['id', 'status', 'title', 'detail', 'fields']) && ['configuration', 'discovery', 'credentials', 'video', 'control'].includes(c.id as string) &&
    ['ok', 'error', 'waiting', 'unknown', 'optional'].includes(c.status as string) && typeof c.title === 'string' &&
    typeof c.detail === 'string' && Array.isArray(c.fields) && c.fields.every(f => typeof f === 'string' &&
      [...connectionValueKeys, 'camera_password', 'router_password'].includes(f)))
const connectCheck: Check<ConnectionSettings & { applying: boolean }> = (v): v is ConnectionSettings & { applying: boolean } => {
  if (!object(v) || typeof v.applying !== 'boolean') return false
  const { applying: _, ...settings } = v
  return connectionSettingsCheck(settings)
}
const routersCheck: Check<{ routers: string[] }> = (v): v is { routers: string[] } => object(v) && Array.isArray(v.routers) &&
  v.routers.every(r => typeof r === 'string' && /^http:\/\/\d{1,3}(\.\d{1,3}){3}$/.test(r))
// These two endpoints return only fixed, secret-free help written for people.
const helpfulPaths = ['settings/connect', 'settings/find-router']
async function helpText(response: Response) {
  try {
    const { detail } = await response.json() as { detail?: unknown }
    return typeof detail === 'string' && detail.length <= 200 && detail !== 'Invalid request' ? `${detail}.` : undefined
  } catch { return undefined }
}
const migrationCheck = (v: unknown) => object(v) && exactKeys(v, ['source', 'target', 'rule_count']) &&
  typeof v.source === 'string' && typeof v.target === 'string' && typeof v.rule_count === 'number'
const internetKeys = ['configured', 'access', 'mode', 'restore_at', 'message']
const cameraInternetCheck: Check<CameraInternetStatus> = (v): v is CameraInternetStatus =>
  object(v) && (Object.hasOwn(v, 'destination_migration')
    ? exactKeys(v, [...internetKeys, 'destination_migration']) && migrationCheck(v.destination_migration)
    : exactKeys(v, internetKeys)) &&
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
      signal: AbortSignal.any([AbortSignal.timeout(helpfulPaths.includes(path) || path === 'slack-test' ? 45000 : 12000), ...(init.signal ? [init.signal] : [])]),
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
    if (response.status === 404 && path === 'settings/connection-status') throw new ApiError('Camera connection checks are missing from this deployment. Update the web proxy and API together.', 404)
    const help = helpfulPaths.includes(path) && [409, 422, 502].includes(response.status) ? await helpText(response) : undefined
    if (help) throw new ApiError(help, response.status)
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
  connectionStatus: (signal?: AbortSignal) => json('settings/connection-status', connectionStatusCheck, { signal }),
  connections: (signal?: AbortSignal) => json('settings/connections', connectionSettingsCheck, { signal }),
  connect: (values: ConnectRequest, csrfToken: string, revision: number, signal?: AbortSignal) =>
    json('settings/connect', connectCheck, { method: 'POST', signal, body: JSON.stringify(values),
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken, 'If-Match': String(revision) } }),
  findRouter: (near: string, csrfToken: string, signal?: AbortSignal) =>
    json('settings/find-router', routersCheck, { method: 'POST', signal, body: JSON.stringify({ near }),
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken } }),
  settings: (signal?: AbortSignal) => json('settings', featureSettingsCheck, { signal }),
  setSettings: (values: FeatureValues, csrfToken: string, revision: number, signal?: AbortSignal) => {
    if (!featureValuesCheck(values)) throw new ApiError('Invalid feature settings.')
    if (!csrfToken.trim()) throw new ApiError('A session CSRF token is required.')
    if (!bytes(revision)) throw new ApiError('A valid settings revision is required.')
    return json('settings', featureSettingsCheck, {
      method: 'PUT', signal, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken, 'If-Match': String(revision) }, body: JSON.stringify(values),
    })
  },
  camera: (signal?: AbortSignal) => json('camera', cameraCheck, { signal }),
  recordings: (signal?: AbortSignal) => json('recordings', recordingsCheck, { signal }),
  recording: (signal?: AbortSignal) => json('recording', recordingStatusCheck, { signal }),
  setRecording: async (action: 'start' | 'stop', csrfToken: string, signal?: AbortSignal) => {
    if (!['start', 'stop'].includes(action)) throw new ApiError('Invalid recording action.')
    if (typeof csrfToken !== 'string' || !csrfToken.trim()) throw new ApiError('A session CSRF token is required.')
    return json('recording', recordingStatusCheck, {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken }, body: JSON.stringify({ action }),
    })
  },
  deleteRecording: async (id: string, confirm: true, csrfToken: string, signal?: AbortSignal) => {
    if (!recordingIdValid(id) || confirm !== true) throw new ApiError('A valid recording and deletion confirmation are required.')
    if (typeof csrfToken !== 'string' || !csrfToken.trim()) throw new ApiError('A session CSRF token is required.')
    await request(`recordings/${id}`, {
      method: 'DELETE', signal, headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken }, body: JSON.stringify({ confirm: true }),
    })
  },
  events: (signal?: AbortSignal) => json('events', eventsCheck, { signal }),
  // TEMPORARY: remove with the Slack test button.
  slackTest: (csrfToken: string, signal?: AbortSignal) =>
    json('slack-test', slackTestCheck, { method: 'POST', signal, headers: { 'X-CSRF-Token': csrfToken } }),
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
