import Markdown from 'react-markdown'
import { Outputs, type Output } from './Output'

const richAuthor = (author: string) => author === 'coordinator' || author === 'coding_agent'

// Coordinator and Coding Agent replies are Markdown. A reply tied to a cell also
// shows that cell's figures, HTML and (from the cell source) its controls.
export function AgentText({ author, content, source, outputs }: { author: string; content: string; source?: string; outputs?: Output[] }) {
  const visuals = (outputs ?? []).filter(output => output.output_type === 'display_data' || output.output_type === 'execute_result')
  return <>
    {richAuthor(author)
      ? <div className="message-markdown"><Markdown skipHtml components={{ a: ({ children }) => <span>{children}</span>, img: ({ alt }) => <span>[Image: {alt ?? ''}]</span> }}>{content}</Markdown></div>
      : <p>{content}</p>}
    {richAuthor(author) && visuals.length > 0 && <div className="message-visuals"><Outputs outputs={visuals} source={source} /></div>}
  </>
}
