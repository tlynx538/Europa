import { createContext, useCallback, useContext, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { json, request, SIGN_IN_REQUIRED } from './api'
import { ActionItem, ActionMenu, ActionSeparator } from './ActionMenu'
import { AssistantSettingsDialog } from './AssistantSettings'
import { Onboarding } from './Onboarding'
import { selectProfileStorage } from './profileStorage'
import { currentTheme } from './theme'

/** `onboarded: false` until first-run setup is finished or skipped. */
export type Profile = { id: string; username: string; onboarded?: boolean }
type AuthStatus = { needs_setup: boolean; authenticated: boolean; username: string | null; required?: boolean; onboarded?: boolean }
type AuthView =
  | { kind: 'loading' }
  | { kind: 'landing' | 'signin' | 'signup'; needsSetup: boolean }
  | { kind: 'ready'; profile: Profile | null }
  | { kind: 'error'; message: string }
type Controls = { profile: Profile; signOut: () => Promise<void> }

const ProfileContext = createContext<Controls | null>(null)
/** The signed-in profile, or null when the server runs without profiles. */
export const useProfile = () => useContext(ProfileContext)
const message = (error: unknown) => error instanceof Error ? error.message : String(error)

const FEATURES = [
  { title: 'Notebooks with a real kernel', text: 'Write and run Python in Jupyter notebooks, with live output beside your code.', icon: 'M5 3h11l3 3v15H5zM9 9h6M9 13h6M9 17h4' },
  { title: 'An Assistant that asks first', text: 'It proposes a plan, writes the analysis cell by cell, and waits for your approval.', icon: 'M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8zM18 15l.8 2.2L21 18l-2.2.8L18 21l-.8-2.2L15 18l2.2-.8z' },
  { title: 'Your files stay here', text: 'Projects, notebooks and data live in folders on this computer.', icon: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z' },
]

function Landing({ needsSetup, go }: { needsSetup: boolean; go: (kind: 'signin' | 'signup') => void }) {
  const actions = needsSetup ? (['signup', 'signin'] as const) : (['signin', 'signup'] as const)
  return <section className="welcome" aria-labelledby="welcome-title">
    <span className="welcome-mark" aria-hidden="true" />
    <h1 id="welcome-title">Europa</h1>
    <p className="welcome-promise">Explore your data in notebooks you can read, run and trust, with an Assistant that works alongside you.</p>
    <ul className="welcome-features">
      {FEATURES.map(feature => <li key={feature.title}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d={feature.icon} /></svg>
        <h2>{feature.title}</h2>
        <p>{feature.text}</p>
      </li>)}
    </ul>
    <div className="welcome-actions">
      {actions.map((kind, index) => <button key={kind} type="button" className={index === 0 ? 'login-primary' : undefined} onClick={() => go(kind)}>{kind === 'signin' ? 'Sign in' : 'Sign up'}</button>)}
    </div>
    {needsSetup && <p className="welcome-note">No accounts yet. The first one you create opens the projects already in this workspace.</p>}
  </section>
}

function CredentialsForm({ heading, submit, confirm, onSubmit, onBack, children }: {
  heading: string; submit: string; confirm?: boolean; onSubmit: (username: string, password: string) => Promise<void>; onBack?: () => void; children?: ReactNode
}) {
  const [username, setUsername] = useState(''), [password, setPassword] = useState(''), [again, setAgain] = useState('')
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const send = async (event: FormEvent) => {
    event.preventDefault()
    if (confirm && password !== again) { setError('The two passwords do not match.'); return }
    setBusy(true); setError('')
    try { await onSubmit(username, password) } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  return <form className="login-form" onSubmit={event => void send(event)}>
    {onBack && <button type="button" className="login-back" onClick={onBack}>← Back</button>}
    <h1>{heading}</h1>
    <label>Username<input autoFocus required autoComplete="username" autoCapitalize="none" spellCheck={false} maxLength={confirm ? 32 : 200} aria-describedby={confirm ? 'username-hint' : undefined} value={username} onChange={event => setUsername(event.target.value)} /></label>
    {confirm && <small id="username-hint" className="login-hint">3 to 32 characters: letters, digits, dot, dash or underscore.</small>}
    <label>Password<input required type="password" autoComplete={confirm ? 'new-password' : 'current-password'} minLength={confirm ? 8 : undefined} maxLength={200} aria-describedby={confirm ? 'password-hint' : undefined} value={password} onChange={event => setPassword(event.target.value)} /></label>
    {confirm && <small id="password-hint" className="login-hint">At least 8 characters.</small>}
    {confirm && <label>Confirm password<input required type="password" autoComplete="new-password" maxLength={200} value={again} onChange={event => setAgain(event.target.value)} /></label>}
    {error && <p role="alert">{error}</p>}
    <button type="submit" className="login-primary" disabled={busy}>{submit}</button>
    {children && <p className="login-switch">{children}</p>}
  </form>
}

export function AuthGate({ children }: { children: ReactNode }) {
  const [view, setView] = useState<AuthView>({ kind: 'loading' })
  const load = useCallback(async () => {
    try {
      const status = await request<AuthStatus>('/auth/status')
      if (!status.authenticated) { setView({ kind: 'landing', needsSetup: status.needs_setup }); return }
      const profile = status.required === false ? null : await request<Profile>('/auth/me')
      selectProfileStorage(profile?.id ?? '')
      setView({ kind: 'ready', profile })
    } catch (e) { setView({ kind: 'error', message: message(e) }) }
  }, [])
  useEffect(() => {
    document.documentElement.dataset.theme = currentTheme()
    void load()
  }, [load])
  useEffect(() => {
    const signIn = () => { selectProfileStorage(''); setView({ kind: 'signin', needsSetup: false }) }
    window.addEventListener(SIGN_IN_REQUIRED, signIn)
    return () => window.removeEventListener(SIGN_IN_REQUIRED, signIn)
  }, [])
  const signOut = useCallback(async () => {
    await request('/auth/logout', json('POST', { operation_id: crypto.randomUUID() }))
    selectProfileStorage(''); setView({ kind: 'landing', needsSetup: false })
  }, [])
  switch (view.kind) {
    case 'loading': return <main className="login-page"><p role="status" className="login-status">Loading Europa…</p></main>
    case 'error': return <main className="login-page"><div className="login-status"><p role="alert">Europa is unavailable: {view.message}</p><button onClick={() => { setView({ kind: 'loading' }); void load() }}>Try again</button></div></main>
    case 'landing': return <main className="login-page"><Landing needsSetup={view.needsSetup} go={kind => setView({ kind, needsSetup: view.needsSetup })} /></main>
    case 'signin': return <main className="login-page"><CredentialsForm key="signin" heading="Sign in to Europa" submit="Sign in"
      onBack={() => setView({ kind: 'landing', needsSetup: view.needsSetup })}
      onSubmit={async (username, password) => { await request('/auth/login', json('POST', { username, password })); await load() }}>
      New here? <button type="button" className="login-link" onClick={() => setView({ kind: 'signup', needsSetup: view.needsSetup })}>Sign up</button>
    </CredentialsForm></main>
    case 'signup': return <main className="login-page"><CredentialsForm key="signup" heading="Create your Europa account" submit="Create account" confirm
      onBack={() => setView({ kind: 'landing', needsSetup: view.needsSetup })}
      onSubmit={async (username, password) => { await request('/auth/signup', json('POST', { username, password })); await load() }}>
      Already have an account? <button type="button" className="login-link" onClick={() => setView({ kind: 'signin', needsSetup: view.needsSetup })}>Sign in</button>
    </CredentialsForm></main>
    case 'ready': {
      const { profile } = view
      if (!profile) return <>{children}</>
      if (profile.onboarded === false) return <main className="login-page">
        <Onboarding onDone={() => setView({ kind: 'ready', profile: { ...profile, onboarded: true } })} />
      </main>
      return <ProfileContext.Provider value={{ profile, signOut }}><div key={profile.id} style={{ display: 'contents' }}>{children}</div></ProfileContext.Provider>
    }
  }
}

export function ProfileMenu() {
  const controls = useProfile()
  const [switching, setSwitching] = useState(false), [notice, setNotice] = useState(''), [assistant, setAssistant] = useState(false)
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => { if (switching) ref.current?.showModal(); else if (ref.current?.open) ref.current.close() }, [switching])
  if (!controls) return null
  const close = () => setSwitching(false)
  return <>
    <ActionMenu label={`Account: ${controls.profile.username}`} trigger={controls.profile.username} triggerClassName="profile-menu">
      <ActionItem className="menu-row" onSelect={() => setAssistant(true)}>Assistant settings…</ActionItem>
      <ActionItem className="menu-row" onSelect={() => { setNotice(''); setSwitching(true) }}>Switch account…</ActionItem>
      <ActionSeparator className="menu-separator" />
      <ActionItem className="menu-row" onSelect={() => void controls.signOut().catch(e => setNotice(message(e)))}>Sign out</ActionItem>
    </ActionMenu>
    {notice && !switching && <span role="alert">{notice}</span>}
    <dialog ref={ref} className="dashboard-dialog login-dialog" aria-label="Switch account" onClose={close}>
      {switching && <CredentialsForm heading="Switch account" submit="Switch" onSubmit={async (username, password) => {
        await request('/auth/switch', json('POST', { username, password, operation_id: crypto.randomUUID() }))
        location.assign('/') // A new profile has its own files, drafts and preferences: start clean.
      }} />}
      <button type="button" onClick={close}>Cancel</button>
    </dialog>
    <AssistantSettingsDialog open={assistant} onClose={() => setAssistant(false)} />
  </>
}
