// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AuthGate } from './Login'
import { ASSISTANT_CHANGED, type AssistantSettings } from './agentApi'

const reply = (body: unknown, status = 200) => new Response(body === null ? null : JSON.stringify(body), { status })
const OFF: AssistantSettings = { provider: 'off', model: '', base_url: '', has_key: false, locked: [], enabled: false, reason: 'Not set up yet', active: null }
const PRACTICE: AssistantSettings = { ...OFF, provider: 'demo', enabled: true, reason: null, active: { provider: 'demo', model: 'deterministic-demo' } }

type Call = { method: string; url: string; body?: Record<string, unknown> }
function server({ onboarded = false, save = (body: Record<string, unknown>) => reply(body.provider === 'demo' ? PRACTICE : { ...OFF, ...body, enabled: true, active: { provider: 'openai-compatible', model: body.model } }) } = {}) {
  const calls: Call[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    const body = init?.body ? JSON.parse(init.body as string) : undefined
    calls.push({ method, url, body })
    if (url === '/api/auth/status') return reply({ needs_setup: false, authenticated: true, username: 'ada', required: true, onboarded })
    if (url === '/api/auth/me') return reply({ id: 'p1', username: 'ada', onboarded })
    if (url === '/api/auth/onboarded' && method === 'POST') return reply(null, 204)
    if (url === '/api/agent/settings' && method === 'GET') return reply(OFF)
    if (url === '/api/agent/settings' && method === 'PUT') return save(body)
    return reply({ detail: 'unexpected' }, 404)
  }))
  return calls
}
const sent = (calls: Call[], method: string, url: string) => calls.filter(call => call.method === method && call.url === url)

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); history.replaceState(null, '', '/') })

describe('first-run setup', () => {
  it('is shown to an account that has not finished it, and not to one that has', async () => {
    server()
    const { unmount } = render(<AuthGate><p>workspace</p></AuthGate>)
    expect(await screen.findByRole('heading', { name: 'Welcome to Europa' })).toBeTruthy()
    expect(screen.getByText('Step 1 of 3')).toBeTruthy()
    expect(screen.queryByText('workspace')).toBeNull()
    await waitFor(() => expect(document.activeElement?.textContent).toBe('Welcome to Europa'))
    unmount()
    server({ onboarded: true })  // After finishing, a reload goes straight to the app.
    render(<AuthGate><p>workspace</p></AuthGate>)
    expect(await screen.findByText('workspace')).toBeTruthy()
    expect(screen.queryByRole('heading', { name: 'Welcome to Europa' })).toBeNull()
  })

  it('Skip setup marks it done without touching the Assistant and lands on Home', async () => {
    history.replaceState(null, '', '/browse')
    const calls = server()
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Skip setup' }))
    expect(await screen.findByText('workspace')).toBeTruthy()
    expect(sent(calls, 'POST', '/api/auth/onboarded')).toHaveLength(1)
    expect(calls.filter(call => call.url === '/api/agent/settings')).toEqual([])
    expect(location.pathname).toBe('/')
  })

  it('Use practice mode saves the practice Assistant, then Finish marks it done and announces the change', async () => {
    const calls = server()
    const changed = vi.fn()
    window.addEventListener(ASSISTANT_CHANGED, changed)
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    expect(await screen.findByRole('heading', { name: 'Set up the Assistant' })).toBeTruthy()
    expect(screen.getByText('Step 2 of 3')).toBeTruthy()
    fireEvent.click(await screen.findByRole('button', { name: 'Use practice mode' }))
    expect(await screen.findByText('Practice mode is on.')).toBeTruthy()
    expect(sent(calls, 'PUT', '/api/agent/settings').map(call => call.body)).toEqual([{ provider: 'demo', model: '', base_url: '', api_key: null }])
    expect(sent(calls, 'POST', '/api/auth/onboarded')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Go to Home' }))
    expect(await screen.findByText('workspace')).toBeTruthy()
    expect(sent(calls, 'POST', '/api/auth/onboarded')).toHaveLength(1)
    expect(changed).toHaveBeenCalledTimes(1)
    window.removeEventListener(ASSISTANT_CHANGED, changed)
  })

  it('Save and continue sends the form, with a blank key as null', async () => {
    const calls = server()
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    fireEvent.click(await screen.findByRole('radio', { name: /OpenAI or compatible/ }))
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'local-model' } })
    fireEvent.change(screen.getByLabelText(/Base URL/), { target: { value: 'http://127.0.0.1:11434/v1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save and continue' }))
    expect(await screen.findByText('The Assistant is on with local-model.')).toBeTruthy()
    expect(sent(calls, 'PUT', '/api/agent/settings').map(call => call.body)).toEqual([
      { provider: 'openai', model: 'local-model', base_url: 'http://127.0.0.1:11434/v1', api_key: null }])
  })

  it('keeps the Assistant step with the message when a setting is rejected', async () => {
    server({ save: () => reply({ detail: 'A model name is required' }, 422) })
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    fireEvent.click(await screen.findByRole('radio', { name: /OpenAI or compatible/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save and continue' }))
    expect((await screen.findByRole('alert')).textContent).toBe('A model name is required')
    expect(screen.getByRole('heading', { name: 'Set up the Assistant' })).toBeTruthy()
  })

  it('Skip for now leaves the Assistant off and says how to turn it on later', async () => {
    const calls = server()
    render(<AuthGate><p>workspace</p></AuthGate>)
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Skip for now' }))
    expect(await screen.findByText(/The Assistant is off\. Turn it on anytime from your account menu/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '← Back' }))
    expect(await screen.findByRole('heading', { name: 'Set up the Assistant' })).toBeTruthy()
    expect(sent(calls, 'PUT', '/api/agent/settings')).toHaveLength(0)
  })
})
