let current = ''
const migrated = ['panel.left', 'width.left', 'agent.ask', 'agent.home.open']

export function profileKey(name: string) {
  return current ? `europa.p.${current}.${name}` : `europa.${name}`
}

export function selectProfileStorage(id: string) {
  current = id
  if (!id) return
  const flag = `europa.profile.migrated.${id}`
  try {
    if (localStorage.getItem(flag)) return
    for (const name of migrated) {
      const value = localStorage.getItem(`europa.${name}`)
      if (value !== null && localStorage.getItem(`europa.p.${id}.${name}`) === null) localStorage.setItem(`europa.p.${id}.${name}`, value)
    }
    localStorage.setItem(flag, '1')
  } catch { /* Storage unavailable: preferences fall back to defaults. */ }
}
