import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from './api'
import { camera, cameraInternet, liveCamera, response, responses, session } from './test-fixtures'
import type { CameraInternetAction, PtzRequest } from './api'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>(async url => response(responses[String(url)]))
  vi.stubGlobal('fetch', fetchMock)
})

describe('same-origin API boundary', () => {
  it('uses relative API paths, cookie credentials, no-store, and an abort signal', async () => {
    await expect(api.session()).resolves.toEqual(session)
    expect(fetchMock).toHaveBeenCalledWith('/api/session', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' }, signal: expect.any(AbortSignal),
    }))
  })

  it('accepts explicit passwordless session metadata without changing credential handling', async () => {
    const passwordless = { ...session, auth_disabled: true }
    fetchMock.mockResolvedValue(response(passwordless))
    await expect(api.session()).resolves.toEqual(passwordless)
  })


  it('posts login JSON without trying to spoof Host or Origin', async () => {
    await api.login('operator', 'test-password')
    expect(fetchMock).toHaveBeenCalledWith('/api/login', expect.objectContaining({
      method: 'POST', headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: 'operator', password: 'test-password' }),
    }))
  })

  it('accepts empty 204 logout responses and sends the CSRF token', async () => {
    fetchMock.mockResolvedValue(response(null, 204))
    await expect(api.logout('csrf')).resolves.toBeUndefined()
    expect(fetchMock).toHaveBeenCalledWith('/api/logout', expect.objectContaining({ method: 'POST', headers: { Accept: 'application/json', 'X-CSRF-Token': 'csrf' } }))
  })

  it.each([
    [401, 'Your session has ended'], [403, 'Request denied'],
    [429, 'Too many requests'], [500, 'Server request failed (500)'],
  ])('handles HTTP %s without exposing raw server text', async (status, message) => {
    fetchMock.mockResolvedValue(response({ detail: 'secret server exception' }, status))
    await expect(api.session()).rejects.toMatchObject({ status, message: expect.stringContaining(message) })
  })

  it('turns connection failures into an actionable error', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'))
    await expect(api.session()).rejects.toThrow('Cannot reach the server')
  })

  it('rejects HTML returned in place of JSON', async () => {
    fetchMock.mockResolvedValue(new Response('<html>fallback</html>'))
    await expect(api.session()).rejects.toThrow('invalid response')
  })

  it.each([
    ['session', { authenticated: true }],
    ['session', { ...session, auth_disabled: 'true' }],
    ['camera', { ...camera, hardware_verified: true }],
    ['recordings', { items: [{ id: 'unexpected' }], source: 'server' }],
    ['events', { items: [], subscription: 'active' }],
    ['system', { mode: 'demo', camera_configured: true }],
    ['health', { status: 'ok', mode: 'production' }],
  ] as const)('rejects unexpected %s schemas rather than assuming success', async (method, value) => {
    fetchMock.mockResolvedValue(response(value))
    await expect(api[method]()).rejects.toThrow('No camera state has been assumed')
  })

  it.each(['camera', 'recordings', 'events', 'system', 'health'] as const)('accepts the demo %s contract', async method => {
    await expect(api[method]()).resolves.toEqual(responses[`/api/${method}`])
  })

  it('preserves caller cancellation rather than showing a connection error', async () => {
    const controller = new AbortController()
    controller.abort()
    const aborted = new DOMException('Aborted', 'AbortError')
    fetchMock.mockRejectedValue(aborted)
    await expect(api.session(controller.signal)).rejects.toBe(aborted)
    const signal = fetchMock.mock.calls[0][1]?.signal
    expect(signal?.aborted).toBe(true)
  })

  it('uses a bounded timeout for requests', async () => {
    const timeout = vi.spyOn(AbortSignal, 'timeout')
    await api.health()
    expect(timeout).toHaveBeenCalledWith(12000)
  })

  it('retains the HTTP status on API errors', () => {
    const error = new ApiError('Denied', 403)
    expect(error).toBeInstanceOf(Error)
    expect(error.status).toBe(403)
  })
})

describe('camera Internet API', () => {
  it('reads only the same-origin status endpoint and forwards cancellation', async () => {
    const controller = new AbortController()
    await expect(api.cameraInternet(controller.signal)).resolves.toEqual(responses['/api/camera-internet'])
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/camera-internet')
    expect(init).toMatchObject({ credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } })
    expect(init?.method).toBeUndefined()
    controller.abort()
    expect(init?.signal?.aborted).toBe(true)
  })

  it.each<CameraInternetAction>([
    { action: 'allow_temporary', duration_seconds: 30, confirm: true },
    { action: 'allow_temporary', duration_seconds: 3600, confirm: true },
    { action: 'allow_persistent', confirm: true },
    { action: 'block' },
    { action: 'block', confirm: true },
    { action: 'block', confirm: false },
  ])('posts validated $action with session CSRF and browser-managed Origin', async action => {
    fetchMock.mockResolvedValue(response(cameraInternet))
    await expect(api.setCameraInternet(action, session.csrf_token)).resolves.toEqual(cameraInternet)
    expect(fetchMock).toHaveBeenCalledWith('/api/camera-internet', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token },
      body: JSON.stringify(action),
    }))
  })

  it.each([
    null, {}, { action: 'allow_persistent' }, { action: 'allow_persistent', confirm: false },
    { action: 'allow_temporary', duration_seconds: 180 },
    ...[29, 3601, 30.5, '180', NaN, Infinity].map(duration_seconds => ({ action: 'allow_temporary', duration_seconds, confirm: true })),
    { action: 'allow_persistent', duration_seconds: 180, confirm: true },
    { action: 'block', duration_seconds: 180 }, { action: 'reset' },
    { action: 'block', router_url: 'http://router.invalid' },
    { action: 'block', confirm: 'yes' },
  ])('rejects invalid action %j without issuing a request', async action => {
    await expect(api.setCameraInternet(action as CameraInternetAction, session.csrf_token)).rejects.toThrow('Invalid camera Internet action')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('requires a CSRF token before posting', async () => {
    await expect(api.setCameraInternet({ action: 'block' }, '')).rejects.toThrow('CSRF token')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('accepts the address-change note the server adds while it moves router rules', async () => {
    const moving = { ...cameraInternet, destination_migration: { source: '192.168.1.46', target: '192.168.1.42', rule_count: 10 } }
    fetchMock.mockImplementation(async () => response(moving))
    await expect(api.cameraInternet()).resolves.toEqual(moving)
    await expect(api.setCameraInternet({ action: 'block' }, session.csrf_token)).resolves.toEqual(moving)
  })

  it.each([
    null, {}, { ...cameraInternet, configured: 'true' }, { ...cameraInternet, access: 'open' },
    { ...cameraInternet, mode: 'enabled' }, { ...cameraInternet, restore_at: '180' },
    ...[-1, 1.5, Number.MAX_SAFE_INTEGER + 1].map(restore_at => ({ ...cameraInternet, restore_at })),
    { ...cameraInternet, message: null }, { ...cameraInternet, router_password: 'unexpected' },
    { ...cameraInternet, destination_migration: null }, { ...cameraInternet, destination_migration: { source: '192.168.1.46', target: 42, rule_count: 10 } },
    { ...cameraInternet, destination_migration: { source: '192.168.1.46', target: '192.168.1.42', rule_count: 10, password: 'x' } },
  ])('rejects malformed read and mutation responses %j', async value => {
    fetchMock.mockImplementation(async () => response(value))
    await expect(api.cameraInternet()).rejects.toThrow('No camera state has been assumed')
    await expect(api.setCameraInternet({ action: 'block' }, session.csrf_token)).rejects.toThrow('No camera state has been assumed')
  })

  it.each([401, 403, 503])('preserves mutation failure HTTP %s', async status => {
    fetchMock.mockResolvedValue(response({}, status))
    await expect(api.setCameraInternet({ action: 'block' }, session.csrf_token)).rejects.toMatchObject({ status })
  })
})


describe('live camera contract and PTZ API', () => {
  it.each(['unknown', 'supported', 'unsupported', 'temporarily_unavailable'])('permits capability state %s only in live mode', async state => {
    fetchMock.mockResolvedValue(response({ ...liveCamera, capabilities: [{ ...camera.capabilities[0], state }] }))
    await expect(api.camera()).resolves.toMatchObject({ mode: 'live', hardware_verified: false })
    fetchMock.mockResolvedValue(response({ ...camera, capabilities: [{ ...camera.capabilities[0], state }] }))
    if (state === 'unknown') await expect(api.camera()).resolves.toMatchObject({ mode: 'demo' })
    else await expect(api.camera()).rejects.toThrow('No camera state has been assumed')
  })

  it.each(['not_configured', 'configured', 'online', 'temporarily_unavailable'])('accepts live connection %s', async connection => {
    fetchMock.mockResolvedValue(response({ ...liveCamera, connection }))
    await expect(api.camera()).resolves.toMatchObject({ connection })
  })

  it('accepts live health and consistent configured system while retaining storage/recording boundaries', async () => {
    fetchMock.mockResolvedValue(response({ status: 'ok', mode: 'live' }))
    await expect(api.health()).resolves.toMatchObject({ mode: 'live' })
    const system = { mode: 'live', camera_configured: true, recording_armed: false, storage: { configured: false }, version: 'test' }
    fetchMock.mockResolvedValue(response(system))
    await expect(api.system()).resolves.toEqual(system)
    fetchMock.mockResolvedValue(response({ ...system, recording_armed: true }))
    await expect(api.system()).resolves.toMatchObject({ recording_armed: true })
    fetchMock.mockResolvedValue(response({ ...system, storage: { configured: true } }))
    await expect(api.system()).resolves.toMatchObject({ storage: { configured: true } })
    for (const invalid of [{ ...system, camera_configured: false }, { ...system, recording_armed: 'true' }, { ...system, mode: 'demo', camera_configured: false, recording_armed: true }, { ...system, storage: { configured: 'true' } }]) {
      fetchMock.mockResolvedValue(response(invalid))
      await expect(api.system()).rejects.toThrow('No camera state has been assumed')
    }
  })

  it.each<PtzRequest>([{ action: 'left', duration_ms: 100 }, { action: 'right', duration_ms: 500 }, { action: 'up' }, { action: 'down', duration_ms: 250 }, { action: 'stop' }])('posts bounded $action with CSRF and same-origin cookies', async action => {
    const accepted = { status: 'accepted', action: action.action, message: 'Accepted' }
    fetchMock.mockResolvedValue(response(accepted))
    await expect(api.ptz(action, session.csrf_token)).resolves.toEqual(accepted)
    expect(fetchMock).toHaveBeenCalledWith('/api/ptz', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token },
      body: JSON.stringify(action),
    }))
  })

  it.each([null, {}, { action: 'home' }, { action: 'left', duration_ms: 99 }, { action: 'left', duration_ms: 501 }, { action: 'left', duration_ms: 100.5 }, { action: 'left', duration_ms: '250' }, { action: 'stop', source: 'secret' }])('rejects invalid PTZ request %j before fetch', async value => {
    await expect(api.ptz(value as PtzRequest, session.csrf_token)).rejects.toThrow('Invalid PTZ')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('requires CSRF and validates the accepted action rather than assuming success', async () => {
    await expect(api.ptz({ action: 'stop' }, '')).rejects.toThrow('CSRF token')
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockResolvedValue(response({ status: 'accepted', action: 'left', message: 'Accepted' }))
    await expect(api.ptz({ action: 'stop' }, 'csrf')).rejects.toThrow('No camera state has been assumed')
  })
})
