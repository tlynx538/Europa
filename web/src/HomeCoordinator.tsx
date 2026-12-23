import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { all, type Message, type RecordData } from './applicationApi'
import { activeRunStates, agentStatus, cancelRun, terminalRunStates, homeConversation, newHomeConversation, pendingAgent, postHomeMessage, providerLabel, retryAgent, scopes, startRun, unknownOutcome, type AgentStatus, type RunView } from './agentApi'
import { AgentText } from './AgentText'
import { ApprovalCard, toolLabel, useAgentRuns } from './AgentRun'
import type { Navigate } from './Navigation'
import { consumeKickoffFocus, requestKickoffFocus } from './kickoffFocus'
import { profileKey } from './profileStorage'
import { workspaceChanged } from './workspaceCreate'
import './agent.css'

export const homeDraftKey = (conversation: string) => `europa.agent.draft.${conversation}`
const UNKNOWN = 'Starting the Assistant has an unknown outcome.'
// A succeeded call of these tools changed what Home and Files show (files or runtimes).
const WORKSPACE_TOOLS = ['create_project_notebook', 'stop_runtime']
const SUGGESTIONS = ['What notebooks do I have?', 'What is running right now?', 'Start a new project']

/** The Assistant launcher for Home and Files: a round button that opens the chat panel. Renders nothing unless agents are enabled. */
export function HomeCoordinator({ navigate }: { navigate: Navigate }) {
  const [status, setStatus] = useState<AgentStatus | null>(null)
  useEffect(() => {
    let alive = true
    agentStatus().then(value => { if (alive) setStatus(value) }).catch(() => { /* unavailable: render nothing */ })
    return () => { alive = false }
  }, [])
  if (status?.enabled !== true) return null
  return <AssistantLauncher status={status} navigate={navigate} />
}

function AssistantLauncher({ status, navigate }: { status: AgentStatus; navigate: Navigate }) {
  // Open state is per profile; the panel opens with focus in the composer only when the owner opened it.
  const [open, setOpen] = useState(() => localStorage.getItem(profileKey('assistant.open')) === '1')
  const [opened, setOpened] = useState(false)
  const launcher = useRef<HTMLButtonElement>(null), restore = useRef(false)
  const toggle = (next: boolean) => {
    localStorage.setItem(profileKey('assistant.open'), next ? '1' : '0')
    setOpen(next); setOpened(next); restore.current = !next
  }
  useEffect(() => { if (!open && restore.current) { restore.current = false; launcher.current?.focus() } }, [open])
  return <>
    {open && <AssistantPanel status={status} navigate={navigate} focusComposer={opened} onClose={() => toggle(false)} />}
    <button ref={launcher} type="button" className="assistant-launcher" aria-label="Open Assistant" aria-expanded={open} aria-controls={open ? 'assistant-panel' : undefined} title="Assistant" onClick={() => toggle(!open)}>
      {open
        ? <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6" /></svg>
        : <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9zM18.5 15.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z" /></svg>}
    </button>
  </>
}

/** One quiet line per run: what it is doing or how many tools it used, expandable to the calls. */
function RunActivity({ run, onChanged }: { run: RunView; onChanged: () => void }) {
  const [stopping, setStopping] = useState(false), [error, setError] = useState('')
  const calls = run.tool_calls
  const working = activeRunStates.includes(run.state), live = !terminalRunStates.includes(run.state)
  const label = run.state === 'waiting_for_approval' ? 'Waiting for your approval'
    : run.state === 'cancelling' ? 'Stopping' : working ? 'Working'
    : run.state === 'cancelled' ? 'Stopped'
    : calls.length ? `Used ${calls.length} ${calls.length === 1 ? 'tool' : 'tools'}` : null
  const stop = async () => {
    setStopping(true); setError('')
    try { await cancelRun(run.id); onChanged() } catch (e) { setError(`Stopping has an unknown outcome: ${e instanceof Error ? e.message : String(e)}`) }
    finally { setStopping(false) }
  }
  return <div className="assistant-activity" data-run={run.id} data-state={run.state}>
    {label && <div className="assistant-activity-line">
      {calls.length ? <details><summary><span className={working ? 'agent-activity' : undefined}>{label}</span></summary>
        <ul className="agent-calls">{calls.map(call => <li key={call.id} data-state={call.state}><span>{toolLabel(call.name)}</span>{call.summary && <p className="tool-detail" title={call.summary}>{call.summary}</p>}</li>)}</ul>
      </details> : <span className={working ? 'agent-activity' : undefined}>{label}</span>}
      {live && run.state !== 'cancelling' && <button type="button" className="assistant-stop" disabled={stopping} onClick={() => void stop()}>Stop</button>}
    </div>}
    {run.approvals.filter(approval => approval.state === 'pending').map(approval => <ApprovalCard key={approval.id} approval={approval} onDecided={onChanged} />)}
    {run.state === 'failed' && run.error && <p role="alert" className="agent-error">{run.error}</p>}
    {run.state === 'interrupted' && <p className="agent-warning">The server restarted while an action was in progress and its outcome could not be verified, so it was not retried. Check the workspace before asking again.</p>}
    {error && <p role="alert" className="agent-error">{error}</p>}
  </div>
}

function AssistantPanel({ status, navigate, focusComposer, onClose }: { status: AgentStatus; navigate: Navigate; focusComposer: boolean; onClose: () => void }) {
  const [conversation, setConversation] = useState<string>()
  const [messages, setMessages] = useState<RecordData<Message>[]>([])
  const [draft, setDraft] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState(''), [unknown, setUnknown] = useState(false)
  const panel = useRef<HTMLElement>(null), thread = useRef<HTMLDivElement>(null), input = useRef<HTMLTextAreaElement>(null)
  const lock = useRef(false), created = useRef<Set<string> | null>(null)

  useEffect(() => {
    let alive = true
    homeConversation().then(record => { if (alive) setConversation(record.id) }).catch(e => { if (alive) setError(`Assistant unavailable: ${String(e)}`) })
    return () => { alive = false }
  }, [])
  // Focus enters the panel at once and reaches the composer when it is ready.
  useEffect(() => { if (focusComposer) panel.current?.focus() }, [focusComposer])
  useEffect(() => { if (focusComposer && conversation) input.current?.focus() }, [focusComposer, conversation])
  const loadMessages = useCallback(async (id = conversation) => {
    if (!id) return
    try { setMessages(await all<Message>(`/conversations/${encodeURIComponent(id)}/messages`)) }
    catch (e) { setError(`Messages unavailable: ${String(e)}`) }
  }, [conversation])
  useEffect(() => {
    if (!conversation) return
    created.current = null
    setDraft(localStorage.getItem(homeDraftKey(conversation)) ?? '')
    setUnknown(!!pendingAgent(scopes.message(conversation)) || !!pendingAgent(scopes.run(conversation)) || !!pendingAgent(scopes.home))
    void loadMessages(conversation)
  }, [conversation, loadMessages])

  const onRunsChanged = useCallback((runs: RunView[]) => {
    const succeeded = runs.flatMap(run => run.tool_calls).filter(call => WORKSPACE_TOOLS.includes(call.name) && call.state === 'succeeded').map(call => call.id)
    const known = created.current
    created.current = new Set(succeeded)
    if (known && succeeded.some(id => !known.has(id))) dispatchEvent(new Event(workspaceChanged))
    void loadMessages()
  }, [loadMessages])
  const { runs, error: runError, refresh } = useAgentRuns(conversation, true, onRunsChanged)

  useLayoutEffect(() => { if (thread.current) thread.current.scrollTop = thread.current.scrollHeight }, [messages.length, runs.length])
  // The composer grows with its text up to its CSS max-height.
  useLayoutEffect(() => {
    const box = input.current
    if (!box) return
    box.style.height = 'auto'
    box.style.height = `${box.scrollHeight}px`
  }, [draft])

  const updateDraft = (value: string) => {
    setDraft(value)
    if (!conversation) return
    if (value) localStorage.setItem(homeDraftKey(conversation), value); else localStorage.removeItem(homeDraftKey(conversation))
  }
  const begin = async (id: string, messageId: string) => {
    await startRun(id, messageId); setUnknown(false); refresh()
  }
  const fail = (e: unknown) => {
    if (unknownOutcome(e)) { setUnknown(true); setError('') } else { setUnknown(false); setError(e instanceof Error ? e.message : String(e)) }
  }
  const guarded = async (work: () => Promise<void>) => {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await work() } catch (e) { fail(e) } finally { lock.current = false; setBusy(false) }
  }
  const send = () => guarded(async () => {
    const content = draft.trim()
    if (!content || !conversation) return
    const message = await postHomeMessage(conversation, content)
    if ((localStorage.getItem(homeDraftKey(conversation)) ?? '') === draft) updateDraft('')
    await loadMessages(conversation)
    await begin(conversation, message.id)
  })
  const retry = () => guarded(async () => {
    if (!conversation) return
    if (pendingAgent(scopes.message(conversation))) {
      const message = await retryAgent<RecordData<Message>>(scopes.message(conversation))
      const sent = message.data.content
      if ((localStorage.getItem(homeDraftKey(conversation)) ?? '').trim() === sent) updateDraft('')
      await loadMessages(conversation)
      await begin(conversation, message.id)
    } else if (pendingAgent(scopes.run(conversation))) {
      await retryAgent<RunView>(scopes.run(conversation)); setUnknown(false); refresh()
    } else if (pendingAgent(scopes.home)) {
      const record = await retryAgent<RecordData<{ title: string }>>(scopes.home)
      setUnknown(false); setMessages([]); setConversation(record.id)
    } else setUnknown(false)
  })
  const fresh = () => guarded(async () => {
    const record = await newHomeConversation()
    setMessages([]); setConversation(record.id)
  })

  // A notebook the Assistant just created opens on its kickoff questions.
  const openCreated = (id: string) => { requestKickoffFocus(id); void navigate(`/notebooks/${id}`).then(moved => { if (!moved) consumeKickoffFocus() }) }

  return <section ref={panel} id="assistant-panel" className="assistant-panel home-coordinator" role="dialog" aria-label="Assistant" tabIndex={-1}
    onKeyDown={event => { if (event.key === 'Escape' && !event.defaultPrevented) { event.stopPropagation(); onClose() } }}>
    <header className="assistant-header">
      <h2>Assistant</h2>
      <button type="button" className="assistant-icon" aria-label="New chat" title="New chat" disabled={busy || unknown} onClick={() => void fresh()}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h8M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z" /></svg>
      </button>
      <button type="button" className="assistant-icon" aria-label="Close Assistant" title="Close" onClick={onClose}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
      </button>
    </header>
    <div className="home-thread assistant-thread" ref={thread} role="log" aria-label="Assistant conversation">
      {!messages.length && <div className="assistant-empty">
        <p className="assistant-greeting">How can I help?</p>
        <p>Ask about your files and what is running, or start something new. Nothing is created without your approval.</p>
        <div className="assistant-suggestions">{SUGGESTIONS.map(text => <button key={text} type="button" disabled={!conversation} onClick={() => { updateDraft(text); input.current?.focus() }}>{text}</button>)}</div>
      </div>}
      {messages.map(message => {
        const owner = message.data.author_role === 'user'
        return <div key={message.id} className="assistant-turn">
          <article className={owner ? 'assistant-owner' : 'assistant-reply'} data-author={owner ? 'user' : 'coordinator'} id={`home-message-${message.id}`}>
            <h3 className="visually-hidden">{owner ? 'You' : 'Assistant'}</h3>
            <AgentText author={owner ? 'user' : 'coordinator'} content={message.data.content} />
            {!owner && message.data.notebook_id && <button type="button" className="assistant-open" onClick={() => openCreated(message.data.notebook_id!)}>Open notebook</button>}
          </article>
          {runs.filter(run => run.trigger_message_id === message.id).map(run => <div key={run.id} className="assistant-run">
            <RunActivity run={run} onChanged={refresh} />
            {/* The reply already offers Open notebook for the notebook it links; only other opened notebooks get a button here. */}
            {run.tool_calls.filter(call => call.name === 'open_notebook' && call.state === 'succeeded' && typeof call.data?.notebook_id === 'string'
              && messages.find(item => item.id === run.result?.message_id)?.data.notebook_id !== call.data.notebook_id).map(call =>
              <button key={call.id} type="button" className="assistant-open" onClick={() => void navigate(`/notebooks/${call.data!.notebook_id as string}`)}>Open notebook</button>)}
          </div>)}
        </div>
      })}
    </div>
    {unknown && <p role="status" className="agent-warning assistant-notice">{UNKNOWN} <button type="button" disabled={busy} onClick={() => void retry()}>Retry</button></p>}
    {(error || runError) && <p role="alert" className="agent-error assistant-notice">{error || runError}</p>}
    <form className="assistant-composer" onSubmit={event => { event.preventDefault(); void send() }}>
      <div className="assistant-input">
        <label htmlFor="home-coordinator-message" className="visually-hidden">Message the Assistant</label>
        <textarea ref={input} id="home-coordinator-message" rows={1} maxLength={32000} placeholder="Ask Europa…" value={draft} disabled={!conversation}
          onChange={event => updateDraft(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void send() } }} />
        <button type="submit" className="assistant-send" aria-label="Send" title="Send" disabled={busy || unknown || !conversation || !draft.trim()}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6" /></svg>
        </button>
      </div>
      <p className="assistant-footer">{providerLabel(status)}</p>
    </form>
  </section>
}
