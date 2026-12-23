import { useEffect, useRef, useState, type ReactNode } from 'react'

export type CellReference = { id: string; revision: number; source: string }
type Draft = { content: string; reply: string | null; needsInput: boolean; reference: CellReference | null }
const empty = (): Draft => ({ content: '', reply: null, needsInput: false, reference: null })
export const draftKey = (notebook: string, conversation: string) => `europa.message.draft.${notebook}.${conversation}`
function recover(notebook: string, conversation: string): Draft {
  const key = draftKey(notebook, conversation)
  if (localStorage.getItem(key)) return read(key)
  const prefix = `europa.message.draft.${notebook}.`
  const candidates = Object.keys(localStorage).filter(k => k.startsWith(prefix) && !k.endsWith('.origin') && k !== key && read(k).content)
  if (candidates.length !== 1) return empty()
  const draft = read(candidates[0])
  localStorage.setItem(key, JSON.stringify(draft))
  localStorage.setItem(`${key}.origin`, candidates[0])
  return draft
}
function read(key: string): Draft {
  try { return { ...empty(), ...JSON.parse(localStorage.getItem(key) ?? '{}') } } catch { return empty() }
}
export function clearSentDraft(notebook: string, conversation: string, content: string) {
  const key = draftKey(notebook, conversation)
  if (read(key).content === content) {
    localStorage.removeItem(key)
    const origin = localStorage.getItem(`${key}.origin`)
    if (origin?.startsWith(`europa.message.draft.${notebook}.`) && read(origin).content === content) localStorage.removeItem(origin)
    localStorage.removeItem(`${key}.origin`)
  }
}

const icon = (path: string) => <svg aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d={path} /></svg>

/** `tools` renders in the footer next to Options (the notebook's Ask Assistant toggle); `notice` is a muted line above the text. */
export function ConversationComposer({ notebookId, conversationId, cells, drafts, conflict, revision, selectedCell, reference, reply, onReplyConsumed, onReferenceRemoved, busy, pending, onSend, placeholder = 'Write a message...', stop = null, tools, notice }: {
  notebookId: string; conversationId: string; cells: { id: string; source: string }[]; drafts: string[]; conflict: boolean; revision?: number; selectedCell?: string
  reference: CellReference | null; reply: string | null; onReplyConsumed: () => void; onReferenceRemoved?: () => void; busy: boolean; pending: boolean
  onSend: (body: object, content: string) => Promise<boolean>; placeholder?: string
  stop?: { onStop: () => void; busy?: boolean } | null
  tools?: ReactNode
  notice?: ReactNode
}) {
  const key = draftKey(notebookId, conversationId)
  const [draft, setDraft] = useState(() => recover(notebookId, conversationId))
  const wasPending = useRef(pending)
  useEffect(() => { setDraft(recover(notebookId, conversationId)) }, [key])
  useEffect(() => { if (reference) setDraft(d => ({ ...d, reference })) }, [reference])
  useEffect(() => { if (reply) setDraft(d => ({ ...d, reply })) }, [reply])
  useEffect(() => { if (wasPending.current && !pending && !localStorage.getItem(key)) setDraft(empty()); wasPending.current = pending }, [pending, key])
  useEffect(() => { if (draft.content || draft.reply || draft.reference || draft.needsInput) localStorage.setItem(key, JSON.stringify(draft)); else localStorage.removeItem(key) }, [key, draft])
  const attached = draft.reference && cells.find(c => c.id === draft.reference?.id)
  const invalid = !!draft.reference && (!attached || drafts.includes(draft.reference.id) || conflict || attached.source !== draft.reference.source || revision === undefined || revision < draft.reference.revision)
  const set = (next: Draft) => { setDraft(next); localStorage.setItem(key, JSON.stringify(next)) }
  const send = async () => {
    if (!draft.content.trim() || invalid || busy || pending) return
    const snapshot = draft
    const body = { content: snapshot.content, parent_id: snapshot.reply, state: snapshot.needsInput ? 'needs_input' : 'published', notebook_id: notebookId, ...(snapshot.reference ? { cell_id: snapshot.reference.id, document_revision: snapshot.reference.revision } : {}) }
    if (await onSend(body, snapshot.content)) { clearSentDraft(notebookId, conversationId, snapshot.content); setDraft(current => current.content === snapshot.content ? empty() : current); onReplyConsumed(); onReferenceRemoved?.() }
  }
  const attachable = !!selectedCell && cells.some(c => c.id === selectedCell)
  return <form className="message-composer" onSubmit={event => { event.preventDefault(); void send() }}>
    {notice && <p className="composer-notice">{notice}</p>}
    <div className="composer-context">
      {draft.reference && <span className="reference-chip"><button type="button" disabled={!attached} onClick={() => document.getElementById(`cell-${draft.reference?.id}`)?.scrollIntoView({ block: 'nearest' })}>{attached ? `Cell ${cells.indexOf(attached) + 1}` : 'Missing cell'} · {draft.reference.source.slice(0, 90) || '(empty)'} · saved revision {draft.reference.revision}</button><button type="button" aria-label="Remove cell reference" onClick={() => { set({ ...draft, reference: null }); onReferenceRemoved?.() }}>×</button></span>}
      {draft.reply && <span className="reply-chip">Reply to <a href={`#message-${draft.reply}`}>message</a> <button type="button" onClick={() => { set({ ...draft, reply: null }); onReplyConsumed() }}>Cancel reply</button></span>}
    </div>
    {invalid && <p role="alert" className="alert">Cell reference is missing, changed, or has an unsaved/conflicted draft. Save and review the cell, or remove the reference before sending.</p>}
    <label htmlFor="conversation-message" className="visually-hidden">Message</label>
    <textarea id="conversation-message" rows={1} placeholder={placeholder} required={!stop} maxLength={32000} value={draft.content} onChange={event => set({ ...draft, content: event.target.value })} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send() } }} />
    <div className="composer-footer">
      {!draft.reference && <button type="button" className="composer-icon" aria-label="Attach selected cell" title={attachable ? 'Attach selected cell' : 'Select a cell to attach it'} disabled={!attachable} onClick={() => { const cell = cells.find(c => c.id === selectedCell); if (cell && revision !== undefined) set({ ...draft, reference: { id: cell.id, source: cell.source, revision } }) }}>{icon('M10.5 4.5 5.8 9.2a1.5 1.5 0 0 0 2.1 2.1l5-5a3 3 0 0 0-4.2-4.2l-5 5a4.5 4.5 0 0 0 6.4 6.4l4.2-4.2')}</button>}
      {tools}
      <details className="composer-options"><summary>Options</summary><label><input type="checkbox" checked={draft.needsInput} onChange={event => set({ ...draft, needsInput: event.target.checked })} />Needs input</label></details>
      {stop && <button type="button" className="composer-send stop" aria-label="Stop" title="Stop" disabled={!!stop.busy} onClick={() => stop.onStop()}><svg aria-hidden="true" viewBox="0 0 16 16"><rect x="4.5" y="4.5" width="7" height="7" rx="1.5" fill="currentColor" /></svg></button>}
      {/* During a run, a message interrupts it: Send appears beside Stop once there is text. */}
      {(!stop || draft.content.trim()) && <button className="composer-send" aria-label="Send" title="Send" disabled={busy || pending || invalid || !draft.content.trim()}>{icon('M8 13V3M3.5 7.5 8 3l4.5 4.5')}</button>}
    </div>
  </form>
}
