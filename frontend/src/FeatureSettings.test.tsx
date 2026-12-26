import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'
import FeatureSettings from './FeatureSettings'
import { api } from './api'
import type { Events, FeatureValues } from './api'
import { featureSettings, response, session } from './test-fixtures'

const listening: Events = { items: [], subscription: 'subscribed', motion_recording: { enabled: true, listening: true, last_result: null } }
let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>
beforeEach(() => {
  // The server echoes what it was sent, with a new revision.
  fetchMock = vi.fn<typeof fetch>(async (_url, init) => response(init?.method === 'PUT'
    ? { ...featureSettings, revision: 1, values: JSON.parse(init.body as string) } : featureSettings))
  vi.stubGlobal('fetch', fetchMock)
})
const serverHas = (values: Partial<FeatureValues>, extra = {}) =>
  fetchMock.mockResolvedValueOnce(response({ ...featureSettings, ...extra, values: { ...featureSettings.values, ...values } }))
async function open(events: Events | undefined = listening, passwordless = false) {
  const onSaved = vi.fn(), onExpired = vi.fn()
  const view = render(<FeatureSettings session={{ ...session, auth_disabled: passwordless }} events={events} onSaved={onSaved} onExpired={onExpired} />)
  if (!passwordless) await screen.findByRole('heading', { name: 'When the camera sees motion' })
  return { ...view, onSaved, onExpired }
}
const sw = (name: string) => screen.getByRole('switch', { name })
const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT')
const lastBody = () => JSON.parse(String(puts().at(-1)?.[1]?.body))

it('groups settings by what they are for', async () => {
  await open()
  const motion = screen.getByRole('region', { name: 'When the camera sees motion' })
  expect(within(motion).getAllByRole('switch').map(s => s.getAttribute('id'))).toEqual(['motion-history', 'motion-record', 'motion-slack'])
  const recording = screen.getByRole('region', { name: 'Recording' })
  expect(within(recording).getByRole('switch', { name: 'Save recordings on this server' })).toBeChecked()
  expect(within(recording).getByRole('button', { name: 'Save limits' })).toBeDisabled()
  expect(within(screen.getByRole('region', { name: 'Pan and tilt' })).getByRole('slider', { name: 'Movement speed' })).toHaveValue('1')
  // Slack extras appear only under Slack, once it is on.
  expect(screen.queryByRole('switch', { name: 'Include a picture' })).not.toBeInTheDocument()
})

it('turns on everything a motion clip needs with one tap, and off without touching the rest', async () => {
  const user = userEvent.setup()
  serverHas({ recording_enabled: false })
  const { onSaved } = await open()
  await user.click(sw('Record a clip'))
  expect(puts()[0][1]).toMatchObject({ headers: { 'If-Match': '0', 'X-CSRF-Token': session.csrf_token } })
  const armed = { ...featureSettings.values, recording_enabled: true, onvif_events_enabled: true, motion_recording_enabled: true }
  expect(lastBody()).toEqual(armed)
  for (const name of ['Record a clip', 'Add to motion history', 'Save recordings on this server']) expect(sw(name)).toBeChecked()
  expect(screen.getByRole('status')).toHaveTextContent('On. Records until motion stops, up to 300 seconds per clip.')
  expect(onSaved).toHaveBeenCalledOnce()
  await user.click(sw('Record a clip'))
  expect(lastBody()).toEqual({ ...armed, motion_recording_enabled: false })
  expect(puts()[1][1]).toMatchObject({ headers: { 'If-Match': '1' } })
})

it('turns off what depends on a switch that goes off', async () => {
  const user = userEvent.setup()
  serverHas({ onvif_events_enabled: true, motion_recording_enabled: true, slack_notifications_enabled: true, slack_pictures_enabled: true, slack_videos_enabled: true })
  await open()
  await user.click(sw('Save recordings on this server'))
  expect(lastBody()).toMatchObject({ recording_enabled: false, motion_recording_enabled: false, slack_videos_enabled: false, slack_pictures_enabled: true })
  await user.click(sw('Add to motion history'))
  expect(lastBody()).toMatchObject({ onvif_events_enabled: false, slack_notifications_enabled: false, slack_pictures_enabled: false })
  expect(screen.queryByRole('switch', { name: 'Include a picture' })).not.toBeInTheDocument()
})

it('keeps Slack pictures and videos as separate choices under the Slack switch', async () => {
  const user = userEvent.setup()
  await open()
  await user.click(sw('Send a Slack message'))
  expect(lastBody()).toEqual({ ...featureSettings.values, onvif_events_enabled: true, slack_notifications_enabled: true })
  expect(sw('Record a clip')).not.toBeChecked()
  expect(sw('Include a picture')).not.toBeChecked()
  expect(sw('Include the video')).toBeDisabled()
  expect(sw('Include the video')).toHaveAccessibleDescription(/Turn on Record a clip/)
  expect(screen.getByText(/everyone in the channel can see them/)).toBeInTheDocument()
  await user.click(sw('Include a picture'))
  expect(lastBody()).toMatchObject({ slack_pictures_enabled: true, slack_videos_enabled: false })
  await user.click(sw('Record a clip'))
  await user.click(sw('Include the video'))
  expect(lastBody()).toMatchObject({ motion_recording_enabled: true, slack_videos_enabled: true })
})

it('shows what the server really has after an unconfirmed change', async () => {
  const user = userEvent.setup()
  const { onSaved } = await open()
  fetchMock.mockResolvedValueOnce(response({ detail: 'secret' }, 412))
  serverHas({ onvif_events_enabled: true })
  await user.click(sw('Add to motion history'))
  expect(await screen.findByRole('alert')).toHaveTextContent('not confirmed')
  await waitFor(() => expect(sw('Add to motion history')).toBeEnabled())
  expect(sw('Add to motion history')).toBeChecked()
  expect(onSaved).not.toHaveBeenCalled()
  expect(document.body).not.toHaveTextContent('secret')
})

it.each([['unavailable', 'the camera is not sending motion'], ['connecting', 'Connecting to the camera']] as const)('does not claim to listen while %s', async (subscription, text) => {
  serverHas({ onvif_events_enabled: true, motion_recording_enabled: true })
  await open({ items: [], subscription, motion_recording: { enabled: true, listening: false, last_result: null } })
  expect(screen.getByRole('status')).toHaveTextContent(text)
})

it('explains a clip that could not be recorded', async () => {
  serverHas({ onvif_events_enabled: true, motion_recording_enabled: true })
  await open({ ...listening, motion_recording: { enabled: true, listening: true, last_result: 'unavailable' } })
  expect(screen.getByRole('alert')).toHaveTextContent('could not be recorded')
})

it.each([['not_in_channel', 'Invite the app'], ['missing_scope', 'files:write'], ['no_snapshot', 'without a picture'], ['no_video', 'video could not be sent']] as const)('explains the Slack problem %s', async (last_error, text) => {
  serverHas({ onvif_events_enabled: true, slack_notifications_enabled: true })
  await open({ ...listening, slack: { last_error } })
  expect(screen.getByRole('alert')).toHaveTextContent(text)
})

it('explains how to set up Slack when it is not configured', async () => {
  serverHas({}, { availability: { ...featureSettings.availability, slack: false } })
  await open()
  expect(sw('Send a Slack message')).toBeDisabled()
  expect(sw('Send a Slack message')).toHaveAccessibleDescription(/SLACK_BOT_TOKEN and SLACK_CHANNEL_ID/)
})

it('disables everything until the camera is connected, and does not poll', async () => {
  serverHas({ recording_enabled: false }, { availability: { recording: false, events: false, ptz: false, slack: false } })
  await open()
  for (const name of ['Add to motion history', 'Record a clip', 'Send a Slack message', 'Save recordings on this server']) {
    expect(sw(name)).toBeDisabled()
    expect(sw(name)).toHaveAccessibleDescription(/after the camera is connected/)
  }
  expect(screen.getByRole('slider')).toBeDisabled()
  const count = fetchMock.mock.calls.length
  vi.useFakeTimers()
  try { await act(async () => { await vi.advanceTimersByTimeAsync(60000) }) } finally { vi.useRealTimers() }
  expect(fetchMock).toHaveBeenCalledTimes(count)
})

it('saves limits with their button and keeps them after a refused save', async () => {
  const user = userEvent.setup()
  const { onSaved } = await open()
  const length = screen.getByRole('spinbutton', { name: 'Maximum clip length (seconds)' })
  await user.clear(length); await user.type(length, '60')
  fetchMock.mockResolvedValueOnce(response({}, 409))
  await user.click(screen.getByRole('button', { name: 'Save limits' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Stop the current recording')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Save limits' })).toBeEnabled())
  expect(length).toHaveValue(60)
  await user.click(screen.getByRole('button', { name: 'Save limits' }))
  expect(lastBody()).toEqual({ ...featureSettings.values, recording_max_seconds: 60 })
  expect(await within(screen.getByRole('region', { name: 'Recording' })).findByRole('status')).toHaveTextContent('Limits saved')
  expect(screen.getByRole('button', { name: 'Save limits' })).toBeDisabled()
  expect(onSaved).toHaveBeenCalledOnce()
})

it('keeps unsaved limits when a switch is saved', async () => {
  const user = userEvent.setup()
  await open()
  const days = screen.getByRole('spinbutton', { name: 'Keep recordings (days)' })
  await user.clear(days); await user.type(days, '30')
  await user.click(sw('Add to motion history'))
  expect(lastBody()).toMatchObject({ onvif_events_enabled: true, recording_retention_days: 7 })
  expect(days).toHaveValue(30)
  expect(screen.getByRole('button', { name: 'Save limits' })).toBeEnabled()
})

it('saves the movement speed once the slider settles', async () => {
  await open()
  fireEvent.change(screen.getByRole('slider', { name: 'Movement speed' }), { target: { value: '0.4' } })
  fireEvent.change(screen.getByRole('slider'), { target: { value: '0.5' } })
  expect(screen.getByText('50%')).toBeInTheDocument()
  await waitFor(() => expect(puts()).toHaveLength(1))
  expect(lastBody()).toEqual({ ...featureSettings.values, ptz_velocity: 0.5 })
})

it('allows retry after load failure and expires on a refused save', async () => {
  const user = userEvent.setup()
  fetchMock.mockResolvedValueOnce(response({}, 503))
  const { onExpired } = await open(listening, true)
  await user.click(await screen.findByRole('button', { name: 'Retry settings' }))
  fetchMock.mockResolvedValueOnce(response({}, 403))
  await user.click(await screen.findByRole('switch', { name: 'Add to motion history' }))
  await waitFor(() => expect(onExpired).toHaveBeenCalledOnce())
})

it('does not duplicate pending saves or apply responses after unmount', async () => {
  const user = userEvent.setup()
  const { unmount, onSaved } = await open()
  let resolve!: (value: Response) => void
  fetchMock.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  await user.click(sw('Add to motion history'))
  expect(sw('Record a clip')).toBeDisabled()
  await user.click(sw('Add to motion history'))
  expect(puts()).toHaveLength(1)
  unmount()
  await act(async () => resolve(response(featureSettings)))
  expect(onSaved).not.toHaveBeenCalled()
})

it('validates feature responses and requests without assuming success', async () => {
  fetchMock.mockResolvedValueOnce(response({ ...featureSettings, values: { ...featureSettings.values, motion_recording_enabled: true } }))
  await expect(api.settings()).rejects.toThrow('does not match')
  expect(() => api.setSettings({ ...featureSettings.values, ptz_velocity: Number.NaN }, session.csrf_token, 0)).toThrow('Invalid feature settings')
  expect(() => api.setSettings(featureSettings.values, '', 0)).toThrow('CSRF')
  expect(() => api.setSettings(featureSettings.values, session.csrf_token, -1)).toThrow('revision')
})
