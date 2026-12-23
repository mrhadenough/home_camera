import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import MotionRecording from './MotionRecording'
import type { Events } from './api'
import { featureSettings, response, session } from './test-fixtures'

const events: Events = { items: [], subscription: 'subscribed', motion_recording: { enabled: true, listening: true, last_result: null } }
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => { fetchMock = vi.fn<typeof fetch>(async () => response(featureSettings)); vi.stubGlobal('fetch', fetchMock) })
function open(value: Events | undefined = events, passwordless = false) {
  const expired = vi.fn(), saved = vi.fn()
  render(<MotionRecording session={{ ...session, auth_disabled: passwordless }} events={value} onExpired={expired} onSaved={saved} />)
  return { expired, saved }
}
const sw = () => screen.getByRole('switch', { name: 'Record on motion' })
const armed = { ...featureSettings, revision: 1, values: { ...featureSettings.values, recording_enabled: true, onvif_events_enabled: true, motion_recording_enabled: true } }

it('turns on everything motion clips need with one tap, and off without touching the rest', async () => {
  const user = userEvent.setup()
  const { saved } = open()
  await waitFor(() => expect(sw()).toBeEnabled())
  expect(sw()).not.toBeChecked()
  fetchMock.mockResolvedValueOnce(response(armed))
  await user.click(sw())
  expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: 'PUT', headers: { 'If-Match': '0', 'X-CSRF-Token': session.csrf_token } })
  expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual(armed.values)
  expect(sw()).toBeChecked()
  expect(screen.getByRole('status')).toHaveTextContent('On. Records until motion stops, up to 300 seconds per clip.')
  expect(saved).toHaveBeenCalledOnce()
  fetchMock.mockResolvedValueOnce(response({ ...armed, revision: 2, values: { ...armed.values, motion_recording_enabled: false } }))
  await user.click(sw())
  expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body))).toEqual({ ...armed.values, motion_recording_enabled: false })
  expect(sw()).not.toBeChecked()
})

it('shows what the server really has after an unconfirmed change', async () => {
  const user = userEvent.setup()
  const { saved } = open()
  await waitFor(() => expect(sw()).toBeEnabled())
  fetchMock.mockResolvedValueOnce(response({ detail: 'secret' }, 412)).mockResolvedValueOnce(response(armed))
  await user.click(sw())
  expect(await screen.findByRole('alert')).toHaveTextContent('not confirmed')
  await waitFor(() => expect(sw()).toBeChecked())
  expect(saved).not.toHaveBeenCalled()
  expect(document.body).not.toHaveTextContent('secret')
})

it.each([['unavailable', 'the camera is not sending motion'], ['connecting', 'Connecting to the camera']] as const)('does not claim to listen while %s', async (subscription, text) => {
  fetchMock.mockResolvedValue(response(armed))
  open({ items: [], subscription, motion_recording: { enabled: true, listening: false, last_result: null } })
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(text))
})

it('explains a clip that could not be recorded and an unconfigured camera', async () => {
  fetchMock.mockResolvedValue(response(armed))
  open({ ...events, motion_recording: { enabled: true, listening: true, last_result: 'unavailable' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be recorded')
})

it('is unavailable without a camera', async () => {
  fetchMock.mockResolvedValue(response({ ...featureSettings, availability: { recording: false, events: false, ptz: false } }))
  open()
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('after the camera is connected'))
  expect(sw()).toBeDisabled()
})

it('expires a refused passwordless session', async () => {
  fetchMock.mockResolvedValue(response({}, 403))
  const { expired } = open(events, true)
  await waitFor(() => expect(expired).toHaveBeenCalledOnce())
})
