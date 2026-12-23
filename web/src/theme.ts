import { useSyncExternalStore } from 'react'

/** The color theme, one per browser. `system` follows the OS setting. */
export type Theme = 'system' | 'light' | 'dark'
const KEY = 'europa.theme'
const listeners = new Set<() => void>()

export function currentTheme(): Theme {
  const value = localStorage.getItem(KEY)
  return value === 'dark' || value === 'system' ? value : 'light'
}

export function setTheme(theme: Theme) {
  localStorage.setItem(KEY, theme)
  document.documentElement.dataset.theme = theme
  for (const listener of listeners) listener()
}

/** Whether the page is drawn dark right now, resolving `system` against the OS. */
export const isDark = (theme: Theme) => theme === 'dark' || (theme === 'system' && matchMedia('(prefers-color-scheme: dark)').matches)

export function useTheme() {
  return useSyncExternalStore(listener => { listeners.add(listener); return () => { listeners.delete(listener) } }, currentTheme)
}
