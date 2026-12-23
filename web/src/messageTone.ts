import type { Message, RecordData } from './applicationApi'
import type { RunView } from './agentApi'
import { CELL_TOOLS } from './AgentRun'

/** How a notebook conversation message reads. Narration and system notes are quiet; the rest keep full prominence. */
export type MessageTone = 'owner' | 'question' | 'report' | 'answer' | 'narration' | 'system'

/** Tools that act on the notebook or the plan, or ask the owner. A reply from a run that used one narrates that
 * work; an asked question is its own needs_input message, so the run's closing line is narration too. */
const OPERATIONS = ['propose_roadmap', 'delegate_task', 'install_packages', 'ask_owner', ...CELL_TOOLS]
const NO_REPLY = '(No reply was produced.)'

export function messageTone(message: RecordData<Message>, runs: RunView[]): MessageTone {
  const { author_role: author, state, content } = message.data
  if (author === 'user') return 'owner'
  if (state === 'needs_input') return 'question'
  // Harness notes, and an agent-authored message that started a run (the Home origin note behind a kickoff).
  if (author === 'system/tool' || runs.some(run => run.trigger_message_id === message.id)) return 'system'
  if (content.startsWith(NO_REPLY)) return 'narration'
  const run = runs.find(candidate => candidate.result?.message_id === message.id)
  if (author === 'coding_agent') return run && !run.tool_calls.some(call => CELL_TOOLS.includes(call.name) && call.state === 'succeeded') ? 'narration' : 'report'
  return run?.tool_calls.some(call => OPERATIONS.includes(call.name)) ? 'narration' : 'answer'
}
