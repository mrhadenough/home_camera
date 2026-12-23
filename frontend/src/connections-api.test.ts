import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import type { ConnectRequest } from './api'
import { connectionSettings, featureSettings, response, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
const request: ConnectRequest = { router_url: '192.168.1.42', router_password: null, camera_username: 'user', camera_password: 'new', camera_ipv4: '', transcode_audio: true }
const connected = { ...connectionSettings, applying: true }
beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>(async () => response(connectionSettings))
  vi.stubGlobal('fetch', fetchMock)
})

describe('connection settings API boundary', () => {
  it('loads the redacted exact contract with same-origin cookies, no cache and cancellation', async () => {
    const controller = new AbortController()
    await expect(api.connections(controller.signal)).resolves.toEqual(connectionSettings)
    expect(fetchMock).toHaveBeenCalledWith('/api/settings/connections', expect.objectContaining({
      credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' }, signal: expect.any(AbortSignal),
    }))
    controller.abort()
    expect(fetchMock.mock.calls[0][1]?.signal?.aborted).toBe(true)
  })

  it('connects with CSRF, revision and cancellation', async () => {
    const controller = new AbortController()
    fetchMock.mockResolvedValue(response(connected))
    await expect(api.connect(request, session.csrf_token, 42, controller.signal)).resolves.toEqual(connected)
    expect(fetchMock).toHaveBeenCalledWith('/api/settings/connect', expect.objectContaining({
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token, 'If-Match': '42' },
      body: JSON.stringify(request),
    }))
    controller.abort()
    expect(fetchMock.mock.calls[0][1]?.signal?.aborted).toBe(true)
  })

  const invalidResponses = [
    null, {}, featureSettings, { ...connectionSettings, revision: -1 }, { ...connectionSettings, revision: 1.5 },
    { ...connectionSettings, revision: Number.MAX_SAFE_INTEGER + 1 }, { ...connectionSettings, restart_required: 'true' },
    { ...connectionSettings, camera_password_set: 'yes' }, { ...connectionSettings, router_password_set: null },
    { ...connectionSettings, router_password: 'must-not-be-returned' },
    { ...connectionSettings, camera_password: 'must-not-be-returned' },
    ...['router_url', 'camera_ipv4', 'rtsp_url', 'onvif_url', 'camera_username', 'onvif_events_origin'].map(key => ({ ...connectionSettings, values: { ...connectionSettings.values, [key]: null } })),
    { ...connectionSettings, values: { ...connectionSettings.values, camera_mode: 'production' } },
    { ...connectionSettings, values: { ...connectionSettings.values, transcode_audio: 1 } },
    { ...connectionSettings, values: { ...connectionSettings.values, camera_password: 'must-not-be-returned' } },
    { ...connectionSettings, values: { ...connectionSettings.values, router_password: 'must-not-be-returned' } },
    { ...connectionSettings, values: [] }, { ...connectionSettings, values: {} },
  ]
  it.each(invalidResponses)('rejects malformed or unredacted settings responses %#', async value => {
    fetchMock.mockImplementation(async () => response(value))
    await expect(api.connections()).rejects.toThrow('No camera state has been assumed')
    fetchMock.mockImplementation(async () => response(value && typeof value === 'object' ? { ...value, applying: true } : value))
    await expect(api.connect(request, session.csrf_token, 0)).rejects.toThrow('No camera state has been assumed')
  })

  it.each([
    [{ detail: 'Enter the router password' }, 422, 'Enter the router password.'],
    [{ detail: 'Invalid request' }, 422, 'Server request failed (422)'],
    [{ detail: { secret: 'x' } }, 422, 'Server request failed (422)'],
    [{ detail: 'secret exception' }, 500, 'Server request failed (500)'],
  ] as const)('shows only written advice from setup endpoints %#', async (body, status, text) => {
    fetchMock.mockResolvedValue(response(body, status))
    await expect(api.connect(request, session.csrf_token, 0)).rejects.toMatchObject({ status, message: expect.stringContaining(text) })
  })

  it('never renders raw errors from other endpoints, and accepts only plain router addresses', async () => {
    fetchMock.mockResolvedValueOnce(response({ detail: 'secret exception' }, 422))
    await expect(api.connections()).rejects.toMatchObject({ message: expect.not.stringContaining('secret') })
    fetchMock.mockResolvedValueOnce(response({ routers: ['http://192.168.1.42'] }))
    await expect(api.findRouter('', session.csrf_token)).resolves.toEqual({ routers: ['http://192.168.1.42'] })
    fetchMock.mockResolvedValueOnce(response({ routers: ['javascript:alert(1)'] }))
    await expect(api.findRouter('', session.csrf_token)).rejects.toThrow('No camera state has been assumed')
  })
})
