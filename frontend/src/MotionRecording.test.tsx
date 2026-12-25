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
  fetchMock.mockResolvedValue(response({ ...featureSettings, availability: { recording: false, events: false, ptz: false, slack: false } }))
  open()
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('after the camera is connected'))
  expect(sw()).toBeDisabled()
})

it('expires a refused passwordless session', async () => {
  fetchMock.mockResolvedValue(response({}, 403))
  const { expired } = open(events, true)
  await waitFor(() => expect(expired).toHaveBeenCalledOnce())
})

const slack = () => screen.getByRole('switch', { name: 'Notify in Slack on motion' })
const notifying = { ...featureSettings, revision: 1, values: { ...featureSettings.values, onvif_events_enabled: true, slack_notifications_enabled: true } }

it('turns on Slack messages without turning on motion clips', async () => {
  const user = userEvent.setup()
  open()
  await waitFor(() => expect(slack()).toBeEnabled())
  expect(slack()).not.toBeChecked()
  fetchMock.mockResolvedValueOnce(response(notifying))
  await user.click(slack())
  expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual(notifying.values)
  expect(slack()).toBeChecked()
  expect(sw()).not.toBeChecked()
})

it('says what is sent and drops videos when motion clips are turned off', async () => {
  const user = userEvent.setup()
  const all = { ...armed, values: { ...armed.values, slack_notifications_enabled: true, slack_pictures_enabled: true, slack_videos_enabled: true } }
  fetchMock.mockResolvedValue(response(all))
  open()
  await waitFor(() => expect(slack()).toHaveAccessibleDescription(/Sends a message, a picture and a video/))
  fetchMock.mockResolvedValueOnce(response({ ...all, values: { ...all.values, motion_recording_enabled: false, slack_videos_enabled: false } }))
  await user.click(sw())
  expect(JSON.parse(String(fetchMock.mock.calls[1][1]?.body))).toEqual({ ...all.values, motion_recording_enabled: false, slack_videos_enabled: false })
  expect(slack()).toHaveAccessibleDescription(/Sends a message and a picture for/)
  fetchMock.mockResolvedValueOnce(response(featureSettings))
  await user.click(slack())
  expect(JSON.parse(String(fetchMock.mock.calls[2][1]?.body))).toMatchObject({ slack_notifications_enabled: false, slack_pictures_enabled: false })
})

it('explains how to set up Slack when it is not configured', async () => {
  fetchMock.mockResolvedValue(response({ ...featureSettings, availability: { ...featureSettings.availability, slack: false } }))
  open()
  await waitFor(() => expect(slack()).toHaveAccessibleDescription(/SLACK_BOT_TOKEN and SLACK_CHANNEL_ID/))
  expect(slack()).toBeDisabled()
})

it.each([['not_in_channel', 'Invite the app'], ['missing_scope', 'files:write'], ['no_snapshot', 'without a picture'], ['no_video', 'video could not be sent']] as const)('explains the Slack problem %s', async (last_error, text) => {
  fetchMock.mockResolvedValue(response(notifying))
  open({ ...events, slack: { last_error } })
  expect(await screen.findByRole('alert')).toHaveTextContent(text)
})

// TEMPORARY: remove with the Slack test button.
const testButton = () => screen.getByRole('button', { name: 'Send test message' })
it.each([[{ error: null }, 200, 'Sent. Check the Slack channel.'], [{ error: 'not_in_channel' }, 200, 'Invite the app'],
  [{}, 504, 'not confirmed']] as const)('sends a Slack test message and shows the result %#', async (body, status, text) => {
  const user = userEvent.setup()
  open()
  await waitFor(() => expect(testButton()).toBeEnabled())
  fetchMock.mockResolvedValueOnce(response(body, status))
  await user.click(testButton())
  expect(fetchMock.mock.calls[1][0]).toBe('/api/slack-test')
  expect(fetchMock.mock.calls[1][1]).toMatchObject({ method: 'POST', headers: { 'X-CSRF-Token': session.csrf_token } })
  expect(await screen.findByText(new RegExp(text))).toBeVisible()
  expect(testButton()).toBeEnabled()
})
