import type { ReactNode } from 'react'
import Markdown from 'react-markdown'
import { Outputs, type Output } from './Output'

export const richAuthor = (author: string) => author === 'coordinator' || author === 'coding_agent'

/** Agent Markdown: links and images are shown as text, raw HTML is skipped. */
export function AgentMarkdown({ content }: { content: string }) {
  return <div className="message-markdown"><Markdown skipHtml components={{ a: ({ children }) => <span>{children}</span>, img: ({ alt }) => <span>[Image: {alt ?? ''}]</span> }}>{content}</Markdown></div>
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
