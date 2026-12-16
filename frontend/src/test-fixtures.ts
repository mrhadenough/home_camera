import { capabilityIds } from './api'
import type { Camera, CameraInternetStatus, Session } from './api'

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

export const responses: Record<string, unknown> = {
  '/api/session': session,
  '/api/login': session,
  '/api/camera': camera,
  '/api/camera-internet': { configured: false, access: 'unknown', mode: 'not_configured', restore_at: null, message: 'Firewall not configured.' },
  '/api/recordings': { items: [], source: 'server' },
  '/api/events': { items: [], subscription: 'not_configured' },
  '/api/system': { mode: 'demo', camera_configured: false, recording_armed: false, storage: { configured: false }, version: '0.1.0' },
  '/api/health': { status: 'ok', mode: 'demo' },
}
export function response(value: unknown, status = 200) {
  return new Response(status === 204 ? null : JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
