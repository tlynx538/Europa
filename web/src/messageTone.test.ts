import { expect, it } from 'vitest'
import { messageTone } from './messageTone'
import type { Message, RecordData } from './applicationApi'
import type { RunView } from './agentApi'

const message = (id: string, author: string, content = 'Text', state = 'published') =>
  ({ id, notebook_id: 'n', revision: 1, created_at: 1, data: { author_role: author, content, parent_id: null, state, placement_after_cell_id: null } }) as unknown as RecordData<Message>
const run = (id: string, over: { trigger?: string; reply?: string; role?: string; calls?: [string, string][] }): RunView => ({
  id, role: over.role ?? 'notebook_coordinator', state: 'completed', conversation_id: 'c', trigger_message_id: over.trigger ?? 'owner', parent_run_id: null,
  notebook_id: 'n', project_id: 'p', provider: 'demo', model: 'demo', error: null, result: over.reply ? { message_id: over.reply } : null,
  created_at: 1, updated_at: 1, finished_at: 1, approvals: [],
  tool_calls: (over.calls ?? []).map(([name, state], index) => ({ id: `${id}-${index}`, name, state, summary: null, status: null, links: null, data: null })),
})

const runs = [
  run('plan', { reply: 'planned', calls: [['read_notebook', 'succeeded'], ['propose_roadmap', 'awaiting_approval']] }),
  run('talk', { reply: 'talked', calls: [['read_notebook', 'succeeded']] }),
  run('ask', { reply: 'asked-then', calls: [['read_notebook', 'succeeded'], ['ask_owner', 'succeeded']] }),
  run('code', { role: 'coding_agent', reply: 'coded', calls: [['insert_code_cell', 'succeeded'], ['execute_cell', 'succeeded']] }),
  run('idle', { role: 'coding_agent', reply: 'looked', calls: [['read_notebook', 'succeeded'], ['insert_code_cell', 'denied']] }),
  run('kickoff', { trigger: 'origin' }),
]

it('decides each tone from the message and the run behind it', () => {
  const tone = (m: RecordData<Message>) => messageTone(m, runs)
  expect(tone(message('owner', 'user'))).toBe('owner')
  expect(tone(message('owner-flag', 'user', 'Check later', 'needs_input'))).toBe('owner')
  expect(tone(message('asked', 'coordinator', '1. Which file?', 'needs_input'))).toBe('question')
  expect(tone(message('coded', 'coding_agent'))).toBe('report')
  expect(tone(message('talked', 'coordinator'))).toBe('answer')
  expect(tone(message('planned', 'coordinator'))).toBe('narration')
  expect(tone(message('asked-then', 'coordinator', "I've sent your questions."))).toBe('narration')
  expect(tone(message('looked', 'coding_agent'))).toBe('narration')
  expect(tone(message('silent', 'coordinator', '(No reply was produced.)'))).toBe('narration')
  expect(tone(message('note', 'system/tool', 'Continuing "Fit" under the approved plan.'))).toBe('system')
  expect(tone(message('origin', 'coordinator', 'Created from your Home conversation. Purpose: Fit'))).toBe('system')
})

it('keeps an Assistant message with no known run prominent', () => {
  expect(messageTone(message('report', 'coding_agent'), [])).toBe('report')
  expect(messageTone(message('reply', 'coordinator'), [])).toBe('answer')
})
