import { useEffect, useState } from 'react'

export type Theme = 'light' | 'dark'

const query = () => typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: light)') : undefined
export const systemTheme = (): Theme => query()?.matches ? 'light' : 'dark'

// A choice from the header lasts until the page is loaded again; then the device decides.
let chosen: Theme | null = null

export function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme
  // Colors the iPhone status bar and Safari toolbar.
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'light' ? '#f5f5f7' : '#111113')
}

export function useTheme() {
  const [system, setSystem] = useState(systemTheme)
  const [choice, setChoice] = useState<Theme | null>(chosen)
  useEffect(() => {
    const media = query()
    if (!media) return
    const follow = () => setSystem(media.matches ? 'light' : 'dark')
    media.addEventListener?.('change', follow)
    return () => media.removeEventListener?.('change', follow)
  }, [])
  const theme = choice ?? system
  useEffect(() => { applyTheme(theme) }, [theme])
  const toggle = () => { chosen = theme === 'light' ? 'dark' : 'light'; setChoice(chosen) }
  return { theme, toggle }
}

export function resetThemeChoice() { chosen = null }
