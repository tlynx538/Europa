// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { UserHome } from './UserHome'
import { AuthGate } from './Login'

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close = function () { this.removeAttribute('open') }
})
afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const notebook = (id: string, title: string, opened_at: number, project: string | null, available = true) =>
  ({ id, title, location: available ? 'Files' : 'Unavailable', available, opened_at, project: project ? { id: `p-${project}`, path: project } : null })

type Call = { method: string; url: string; body?: Record<string, unknown> }
function server(items: unknown[], projectStatus = () => 201) {
  const calls: Call[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    calls.push({ method, url, body: init?.body ? JSON.parse(init.body as string) : undefined })
    if (url.startsWith('/api/dashboard/recent')) return new Response(JSON.stringify({ items }))
    if (url === '/api/workspace/projects' && method === 'POST') { const status = projectStatus(); return new Response(JSON.stringify(status === 201 ? { path: 'Ada Work', type: 'project' } : { detail: 'Unavailable' }), { status }) }
    return new Response(JSON.stringify({ detail: 'unexpected' }), { status: 404 })
  }))
  return calls
}

it('lists each recent project once, newest first, before the recent notebooks', async () => {
  server([
    notebook('n1', 'Churn.ipynb', 300, 'Clients/Acme'),
    notebook('n2', 'Scratch.ipynb', 250, null),
    notebook('n3', 'Sales.ipynb', 200, 'Forecast'),
    notebook('n4', 'Older.ipynb', 100, 'Clients/Acme'),
    notebook('n5', 'Gone.ipynb', 50, null, false),
  ])
  const navigate = vi.fn(async () => true)
  render(<UserHome navigate={navigate} />)
  const projects = await screen.findByRole('list', { name: 'Recent projects' })
  expect(within(projects).getAllByRole('button').map(button => button.textContent)).toEqual(['Acme Files / Clients', 'Forecast Files'])
  const notebooks = screen.getByRole('list', { name: 'Recent notebooks' })
  expect(within(notebooks).getAllByRole('button').map(button => button.querySelector('.user-home-title')?.textContent)).toEqual(['Churn.ipynb', 'Scratch.ipynb', 'Sales.ipynb', 'Older.ipynb', 'Gone.ipynb'])
  expect((within(notebooks).getByRole('button', { name: /Gone/ }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.click(within(projects).getByRole('button', { name: /Acme/ }))
  expect(navigate).toHaveBeenLastCalledWith('/browse?path=Clients%2FAcme')
  fireEvent.click(within(notebooks).getByRole('button', { name: /Sales/ }))
  expect(navigate).toHaveBeenLastCalledWith('/notebooks/n3')
})

it('offers New project when there is nothing recent', async () => {
  server([])
  render(<UserHome navigate={async () => true} />)
  expect(await screen.findByText(/Nothing here yet/)).toBeTruthy()
  expect(screen.queryByRole('list', { name: 'Recent notebooks' })).toBeNull()
  expect(screen.getAllByRole('button', { name: 'New project…' })).toHaveLength(2)
})

it('creates a project through the journaled endpoint, then opens it in Files', async () => {
  const calls = server([])
  const navigate = vi.fn(async () => true)
  render(<UserHome navigate={navigate} />)
  await screen.findByText(/Nothing here yet/)
  fireEvent.click(screen.getAllByRole('button', { name: 'New project…' })[0])
  fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Ada Work' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create' }))
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('/browse?path=Ada%20Work'))
  const posts = calls.filter(call => call.method === 'POST')
  expect(posts).toEqual([{ method: 'POST', url: '/api/workspace/projects', body: { path: 'Ada Work', operation_id: expect.any(String) } }])
  expect(localStorage.getItem('europa.dashboard.operation')).toBeNull()
})

it('keeps a failed creation pending and retries it with the same operation_id', async () => {
  let status = 503
  const calls = server([], () => status)
  const navigate = vi.fn(async () => true)
  render(<UserHome navigate={navigate} />)
  await screen.findByText(/Nothing here yet/)
  fireEvent.click(screen.getAllByRole('button', { name: 'New project…' })[0])
  fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'Ada Work' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create' }))
  const retry = await screen.findByRole('button', { name: 'Retry exact operation' })
  expect(navigate).not.toHaveBeenCalled()
  status = 201
  fireEvent.click(retry)
  await waitFor(() => expect(navigate).toHaveBeenCalledWith('/browse?path=Ada%20Work'))
  const [first, second] = calls.filter(call => call.url === '/api/workspace/projects')
  expect(second.body).toEqual(first.body)
})

it('greets by the first part of the username and switches between light and dark', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/auth/status') return new Response(JSON.stringify({ needs_setup: false, authenticated: true, username: 'vinayak-jaiwant-mooliyil', required: true }))
    if (url === '/api/auth/me') return new Response(JSON.stringify({ id: 'p1', username: 'vinayak-jaiwant-mooliyil' }))
    if (url.startsWith('/api/dashboard/recent')) return new Response(JSON.stringify({ items: [] }))
    return new Response(JSON.stringify({ detail: 'unexpected' }), { status: 404 })
  }))
  render(<AuthGate><UserHome navigate={async () => true} /></AuthGate>)
  const heading = await screen.findByRole('heading', { level: 1 })
  expect(heading.textContent).toMatch(/, Vinayak$/)
  fireEvent.click(screen.getByRole('button', { name: 'Switch to dark mode' }))
  expect(document.documentElement.dataset.theme).toBe('dark')
  expect(localStorage.getItem('europa.theme')).toBe('dark')
  fireEvent.click(screen.getByRole('button', { name: 'Switch to light mode' }))
  expect(document.documentElement.dataset.theme).toBe('light')
})

it('offers Set up the Assistant only while it is off, and updates when the settings change', async () => {
  let enabled = false
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.startsWith('/api/dashboard/recent')) return new Response(JSON.stringify({ items: [] }))
    if (url === '/api/agent/status') return new Response(JSON.stringify({ enabled, provider: enabled ? 'demo' : null, model: null, reason: enabled ? null : 'Not set up yet' }))
    if (url === '/api/agent/settings') return new Response(JSON.stringify({ provider: 'off', model: '', base_url: '', has_key: false, locked: [], enabled: false, reason: 'Not set up yet', active: null }))
    return new Response(JSON.stringify({ detail: 'unexpected' }), { status: 404 })
  }))
  render(<UserHome navigate={async () => true} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Set up the Assistant…' }))
  expect(await screen.findByRole('heading', { name: 'Assistant settings' })).toBeTruthy()
  expect(await screen.findByText('Off · Not set up yet')).toBeTruthy()
  enabled = true
  window.dispatchEvent(new Event('europa:assistant-changed'))
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Set up the Assistant…' })).toBeNull())
})
