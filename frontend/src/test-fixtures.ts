import { capabilityIds } from './api'
import type { Camera, Session } from './api'

export const session: Session = { authenticated: true, csrf_token: 'test-csrf-token' }
export const camera: Camera = {
  name: 'Tapo C200C', mode: 'demo', connection: 'not_configured', hardware_verified: false,
  model: null, hardware_version: null, firmware: null,
  capabilities: capabilityIds.map(id => ({ id, name: id, state: 'unknown', reason: 'Not probed: no hardware adapter configured.' })),
  message: 'Camera-free demo. No video, motor commands, recording or motion analysis is running.',
}
export const responses: Record<string, unknown> = {
  '/api/session': session,
  '/api/login': session,
  '/api/camera': camera,
  '/api/recordings': { items: [], source: 'server' },
  '/api/events': { items: [], subscription: 'not_configured' },
  '/api/system': { mode: 'demo', camera_configured: false, recording_armed: false, storage: { configured: false }, version: '0.1.0' },
  '/api/health': { status: 'ok', mode: 'demo' },
}
export function response(value: unknown, status = 200) {
  return new Response(status === 204 ? null : JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } })
}
