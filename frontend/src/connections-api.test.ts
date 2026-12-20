import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './api'
import type { ConnectionUpdate } from './api'
import { connectionSettings, featureSettings, response, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
const update: ConnectionUpdate = { ...connectionSettings.values, router_password: null, camera_password: null }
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

  it.each([
    { router_password: null, camera_password: null },
    { router_password: 'replace-router', camera_password: 'replace-camera' },
    { router_password: '', camera_password: '' },
  ])('sends full flat values and explicit secret semantics %j', async passwords => {
    const controller = new AbortController()
    const payload = { ...update, ...passwords }
    await expect(api.setConnections(payload, session.csrf_token, 42, controller.signal)).resolves.toEqual(connectionSettings)
    expect(fetchMock).toHaveBeenCalledWith('/api/settings/connections', expect.objectContaining({
      method: 'PUT', credentials: 'same-origin', cache: 'no-store',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token, 'If-Match': '42' },
      body: JSON.stringify(payload),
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
  it.each(invalidResponses)('rejects malformed or unredacted GET and PUT responses %#', async value => {
    fetchMock.mockImplementation(async () => response(value))
    await expect(api.connections()).rejects.toThrow('No camera state has been assumed')
    await expect(api.setConnections(update, session.csrf_token, 0)).rejects.toThrow('No camera state has been assumed')
  })

  it.each([
    {}, { ...update, router_password: 1 }, { ...update, camera_password: false },
    { ...update, camera_mode: 'live', camera_password: '' },
    { ...update, revision: 1 }, { ...update, transcode_audio: 'true' },
    { ...update, values: connectionSettings.values },
  ])('rejects malformed requests before fetch %#', value => {
    expect(() => api.setConnections(value as ConnectionUpdate, session.csrf_token, 0)).toThrow('Invalid connection settings')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('requires a valid revision and CSRF token without changing FeatureSettings', async () => {
    expect(() => api.setConnections(update, '', 0)).toThrow('CSRF')
    for (const revision of [-1, 0.1, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
      expect(() => api.setConnections(update, session.csrf_token, revision)).toThrow('revision')
    }
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockResolvedValueOnce(response(featureSettings))
    await expect(api.settings()).resolves.toEqual(featureSettings)
  })

  it.each([401, 403, 409, 422, 503])('retains HTTP %s but never renders raw server errors', async status => {
    fetchMock.mockResolvedValue(response({ detail: 'secret exception' }, status))
    await expect(api.setConnections(update, session.csrf_token, 0)).rejects.toMatchObject({ status, message: expect.not.stringContaining('secret exception') })
  })
})
