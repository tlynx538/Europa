// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackagesDialog, parseSpecs } from './PackagesDialog'

afterEach(() => { cleanup(); sessionStorage.clear(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

const view = {
  env_id: 'abc', scope: 'project', warning: 'Packages are downloaded from PyPI and run with your local permissions.',
  installed: [{ name: 'europa-test-pkg', version: '1.0', source: 'environment' }, { name: 'ipykernel', version: '6.30.1', source: 'base' }],
  running: [], history: [],
}

it('parses plain requirements and rejects empty input', () => {
  expect(parseSpecs(' pandas>=2,<3  numpy ')).toEqual(['pandas>=2,<3', 'numpy'])
  expect(parseSpecs('   ')).toEqual([])
})

it('lists installed packages and posts one operation id, then shows the settled install', async () => {
  const sent: { url: string; body?: Record<string, unknown> }[] = []
  let polls = 0
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    sent.push({ url, body: init?.body ? JSON.parse(init.body as string) : undefined })
    if (url.endsWith('/packages') && init?.method === 'POST') {
      return new Response(JSON.stringify({ id: 'i1', env_id: 'abc', operation_id: 'op', specs: ['pandas>=2,<3'], state: 'running', exit_code: null, output_tail: '', error: null, requested_by: 'user' }))
    }
    if (url.endsWith('/package-installs/i1')) {
      polls += 1
      const state = polls > 0 ? 'succeeded' : 'running'
      return new Response(JSON.stringify({ id: 'i1', env_id: 'abc', operation_id: 'op', specs: ['pandas>=2,<3'], state, exit_code: state === 'succeeded' ? 0 : null, output_tail: state === 'succeeded' ? 'Successfully installed pandas' : '', error: null, requested_by: 'user' }))
    }
    return new Response(JSON.stringify(view))
  }))
  render(<PackagesDialog notebookId="n1" onClose={() => {}} />)
  expect(await screen.findByText('europa-test-pkg')).toBeTruthy()
  expect(screen.getByText('base')).toBeTruthy()
  expect(screen.getByText(/downloaded from PyPI/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('Requirements'), { target: { value: 'pandas>=2,<3' } })
  fireEvent.click(screen.getByRole('button', { name: 'Install' }))
  expect(await screen.findByText(/Successfully installed pandas/)).toBeTruthy()
  const post = sent.find(item => item.url.endsWith('/packages') && item.body)
  expect(post?.body).toMatchObject({ specs: ['pandas>=2,<3'], operation_id: expect.any(String) })
  expect(sessionStorage.getItem('europa.packages.pending.n1')).toBeNull()
})

it('keeps the same operation id when the first install request fails in transit', async () => {
  let fail = true
  const bodies: Record<string, unknown>[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/packages') && init?.method === 'POST') {
      const body = JSON.parse(init.body as string)
      bodies.push(body)
      if (fail) return new Response('nope', { status: 503 })
      return new Response(JSON.stringify({ id: 'i1', env_id: 'abc', operation_id: body.operation_id, specs: body.specs, state: 'succeeded', exit_code: 0, output_tail: '', error: null, requested_by: 'user' }))
    }
    return new Response(JSON.stringify(view))
  }))
  render(<PackagesDialog notebookId="n1" onClose={() => {}} />)
  await screen.findByText('europa-test-pkg')
  fireEvent.change(screen.getByLabelText('Requirements'), { target: { value: 'numpy' } })
  fireEvent.click(screen.getByRole('button', { name: 'Install' }))
  expect(await screen.findByRole('alert')).toBeTruthy()
  expect(sessionStorage.getItem('europa.packages.pending.n1')).toBe(bodies[0].operation_id)
  fail = false
  fireEvent.click(screen.getByRole('button', { name: 'Install' }))
  await waitFor(() => expect(bodies).toHaveLength(2))
  expect(bodies[1].operation_id).toBe(bodies[0].operation_id)
})

it('shows notebooks from a reset conflict and hides install controls when the provider returns 501', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Package installs require Europa\'s local runtime provider' }), { status: 501 })))
  const unsupported = render(<PackagesDialog notebookId="n1" onClose={() => {}} />)
  expect(await screen.findByText(/local runtime provider/)).toBeTruthy()
  expect(screen.queryByRole('button', { name: 'Install' })).toBeNull()
  unsupported.unmount()

  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (url.endsWith('/environment/reset')) return new Response(JSON.stringify({ detail: { message: 'Kernel environment is in use', notebooks: ['nb-live'], installs: [{ id: 'i9' }] } }), { status: 409 })
    return new Response(JSON.stringify(view))
  }))
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  render(<PackagesDialog notebookId="n1" onClose={() => {}} />)
  await screen.findByText('europa-test-pkg')
  fireEvent.click(screen.getByRole('button', { name: 'Reset project environment' }))
  expect((await screen.findByRole('alert')).textContent).toMatch(/nb-live/)
  expect(screen.getByRole('alert').textContent).toMatch(/still running/)
})
