import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from './api'
import { camera, response, responses, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>(async url => response(responses[String(url)]))
  vi.stubGlobal('fetch', fetchMock)
})

describe('same-origin API boundary', () => {
  it('uses relative API paths, cookie credentials, no-store, and an abort signal', async () => {
    await expect(api.session()).resolves.toEqual(session)
    expect(fetchMock).toHaveBeenCalledWith('/api/session', expect.objectContaining({
      credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' }, signal: expect.any(AbortSignal),
    }))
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
