import { capabilityIds } from './api'
import type { Camera, CameraInternetStatus, ConnectionSettings, Recording, RecordingStatus, Session } from './api'

export const session: Session = { authenticated: true, csrf_token: 'test-csrf-token' }
export const camera: Camera = {
  name: 'Tapo C200C', mode: 'demo', connection: 'not_configured', hardware_verified: false,
  model: null, hardware_version: null, firmware: null,
  capabilities: capabilityIds.map(id => ({ id, name: id, state: 'unknown', reason: 'Not probed: no hardware adapter configured.' })),
  message: 'Camera-free demo. No video, motor commands, recording or motion analysis is running.',
}
export const liveCamera: Camera = {
  ...camera, name: 'Configured test camera', mode: 'live', connection: 'configured', model: 'Reported model', firmware: 'Reported firmware',
  capabilities: camera.capabilities.map(capability => capability.id === 'ptz' ? { ...capability, state: 'supported', reason: 'Server-reported PTZ support.' } : capability),
  message: 'Configured for live streaming. Hardware not physically verified.',
}

export const cameraInternet: CameraInternetStatus = {
  configured: true, access: 'blocked', mode: 'blocked', restore_at: null, message: 'Firewall verified by server.',
}

export const recording: Recording = {
  id: 'a'.repeat(32), state: 'ready', reason: 'manual', started_at: 1700000000, ended_at: 1700000010,
  duration_seconds: 10, size_bytes: 4096, error: null,
}
export const recordingStatus: RecordingStatus = {
  configured: true, available: true, state: 'idle', active: null, message: 'Recorder ready.', max_duration_seconds: 300,
  storage: { configured: true, used_bytes: 4096, max_bytes: 1048576, free_bytes: 2097152, min_free_bytes: 1024, retention_days: 7 },
}
export const disabledRecordingStatus: RecordingStatus = {
  ...recordingStatus, configured: false, available: false, state: 'disabled', storage: { ...recordingStatus.storage, configured: false },
}

export const featureSettings = {
  revision: 0,
  values: { recording_enabled: true, onvif_events_enabled: false, motion_recording_enabled: false, slack_notifications_enabled: false,
    slack_pictures_enabled: false, slack_videos_enabled: false,
    ptz_velocity: 1.0, recording_max_seconds: 300, recording_storage_max_bytes: 2147483648,
    recording_min_free_bytes: 268435456, recording_retention_days: 7 },
  availability: { recording: true, events: true, ptz: true, slack: true },
}

export const connectionSettings: ConnectionSettings = {
  values: { router_url: '', camera_ipv4: '', camera_mode: 'demo', rtsp_url: '', onvif_url: '', camera_username: '', transcode_audio: false, onvif_events_origin: '' },
  router_password_set: false, camera_password_set: false, revision: 0, restart_required: false,
}

export const connectionStatus = { checks: [
  { id: 'configuration', status: 'ok', title: 'Camera setup', detail: 'Camera settings are active.', fields: [] },
  { id: 'discovery', status: 'ok', title: 'Camera reachable', detail: 'Configured video endpoint responded.', fields: [] },
  { id: 'credentials', status: 'ok', title: 'Camera account', detail: 'Camera accepted the configured account.', fields: [] },
  { id: 'video', status: 'ok', title: 'Video stream', detail: 'The server received video. Browser playback is checked separately.', fields: [] },
  { id: 'control', status: 'optional', title: 'Pan & tilt', detail: 'Optional for video.', fields: [] },
] }
export const responses: Record<string, unknown> = {
  '/api/session': session,
  '/api/login': session,
  '/api/settings': featureSettings,
  '/api/settings/connections': connectionSettings,
  '/api/settings/connection-status': connectionStatus,
  '/api/camera': camera,
  '/api/camera-internet': { configured: false, access: 'unknown', mode: 'not_configured', restore_at: null, message: 'Firewall not configured.' },
  '/api/recording': disabledRecordingStatus,
  '/api/recordings': { items: [], source: 'server' },
  '/api/events': { items: [], subscription: 'not_configured' },
  '/api/system': { mode: 'demo', camera_configured: false, recording_armed: false, storage: { configured: false }, version: '0.1.0' },
  '/api/health': { status: 'ok', mode: 'demo' },
}
export function response(value: unknown, status = 200) {
  return new Response(status === 204 ? null : JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
