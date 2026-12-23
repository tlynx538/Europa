// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AssistantSettingsDialog } from './AssistantSettings'
import { ASSISTANT_CHANGED, type AssistantSettings } from './agentApi'

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const OFF: AssistantSettings = { provider: 'off', model: '', base_url: '', has_key: false, locked: [], enabled: false, reason: 'Not set up yet', active: null }
const KEYED: AssistantSettings = { provider: 'openrouter', model: 'some/model', base_url: '', has_key: true, locked: [], enabled: true, reason: null, active: { provider: 'openrouter', model: 'some/model' } }

type Call = { method: string; url: string; body?: Record<string, unknown> }
function server(settings: AssistantSettings, save: (body: Record<string, unknown>) => Response = body => reply({ ...settings, ...body, has_key: settings.has_key })) {
  const calls: Call[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    const body = init?.body ? JSON.parse(init.body as string) : undefined
    calls.push({ method, url, body })
    if (url === '/api/agent/settings' && method === 'GET') return reply(settings)
    if (url === '/api/agent/settings' && method === 'PUT') return save(body)
    return reply({ detail: 'unexpected' }, 404)
  }))
  return calls
}
const puts = (calls: Call[]) => calls.filter(call => call.method === 'PUT').map(call => call.body)

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open') }
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

describe('AssistantSettingsDialog', () => {
  it('loads the saved choice and shows what is running', async () => {
    server(OFF)
    render(<AssistantSettingsDialog open onClose={() => {}} />)
    expect(await screen.findByText('Off · Not set up yet')).toBeTruthy()
    expect((screen.getByRole('radio', { name: /^Off/ }) as HTMLInputElement).checked).toBe(true)
    expect(screen.queryByLabelText('API key')).toBeNull()  // Model fields appear only for a hosted provider.
    expect(screen.getByText('Saving restarts the Assistant. Work in progress stops.')).toBeTruthy()
  })

  it('never prefills a saved key and sends null for a blank one', async () => {
    const calls = server(KEYED)
    const onClose = vi.fn()
    const changed = vi.fn()
    window.addEventListener(ASSISTANT_CHANGED, changed)
    render(<AssistantSettingsDialog open onClose={onClose} />)
    expect(await screen.findByText('On · some/model')).toBeTruthy()
    const key = screen.getByLabelText('API key') as HTMLInputElement
    expect(key.value).toBe('')
    expect(key.type).toBe('password')
    expect(key.autocomplete).toBe('off')
    expect(key.placeholder).toBe('Saved. Leave blank to keep it')
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: ' other/model ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onClose).toHaveBeenCalled())
    expect(puts(calls)).toEqual([{ provider: 'openrouter', model: 'other/model', base_url: '', api_key: null }])
    expect(changed).toHaveBeenCalledTimes(1)
    window.removeEventListener(ASSISTANT_CHANGED, changed)
  })

  it('removes the saved key with an empty string', async () => {
    const calls = server(KEYED)
    render(<AssistantSettingsDialog open onClose={() => {}} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Remove saved key' }))
    expect(screen.getByText(/will be removed when you save/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(puts(calls)).toHaveLength(1))
    expect(puts(calls)[0]).toMatchObject({ api_key: '' })
  })

  it('sends a typed key and picks a provider', async () => {
    const calls = server(OFF)
    const key = crypto.randomUUID()
    render(<AssistantSettingsDialog open onClose={() => {}} />)
    fireEvent.click(await screen.findByRole('radio', { name: /OpenAI or compatible/ }))
    expect((screen.getByLabelText(/Base URL/) as HTMLInputElement).placeholder).toBe('https://api.openai.com/v1')
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'local' } })
    fireEvent.change(screen.getByLabelText(/Base URL/), { target: { value: 'http://127.0.0.1:11434/v1' } })
    fireEvent.change(screen.getByLabelText('API key'), { target: { value: key } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(puts(calls)).toHaveLength(1))
    expect(puts(calls)[0]).toEqual({ provider: 'openai', model: 'local', base_url: 'http://127.0.0.1:11434/v1', api_key: key })
  })

  it('disables fields the environment sets', async () => {
    server({ ...KEYED, locked: ['provider', 'api_key'] })
    render(<AssistantSettingsDialog open onClose={() => {}} />)
    const radio = await screen.findByRole('radio', { name: /OpenRouter/ }) as HTMLInputElement
    expect(radio.disabled).toBe(true)
    expect((screen.getByLabelText('API key') as HTMLInputElement).disabled).toBe(true)
    expect((screen.getByLabelText('Model') as HTMLInputElement).disabled).toBe(false)
    expect(screen.getAllByText('Set on this computer by an environment variable')).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'Remove saved key' })).toBeNull()
  })

  it('shows a rejected setting inline and stays open', async () => {
    server(OFF, () => reply({ detail: 'Provider base URL must use HTTPS (plain HTTP is allowed only on loopback)' }, 422))
    const onClose = vi.fn(), changed = vi.fn()
    window.addEventListener(ASSISTANT_CHANGED, changed)
    render(<AssistantSettingsDialog open onClose={onClose} />)
    fireEvent.click(await screen.findByRole('radio', { name: /OpenAI or compatible/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect((await screen.findByRole('alert')).textContent).toBe('Provider base URL must use HTTPS (plain HTTP is allowed only on loopback)')
    expect(onClose).not.toHaveBeenCalled()
    expect(changed).not.toHaveBeenCalled()
    window.removeEventListener(ASSISTANT_CHANGED, changed)
  })
})
