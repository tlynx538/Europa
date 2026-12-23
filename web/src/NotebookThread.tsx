/** Notebook conversation thread on assistant-ui. The cell canvas stays Europa's.

One external-store runtime covers the open notebook. Its messages are the polled
conversation messages, one assistant message per turn of agent runs (their tool
calls are the "Worked on" parts), and, while a run is active, a last running
assistant message holding the faded working line. Nothing here calls a chat transport or
replaces AgentRuntime: sending still posts a conversation message and starts a
run, and cancel calls the existing cancelRun.

The canvas places each message next to its cell, so messages are rendered one at
a time with `ThreadPrimitive.Unstable_MessageById` at their canvas position
instead of one `ThreadPrimitive.Messages` list.
*/
import { createContext, useContext, useMemo, type ComponentProps, type ReactNode } from 'react'
import { AssistantRuntimeProvider, MessagePrimitive, ThreadPrimitive, useAuiState, useExternalStoreRuntime,
  type TextMessagePartProps, type ThreadMessageLike, type ToolCallMessagePartProps } from '@assistant-ui/react'
import { activeRunStates, type RunView, type ToolCallView } from './agentApi'
import { AgentMarkdown, AgentReport, richAuthor, withoutIds } from './AgentText'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as typeof ResizeObserver
}

export type ThreadItem = { id: string; author: string; content: string; createdAt: number }

/** Thread id of a work log message. A turn's log is keyed by its first run. */
export const runMessageId = (runId: string) => `run:${runId}`
/** Thread id of the running message that carries the working line. */
export const WORKING_ID = 'europa-working'

type Tone = 'done' | 'active' | 'muted' | 'error'
const failedStates = ['rejected', 'denied', 'expired', 'failed', 'uncertain', 'cancelled']
/** How a tool call reads in the work log. A failure the run recovered from (a later call succeeded,
 * or the run completed) is muted rather than alarming. */
function toolTone(run: RunView, call: ToolCallView, index: number): Tone {
  if (call.state === 'succeeded') return 'done'
  if (!failedStates.includes(call.state)) return activeRunStates.includes(run.state) || run.state === 'waiting_for_approval' ? 'active' : 'done'
  const recovered = run.state === 'completed' || run.tool_calls.slice(index + 1).some(later => later.state === 'succeeded')
  return recovered ? 'muted' : 'error'
}

function threadMessages(items: ThreadItem[], runs: RunView[], activity: string | null, turns?: ReadonlyMap<string, string>): ThreadMessageLike[] {
  const messages: (ThreadMessageLike & { at: number })[] = items.map(item => ({
    id: item.id, role: item.author === 'user' ? 'user' : 'assistant', content: item.content,
    createdAt: new Date(item.createdAt * 1000), at: item.createdAt,
  }))
  const logs = new Map<string, { at: number; parts: { type: 'tool-call'; toolCallId: string; toolName: string; args: { tone: Tone }; argsText: string; result: string }[] }>()
  for (const run of runs) {
    if (!run.tool_calls.length) continue
    const id = runMessageId(turns?.get(run.id) ?? run.id)
    const log = logs.get(id) ?? { at: run.created_at, parts: [] }
    logs.set(id, log)
    log.parts.push(...run.tool_calls.map((call, index) => {
      const args = { tone: toolTone(run, call, index) }
      return { type: 'tool-call' as const, toolCallId: call.id, toolName: call.name, args, argsText: JSON.stringify(args), result: call.summary ?? '' }
    }))
  }
  for (const [id, log] of logs) messages.push({ id, role: 'assistant', createdAt: new Date(log.at * 1000), at: log.at, content: log.parts })
  messages.sort((a, b) => a.at - b.at)
  // The running message is last: the store marks the last assistant message as running while isRunning.
  if (activity) messages.push({ id: WORKING_ID, role: 'assistant', content: activity, createdAt: new Date(), at: Infinity })
  return messages.map(({ at: _at, ...message }) => message)
}

/** Runtime for the open notebook's thread. Wrap the whole notebook view in it.
 * `turns` maps a run id to the run id whose work log it joins (one log per turn); unmapped runs log alone. */
export function NotebookThread({ items, runs, activity, turns, onCancel, children }: {
  items: ThreadItem[]
  runs: RunView[]
  activity: string | null
  turns?: ReadonlyMap<string, string>
  onCancel: () => void
  children: ReactNode
}) {
  const messages = useMemo(() => threadMessages(items, runs, activity, turns), [items, runs, activity, turns])
  const runtime = useExternalStoreRuntime({
    isRunning: !!activity,
    messages,
    // The store treats a message-like as a full message unless this runs, and then metadata is missing.
    convertMessage: message => message,
    // Europa's composer posts the message and starts the run; the store only mirrors the result.
    onNew: async () => {},
    onCancel: async () => { onCancel() },
  })
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>
}

/** The notebook's scroll column as the thread viewport. Europa follows the cell being
 * executed, so the viewport never auto-scrolls; "Latest" jumps to the end on request. */
export function NotebookViewport({ children, ...props }: ComponentProps<'div'>) {
  return <ThreadPrimitive.Viewport {...props} autoScroll={false} scrollToBottomOnInitialize={false}
    scrollToBottomOnRunStart={false} scrollToBottomOnThreadSwitch={false}>
    {children}
    <ThreadPrimitive.ScrollToBottom className="europa-thread-jump" aria-label="Latest" title="Jump to latest">
      <svg aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d="M8 3v10M3.5 8.5 8 13l4.5-4.5" /></svg>
    </ThreadPrimitive.ScrollToBottom>
  </ThreadPrimitive.Viewport>
}

const AuthorContext = createContext('user')

function MessageText({ text }: TextMessagePartProps) {
  const author = useContext(AuthorContext)
  if (author === 'user') return <p>{text}</p>
  const shown = withoutIds(text)
  if (author === 'coding_agent') return <AgentReport content={shown} />
  return richAuthor(author) ? <AgentMarkdown content={shown} /> : <p>{shown}</p>
}
const bodyParts = { Text: MessageText }
function Body() {
  return <MessagePrimitive.Root className="thread-message-body"><MessagePrimitive.Parts components={bodyParts} /></MessagePrimitive.Root>
}
const bodyComponents = { Message: Body }

/** A conversation message's text, rendered by the thread. Coordinator and Coding Agent text is Markdown. */
export function ThreadMessageBody({ id, author }: { id: string; author: string }) {
  return <AuthorContext.Provider value={author}>
    <ThreadPrimitive.Unstable_MessageById messageId={id} components={bodyComponents} />
  </AuthorContext.Provider>
}

const LabelContext = createContext<(tool: string) => string>(tool => tool)

const toolKinds: Record<string, keyof typeof toolIcons> = {
  list_workspace: 'read', list_projects: 'read', list_notebooks: 'read', read_notebook_summary: 'read', read_notebook: 'read',
  read_roadmap: 'read', read_execution: 'read', propose_roadmap: 'plan', ask_owner: 'ask', delegate_task: 'delegate',
  insert_code_cell: 'write', insert_markdown_cell: 'write', replace_cell_source: 'write', create_project_notebook: 'write',
  execute_cell: 'run', install_packages: 'install',
}
const toolIcons = {
  read: 'M4 2.5h5l3 3v8H4zM9 2.5v3h3',
  write: 'M3 13l.8-3L10.5 3.3l2.2 2.2L6 12.2zM9.3 4.5l2.2 2.2',
  run: 'M5 3.2v9.6L12.5 8z',
  ask: 'M2.5 3.5h11v7H7l-3 2.5v-2.5H2.5z',
  plan: 'M6 4.5h7M6 8h7M6 11.5h7M3 4.5h.5M3 8h.5M3 11.5h.5',
  install: 'M2.5 5 8 2.5 13.5 5v6L8 13.5 2.5 11zM2.5 5 8 7.5 13.5 5M8 7.5v6',
  delegate: 'M3 8h9.5M9 4.5 12.5 8 9 11.5',
  other: 'M8 5.5v5M5.5 8h5',
  failed: 'M5 5l6 6M11 5l-6 6',
}
function ToolIcon({ path }: { path: string }) {
  return <svg className="tool-icon" aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"><path d={path} /></svg>
}

/** A tool's summary on one line. Multi-line or long text (such as invalid-argument lines) opens in place with its line breaks. */
function ToolDetail({ text }: { text: string }) {
  if (!text.includes('\n') && text.length <= 120) return <p className="tool-detail" title={text}>{text}</p>
  return <details className="tool-detail"><summary title="Show the full message">{text}</summary></details>
}

function ToolLine({ toolName, result, args }: ToolCallMessagePartProps) {
  const label = useContext(LabelContext)
  const tone = typeof args?.tone === 'string' ? args.tone : 'done'
  const detail = typeof result === 'string' ? withoutIds(result, true).trim() : ''
  const icon = tone === 'muted' || tone === 'error' ? toolIcons.failed : toolIcons[toolKinds[toolName] ?? 'other']
  return <li data-tone={tone}><ToolIcon path={icon} /><span>{label(toolName)}</span>{detail && <ToolDetail text={detail} />}</li>
}
const workParts = { tools: { Fallback: ToolLine } }
function WorkLog() {
  const steps = useAuiState(state => state.message.parts.length)
  return <MessagePrimitive.Root className="agent-worked-message">
    <details className="agent-worked"><summary>Worked on · {steps} {steps === 1 ? 'step' : 'steps'}</summary>
      <ul className="agent-calls"><MessagePrimitive.Parts components={workParts} /></ul>
    </details>
  </MessagePrimitive.Root>
}
const workComponents = { Message: WorkLog }

/** A run's (or a turn's) tool calls as a closed "Worked on" disclosure. Renders nothing for a run with no calls. */
export function RunWorkLog({ runId, label }: { runId: string; label: (tool: string) => string }) {
  return <LabelContext.Provider value={label}>
    <ThreadPrimitive.Unstable_MessageById messageId={runMessageId(runId)} components={workComponents} />
  </LabelContext.Provider>
}

function WorkingText({ text }: TextMessagePartProps) { return <>{text}</> }
const workingParts = { Text: WorkingText }
function Working() {
  return <MessagePrimitive.Root className="agent-activity" role="status"><MessagePrimitive.Parts components={workingParts} /></MessagePrimitive.Root>
}
const workingComponents = { Message: Working }

/** The faded working line: the thread's running message. Nothing while no run is active. */
export function WorkingLine() {
  return <ThreadPrimitive.Unstable_MessageById messageId={WORKING_ID} components={workingComponents} />
}
