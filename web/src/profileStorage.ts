/** Browser preferences per signed-in profile: `europa.p.{profileId}.{name}`. Without a profile (profiles off) the old `europa.{name}` keys stay in use. */
let current = ''
const migrated = ['panel.left', 'width.left', 'agent.ask', 'agent.home.open']

export function profileKey(name: string) {
  return current ? `europa.p.${current}.${name}` : `europa.${name}`
}

/** Select the profile whose keys are read and written. The first time a profile signs in on this browser, copy the shared preferences (never drafts or pending operations). */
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
