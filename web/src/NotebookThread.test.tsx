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

it('shows the working line as the running message and the run work log closed', () => {
  const view = render(<NotebookThread items={items} runs={[run('running', [{ id: 't1', name: 'insert_code_cell', summary: 'Inserted the loader' }, { id: 't2', name: 'execute_cell' }])]} activity="Running a cell" onCancel={() => {}}>
    <RunWorkLog runId="r1" label={label} /><WorkingLine />
  </NotebookThread>)
  expect(screen.getByRole('status').textContent).toBe('Running a cell')
  const log = view.container.querySelector('details.agent-worked') as HTMLDetailsElement
  expect(log.open).toBe(false)
  expect(log.querySelector('summary')?.textContent).toBe('Worked on')
  expect(Array.from(log.querySelectorAll('li > span')).map(item => item.textContent)).toEqual(['Insert code cell', 'Run cell'])
  expect(log.textContent).toContain('Inserted the loader')
})

it('renders nothing for a run without tool calls and no working line when idle', () => {
  const view = render(<NotebookThread items={items} runs={[run('completed')]} activity={null} onCancel={() => {}}>
    <RunWorkLog runId="r1" label={label} /><WorkingLine />
  </NotebookThread>)
  expect(view.container.querySelector('.agent-worked')).toBeNull()
  expect(screen.queryByRole('status')).toBeNull()
})
