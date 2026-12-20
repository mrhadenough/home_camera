import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import CameraInternet from './CameraInternet'
import App from './App'
import type { CameraInternetStatus } from './api'
import { cameraInternet, response, responses, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
let status: CameraInternetStatus
let mutation: () => Response | Promise<Response>
beforeEach(() => {
  status = { ...cameraInternet }
  mutation = () => response(status)
  fetchMock = vi.fn<typeof fetch>(async (url, init) => {
    if (url === '/api/camera-internet') return init?.method === 'POST' ? mutation() : response(status)
    if (String(url) in responses) return response(responses[String(url)])
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => vi.useRealTimers())

const enableButton = () => screen.getByRole('button', { name: 'Enable Internet access' })
const blockButton = () => screen.getByRole('button', { name: 'Block Internet now' })
const refreshButton = () => screen.getByRole('button', { name: 'Refresh status' })
const acknowledgement = () => screen.getByRole('checkbox', { name: /I acknowledge/ })
const posts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST')
async function openCard(onExpired = vi.fn()) {
  const view = render(<CameraInternet session={session} onExpired={onExpired} />)
  await waitFor(() => expect(refreshButton()).toBeEnabled())
  return view
}

describe('Camera Internet firewall card', () => {
  it('requires explicit acknowledgement and sends the default temporary duration without optimistic success', async () => {
    const user = userEvent.setup()
    let resolve!: (value: Response) => void
    mutation = () => new Promise<Response>(done => { resolve = done })
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    expect(screen.getByLabelText('Temporary duration')).toHaveValue('180')
    expect(acknowledgement()).not.toBeChecked()
    expect(enableButton()).toBeDisabled()
    await user.click(enableButton())
    expect(posts()).toHaveLength(0)
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(posts()).toHaveLength(1)
    expect(JSON.parse(posts()[0][1]!.body as string)).toEqual({ action: 'allow_temporary', duration_seconds: 180, confirm: true })
    expect(posts()[0][1]?.headers).toMatchObject({ 'X-CSRF-Token': session.csrf_token })
    for (const button of [enableButton(), blockButton(), refreshButton()]) expect(button).toBeDisabled()
    expect(screen.getByRole('status')).not.toHaveTextContent('Allowed')
    await user.click(blockButton())
    await user.click(enableButton())
    expect(posts()).toHaveLength(1)
    await act(async () => resolve(response({ ...status, access: 'allowed', mode: 'temporary', restore_at: Math.floor(Date.now() / 1000) + 180 })))
    expect(screen.getByRole('status')).toHaveTextContent('Allowed — temporary')
    expect(screen.getByText(/Scheduled block time/)).toBeInTheDocument()
    expect(enableButton()).toBeDisabled()
    expect(acknowledgement()).not.toBeChecked()
  })

  it.each(['900', '3600'])('allows temporary option %s with renewed acknowledgement', async duration => {
    const user = userEvent.setup()
    await openCard()
    await user.click(acknowledgement())
    await user.selectOptions(screen.getByLabelText('Temporary duration'), duration)
    expect(acknowledgement()).not.toBeChecked()
    expect(enableButton()).toBeDisabled()
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(JSON.parse(posts()[0][1]!.body as string)).toEqual({ action: 'allow_temporary', duration_seconds: Number(duration), confirm: true })
  })

  it('requires renewed acknowledgement for persistent access and sends no duration', async () => {
    const user = userEvent.setup()
    mutation = () => response({ ...status, mode: 'persistent', access: 'allowed' })
    await openCard()
    await user.click(acknowledgement())
    await user.click(screen.getByRole('radio', { name: /Persistent/ }))
    expect(enableButton()).toBeDisabled()
    expect(screen.getByLabelText('Temporary duration')).toBeDisabled()
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(JSON.parse(posts()[0][1]!.body as string)).toEqual({ action: 'allow_persistent', confirm: true })
    expect(screen.getByRole('status')).toHaveTextContent('Allowed — until manually blocked')
    expect(screen.getByText(/Allowing Internet may let the camera send telemetry and queued uploads/)).toBeInTheDocument()
  })

  it('blocks immediately without enabling acknowledgement and waits for server verification', async () => {
    const user = userEvent.setup()
    status = { ...status, access: 'allowed', mode: 'persistent' }
    mutation = () => response(cameraInternet)
    await openCard()
    expect(acknowledgement()).not.toBeChecked()
    await user.click(blockButton())
    expect(JSON.parse(posts()[0][1]!.body as string)).toEqual({ action: 'block' })
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    expect(enableButton()).toBeDisabled()
  })

  it.each([
    { configured: true, mode: 'unknown', access: 'unknown', block: true, label: 'Unknown — not verified' },
    { configured: true, mode: 'unknown', access: 'blocked', block: true, label: 'Unknown — not verified' },
    { configured: true, mode: 'unmanaged', access: 'allowed', block: true, label: 'Unknown — not verified' },
    { configured: true, mode: 'blocked', access: 'unknown', block: true, label: 'Unknown — not verified' },
    { configured: false, mode: 'not_configured', access: 'unknown', block: false, label: 'Not configured — access unknown' },
    { configured: false, mode: 'blocked', access: 'blocked', block: false, label: 'Not configured — access unknown' },
  ] as const)('fails closed for $configured / $mode / $access but permits configured block attempts', async value => {
    const user = userEvent.setup()
    status = { ...cameraInternet, configured: value.configured, mode: value.mode, access: value.access }
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent(value.label)
    expect(enableButton()).toBeDisabled()
    expect(acknowledgement()).toBeDisabled()
    if (value.block) {
      expect(blockButton()).toBeEnabled()
      await user.click(blockButton())
      expect(JSON.parse(posts()[0][1]!.body as string)).toEqual({ action: 'block' })
      expect(screen.getByRole('status')).toHaveTextContent(value.label)
    } else {
      expect(blockButton()).toBeDisabled()
      await user.click(blockButton())
      expect(posts()).toHaveLength(0)
    }
  })

  it.each(['temporary', 'persistent', 'block'] as const)('reports unverified state after a failed %s mutation and recovers with read-only refresh', async mode => {
    const user = userEvent.setup()
    mutation = () => response({}, 503)
    await openCard()
    if (mode === 'block') await user.click(blockButton())
    else {
      if (mode === 'persistent') await user.click(screen.getByRole('radio', { name: /Persistent/ }))
      await user.click(acknowledgement())
      await user.click(enableButton())
    }
    expect(screen.getByRole('alert')).toHaveTextContent('state is not verified. Refresh status or inspect the router')
    expect(screen.getByRole('status')).toHaveTextContent('Unknown — not verified')
    expect(enableButton()).toBeDisabled()
    expect(blockButton()).toBeEnabled()
    await user.click(refreshButton())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    expect(posts()).toHaveLength(1)
  })

  it.each(['network', 'schema'])('does not assume success for %s mutation failures', async failure => {
    const user = userEvent.setup()
    mutation = () => failure === 'network' ? Promise.reject(new TypeError('offline')) : response({ ...status, access: 'invalid' })
    await openCard()
    await user.click(blockButton())
    expect(screen.getByRole('alert')).toHaveTextContent('state is not verified')
    expect(screen.getByRole('status')).toHaveTextContent('Unknown')
    expect(enableButton()).toBeDisabled()
  })

  it('does not invent a block when the temporary deadline has passed', async () => {
    status = { ...status, access: 'allowed', mode: 'temporary', restore_at: Math.floor(Date.now() / 1000) - 1 }
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Unknown — temporary deadline requires verification')
    expect(enableButton()).toBeDisabled()
    expect(blockButton()).toBeEnabled()
    expect(posts()).toHaveLength(0)
  })

  it('handles initial status failures without offering enable or assuming configuration', async () => {
    fetchMock.mockRejectedValue(new TypeError('offline'))
    await openCard()
    expect(screen.getByRole('alert')).toHaveTextContent('state is not verified')
    expect(enableButton()).toBeDisabled()
    expect(blockButton()).toBeDisabled()
    expect(refreshButton()).toBeEnabled()
  })

  it('polls read-only status every 10 seconds and cleans up on unmount', async () => {
    vi.useFakeTimers()
    const view = render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    expect(refreshButton()).toBeEnabled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(fetchMock).toHaveBeenCalledTimes(7)
    expect(posts()).toHaveLength(0)
    view.unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(fetchMock).toHaveBeenCalledTimes(7)
  })

  it.each(['hidden', 'offline', 'disabled', 'expired'])('suspends automatic firewall reads while %s', async reason => {
    vi.useFakeTimers()
    if (reason === 'disabled') status = { ...status, configured: false, mode: 'not_configured', access: 'unknown' }
    if (reason === 'expired') fetchMock.mockResolvedValue(response({}, 401))
    const expired = vi.fn()
    const view = render(<CameraInternet session={session} onExpired={expired} />)
    await act(async () => {})
    if (reason === 'hidden') vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    if (reason === 'offline') vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(posts()).toHaveLength(0)
    if (reason === 'expired') expect(expired).toHaveBeenCalledOnce()
    view.unmount()
    vi.restoreAllMocks()
  })

  it('automatically recovers from an initial read failure without enabling access', async () => {
    vi.useFakeTimers()
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    const view = render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    expect(screen.getByRole('status')).toHaveTextContent('Unknown')
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    expect(enableButton()).toBeDisabled()
    expect(posts()).toHaveLength(0)
    view.unmount()
  })

  it('refreshes status after failed mutations without replaying the mutation', async () => {
    vi.useFakeTimers()
    const view = render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    mutation = () => response({}, 503)
    await act(async () => blockButton().click())
    expect(screen.getByRole('alert')).toHaveTextContent('state is not verified')
    status = { ...status, mode: 'unknown', access: 'unknown' }
    await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
    expect(posts()).toHaveLength(1)
    expect(fetchMock).toHaveBeenCalledTimes(3)
    expect(screen.getByRole('status')).toHaveTextContent('Unknown — not verified')
    expect(enableButton()).toBeDisabled()
    view.unmount()
  })


  it('preserves details and does not overlap pending manual or automatic requests', async () => {
    vi.useFakeTimers()
    status = { ...status, mode: 'temporary', access: 'allowed', restore_at: Math.floor(Date.now() / 1000) + 180 }
    const view = render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    const message = screen.getByText(status.message)
    const deadline = screen.getByText(/Scheduled block time/)
    let resolve!: (value: Response) => void
    fetchMock.mockImplementation(() => new Promise<Response>(done => { resolve = done }))
    await act(async () => refreshButton().click())
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(message).toBeInTheDocument()
    expect(deadline).toBeInTheDocument()
    expect(refreshButton()).toBeDisabled()
    expect(blockButton()).toBeDisabled()
    await act(async () => refreshButton().click())
    await act(async () => { await vi.advanceTimersByTimeAsync(15000) })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await act(async () => resolve(response(cameraInternet)))
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    expect(posts()).toHaveLength(0)
    view.unmount()
  })


  it('invalidates the previous result when a manual refresh fails', async () => {
    const user = userEvent.setup()
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Blocked — verified by server')
    fetchMock.mockRejectedValue(new TypeError('offline'))
    await user.click(refreshButton())
    expect(screen.getByRole('status')).toHaveTextContent('Unknown — not verified')
    expect(screen.getByRole('alert')).toHaveTextContent('state is not verified')
    expect(enableButton()).toBeDisabled()
    expect(blockButton()).toBeEnabled()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })


  it('fetches on each Settings entry, not when other pages open or form choices change', async () => {
    const user = userEvent.setup()
    render(<App />)
    await screen.findByRole('heading', { name: 'Live view' })
    const reads = () => fetchMock.mock.calls.filter(([url, init]) => url === '/api/camera-internet' && !init?.method)
    expect(reads()).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await screen.findByText('Blocked — verified by server')
    expect(reads()).toHaveLength(1)
    await user.click(acknowledgement())
    await user.selectOptions(screen.getByLabelText('Temporary duration'), '900')
    await user.click(screen.getByRole('radio', { name: /Persistent/ }))
    expect(reads()).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'History' }))
    expect(reads()).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    await screen.findByText('Blocked — verified by server')
    expect(reads()).toHaveLength(2)
  })


  it.each(['read', 'mutation'])('aborts in-flight %s on unmount and never schedules another request', async kind => {
    const user = userEvent.setup()
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>(done => { resolve = done })
    const expired = vi.fn()
    let view: ReturnType<typeof render>
    if (kind === 'read') {
      fetchMock.mockReturnValue(pending)
      view = render(<CameraInternet session={session} onExpired={expired} />)
    } else {
      view = await openCard(expired)
      mutation = () => pending
      await user.click(blockButton())
    }
    const signal = fetchMock.mock.calls.at(-1)![1]?.signal
    view.unmount()
    expect(signal?.aborted).toBe(true)
    await act(async () => resolve(response({}, 401)))
    expect(expired).not.toHaveBeenCalled()
  })

  it.each(['read', 'mutation'])('returns the app to sign-in for an expired %s session', async kind => {
    const user = userEvent.setup()
    if (kind === 'read') fetchMock.mockImplementation(async url => url === '/api/camera-internet' ? response({}, 401) : response(responses[String(url)]))
    else mutation = () => response({}, 401)
    render(<App />)
    await screen.findByRole('heading', { name: 'Live view' })
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    if (kind === 'mutation') {
      await screen.findByText('Blocked — verified by server')
      await user.click(blockButton())
    }
    await screen.findByRole('heading', { name: 'Sign in to your console' })
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
    if (kind === 'mutation') expect(screen.getByRole('status')).toHaveTextContent('state is not verified')
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  })
})
