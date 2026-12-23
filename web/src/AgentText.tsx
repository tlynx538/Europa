import type { ReactNode } from 'react'
import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Outputs, type Output } from './Output'

export const richAuthor = (author: string) => author === 'coordinator' || author === 'coding_agent'

const roleNames: Record<string, string> = { coordinator: 'Assistant', coding_agent: 'Assistant', 'system/tool': 'Europa', user: 'You' }
/** Display name for a message author role. */
export const roleName = (role: string) => roleNames[role] ?? role

const LEGACY_ORIGIN = / \(origin [0-9a-f]{32}\)/g
const BARE_ID = / ?\b(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b/gi
/** Text stored before ids left the notebook's wording. Message text loses only the Home origin note's id;
 * a tool detail (server text, never Markdown or code) also loses any bare 32-hex or UUID token. */
export function withoutIds(text: string, toolDetail = false) {
  const message = text.replace(LEGACY_ORIGIN, '')
  return toolDetail ? message.replace(BARE_ID, '') : message
}

/** Markdown options shared by agent replies and Markdown cells: GitHub tables, links and images as text, no raw HTML. */
export const markdownPlugins = [remarkGfm]
export const markdownComponents: Components = { a: ({ children }) => <span>{children}</span>, img: ({ alt }) => <span>[Image: {alt ?? ''}]</span> }

export function AgentMarkdown({ content }: { content: string }) {
  return <div className="message-markdown"><Markdown skipHtml remarkPlugins={markdownPlugins} components={markdownComponents}>{content}</Markdown></div>
}

// The harness appends this record to every Coding Agent report (see api/src/agents/runtime.py `_coding_record`).
const RECORD = '\n\nExecution record:'

function recordStatus(record: string): { text: string; outcome: 'ok' | 'error' | 'none' } {
  const ran = /^ receipt \S+ applied, status (\S+?)\./.exec(record)
  if (ran) return { text: `Ran · ${ran[1]}`, outcome: ran[1] === 'ok' ? 'ok' : 'error' }
  const nothing = /^ nothing ran \((.*)\)\.$/.exec(record)
  if (nothing) return { text: `Nothing ran · ${nothing[1]}`, outcome: 'none' }
  const settled = /^ receipt \S+ is (\S+?);/.exec(record)
  if (settled) return { text: `Run ${settled[1]} · no output claimed`, outcome: 'error' }
  return { text: 'Run outcome unavailable · no output claimed', outcome: 'none' }
}

/** A Coding Agent report: the agent's Markdown, then the harness record as a status line with the
 * observed output in a closed disclosure. The output is preformatted text, never Markdown. */
export function AgentReport({ content }: { content: string }) {
  const at = content.indexOf(RECORD)
  if (at < 0) return <AgentMarkdown content={content} />
  const [head, ...rest] = content.slice(at + RECORD.length).split('\n')
  const output = rest[0] === 'Observed output:' ? rest.slice(1).join('\n') : ''
  const status = recordStatus(head)
  return <>
    <AgentMarkdown content={content.slice(0, at)} />
    <div className="agent-record">
      <p className="agent-record-status" data-outcome={status.outcome}>{status.text}</p>
      {output && output !== '(no output)' && <details className="agent-record-output"><summary>Output</summary><pre>{output}</pre></details>}
    </div>
  </>
}

// Coordinator and Coding Agent replies are Markdown. A reply tied to a cell also
// shows that cell's figures, HTML and (from the cell source) its controls.
// `body` replaces the text rendering (the notebook thread renders it).
export function AgentText({ author, content, source, outputs, body }: { author: string; content: string; source?: string; outputs?: Output[]; body?: ReactNode }) {
  const visuals = (outputs ?? []).filter(output => output.output_type === 'display_data' || output.output_type === 'execute_result')
  return <>
    {body ?? (richAuthor(author) ? <AgentMarkdown content={content} /> : <p>{content}</p>)}
    {richAuthor(author) && visuals.length > 0 && <div className="message-visuals"><Outputs outputs={visuals} source={source} /></div>}
  </>
}
