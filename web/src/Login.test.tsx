// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { AuthGate, ProfileMenu } from './Login'
import { request } from './api'
import { profileKey } from './profileStorage'

const PASSWORD = crypto.randomUUID()
const WRONG_PASSWORD = `${PASSWORD}-wrong`

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
type Status = { needs_setup: boolean; authenticated: boolean; display_name: string | null }

function server(status: Status) {
  const fetcher = vi.fn(async (url: string) => {
    if (url === '/api/auth/status') return reply(status)
    if (url === '/api/auth/me') return reply({ id: 'p1', display_name: 'Ada', slug: 'ada' })
    if (url === '/api/projects') return reply({ detail: 'Sign in required' }, 401)
    return reply({ detail: 'unexpected' }, 500)
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear() })

describe('AuthGate', () => {
  it('asks for a new account when Europa has none', async () => {
    server({ needs_setup: true, authenticated: false, display_name: null })
    render(<AuthGate><p>workspace</p></AuthGate>)
    expect(await screen.findByRole('heading', { name: 'Create your Europa account' })).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ada' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: PASSWORD } })
    fireEvent.change(screen.getByLabelText('Confirm password'), { target: { value: PASSWORD.slice(0, -1) } })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect((await screen.findByRole('alert')).textContent).toBe('The two passwords do not match.')
    expect(screen.queryByText('workspace')).toBeNull()
  })

  it('asks to sign in when accounts exist and no one is signed in', async () => {
    server({ needs_setup: false, authenticated: false, display_name: null })
    render(<AuthGate><p>workspace</p></AuthGate>)
    expect(await screen.findByRole('heading', { name: 'Sign in to Europa' })).toBeTruthy()
    expect(screen.queryByLabelText('Confirm password')).toBeNull()
    expect(screen.queryByText('Create another account')).toBeNull()
  })

  it('returns to sign-in when a later request finds the session gone', async () => {
    const fetcher = server({ needs_setup: false, authenticated: true, display_name: 'Ada' })
    render(<AuthGate><p>workspace</p><ProfileMenu /></AuthGate>)
    expect(await screen.findByText('workspace')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Account: Ada' })).toBeTruthy()
    expect(profileKey('agent.ask')).toBe('europa.p.p1.agent.ask')
    await expect(request('/projects')).rejects.toMatchObject({ status: 401 })
    expect(await screen.findByRole('heading', { name: 'Sign in to Europa' })).toBeTruthy()
    expect(screen.queryByText('workspace')).toBeNull()
    expect(fetcher.mock.calls.filter(([url]) => url === '/api/auth/status')).toHaveLength(1)
  })

  it('copies shared preferences into a profile once', async () => {
    localStorage.setItem('europa.agent.ask', '0')
    localStorage.setItem('europa.message.draft.nb.c', 'draft')
    server({ needs_setup: false, authenticated: true, display_name: 'Ada' })
    render(<AuthGate><p>workspace</p></AuthGate>)
    await screen.findByText('workspace')
    expect(localStorage.getItem('europa.p.p1.agent.ask')).toBe('0')
    expect(localStorage.getItem('europa.profile.migrated.p1')).toBe('1')
    expect(Object.keys(localStorage).filter(key => key.startsWith('europa.p.p1.')).sort()).toEqual(['europa.p.p1.agent.ask'])
  })
})
