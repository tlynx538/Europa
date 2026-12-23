import type { ReactNode } from 'react'
import Markdown from 'react-markdown'
import { Outputs, type Output } from './Output'

export const richAuthor = (author: string) => author === 'coordinator' || author === 'coding_agent'

/** Agent Markdown: links and images are shown as text, raw HTML is skipped. */
export function AgentMarkdown({ content }: { content: string }) {
  return <div className="message-markdown"><Markdown skipHtml components={{ a: ({ children }) => <span>{children}</span>, img: ({ alt }) => <span>[Image: {alt ?? ''}]</span> }}>{content}</Markdown></div>
}

// The harness appends this record to every Coding Agent report (see api/src/agents/runtime.py `_coding_record`).
const RECORD = '\n\nExecution record:'

function recordStatus(record: string) {
  const ran = /^ receipt \S+ applied, status (\S+?)\./.exec(record)
  if (ran) return `Ran · ${ran[1]}`
  const nothing = /^ nothing ran \((.*)\)\.$/.exec(record)
  if (nothing) return `Nothing ran · ${nothing[1]}`
  const settled = /^ receipt \S+ is (\S+?);/.exec(record)
  if (settled) return `Run ${settled[1]} · no output claimed`
  return 'Run outcome unavailable · no output claimed'
}

/** A Coding Agent report: the agent's Markdown, then the harness record as a status line with the
 * observed output in a closed disclosure. The output is preformatted text, never Markdown. */
export function AgentReport({ content }: { content: string }) {
  const at = content.indexOf(RECORD)
  if (at < 0) return <AgentMarkdown content={content} />
  const [head, ...rest] = content.slice(at + RECORD.length).split('\n')
  const output = rest[0] === 'Observed output:' ? rest.slice(1).join('\n') : ''
  return <>
    <AgentMarkdown content={content.slice(0, at)} />
    <div className="agent-record">
      <p className="agent-record-status">{recordStatus(head)}</p>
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
