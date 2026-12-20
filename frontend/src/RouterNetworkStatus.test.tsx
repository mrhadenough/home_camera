import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import RouterNetworkStatus from './RouterNetworkStatus'
import { response, session } from './test-fixtures'

const network = { enabled: true, hostname: 'esp32-nat-router.local', active_ipv4: '192.168.1.42', observed_ipv4: '192.168.1.42', state: 'ready', checked_at: 1700000000, changed_at: 1699999990 }
let hidden = false
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  vi.useFakeTimers(); hidden = false
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  fetchMock = vi.fn(async () => response(network))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => { cleanup(); vi.useRealTimers() })
const flush = () => act(async () => {})
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
function visibility(value: boolean) { hidden = value; fireEvent(document, new Event('visibilitychange')) }

describe('host router monitoring', () => {
  it('displays observed and active addresses while polling only read-only monitor state', async () => {
    render(<RouterNetworkStatus session={session} onExpired={vi.fn()} />)
    await flush()
    expect(screen.getByText('Router discovery · Transport current')).toBeInTheDocument()
    expect(screen.getByText('esp32-nat-router.local')).toBeInTheDocument()
    expect(screen.getByText(/Active transport IP: 192.168.1.42/)).toBeInTheDocument()
    expect(screen.getByText(/does not repair numeric-IP firewall rules/)).toBeInTheDocument()
    await advance(10000)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls.every(([url, init]) => url === '/api/router-network' && !init?.method && init?.credentials === 'same-origin')).toBe(true)
  })

  it('suspends polling while hidden and refreshes on visibility return', async () => {
    render(<RouterNetworkStatus session={session} onExpired={vi.fn()} />)
    await flush(); visibility(true); await advance(60000)
    expect(fetchMock).toHaveBeenCalledOnce()
    visibility(false); await flush()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('does not overlap pending loads and aborts on unmount', async () => {
    fetchMock.mockImplementation(() => new Promise(() => {}))
    const view = render(<RouterNetworkStatus session={session} onExpired={vi.fn()} />)
    await flush(); visibility(true); visibility(false); await advance(20000)
    expect(fetchMock).toHaveBeenCalledOnce()
    const signal = fetchMock.mock.calls[0][1]!.signal!
    view.unmount()
    expect(signal.aborted).toBe(true)
  })

  it('stops polling when monitoring is disabled', async () => {
    fetchMock.mockResolvedValue(response({ ...network, enabled: false, state: 'disabled', hostname: null }))
    render(<RouterNetworkStatus session={session} onExpired={vi.fn()} />)
    await flush(); await advance(60000)
    expect(fetchMock).toHaveBeenCalledOnce()
    expect(screen.getByText(/putting .local in a URL alone is not sufficient/)).toBeInTheDocument()
  })

  it.each([401, 403])('expires a passwordless session on %s without polling again', async status => {
    fetchMock.mockResolvedValue(response({}, status))
    const expired = vi.fn()
    render(<RouterNetworkStatus session={{ ...session, auth_disabled: true }} onExpired={expired} />)
    await flush(); await advance(60000)
    expect(expired).toHaveBeenCalledOnce()
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it.each([{ ...network, state: 'secret error' }, { ...network, active_ipv4: 'not-an-ip' }, { ...network, checked_at: -1 }])('never displays malformed or raw server diagnostics', async data => {
    fetchMock.mockResolvedValue(response(data))
    render(<RouterNetworkStatus session={session} onExpired={vi.fn()} />)
    await flush()
    expect(screen.getByText('Router discovery · Status unavailable')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('secret error')
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })
})
