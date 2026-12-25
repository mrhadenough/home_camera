import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { resetThemeChoice, systemTheme, useTheme } from './theme'

function Switch() {
  const { theme, toggle } = useTheme()
  return <button onClick={toggle}>{theme}</button>
}
let listeners: (() => void)[] = []
function device(light: boolean) {
  const media = { matches: light, addEventListener: (_: string, f: () => void) => listeners.push(f), removeEventListener: vi.fn() }
  vi.stubGlobal('matchMedia', () => media)
  return media
}
afterEach(() => { resetThemeChoice(); listeners = [] })

it('starts from the device theme and follows it while nothing was chosen', () => {
  const media = device(true)
  expect(systemTheme()).toBe('light')
  render(<Switch />)
  expect(document.documentElement.dataset.theme).toBe('light')
  media.matches = false
  act(() => listeners.forEach(f => f()))
  expect(document.documentElement.dataset.theme).toBe('dark')
})

it('keeps a manual choice only until the page is loaded again', async () => {
  const user = userEvent.setup()
  device(false)
  const view = render(<Switch />)
  await user.click(screen.getByRole('button'))
  expect(document.documentElement.dataset.theme).toBe('light')
  view.unmount(); render(<Switch />) // Signing out and in keeps it.
  expect(document.documentElement.dataset.theme).toBe('light')
  expect(sessionStorage.length + localStorage.length).toBe(0) // Nothing outlives the page.
})

it('is dark where the browser cannot tell', () => {
  vi.stubGlobal('matchMedia', undefined)
  expect(systemTheme()).toBe('dark')
})
