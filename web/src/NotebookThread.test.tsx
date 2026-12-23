// @vitest-environment jsdom
import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { NotebookThread, NotebookViewport, RunWorkLog, ThreadMessageBody, WorkingLine, type ThreadItem } from './NotebookThread'
import type { RunView } from './agentApi'

const items: ThreadItem[] = [
  { id: 'm1', author: 'user', content: 'Load **boston.txt**', createdAt: 1 },
  { id: 'm2', author: 'coordinator', content: 'Which file is **the dataset**?', createdAt: 2 },
]
const run = (state: RunView['state'], calls: { id: string; name: string; summary?: string }[] = []): RunView => ({
  id: 'r1', role: 'coding_agent', state, conversation_id: 'c1', trigger_message_id: 'm1', notebook_id: 'n1', project_id: 'p1', provider: 'demo', model: 'demo',
  error: null, result: null, created_at: 3, updated_at: 3, finished_at: null, approvals: [],
  tool_calls: calls.map(call => ({ ...call, state: 'succeeded' })) as unknown as RunView['tool_calls'],
})
afterEach(cleanup)
const label = (tool: string) => ({ insert_code_cell: 'Insert code cell', execute_cell: 'Run cell' } as Record<string, string>)[tool] ?? tool

it('renders each message body through the thread, Markdown for agents and plain text for the owner', () => {
  const view = render(<NotebookThread items={items} runs={[]} activity={null} onCancel={() => {}}>
    <NotebookViewport aria-label="Notebook"><ThreadMessageBody id="m1" author="user" /><ThreadMessageBody id="m2" author="coordinator" /></NotebookViewport>
  </NotebookThread>)
  expect(screen.getByText('Load **boston.txt**').tagName).toBe('P')
  expect(screen.getByText('the dataset').tagName).toBe('STRONG')
  expect(view.container.querySelectorAll('.thread-message-body')).toHaveLength(2)
  expect(screen.queryByRole('status')).toBeNull()
})

it('renders a Coding Agent report as Markdown, a status line, and the observed output in a closed preformatted disclosure', () => {
  const table = '   Customer  **Spend**\n0     12346    77183.60\n1     12347     4310.00'
  const report = `- Most revenue comes from **a few** customers.\n\nExecution record: receipt ${'a'.repeat(32)} applied, status ok.\nObserved output:\n${table}`
  const nothing = '- Could not load the file.\n\nExecution record: nothing ran (the run was denied).'
  const view = render(<NotebookThread items={[{ id: 'r', author: 'coding_agent', content: report, createdAt: 1 }, { id: 'n', author: 'coding_agent', content: nothing, createdAt: 2 }]} runs={[]} activity={null} onCancel={() => {}}>
    <div id="ran"><ThreadMessageBody id="r" author="coding_agent" /></div><div id="none"><ThreadMessageBody id="n" author="coding_agent" /></div>
  </NotebookThread>)
  const ran = view.container.querySelector('#ran')!
  expect(screen.getByText('a few').tagName).toBe('STRONG')
  expect(ran.querySelector('.agent-record-status')?.textContent).toBe('Ran · ok')
  const output = ran.querySelector('details.agent-record-output') as HTMLDetailsElement
  expect(output.open).toBe(false)
  expect(output.querySelector('pre')?.textContent).toBe(table)
  expect(output.querySelector('strong')).toBeNull()
  expect(ran.textContent).not.toContain('Execution record')
  expect(ran.textContent).not.toContain('a'.repeat(32))
  const none = view.container.querySelector('#none')!
  expect(none.querySelector('.agent-record-status')?.textContent).toBe('Nothing ran · the run was denied')
  expect(none.querySelector('details')).toBeNull()
})

it('shows the working line as the running message and the run work log closed', () => {
  const view = render(<NotebookThread items={items} runs={[run('running', [{ id: 't1', name: 'insert_code_cell', summary: 'Inserted the loader' }, { id: 't2', name: 'execute_cell' }])]} activity="Running a cell" onCancel={() => {}}>
    <RunWorkLog runId="r1" label={label} /><WorkingLine />
  </NotebookThread>)
  expect(screen.getByRole('status').textContent).toBe('Running a cell')
  const log = view.container.querySelector('details.agent-worked') as HTMLDetailsElement
  expect(log.open).toBe(false)
  expect(log.querySelector('summary')?.textContent).toBe('Worked on · 2 steps')
  expect(Array.from(log.querySelectorAll('li > span')).map(item => item.textContent)).toEqual(['Insert code cell', 'Run cell'])
  expect(log.textContent).toContain('Inserted the loader')
})

it('mutes a rejection the run recovered from and keeps its multi-line reason in a closed disclosure', () => {
  const reason = 'Invalid arguments:\ntasks.0.status: extra field not allowed\ntasks.1.status: extra field not allowed'
  const recovered = { ...run('completed'), tool_calls: [{ id: 'a', name: 'propose_roadmap', state: 'rejected', summary: reason }, { id: 'b', name: 'propose_roadmap', state: 'succeeded', summary: 'Saved' }] } as unknown as RunView
  const view = render(<NotebookThread items={items} runs={[recovered]} activity={null} onCancel={() => {}}><RunWorkLog runId="r1" label={label} /></NotebookThread>)
  const [rejected, saved] = Array.from(view.container.querySelectorAll<HTMLElement>('.agent-calls > li'))
  expect([rejected.dataset.tone, saved.dataset.tone]).toEqual(['muted', 'done'])
  const detail = rejected.querySelector('details.tool-detail') as HTMLDetailsElement
  expect(detail.open).toBe(false)
  expect(detail.querySelector('summary')?.textContent).toBe(reason)
})

it('merges the runs of one turn into a single work log', () => {
  const parent = run('completed', [{ id: 't1', name: 'propose_roadmap' }])
  const child = { ...run('completed', [{ id: 't2', name: 'insert_code_cell' }, { id: 't3', name: 'execute_cell' }]), id: 'r2', parent_run_id: 'r1' } as RunView
  const view = render(<NotebookThread items={items} runs={[parent, child]} activity={null} turns={new Map([['r1', 'r1'], ['r2', 'r1']])} onCancel={() => {}}>
    <RunWorkLog runId="r1" label={label} /><RunWorkLog runId="r2" label={label} />
  </NotebookThread>)
  expect(Array.from(view.container.querySelectorAll('details.agent-worked > summary')).map(summary => summary.textContent)).toEqual(['Worked on · 3 steps'])
})

it('renders nothing for a run without tool calls and no working line when idle', () => {
  const view = render(<NotebookThread items={items} runs={[run('completed')]} activity={null} onCancel={() => {}}>
    <RunWorkLog runId="r1" label={label} /><WorkingLine />
  </NotebookThread>)
  expect(view.container.querySelector('.agent-worked')).toBeNull()
  expect(screen.queryByRole('status')).toBeNull()
})

it('drops ids from legacy stored text: the Home origin note and bare ids in tool details, but not from Assistant Markdown', () => {
  const hex = '0123456789abcdef0123456789abcdef'
  const legacy = [{ id: 'o', author: 'coordinator', content: `Notebook created from a Home conversation (origin ${hex}). Purpose: Markov chain`, createdAt: 1 },
    { id: 'a', author: 'coordinator', content: `The checksum is \`${hex}\`.`, createdAt: 2 }]
  const ran = run('completed', [{ id: 't1', name: 'execute_cell', summary: `Execution ${hex} finished: ok` },
    { id: 't2', name: 'read_execution', summary: 'Receipt 01234567-89ab-cdef-0123-456789abcdef: applied' }])
  const view = render(<NotebookThread items={legacy} runs={[ran]} activity={null} onCancel={() => {}}>
    <div id="origin"><ThreadMessageBody id="o" author="coordinator" /></div><div id="answer"><ThreadMessageBody id="a" author="coordinator" /></div><RunWorkLog runId="r1" label={label} />
  </NotebookThread>)
  expect(view.container.querySelector('#origin')?.textContent).toBe('Notebook created from a Home conversation. Purpose: Markov chain')
  expect(view.container.querySelector('#answer')?.textContent).toContain(hex)
  expect(Array.from(view.container.querySelectorAll('.tool-detail')).map(detail => detail.textContent)).toEqual(['Execution finished: ok', 'Receipt: applied'])
})
