import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ManualRecording, { RecordingStorage } from './ManualRecording'
import RecordingHistory from './RecordingHistory'
import { api, recordingUrl } from './api'
import type { RecordingStatus } from './api'
import { recording, recordingStatus, response, session } from './test-fixtures'

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  fetchMock = vi.fn<typeof fetch>(async () => response(recordingStatus))
  vi.stubGlobal('fetch', fetchMock)
})
const activeStatus = (state: 'starting' | 'recording' | 'finalizing'): RecordingStatus => ({ ...recordingStatus, state, active: { ...recording, state, ended_at: null, duration_seconds: null } })
const start = () => screen.getByRole('button', { name: 'Start recording' })
async function openManual(authDisabled = false) {
  const expired = vi.fn()
  const view = render(<ManualRecording session={{ ...session, auth_disabled: authDisabled }} onExpired={expired} />)
  await waitFor(() => expect(start()).toBeEnabled())
  return { ...view, expired }
}
function openHistory(authDisabled = false) {
  const refresh = vi.fn(), expired = vi.fn()
  const data = { source: 'server' as const, items: [recording] }
  return { ...render(<RecordingHistory data={data} loading={false} onRefresh={refresh} session={{ ...session, auth_disabled: authDisabled }} onExpired={expired} />), refresh, expired }
}

describe('manual recording controls (mock server only)', () => {
  it('serializes commands, uses actual returned states, supports finalization and manual refresh without polling', async () => {
    const user = userEvent.setup()
    await openManual()
    expect(screen.getByText(/Server-enforced maximum/)).toHaveTextContent('300 seconds (5 minutes)')
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    fireEvent.click(start()); fireEvent.click(start())
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('button', { name: 'Stop recording' })).toBeDisabled()
    await act(async () => finish(response(activeStatus('starting'))))
    expect(screen.getByText('Starting — waiting for the server')).toBeInTheDocument()
    fetchMock.mockResolvedValueOnce(response(activeStatus('recording')))
    await user.click(screen.getByRole('button', { name: 'Refresh recording status' }))
    expect(screen.getByText('Recording — server reported')).toBeInTheDocument()
    fetchMock.mockResolvedValueOnce(response(activeStatus('finalizing')))
    await user.click(screen.getByRole('button', { name: 'Stop recording' }))
    expect(screen.getByText('Finalizing — media is not ready yet')).toBeInTheDocument()
    expect(start()).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Stop recording' })).toBeDisabled()
    expect(fetchMock.mock.calls[1]).toEqual(['/api/recording', expect.objectContaining({ method: 'POST', credentials: 'same-origin', headers: expect.objectContaining({ 'X-CSRF-Token': session.csrf_token }), body: '{"action":"start"}' })])
    expect(fetchMock.mock.calls[3][1]?.body).toBe('{"action":"stop"}')
    const count = fetchMock.mock.calls.length
    vi.useFakeTimers()
    try { await act(async () => { vi.advanceTimersByTime(60000) }) } finally { vi.useRealTimers() }
    expect(fetchMock).toHaveBeenCalledTimes(count)
    await user.click(screen.getByRole('button', { name: 'Refresh recording status' }))
    expect(start()).toBeEnabled()
    expect(fetchMock.mock.calls.every(([url]) => url === '/api/recording')).toBe(true)
  })

  it.each([401, 403, 429, 503])('fails closed on HTTP %s, hides secret text and never retries a command', async status => {
    const user = userEvent.setup()
    const { expired } = await openManual()
    fetchMock.mockResolvedValueOnce(response({ message: 'secret rtsp://user:password@camera', detail: 'secret' }, status))
    await user.click(start())
    expect(screen.getByRole('alert')).toHaveTextContent('Recording state is unknown')
    expect(document.body).not.toHaveTextContent('secret')
    expect(start()).toBeDisabled()
    expect(expired).toHaveBeenCalledTimes(status === 401 ? 1 : 0)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await user.click(screen.getByRole('button', { name: 'Refresh recording status' }))
    expect(start()).toBeEnabled()
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
  })

  it('expires passwordless sessions on forbidden commands', async () => {
    const user = userEvent.setup()
    const { expired } = await openManual(true)
    fetchMock.mockResolvedValueOnce(response({ detail: 'secret' }, 403))
    await user.click(start())
    expect(expired).toHaveBeenCalledOnce()
  })

  it('handles offline, missing and malformed status without assuming state', async () => {
    const user = userEvent.setup()
    fetchMock.mockRejectedValueOnce(new Error('secret connection data'))
    render(<ManualRecording session={session} onExpired={vi.fn()} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the server')
    expect(start()).toBeDisabled()
    expect(document.body).not.toHaveTextContent('secret')
    fetchMock.mockResolvedValueOnce(response({}))
    await user.click(screen.getByRole('button', { name: 'Refresh recording status' }))
    expect(screen.getByRole('alert')).toHaveTextContent('does not match')
    expect(start()).toBeDisabled()
    fetchMock.mockResolvedValueOnce(response({ ...recordingStatus, state: 'unavailable', available: false, message: 'secret' }))
    await user.click(screen.getByRole('button', { name: 'Refresh recording status' }))
    expect(screen.getByText(/Unavailable — recorder or camera offline/)).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('secret')
  })

  it.each([401, 403])('expires protected status reads for passwordless HTTP %s', async status => {
    const expired = vi.fn()
    fetchMock.mockResolvedValueOnce(response({ message: 'secret' }, status))
    render(<ManualRecording session={{ ...session, auth_disabled: true }} onExpired={expired} />)
    await waitFor(() => expect(expired).toHaveBeenCalledOnce())
    expect(document.body).not.toHaveTextContent('secret')
    expect(start()).toBeDisabled()
  })

  it('cancels a pending status request on unmount and never performs a follow-up command', async () => {
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const expired = vi.fn()
    const { unmount } = render(<ManualRecording session={session} onExpired={expired} />)
    const signal = fetchMock.mock.calls[0][1]?.signal
    unmount()
    expect(signal?.aborted).toBe(true)
    await act(async () => finish(response({}, 401)))
    expect(expired).not.toHaveBeenCalled()
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })


  it('shows truthful storage including unknown free space, never raw server messages', async () => {
    fetchMock.mockResolvedValue(response({ ...recordingStatus, message: 'secret', storage: { ...recordingStatus.storage, free_bytes: null } }))
    render(<RecordingStorage session={session} onExpired={vi.fn()} />)
    await screen.findByText('4.0 KiB')
    expect(screen.getByText('Free disk space').nextElementSibling).toHaveTextContent('Unknown')
    expect(screen.getByText('Recording storage configured').nextElementSibling).toHaveTextContent('Yes')
    expect(document.body).not.toHaveTextContent('secret')
  })
})

describe('recording history', () => {
  it('shows clips, filters locally, and builds authenticated ready media URLs from safe IDs', async () => {
    const user = userEvent.setup()
    openHistory()
    expect(screen.getByText('10 sec · 4.0 KiB')).toBeInTheDocument()
    const download = screen.getByRole('link', { name: 'Download recording' })
    expect(download).toHaveAttribute('href', `/api/recordings/${recording.id}/download`)
    await user.click(screen.getByRole('button', { name: 'Play recording' }))
    const video = screen.getByLabelText('Recorded video') as HTMLVideoElement
    expect(video).toHaveAttribute('src', `/api/recordings/${recording.id}/media`)
    expect(video.controls).toBe(true)
    expect(video.muted).toBe(false)
    await user.selectOptions(screen.getByLabelText('Show'), 'motion')
    expect(screen.getByText('No recordings match')).toBeInTheDocument()
    expect(screen.queryByLabelText('Recorded video')).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Show'), 'all')
    fireEvent.change(screen.getByLabelText('Date'), { target: { value: '2020-01-01' } })
    expect(screen.getByText('No recordings match')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('confirms deletion in a focus-trapped modal, supports cancel/Escape and sends only one confirmed request', async () => {
    const user = userEvent.setup()
    const { refresh } = openHistory()
    const button = screen.getByRole('button', { name: 'Delete recording' })
    await user.click(button)
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await user.tab({ shift: true })
    expect(screen.getByRole('button', { name: 'Delete permanently' })).toHaveFocus()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(button).toHaveFocus()
    await user.click(button)
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(fetchMock).not.toHaveBeenCalled()
    await user.click(button)
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const confirm = screen.getByRole('button', { name: 'Delete permanently' })
    fireEvent.click(confirm); fireEvent.click(confirm)
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(`/api/recordings/${recording.id}`, expect.objectContaining({ method: 'DELETE', body: '{"confirm":true}', headers: expect.objectContaining({ 'X-CSRF-Token': session.csrf_token }) }))
    expect(refresh).not.toHaveBeenCalled()
    await act(async () => finish(response(null, 204)))
    expect(refresh).toHaveBeenCalledOnce()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    // Parent must refresh actual data; no optimistic removal from the library.
    expect(within(screen.getByRole('list')).getByText('Manual')).toBeInTheDocument()
  })

  it.each([401, 403, 503])('keeps failed deletion unconfirmed and protects passwordless HTTP %s', async status => {
    const user = userEvent.setup()
    const { refresh, expired } = openHistory(true)
    fetchMock.mockResolvedValueOnce(response({ error: 'secret' }, status))
    await user.click(screen.getByRole('button', { name: 'Delete recording' }))
    await user.click(screen.getByRole('button', { name: 'Delete permanently' }))
    expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('Deletion is not confirmed')
    expect(document.body).not.toHaveTextContent('secret')
    expect(refresh).not.toHaveBeenCalled()
    expect(expired).toHaveBeenCalledTimes(status === 503 ? 0 : 1)
  })

  it.each(['starting', 'recording', 'finalizing', 'interrupted', 'failed'] as const)('offers no media for %s and no deletion for active states', state => {
    render(<RecordingHistory data={{ source: 'server', items: [{ ...recording, state, error: 'secret' }] }} loading={false} session={session} onExpired={vi.fn()} onRefresh={vi.fn()} />)
    expect(screen.queryByRole('button', { name: 'Play recording' })).not.toBeInTheDocument()
    expect(!screen.queryByRole('button', { name: 'Delete recording' })).toBe(['starting', 'recording', 'finalizing'].includes(state))
    expect(document.body).not.toHaveTextContent('secret')
    expect(document.querySelector('video, a')).toBeNull()
  })
})

describe('automatic library refresh', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })
  it('looks for new clips by itself, but never under a playing video or an open question', () => {
    const { refresh } = openHistory()
    act(() => { vi.advanceTimersByTime(10000) })
    expect(refresh).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Play recording' }))
    act(() => { vi.advanceTimersByTime(60000) })
    expect(refresh).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Close recording' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete recording' }))
    act(() => { vi.advanceTimersByTime(60000) })
    expect(refresh).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
    act(() => { vi.advanceTimersByTime(10000) })
    expect(refresh).toHaveBeenCalledTimes(1)
    vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    act(() => { vi.advanceTimersByTime(10000) })
    expect(refresh).toHaveBeenCalledTimes(2)
  })
})

describe('validated recording API contracts', () => {
  it.each(['../etc/passwd', 'a'.repeat(31), 'A'.repeat(32), 'a'.repeat(32) + '?url=secret', 'https://evil.invalid'])('rejects unsafe IDs %s without requests', async id => {
    expect(() => recordingUrl(id, 'media')).toThrow('Invalid recording reference')
    await expect(api.deleteRecording(id, true, session.csrf_token)).rejects.toThrow('valid recording')
    expect(fetchMock).not.toHaveBeenCalled()
  })
  it.each([
    { ...recording, id: '../media' }, { ...recording, state: 'unknown' }, { ...recording, reason: 'person' },
    { ...recording, duration_seconds: -1 }, { ...recording, started_at: -1 }, { ...recording, size_bytes: 0.1 },
    { ...recording, ended_at: 1 }, { ...recording, error: {} },
  ])('rejects malformed library items %j', async item => {
    fetchMock.mockResolvedValue(response({ items: [item], source: 'server' }))
    await expect(api.recordings()).rejects.toThrow('does not match')
  })
  it.each([
    { ...recordingStatus, state: 'success' }, { ...recordingStatus, active: {} },
    { ...recordingStatus, available: 'yes' }, { ...recordingStatus, max_duration_seconds: -1 },
    { ...recordingStatus, storage: { ...recordingStatus.storage, free_bytes: -1 } },
  ])('rejects malformed read and command status %j', async value => {
    fetchMock.mockImplementation(async () => response(value))
    await expect(api.recording()).rejects.toThrow('does not match')
    await expect(api.setRecording('start', session.csrf_token)).rejects.toThrow('does not match')
  })
  it('requires valid commands, CSRF, explicit confirmation and validates list source', async () => {
    await expect(api.setRecording('retry' as 'start', session.csrf_token)).rejects.toThrow('Invalid recording action')
    await expect(api.setRecording('start', '')).rejects.toThrow('CSRF')
    await expect(api.deleteRecording(recording.id, false as true, session.csrf_token)).rejects.toThrow('confirmation')
    await expect(api.deleteRecording(recording.id, true, '')).rejects.toThrow('CSRF')
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockResolvedValue(response({ items: [recording], source: 'camera' }))
    await expect(api.recordings()).rejects.toThrow('does not match')
    fetchMock.mockResolvedValue(response({ items: [recording], source: 'server' }))
    await expect(api.recordings()).resolves.toMatchObject({ items: [recording] })
  })
})

describe('motion recording support', () => {
  it('accepts motion history and active status from the server', async () => {
    const motion = { ...recording, reason: 'motion' as const }
    fetchMock.mockResolvedValueOnce(response({ items: [motion], source: 'server' }))
    await expect(api.recordings()).resolves.toMatchObject({ items: [motion] })
    fetchMock.mockResolvedValueOnce(response({ ...activeStatus('recording'), active: { ...motion, state: 'recording', ended_at: null, duration_seconds: null } }))
    await expect(api.recording()).resolves.toMatchObject({ active: { reason: 'motion' } })
  })

  it('labels motion clips honestly and retains authenticated playback and deletion', async () => {
    const user = userEvent.setup()
    render(<RecordingHistory data={{ source: 'server', items: [{ ...recording, reason: 'motion' }] }} loading={false} session={session} onExpired={vi.fn()} onRefresh={vi.fn()} />)
    expect(within(screen.getByRole('list')).getByText('Motion')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Download recording' })).toHaveAttribute('href', `/api/recordings/${recording.id}/download`)
    await user.click(screen.getByRole('button', { name: 'Delete recording' }))
    expect(screen.getByRole('dialog')).toHaveTextContent('selected recording')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('manual recording')
  })
})
