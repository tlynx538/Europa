/** Notebook conversation thread on assistant-ui. The cell canvas stays Europa's.

One external-store runtime covers the open notebook. Its messages are the polled
conversation messages, one assistant message per agent run (its tool calls are
the "Worked on" parts), and, while a run is active, a last running assistant
message holding the faded working line. Nothing here calls a chat transport or
replaces AgentRuntime: sending still posts a conversation message and starts a
run, and cancel calls the existing cancelRun.

The canvas places each message next to its cell, so messages are rendered one at
a time with `ThreadPrimitive.Unstable_MessageById` at their canvas position
instead of one `ThreadPrimitive.Messages` list.
*/
import { createContext, useContext, useMemo, type ComponentProps, type ReactNode } from 'react'
import { AssistantRuntimeProvider, MessagePrimitive, ThreadPrimitive, useExternalStoreRuntime,
  type TextMessagePartProps, type ThreadMessageLike, type ToolCallMessagePartProps } from '@assistant-ui/react'
import type { RunView } from './agentApi'
import { AgentMarkdown, AgentReport, richAuthor } from './AgentText'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as typeof ResizeObserver
}

export type ThreadItem = { id: string; author: string; content: string; createdAt: number }

/** Thread id of a run's work log message. */
export const runMessageId = (runId: string) => `run:${runId}`
/** Thread id of the running message that carries the working line. */
export const WORKING_ID = 'europa-working'

function threadMessages(items: ThreadItem[], runs: RunView[], activity: string | null): ThreadMessageLike[] {
  const messages: (ThreadMessageLike & { at: number })[] = items.map(item => ({
    id: item.id, role: item.author === 'user' ? 'user' : 'assistant', content: item.content,
    createdAt: new Date(item.createdAt * 1000), at: item.createdAt,
  }))
  for (const run of runs) {
    if (!run.tool_calls.length) continue
    messages.push({
      id: runMessageId(run.id), role: 'assistant', createdAt: new Date(run.created_at * 1000), at: run.created_at,
      content: run.tool_calls.map(call => ({
        type: 'tool-call' as const, toolCallId: call.id, toolName: call.name, args: {}, argsText: '{}', result: call.summary ?? '',
      })),
    })
  }
  messages.sort((a, b) => a.at - b.at)
  // The running message is last: the store marks the last assistant message as running while isRunning.
  if (activity) messages.push({ id: WORKING_ID, role: 'assistant', content: activity, createdAt: new Date(), at: Infinity })
  return messages.map(({ at: _at, ...message }) => message)
}

/** Runtime for the open notebook's thread. Wrap the whole notebook view in it. */
export function NotebookThread({ items, runs, activity, onCancel, children }: {
  items: ThreadItem[]
  runs: RunView[]
  activity: string | null
  onCancel: () => void
  children: ReactNode
}) {
  const messages = useMemo(() => threadMessages(items, runs, activity), [items, runs, activity])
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
    <ThreadPrimitive.ScrollToBottom className="europa-thread-jump">Latest</ThreadPrimitive.ScrollToBottom>
  </ThreadPrimitive.Viewport>
}

const AuthorContext = createContext('user')

function MessageText({ text }: TextMessagePartProps) {
  const author = useContext(AuthorContext)
  if (author === 'coding_agent') return <AgentReport content={text} />
  return richAuthor(author)
    ? <AgentMarkdown content={text} />
    : <p>{text}</p>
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

function ToolLine({ toolName, result }: ToolCallMessagePartProps) {
  const label = useContext(LabelContext)
  return <li><span>{label(toolName)}</span>{typeof result === 'string' && result && <p>{result}</p>}</li>
}
const workParts = { tools: { Fallback: ToolLine } }
function WorkLog() {
  return <MessagePrimitive.Root className="agent-worked-message">
    <details className="agent-worked"><summary>Worked on</summary>
      <ul className="agent-calls"><MessagePrimitive.Parts components={workParts} /></ul>
    </details>
  </MessagePrimitive.Root>
}
const workComponents = { Message: WorkLog }

/** A run's tool calls as a closed "Worked on" disclosure. Renders nothing for a run with no calls. */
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
