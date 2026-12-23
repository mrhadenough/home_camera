import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ConnectionSettings from './ConnectionSettings'
import type { ConnectionSettings as Settings, ConnectionUpdate } from './api'
import { connectionSettings, response, session } from './test-fixtures'

const saved: Settings = {
  ...connectionSettings, revision: 3, router_password_set: true, camera_password_set: true,
  values: {
    router_url: 'http://192.168.1.1', camera_ipv4: '192.168.1.20', camera_mode: 'live',
    rtsp_url: 'rtsp://192.168.1.20/stream1', onvif_url: 'http://192.168.1.20/onvif/device_service',
    camera_username: 'local-camera', transcode_audio: false, onvif_events_origin: 'http://192.168.1.2:8080',
  },
}
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
let persisted: Settings
beforeEach(() => {
  persisted = structuredClone(saved)
  fetchMock = vi.fn<typeof fetch>(async (_url, init) => {
    if (init?.method === 'PUT') {
      const { router_password, camera_password, ...values } = JSON.parse(init.body as string) as ConnectionUpdate
      persisted = {
        ...persisted, values, revision: persisted.revision + 1,
        router_password_set: router_password === null ? persisted.router_password_set : router_password !== '',
        camera_password_set: camera_password === null ? persisted.camera_password_set : camera_password !== '',
      }
    }
    return response(persisted)
  })
  vi.stubGlobal('fetch', fetchMock)
})

async function open(props = {}) {
  const onSaved = vi.fn(), onExpired = vi.fn()
  const view = render(<ConnectionSettings session={session} onSaved={onSaved} onExpired={onExpired} {...props} />)
  await screen.findByLabelText('Camera IPv4')
  await waitFor(() => expect(screen.getByLabelText('Camera IPv4')).toBeEnabled())
  return { ...view, onSaved, onExpired }
}
function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}
function submit() {
  fireEvent.submit(screen.getByRole('form', { name: 'Camera & router connections' }))
}
const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')
const payload = () => JSON.parse(puts().at(-1)![1]!.body as string)
async function savedMessage() { await screen.findByText(/^Connections saved\./) }

describe('Connection settings', () => {
  it.each([
    ['router_url', 'Router URL', 'Needs attention · check this value.'],
    ['router_password', 'Router password', 'Enter the router administrator password to detect camera addresses automatically.'],
    ['camera_ipv4', 'Camera IPv4', 'Needs attention · check this value.'],
  ])('associates %s errors with a dismissible tooltip instead of an inline hint', async (field, label, message) => {
    const user = userEvent.setup()
    await open({ checks: [{ id: 'discovery', status: 'error', fields: [field] }] })
    const input = screen.getByLabelText(label)
    const tooltip = screen.getByRole('tooltip')
    expect(tooltip).toHaveTextContent(message)
    expect(tooltip).toHaveClass('field-tooltip')
    expect(tooltip).toHaveAttribute('id', `help-${field}`)
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(input.getAttribute('aria-describedby')?.split(' ')).toContain(tooltip.id)
    expect(input).toHaveAccessibleDescription(expect.stringContaining(message))
    expect(input.parentElement).toContainElement(tooltip)
    const fields = input.closest('.router-fields')!
    expect(fields).not.toHaveAttribute('data-tooltip-dismissed')
    await user.click(input)
    await user.keyboard('{Escape}')
    expect(fields).toHaveAttribute('data-tooltip-dismissed', 'true')
    await user.unhover(input)
    await user.hover(input)
    expect(fields).not.toHaveAttribute('data-tooltip-dismissed')
    await user.keyboard('{Escape}')
    await user.tab()
    await user.tab({ shift: true })
    expect(fields).not.toHaveAttribute('data-tooltip-dismissed')
  })

  it('does not render router tooltips when the fields need no attention', async () => {
    await open()
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Router password')).toHaveAttribute('aria-describedby', 'router-password-help')
    expect(screen.getByLabelText('Router URL')).toHaveAttribute('aria-describedby', 'router-routing-help')
  })

  it('links to the saved router firewall in a separate tab without using draft addresses or credentials', async () => {
    await open()
    const link = screen.getByRole('link', { name: 'Open router firewall' })
    expect(link).toHaveAttribute('href', 'http://192.168.1.1/firewall')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    change('Router URL', 'http://192.168.1.47:8080')
    expect(link).toHaveAttribute('href', 'http://192.168.1.1/firewall')
    expect(fetchMock).toHaveBeenCalledOnce()
    change('Router password', 'private-router-password')
    submit()
    await savedMessage()
    expect(screen.getByRole('link', { name: 'Open router firewall' })).toHaveAttribute('href', 'http://192.168.1.47:8080/firewall')
    expect(screen.getByRole('link').outerHTML).not.toContain('private-router-password')
  })

  it.each(['', 'javascript:alert(1)', '//router.local', 'http://user:secret@router.local', 'http://router.local/admin', 'http://router.local/?query=secret'])('does not expose an unsafe or unconfigured router link: %s', async router_url => {
    persisted.values.router_url = router_url
    await open()
    expect(screen.queryByRole('link', { name: 'Open router firewall' })).not.toBeInTheDocument()
  })

  it('shows connection addresses as read-only details, not separate IP or URI inputs', async () => {
    await open()
    for (const label of ['RTSP URL', 'ONVIF URL', 'ONVIF events origin']) {
      expect(screen.queryByRole('textbox', { name: label })).not.toBeInTheDocument()
      expect(screen.getByLabelText(label).tagName).toBe('CODE')
    }
    expect(screen.getByLabelText('RTSP URL')).toHaveTextContent(saved.values.rtsp_url)
    expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent(saved.values.onvif_url)
    expect(screen.getByText('Connection details & audio').closest('details')).not.toHaveAttribute('open')
    expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
  })

  it('displays the named router transport instead of the old IP while preserving policy identity on save', async () => {
    const policyUrl = 'http://192.168.1.46'
    persisted.values.router_url = policyUrl
    persisted.router_transport = { hostname: 'esp32-nat-router.local', router_url: 'http://esp32-nat-router.local' }
    persisted.values.rtsp_url = 'rtsp://192.168.1.46:8554/stream2'
    persisted.values.onvif_url = 'http://192.168.1.46:2020/onvif/device_service'
    persisted.values.onvif_events_origin = 'http://192.168.1.46:1024'
    persisted.restart_required = true
    fetchMock.mockImplementation(async url => response(url === '/api/router-network'
      ? { enabled: true, hostname: 'esp32-nat-router.local', active_ipv4: '192.168.1.42', observed_ipv4: '192.168.1.42', state: 'ready', checked_at: null, changed_at: null }
      : persisted))
    await open()
    expect(screen.getByRole('link', { name: 'Open router firewall' })).toHaveAttribute('href', 'http://esp32-nat-router.local/firewall')
    expect(screen.getByLabelText('Router URL')).toHaveValue('http://esp32-nat-router.local')
    expect(screen.getByLabelText('RTSP URL')).toHaveTextContent('rtsp://esp32-nat-router.local:8554/stream2')
    expect(screen.getByLabelText('ONVIF URL')).toHaveTextContent('http://esp32-nat-router.local:2020/onvif/device_service')
    expect(screen.getByLabelText('ONVIF events origin')).toHaveTextContent('http://esp32-nat-router.local:1024')
    expect(screen.getByLabelText('RTSP URL')).not.toHaveTextContent('192.168.1.46')
    expect(screen.getByText('Saved firewall restoration identity')).toBeInTheDocument()
    expect(screen.getByText(policyUrl)).toBeInTheDocument()
    expect(screen.getByText(/It is not the current transport address/)).toBeInTheDocument()
    expect(screen.getByLabelText('Router URL')).toBeDisabled()
    expect(await screen.findByText('Router discovery · Transport current')).toBeInTheDocument()
    expect(screen.getByText('make camera-apply')).toBeInTheDocument()
    change('Camera username', 'unsaved-camera-draft')
    expect(screen.getByLabelText('Camera username')).toHaveValue('unsaved-camera-draft')
    expect(puts()).toHaveLength(0)
    submit()
    await savedMessage()
    expect(payload().router_url).toBe(policyUrl)
    expect(payload().rtsp_url).toBe('rtsp://192.168.1.46:8554/stream2')
    expect(payload().onvif_url).toBe('http://192.168.1.46:2020/onvif/device_service')
    expect(payload().router_password).toBeNull()
    expect(screen.getByLabelText('Router URL')).toHaveValue('http://esp32-nat-router.local')
  })

  it('explicitly identifies a literal saved URL when automatic routing is not enabled', async () => {
    persisted.values.router_url = 'http://192.168.1.46'
    await open()
    expect(screen.getByLabelText('Router URL')).toHaveValue('http://192.168.1.46')
    expect(screen.getByText(/Automatic router routing is not enabled/)).toBeInTheDocument()
    expect(screen.getByText('make camera-monitor-enable MONITOR_ARGS=--trust-mdns')).toBeInTheDocument()
    expect(screen.queryByText('Saved firewall restoration identity')).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([url]) => url === '/api/router-network')).toBe(false)
    expect(puts()).toHaveLength(0)
  })


  it('preserves secrets with null, sends the revision/CSRF, and saves IPv4 as an immediate firewall-only change', async () => {
    const { onSaved } = await open({ activeMode: 'demo' })
    expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
    expect(screen.getByLabelText('Router password')).toHaveValue('')
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    const router = screen.getByRole('group', { name: 'Router · applies immediately' })
    expect(within(router).getByLabelText('Camera IPv4')).toBeInTheDocument()
    expect(router).toHaveTextContent('not the video address')
    expect(router).toHaveTextContent('Internet access is not required for local video')
    change('Camera IPv4', '192.168.1.21')
    submit()
    await savedMessage()
    expect(payload()).toEqual({ ...saved.values, camera_ipv4: '192.168.1.21', router_password: null, camera_password: null })
    expect(fetchMock).toHaveBeenLastCalledWith('/api/settings/connections', expect.objectContaining({
      method: 'PUT', headers: expect.objectContaining({ 'X-CSRF-Token': session.csrf_token, 'If-Match': '3' }),
    }))
    expect(onSaved).toHaveBeenCalledOnce()
    expect(screen.getByText(/Active camera mode:/)).toHaveTextContent('Demo (server reported)')
    expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
  })

  it('replaces passwords and immediately empties both fields, including while a save is pending', async () => {
    const { onSaved } = await open()
    change('Router password', 'replacement-router')
    change('Camera password', 'replacement-camera')
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    submit()
    expect(payload()).toEqual({ ...saved.values, router_password: 'replacement-router', camera_password: 'replacement-camera' })
    expect(screen.getByLabelText('Router password')).toHaveValue('')
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    expect(screen.getByLabelText('Router URL')).toBeDisabled()
    await act(async () => finish(response({ ...saved, revision: 4 })))
    expect(onSaved).toHaveBeenCalledOnce()
    change('Camera username', 'other-local-account')
    submit()
    await savedMessage()
    expect(payload()).toMatchObject({ router_password: null, camera_password: null })
    expect(puts().at(-1)![1]!.headers).toMatchObject({ 'If-Match': '4' })
  })

  it('clears only on explicit request, permits a new destination with clear, and resets the clear checkboxes', async () => {
    persisted.values.camera_mode = 'demo'
    const user = userEvent.setup()
    await open()
    change('Router URL', 'http://192.168.1.5')
    change('Router password', 'discard-router')
    change('Camera password', 'discard-camera')
    await user.click(screen.getByLabelText('Clear saved router password (passwordless router)'))
    await user.click(screen.getByLabelText('Clear saved camera password (demo only)'))
    expect(screen.getByLabelText('Router password')).toBeDisabled()
    expect(screen.getByLabelText('Camera password')).toBeDisabled()
    submit()
    await savedMessage()
    expect(payload()).toEqual({ ...persisted.values, router_password: '', camera_password: '' })
    expect(screen.getByLabelText('Clear saved router password (passwordless router)')).not.toBeChecked()
    expect(screen.getByLabelText('Clear saved camera password (demo only)')).not.toBeChecked()
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    expect(screen.getByLabelText('Camera password')).toBeEnabled()
    expect(screen.getByLabelText('Camera password')).toHaveAccessibleDescription(/Not set/)
  })

  it('never sends a camera clear in live mode, even after switching from a demo clear', async () => {
    persisted.values.camera_mode = 'demo'
    const user = userEvent.setup()
    await open()
    await user.click(screen.getByLabelText('Clear saved camera password (demo only)'))
    await user.selectOptions(screen.getByLabelText('Camera mode'), 'live')
    expect(screen.queryByLabelText('Clear saved camera password (demo only)')).not.toBeInTheDocument()
    submit()
    await savedMessage()
    expect(payload().camera_password).toBeNull()
    expect(screen.getByLabelText('Camera password')).toBeEnabled()
  })

  it.each([
    ['Router URL', 'https://192.168.1.1', 'Router', 'Router password', 'router_password'],
    ['Router URL', 'http://192.168.1.1:8080', 'Router', 'Router password', 'router_password'],
  ])('guards a saved secret when %s changes to %s', async (label, destination, kind, passwordLabel, passwordKey) => {
    await open()
    change(label, destination)
    submit()
    expect(screen.getByRole('alert')).toHaveTextContent(`${kind} destination changed`)
    expect(puts()).toHaveLength(0)
    expect(screen.queryByRole('button', { name: 'Reload connections' })).not.toBeInTheDocument()
    change(passwordLabel, 'explicit-reentry')
    submit()
    await savedMessage()
    expect(payload()[passwordKey]).toBe('explicit-reentry')
    expect(screen.getByLabelText(passwordLabel)).toHaveValue('')
  })

  it.each(['Router URL'])('does not demand a nonexistent stored secret for %s in demo mode', async label => {
    persisted.router_password_set = false
    persisted.camera_password_set = false
    persisted.values.camera_mode = 'demo'
    await open()
    change(label, 'http://192.168.1.25:8081')
    submit()
    await savedMessage()
    expect(payload()).toMatchObject({ router_password: null, camera_password: null })
  })

  it('requires an entered password for first-time live setup, even with no destination change', async () => {
    persisted.camera_password_set = false
    persisted.values.camera_mode = 'demo'
    const user = userEvent.setup()
    await open()
    await user.selectOptions(screen.getByLabelText('Camera mode'), 'live')
    submit()
    expect(screen.getByRole('alert')).toHaveTextContent('Live camera setup requires entering a camera password')
    expect(puts()).toHaveLength(0)
    change('Camera password', 'first-live-password')
    submit()
    await savedMessage()
    expect(payload().camera_password).toBe('first-live-password')
  })

  it('preserves passwords for equivalent default-port origins', async () => {
    await open()
    change('Router URL', 'http://192.168.1.1:80')
    submit()
    await savedMessage()
    expect(payload()).toMatchObject({ router_password: null, camera_password: null })
  })

  it.each([
    ['Router URL', 'not a URL'],
  ])('rejects unsupported or credential-bearing URL %s: %s before sending', async (label, value) => {
    await open()
    change(label, value)
    submit()
    expect(screen.getByRole('alert')).toHaveTextContent('RTSP URLs must use rtsp:// (not rtsps://)')
    expect(puts()).toHaveLength(0)
  })

  it.each([409, 422, 502, 503, 'lost response'] as const)('discards secrets after %s and requires an explicit reload before retry', async failure => {
    const user = userEvent.setup()
    await open()
    change('Router password', 'never-retained-router')
    change('Camera password', 'never-retained-camera')
    change('Camera username', 'unsaved-edit')
    if (typeof failure === 'number') fetchMock.mockResolvedValueOnce(response({}, failure))
    else fetchMock.mockRejectedValueOnce(new TypeError(failure))
    submit()
    const alert = await screen.findByRole('alert')
    if (failure === 409) expect(alert).toHaveTextContent('Connection settings conflict')
    if (failure === 422) expect(alert).toHaveTextContent('Invalid connection values')
    if (failure === 502) expect(alert).toHaveTextContent('Router connection or credentials could not be verified')
    expect(screen.getByLabelText('Camera username')).toHaveValue('unsaved-edit')
    expect(screen.getByLabelText('Router password')).toHaveValue('')
    expect(screen.getByLabelText('Camera password')).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Save connections' })).toBeDisabled()
    submit()
    expect(puts()).toHaveLength(1)
    persisted = { ...saved, revision: 7, values: { ...saved.values, camera_username: 'server-edit' } }
    await user.click(screen.getByRole('button', { name: 'Reload connections' }))
    await waitFor(() => expect(screen.getByLabelText('Camera username')).toBeEnabled())
    expect(screen.getByLabelText('Camera username')).toHaveValue('server-edit')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    change('Camera username', 'retry-edit')
    submit()
    await savedMessage()
    expect(puts().at(-1)![1]!.headers).toMatchObject({ 'If-Match': '7' })
    expect(payload()).toMatchObject({ router_password: null, camera_password: null })
  })

  it.each([
    ['load', 401, false], ['save', 401, false], ['load', 403, true], ['save', 403, true],
  ] as const)('expires on %s status %s (passwordless: %s)', async (phase, status, authDisabled) => {
    const onExpired = vi.fn()
    if (phase === 'load') fetchMock.mockResolvedValueOnce(response({}, status))
    const props = { session: { ...session, auth_disabled: authDisabled }, onExpired, onSaved: vi.fn() }
    if (phase === 'load') render(<ConnectionSettings {...props} />)
    else {
      await open(props)
      change('Camera password', 'discard-on-expiry')
      fetchMock.mockResolvedValueOnce(response({}, status))
      submit()
    }
    await waitFor(() => expect(onExpired).toHaveBeenCalledOnce())
    if (phase === 'save') expect(screen.getByLabelText('Camera password')).toHaveValue('')
  })

  it('offers retry on a failed load and does not treat an authenticated 403 as session expiry', async () => {
    const user = userEvent.setup(), onExpired = vi.fn()
    fetchMock.mockResolvedValueOnce(response({}, 503))
    render(<ConnectionSettings session={session} onExpired={onExpired} onSaved={vi.fn()} />)
    await user.click(await screen.findByRole('button', { name: 'Retry connections' }))
    await screen.findByLabelText('Camera IPv4')
    change('Camera username', 'edit')
    fetchMock.mockResolvedValueOnce(response({}, 403))
    submit()
    expect(await screen.findByRole('alert')).toHaveTextContent('Request denied')
    expect(onExpired).not.toHaveBeenCalled()
  })

  it('prevents duplicate submissions while pending and cancels a save on unmount', async () => {
    const { unmount, onSaved, onExpired } = await open()
    change('Camera password', 'replacement')
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    act(() => { submit(); submit() })
    expect(puts()).toHaveLength(1)
    const signal = puts()[0][1]!.signal!
    expect(signal.aborted).toBe(false)
    unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => finish(response(saved)))
    expect(onSaved).not.toHaveBeenCalled()
    expect(onExpired).not.toHaveBeenCalled()
  })

  it('cancels the initial load and ignores an expiry response after unmount', async () => {
    const onExpired = vi.fn()
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { unmount } = render(<ConnectionSettings session={session} onSaved={vi.fn()} onExpired={onExpired} />)
    const signal = fetchMock.mock.calls[0][1]!.signal!
    unmount()
    expect(signal.aborted).toBe(true)
    await act(async () => finish(response({}, 401)))
    expect(onExpired).not.toHaveBeenCalled()
  })

  it('keeps unsaved edits through background time, inline callbacks, session-object and active-mode updates', async () => {
    const { rerender } = await open({ activeMode: 'demo' })
    change('Camera username', 'keep-this-draft')
    change('Camera password', 'keep-until-submission')
    const onSaved = vi.fn(), onExpired = vi.fn()
    rerender(<ConnectionSettings session={{ ...session }} activeMode="live" onSaved={() => onSaved()} onExpired={() => onExpired()} />)
    vi.useFakeTimers()
    try { await act(async () => { await vi.advanceTimersByTimeAsync(60000) }) } finally { vi.useRealTimers() }
    expect(fetchMock).toHaveBeenCalledOnce()
    expect(screen.getByLabelText('Camera username')).toHaveValue('keep-this-draft')
    expect(screen.getByLabelText('Camera password')).toHaveValue('keep-until-submission')
    expect(screen.getByText(/Active camera mode:/)).toHaveTextContent('Live (server reported)')
    let finish!: (value: Response) => void
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    submit()
    const latestSaved = vi.fn()
    rerender(<ConnectionSettings session={session} activeMode="demo" onSaved={() => latestSaved()} onExpired={() => onExpired()} />)
    await act(async () => finish(response(saved)))
    expect(latestSaved).toHaveBeenCalledOnce()
    expect(onSaved).not.toHaveBeenCalled()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('uses the latest failure callback and auth mode without reloading the draft', async () => {
    const { rerender, onExpired } = await open()
    const latestExpired = vi.fn()
    let finish!: (value: Response) => void
    change('Camera username', 'draft')
    fetchMock.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    submit()
    rerender(<ConnectionSettings session={{ ...session, auth_disabled: true }} onSaved={() => {}} onExpired={() => latestExpired()} />)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await act(async () => finish(response({}, 403)))
    expect(latestExpired).toHaveBeenCalledOnce()
    expect(onExpired).not.toHaveBeenCalled()
  })

  it('warns that saved camera changes are not active until recreation, stopping recording and reconnection', async () => {
    persisted.restart_required = true
    await open({ activeMode: 'demo' })
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('Camera services are not ready for the saved settings')
    expect(status).toHaveTextContent('Stop recordings before running')
    expect(status).toHaveTextContent('Reconnect this console afterward')
    expect(status).toHaveTextContent('make camera-apply')
    expect(screen.getByLabelText('Camera mode')).toHaveValue('live')
    expect(screen.getByText(/Active camera mode:/)).toHaveTextContent('Demo (server reported)')
  })
})
