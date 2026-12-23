import { createContext, useCallback, useContext, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { json, request, SIGN_IN_REQUIRED } from './api'
import { ActionItem, ActionMenu, ActionSeparator } from './ActionMenu'
import { selectProfileStorage } from './profileStorage'

export type Profile = { id: string; display_name: string; slug: string }
type Status = { needs_setup: boolean; authenticated: boolean; display_name: string | null; required?: boolean }
type Controls = { profile: Profile; signOut: () => Promise<void> }

const ProfileContext = createContext<Controls | null>(null)
/** The signed-in profile, or null when the server runs without profiles. */
export const useProfile = () => useContext(ProfileContext)
const message = (error: unknown) => error instanceof Error ? error.message : String(error)

function CredentialsForm({ heading, submit, confirm, onSubmit }: { heading: string; submit: string; confirm?: boolean; onSubmit: (name: string, password: string) => Promise<void> }) {
  const [name, setName] = useState(''), [password, setPassword] = useState(''), [again, setAgain] = useState('')
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const send = async (event: FormEvent) => {
    event.preventDefault()
    if (confirm && password !== again) { setError('The two passwords do not match.'); return }
    setBusy(true); setError('')
    try { await onSubmit(name, password) } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  return <form className="login-form" onSubmit={event => void send(event)}>
    <h1>{heading}</h1>
    <label>Name<input autoFocus required autoComplete="username" maxLength={40} value={name} onChange={event => setName(event.target.value)} /></label>
    <label>Password<input required type="password" autoComplete={confirm ? 'new-password' : 'current-password'} minLength={confirm ? 8 : undefined} maxLength={200} value={password} onChange={event => setPassword(event.target.value)} /></label>
    {confirm && <label>Confirm password<input required type="password" autoComplete="new-password" maxLength={200} value={again} onChange={event => setAgain(event.target.value)} /></label>}
    {error && <p role="alert">{error}</p>}
    <button type="submit" disabled={busy}>{submit}</button>
  </form>
}

/** Boots on GET /api/auth/status: Create account, Sign in, or the app for the signed-in profile. */
export function AuthGate({ children }: { children: ReactNode }) {
  const [view, setView] = useState<'loading' | 'setup' | 'signin' | 'ready' | 'error'>('loading')
  const [profile, setProfile] = useState<Profile | null>(null), [error, setError] = useState('')
  const load = useCallback(async () => {
    try {
      const status = await request<Status>('/auth/status')
      if (status.needs_setup) { setView('setup'); return }
      if (!status.authenticated) { setView('signin'); return }
      const me = status.required === false ? null : await request<Profile>('/auth/me')
      selectProfileStorage(me?.id ?? '')
      setProfile(me); setView('ready')
    } catch (e) { setError(message(e)); setView('error') }
  }, [])
  useEffect(() => { void load() }, [load])
  useEffect(() => {
    const signIn = () => { selectProfileStorage(''); setProfile(null); setView('signin') }
    window.addEventListener(SIGN_IN_REQUIRED, signIn)
    return () => window.removeEventListener(SIGN_IN_REQUIRED, signIn)
  }, [])
  const signOut = useCallback(async () => {
    await request('/auth/logout', json('POST', { operation_id: crypto.randomUUID() }))
    selectProfileStorage(''); setProfile(null); setView('signin')
  }, [])
  if (view === 'loading') return <main className="login-page"><p role="status">Loading Europa…</p></main>
  if (view === 'error') return <main className="login-page"><p role="alert">Europa is unavailable: {error}</p><button onClick={() => { setView('loading'); void load() }}>Try again</button></main>
  if (view === 'setup') return <main className="login-page"><CredentialsForm heading="Create your Europa account" submit="Create account" confirm onSubmit={async (name, password) => { await request('/auth/setup', json('POST', { display_name: name, password })); await load() }} /></main>
  if (view === 'signin') return <main className="login-page"><CredentialsForm heading="Sign in to Europa" submit="Sign in" onSubmit={async (name, password) => { await request('/auth/login', json('POST', { display_name: name, password })); await load() }} /></main>
  if (!profile) return <>{children}</>
  return <ProfileContext.Provider value={{ profile, signOut }}><div key={profile.id} style={{ display: 'contents' }}>{children}</div></ProfileContext.Provider>
}

/** Current profile with Switch account…, New account… and Sign out. Renders nothing without profiles. */
export function ProfileMenu() {
  const controls = useProfile()
  const [dialog, setDialog] = useState<'switch' | 'new' | null>(null), [notice, setNotice] = useState('')
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => { if (dialog) ref.current?.showModal(); else if (ref.current?.open) ref.current.close() }, [dialog])
  if (!controls) return null
  const close = () => setDialog(null)
  return <>
    <ActionMenu label={`Account: ${controls.profile.display_name}`} trigger={controls.profile.display_name} triggerClassName="profile-menu">
      <ActionItem className="menu-row" onSelect={() => { setNotice(''); setDialog('switch') }}>Switch account…</ActionItem>
      <ActionItem className="menu-row" onSelect={() => { setNotice(''); setDialog('new') }}>New account…</ActionItem>
      <ActionSeparator className="menu-separator" />
      <ActionItem className="menu-row" onSelect={() => void controls.signOut().catch(e => setNotice(message(e)))}>Sign out</ActionItem>
    </ActionMenu>
    {notice && !dialog && <span role="alert">{notice}</span>}
    <dialog ref={ref} className="dashboard-dialog login-dialog" aria-label={dialog === 'new' ? 'New account' : 'Switch account'} onClose={close}>
      {dialog === 'switch' && <CredentialsForm heading="Switch account" submit="Switch" onSubmit={async (name, password) => {
        await request('/auth/switch', json('POST', { display_name: name, password, operation_id: crypto.randomUUID() }))
        location.assign('/') // A new profile has its own files, drafts and preferences: start clean.
      }} />}
      {dialog === 'new' && <CredentialsForm heading="New account" submit="Create account" confirm onSubmit={async (name, password) => {
        const created = await request<Profile>('/auth/profiles', json('POST', { display_name: name, password, operation_id: crypto.randomUUID() }))
        close(); setNotice(`Created ${created.display_name}. You are still signed in as ${controls.profile.display_name}.`)
      }} />}
      <button type="button" onClick={close}>Cancel</button>
    </dialog>
  </>
}
