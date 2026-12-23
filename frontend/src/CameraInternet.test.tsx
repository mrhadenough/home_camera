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

const enableButton = () => screen.getByRole('button', { name: 'Allow internet' })
const blockButton = () => screen.getByRole('button', { name: 'Block internet' })
const acknowledgement = () => screen.getByRole('checkbox', { name: /I understand/ })
const posts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST')
const sent = () => JSON.parse(posts()[0][1]!.body as string)
const allowed = { access: 'allowed', mode: 'persistent' } as const
async function openCard(onExpired = vi.fn()) {
  const view = render(<CameraInternet session={session} onExpired={onExpired} />)
  await waitFor(() => expect(screen.getByRole('status')).not.toHaveTextContent('Checking'))
  return view
}

describe('Camera internet access card', () => {
  it('requires acknowledgement, sends once and waits for the server before claiming success', async () => {
    const user = userEvent.setup()
    let resolve!: (value: Response) => void
    mutation = () => new Promise<Response>(done => { resolve = done })
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Blocked')
    expect(screen.getByLabelText('Allow for')).toHaveValue('180')
    expect(acknowledgement()).not.toBeChecked()
    expect(enableButton()).toBeDisabled()
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(sent()).toEqual({ action: 'allow_temporary', duration_seconds: 180, confirm: true })
    expect(posts()[0][1]?.headers).toMatchObject({ 'X-CSRF-Token': session.csrf_token })
    expect(enableButton()).toBeDisabled()
    expect(screen.getByRole('status')).not.toHaveTextContent('Allowed')
    await user.click(enableButton())
    expect(posts()).toHaveLength(1)
    await act(async () => resolve(response({ ...status, access: 'allowed', mode: 'temporary', restore_at: Math.floor(Date.now() / 1000) + 180 })))
    expect(screen.getByRole('status')).toHaveTextContent('Allowed for a limited time')
    expect(screen.getByText(/Blocks again at/)).toBeInTheDocument()
    expect(blockButton()).toBeEnabled()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })

  it.each([
    ['900', { action: 'allow_temporary', duration_seconds: 900, confirm: true }],
    ['3600', { action: 'allow_temporary', duration_seconds: 3600, confirm: true }],
    ['persistent', { action: 'allow_persistent', confirm: true }],
  ])('asks again after the choice changes to %s', async (choice, body) => {
    const user = userEvent.setup()
    await openCard()
    await user.click(acknowledgement())
    await user.selectOptions(screen.getByLabelText('Allow for'), choice)
    expect(acknowledgement()).not.toBeChecked()
    expect(enableButton()).toBeDisabled()
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(sent()).toEqual(body)
  })

  it('blocks in one click and shows the verified result', async () => {
    const user = userEvent.setup()
    status = { ...status, ...allowed }
    mutation = () => response(cameraInternet)
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Allowed until you block it')
    await user.click(blockButton())
    expect(sent()).toEqual({ action: 'block' })
    expect(screen.getByRole('status')).toHaveTextContent('Blocked')
    expect(enableButton()).toBeDisabled()
  })

  it.each([
    ['unknown', 'unknown'], ['unknown', 'blocked'], ['unmanaged', 'allowed'], ['blocked', 'unknown'],
  ] as const)('treats %s / %s as unknown: offers only blocking', async (mode, access) => {
    status = { ...cameraInternet, mode, access }
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Unknown')
    expect(screen.queryByRole('button', { name: 'Allow internet' })).not.toBeInTheDocument()
    await userEvent.setup().click(blockButton())
    expect(sent()).toEqual({ action: 'block' })
  })

  it.each([['not_configured', 'unknown'], ['blocked', 'blocked']] as const)('offers no action before a camera is connected (%s)', async (mode, access) => {
    status = { ...cameraInternet, configured: false, mode, access }
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('Available after the camera is connected')
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it.each(['http', 'network', 'schema'])('reports an unknown state after a %s failure and recovers by reading, not resending', async failure => {
    const user = userEvent.setup()
    mutation = () => failure === 'http' ? response({}, 503) : failure === 'network' ? Promise.reject(new TypeError('offline')) : response({ ...status, access: 'invalid' })
    await openCard()
    await user.click(acknowledgement())
    await user.click(enableButton())
    expect(screen.getByRole('alert')).toHaveTextContent('Could not confirm')
    expect(screen.getByRole('status')).toHaveTextContent('Unknown')
    expect(blockButton()).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Check again' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Blocked')
    expect(acknowledgement()).not.toBeChecked()
    expect(posts()).toHaveLength(1)
  })

  it('does not invent a block when the time limit has passed', async () => {
    status = { ...status, access: 'allowed', mode: 'temporary', restore_at: Math.floor(Date.now() / 1000) - 1 }
    await openCard()
    expect(screen.getByRole('status')).toHaveTextContent('the time limit has passed')
    expect(blockButton()).toBeEnabled()
    expect(posts()).toHaveLength(0)
  })

  it('offers no change when the first read fails, then recovers by polling', async () => {
    vi.useFakeTimers()
    fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    expect(screen.getByRole('alert')).toHaveTextContent('Could not confirm')
    expect(screen.getAllByRole('button')).toHaveLength(1) // Only "Check again".
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByRole('status')).toHaveTextContent('Blocked')
    expect(posts()).toHaveLength(0)
  })

  it('polls read-only every 10 seconds, never overlaps, and stops on unmount', async () => {
    vi.useFakeTimers()
    const view = render(<CameraInternet session={session} onExpired={vi.fn()} />)
    await act(async () => {})
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(fetchMock).toHaveBeenCalledTimes(7)
    fetchMock.mockImplementation(() => new Promise<Response>(() => {}))
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(fetchMock).toHaveBeenCalledTimes(8)
    expect(posts()).toHaveLength(0)
    view.unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(20000) })
    expect(fetchMock).toHaveBeenCalledTimes(8)
  })

  it.each(['hidden', 'offline', 'disabled', 'expired'])('suspends automatic reads while %s', async reason => {
    vi.useFakeTimers()
    if (reason === 'disabled') status = { ...status, configured: false, mode: 'not_configured', access: 'unknown' }
    if (reason === 'expired') fetchMock.mockResolvedValue(response({}, 401))
    const expired = vi.fn()
    render(<CameraInternet session={session} onExpired={expired} />)
    await act(async () => {})
    if (reason === 'hidden') vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    if (reason === 'offline') vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(fetchMock).toHaveBeenCalledTimes(1)
    if (reason === 'expired') expect(expired).toHaveBeenCalledOnce()
    vi.restoreAllMocks()
  })

  it.each(['read', 'mutation'])('aborts an in-flight %s on unmount', async kind => {
    let resolve!: (value: Response) => void
    const pending = new Promise<Response>(done => { resolve = done })
    const expired = vi.fn()
    status = { ...status, ...allowed }
    if (kind === 'read') fetchMock.mockReturnValue(pending)
    const view = kind === 'read' ? render(<CameraInternet session={session} onExpired={expired} />) : await openCard(expired)
    if (kind === 'mutation') { mutation = () => pending; await userEvent.setup().click(blockButton()) }
    const signal = fetchMock.mock.calls.at(-1)![1]?.signal
    view.unmount()
    expect(signal?.aborted).toBe(true)
    await act(async () => resolve(response({}, 401)))
    expect(expired).not.toHaveBeenCalled()
  })

  it.each(['read', 'mutation'])('returns the app to sign-in for an expired %s session', async kind => {
    const user = userEvent.setup()
    status = { ...status, ...allowed }
    if (kind === 'read') fetchMock.mockImplementation(async url => url === '/api/camera-internet' ? response({}, 401) : response(responses[String(url)]))
    else mutation = () => response({}, 401)
    render(<App />)
    await screen.findByRole('heading', { name: 'Camera' })
    await user.click(screen.getByRole('button', { name: 'Settings' }))
    if (kind === 'mutation') await user.click(await screen.findByRole('button', { name: 'Block internet' }))
    await screen.findByRole('heading', { name: 'Sign in to your console' })
    expect(screen.getByRole('status')).toHaveTextContent('Your session has ended')
    if (kind === 'mutation') expect(screen.getByRole('status')).toHaveTextContent('Could not confirm')
  })
})
