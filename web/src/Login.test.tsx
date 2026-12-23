// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { AuthGate, ProfileMenu } from './Login'
import { request } from './api'
import { profileKey } from './profileStorage'

const PASSWORD = crypto.randomUUID()
const WRONG_PASSWORD = `${PASSWORD}-wrong`

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
type Status = { needs_setup: boolean; authenticated: boolean; username: string | null }

function server(status: Status) {
  const fetcher = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url === '/api/auth/status') return reply(status)
    if (url === '/api/auth/me') return reply({ id: 'p1', username: 'ada' })
    if (url === '/api/auth/login') return reply({ detail: 'That username or password is wrong' }, 401)
    if (url === '/api/projects') return reply({ detail: 'Sign in required' }, 401)
    return reply({ detail: 'unexpected' }, 500)
  })
  vi.stubGlobal('fetch', fetcher)
  return fetcher
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear() })

describe('AuthGate', () => {
  it('welcomes a signed-out visitor with Sign in and Sign up', async () => {
    server({ needs_setup: false, authenticated: false, username: null })
    render(<AuthGate><p>workspace</p></AuthGate>)
    expect(await screen.findByRole('heading', { name: 'Europa', level: 1 })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Sign up' })).toBeTruthy()
    expect(screen.queryByText('workspace')).toBeNull()
  })

  it('checks that the two passwords match before signing up', async () => {
    const fetcher = server({ needs_setup: true, authenticated: false, username: null })
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Sign up' }))
    expect(screen.getByRole('heading', { name: 'Create your Europa account' })).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'ada' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: PASSWORD } })
    fireEvent.change(screen.getByLabelText('Confirm password'), { target: { value: PASSWORD.slice(0, -1) } })
    fireEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect((await screen.findByRole('alert')).textContent).toBe('The two passwords do not match.')
    expect(fetcher.mock.calls.map(([url]) => url)).toEqual(['/api/auth/status'])
  })

  it('signs in with a username and password', async () => {
    const fetcher = server({ needs_setup: false, authenticated: false, username: null })
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }))
    expect(screen.queryByLabelText('Confirm password')).toBeNull()
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'ada' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: WRONG_PASSWORD } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
    expect((await screen.findByRole('alert')).textContent).toBe('That username or password is wrong')
    const login = fetcher.mock.calls.find(([url]) => url === '/api/auth/login')
    expect(JSON.parse(String(login?.[1]?.body))).toEqual({ username: 'ada', password: WRONG_PASSWORD })
  })

  it('returns to sign-in when a later request finds the session gone', async () => {
    const fetcher = server({ needs_setup: false, authenticated: true, username: 'ada' })
    render(<AuthGate><p>workspace</p><ProfileMenu /></AuthGate>)
    expect(await screen.findByText('workspace')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Account: ada' })).toBeTruthy()
    expect(profileKey('agent.ask')).toBe('europa.p.p1.agent.ask')
    await expect(request('/projects')).rejects.toMatchObject({ status: 401 })
    expect(await screen.findByRole('heading', { name: 'Sign in to Europa' })).toBeTruthy()
    expect(screen.queryByText('workspace')).toBeNull()
    expect(fetcher.mock.calls.filter(([url]) => url === '/api/auth/status')).toHaveLength(1)
  })

  it('copies shared preferences into a profile once', async () => {
    localStorage.setItem('europa.agent.ask', '0')
    localStorage.setItem('europa.message.draft.nb.c', 'draft')
    server({ needs_setup: false, authenticated: true, username: 'ada' })
    render(<AuthGate><p>workspace</p></AuthGate>)
    await screen.findByText('workspace')
    expect(localStorage.getItem('europa.p.p1.agent.ask')).toBe('0')
    expect(localStorage.getItem('europa.profile.migrated.p1')).toBe('1')
    expect(Object.keys(localStorage).filter(key => key.startsWith('europa.p.p1.')).sort()).toEqual(['europa.p.p1.agent.ask'])
  })
})
