import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import EventHistory, { motions } from './EventHistory'
import { api } from './api'
import type { CameraEvent, Events } from './api'
import { response } from './test-fixtures'

const event: CameraEvent = { id: 'a'.repeat(32), kind: 'motion', state: 'active', topic: 'RuleEngine/CellMotionDetector/Motion', received_at: 1700000000, device_at: '2023-11-14T22:13:20Z' }
const data: Events = { items: [event], subscription: 'subscribed', last_event_at: event.received_at }

describe('native event history', () => {
  it('groups repeated camera notifications into one motion and leaves other topics out', () => {
    const at = (offset: number, state: CameraEvent['state'], extra = {}): CameraEvent => ({ ...event, id: offset.toString(16).padStart(32, '0'), received_at: event.received_at + offset, state, ...extra })
    const items = [at(65, 'inactive'), at(60, 'active'), at(30, 'unknown', { kind: 'other', topic: 'OtherTopic' }), at(4, 'inactive'), at(2, 'active'), at(1, 'active'), at(0, 'active')]
    expect(motions(items).map(m => [m.start - event.received_at, m.end - event.received_at])).toEqual([[60, 65], [0, 4]])
    render(<EventHistory data={{ ...data, items }} loading={false} />)
    expect(screen.getByText('Motion log (2)')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('OtherTopic')
  })

  it('does not count a lone inactive notification as motion', () => {
    expect(motions([{ ...event, state: 'inactive' }])).toEqual([])
  })

  it.each([['not_configured', 'Motion detection is off.'], ['connecting', 'No motion seen yet.'], ['subscribed', 'No motion seen yet.']] as const)('explains an empty %s log', (subscription, text) => {
    render(<EventHistory data={{ items: [], subscription }} loading={false} />)
    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it.each([
    { ...event, kind: 'person' }, { ...event, state: 'tracking' }, { ...event, topic: 'x'.repeat(513) },
    { ...event, topic: 'line\nbreak' }, { ...event, received_at: -1 }, { ...event, device_at: 'invalid' }, { ...event, id: '../secret' },
  ])('rejects malformed or inferred events %j', async value => {
    vi.stubGlobal('fetch', vi.fn(async () => response({ items: [value], subscription: 'subscribed' })))
    await expect(api.events()).rejects.toThrow('does not match')
  })

  it('accepts native events and the disabled legacy response but rejects duplicate IDs', async () => {
    const fetch = vi.fn(async () => response(data))
    vi.stubGlobal('fetch', fetch)
    await expect(api.events()).resolves.toMatchObject(data)
    fetch.mockResolvedValueOnce(response({ items: [], subscription: 'not_configured' }))
    await expect(api.events()).resolves.toEqual({ items: [], subscription: 'not_configured' })
    fetch.mockResolvedValueOnce(response({ ...data, items: [event, event] }))
    await expect(api.events()).rejects.toThrow('does not match')
  })

  it.each([
    { enabled: 'true', listening: false, last_result: null },
    { enabled: false, listening: true, last_result: null },
    { enabled: true, listening: true, last_result: 'raw secret error' },
  ])('rejects malformed motion recorder diagnostics', async motion_recording => {
    vi.stubGlobal('fetch', vi.fn(async () => response({ ...data, motion_recording })))
    await expect(api.events()).rejects.toThrow('does not match')
  })

})
