import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { activeRunStates, cancelRun, conversationRuns, decide, pendingAgent, roadmapPreview, scopes, terminalRunStates, unknownOutcome, type ApprovalView, type RunView } from './agentApi'
import './agent.css'

/** Tools that change or run a notebook cell. */
export const CELL_TOOLS = ['insert_code_cell', 'insert_markdown_cell', 'replace_cell_source', 'execute_cell']

export const pollDelay = (runs: RunView[]) =>
  runs.some(run => activeRunStates.includes(run.state)) ? 800 : runs.some(run => run.state === 'waiting_for_approval') ? 2500 : 4000

const signature = (runs: RunView[]) => JSON.stringify(runs.map(run => [run.id, run.state,
  run.tool_calls.map(call => [call.id, call.state]), run.approvals.map(approval => [approval.id, approval.state])]))

/** Poll a conversation's runs. `onChange` fires only when a run, tool call or approval state changes
 * (including the first load, when `previous` is null). */
export function useAgentRuns(conversationId: string | undefined, enabled: boolean,
  onChange?: (runs: RunView[], previous: RunView[] | null) => void) {
  const [runs, setRuns] = useState<RunView[]>([]), [error, setError] = useState('')
  const last = useRef<{ key: string; runs: RunView[] } | null>(null)
  const callback = useRef(onChange); callback.current = onChange
  const kick = useRef<() => void>(() => {})
  useEffect(() => {
    last.current = null; setRuns([]); setError('')
    if (!enabled || !conversationId) return
    let alive = true, timer: ReturnType<typeof setTimeout> | undefined
    const poll = async () => {
      clearTimeout(timer)
      let next = last.current?.runs ?? []
      try {
        next = await conversationRuns(conversationId)
        if (!alive) return
        setError('')
        const key = signature(next)
        if (key !== last.current?.key) {
          const previous = last.current?.runs ?? null
          last.current = { key, runs: next }
          setRuns(next)
          callback.current?.(next, previous)
        }
      } catch (e) {
        if (alive) setError(`Agent status unavailable: ${String(e)}`)
      }
      if (alive) timer = setTimeout(() => void poll(), pollDelay(next))
    }
    kick.current = () => { if (alive) void poll() }
    void poll()
    return () => { alive = false; clearTimeout(timer); kick.current = () => {} }
  }, [conversationId, enabled])
  const refresh = useCallback(() => kick.current(), [])
  return { runs, error, refresh }
}

const toolLabels: Record<string, string> = {
  list_workspace: 'Looked at workspace files', list_projects: 'Listed projects', list_notebooks: 'Listed notebooks',
  read_notebook_summary: 'Read a notebook summary', create_project_notebook: 'Create project and notebook',
  read_notebook: 'Read the notebook', read_roadmap: 'Read the roadmap', read_execution: 'Read an execution receipt',
  propose_roadmap: 'Propose plan', ask_owner: 'Ask the owner', delegate_task: 'Assign this task', open_notebook: 'Open notebook', stop_runtime: 'Stop runtime',
  insert_code_cell: 'Insert code cell', insert_markdown_cell: 'Insert Markdown cell', replace_cell_source: 'Replace cell source',
  execute_cell: 'Run cell', install_packages: 'Install packages',
}
/** Human label for a tool name. */
export const toolLabel = (tool: string) => toolLabels[tool] ?? tool
/** Cell-changing approvals: they bind a notebook revision and must not race the owner's unsaved edits. */
export const cellTools = ['insert_code_cell', 'insert_markdown_cell', 'replace_cell_source', 'execute_cell']
/** The open notebook's editing state, passed to approval cards in the notebook view only. */
export type EditGuard = { drafts: boolean; revision?: number }
/** Shown when the loaded notebook revision differs from the card's bound revision (owner may Re-propose). */
export const STALE_TEXT = 'Notebook changed since this was proposed.'
export function approveBlocked(approval: ApprovalView, guard?: EditGuard) {
  if (!guard || !cellTools.includes(approval.tool)) return null
  if (guard.drafts) return 'Save or discard your edits first.'
  const bound = approval.preview.notebook_revision
  if (typeof bound === 'number' && guard.revision !== bound) return STALE_TEXT
  return null
}
const textOf = (value: unknown) => typeof value === 'string' && value ? value : null

const callStates: Record<string, string> = {
  rejected: 'Not allowed', awaiting_approval: 'Waiting for approval', approved: 'Approved', denied: 'Denied', expired: 'Expired',
  executing: 'In progress', succeeded: 'Done', failed: 'Failed', uncertain: 'Outcome unknown', cancelled: 'Cancelled',
}
const runStates: Record<string, string> = {
  queued: 'Queued', running: 'Working…', waiting_for_approval: 'Waiting for your approval', cancelling: 'Stopping…',
  completed: 'Completed', failed: 'Failed', cancelled: 'Stopped', interrupted: 'Interrupted',
}

/** Roadmap proposal: plain text only (React escapes every value; no HTML is interpreted). */
function RoadmapPlan({ plan }: { plan: NonNullable<ReturnType<typeof roadmapPreview>> }) {
  return <div className="agent-plan">
    {plan.objective && <p className="agent-objective"><strong>Objective:</strong> {plan.objective}</p>}
    {plan.rationale && <p className="agent-purpose">{plan.rationale}</p>}
    {plan.tasks.length > 0 && <ol className="agent-plan-tasks" aria-label="Proposed tasks">{plan.tasks.map((task, index) => <li key={index}>
      <span className="agent-task-title">{task.title}</span>
      {task.status && task.status !== 'pending' && <small> · {task.status.replace('_', ' ')}</small>}
      {task.depends_on.length > 0 && <small className="agent-task-after"> after {task.depends_on.join(', ')}</small>}
      {task.acceptance_criteria.length > 0 && <ul className="agent-criteria">{task.acceptance_criteria.map((criterion, i) => <li key={i}>{criterion}</li>)}</ul>}
    </li>)}</ol>}
    {plan.removed.length > 0 && <p role="note" className="agent-warning">Removes {plan.removed.length === 1 ? 'task' : 'tasks'}: {plan.removed.join(', ')}</p>}
    {plan.revision !== null && <p className="agent-binding">Bound to roadmap revision {plan.revision}</p>}
  </div>
}

const activityText: Record<string, string> = {
  list_workspace: 'Looking for the dataset', read_notebook: 'Reading the notebook', ask_owner: 'Asking a question',
  propose_roadmap: 'Writing a plan', insert_code_cell: 'Writing a cell', replace_cell_source: 'Writing a cell',
  insert_markdown_cell: 'Writing a note', execute_cell: 'Running a cell', install_packages: 'Installing packages',
}

/** One faded line for the newest active notebook run. Null when nothing is running. */
export function activityLine(runs: RunView[]): string | null {
  const active = runs.filter(run => activeRunStates.includes(run.state))
  const run = active[active.length - 1]
  if (!run) return null
  const call = [...run.tool_calls].reverse().find(item => item.state === 'executing' || item.state === 'succeeded')
  return (call && (activityText[call.name] ?? toolLabels[call.name])) || 'Working'
}

/** Newest tool result that names a cell, so the canvas can follow it. */
export function linkedCell(runs: RunView[]): string | null {
  for (const run of [...runs].reverse()) {
    for (const call of [...run.tool_calls].reverse()) {
      if (typeof call.links?.cell_id === 'string') return call.links.cell_id
    }
  }
  return null
}

export function ApprovalCard({ approval, onDecided, guard }: { approval: ApprovalView; onDecided?: () => void; guard?: EditGuard }) {
  const title = approval.preview.title || 'Proposed action'
  const plan = roadmapPreview(approval.preview)
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [unknown, setUnknown] = useState(() => !!pendingAgent(scopes.decision(approval.id)))
  const [note, setNote] = useState(''), [directory, setDirectory] = useState('')
  const send = async (decision: 'approve' | 'deny' | 'repropose', changes = '') => {
    setBusy(true); setError('')
    try { await decide(approval, decision, changes); setUnknown(false); onDecided?.() }
    catch (e) { setUnknown(unknownOutcome(e)); setError(String(e instanceof Error ? e.message : e)) }
    finally { setBusy(false) }
  }
  const storedBody = pendingAgent(scopes.decision(approval.id))?.body
  const stored = storedBody?.decision as 'approve' | 'deny' | 'repropose' | undefined
  const storedChanges = typeof storedBody?.changes === 'string' ? storedBody.changes : ''
  const folder = textOf(approval.preview.folder) || textOf(approval.preview.parent_directory) || (approval.tool === 'create_project_notebook' ? 'the workspace root' : '')
  const pending = approval.state === 'pending'
  const blocked = pending ? approveBlocked(approval, guard) : null
  const reasonId = `approval-reason-${approval.id}`
  const before = textOf(approval.preview.before), source = textOf(approval.preview.source), explanation = textOf(approval.preview.explanation)
  const warning = textOf(approval.preview.warning), instructions = textOf(approval.preview.instructions)
  const environment = textOf(approval.preview.environment), scope = textOf(approval.preview.scope)
  const specs = Array.isArray(approval.preview.specs) ? approval.preview.specs.filter((item): item is string => typeof item === 'string' && item.length > 0) : []
  const criteria = !plan && Array.isArray(approval.preview.acceptance_criteria) ? approval.preview.acceptance_criteria.filter((c): c is string => typeof c === 'string') : []
  // Plans and cell changes take a correction. Request changes sends it back; nothing is saved.
  const correctable = !!plan || CELL_TOOLS.includes(approval.tool)
  return <section className="agent-approval" role="region" aria-label={`Approval: ${title}`}>
    <h3>{title}</h3>
    {approval.preview.purpose && <p className="agent-purpose">{approval.preview.purpose}</p>}
    {!!approval.preview.actions?.length && <ul className="agent-actions">{approval.preview.actions.map(action => <li key={action}>{action}</li>)}</ul>}
    {plan && <RoadmapPlan plan={plan} />}
    {plan && <p className="agent-binding">Libraries: {plan.packages.length ? plan.packages.join(', ') : 'none'}</p>}
    {specs.length > 0 && <ul className="agent-criteria" aria-label="Packages">{specs.map(spec => <li key={spec}><code>{spec}</code></li>)}</ul>}
    {(environment || scope) && <p className="agent-binding">{scope ?? 'Environment'}{environment ? ` · ${environment}` : ''}</p>}
    {explanation && <p className="agent-purpose">{explanation}</p>}
    {instructions && <p className="agent-purpose"><strong>Instructions:</strong> {instructions}</p>}
    {criteria.length > 0 && <ul className="agent-criteria" aria-label="Acceptance criteria">{criteria.map((c, i) => <li key={i}>{c}</li>)}</ul>}
    {before && <><p className="agent-code-label">Before</p><pre className="agent-code">{before}</pre></>}
    {source && <><p className="agent-code-label">{before ? 'After' : 'Source'}</p><pre className="agent-code">{source}</pre></>}
    {warning && <p role="note" className="agent-warning">{warning}</p>}
    {pending ? <>
      <p className="agent-expiry">Expires <time dateTime={new Date(approval.expires_at * 1000).toISOString()}>{new Date(approval.expires_at * 1000).toLocaleString(undefined, { timeStyle: 'short', dateStyle: 'short' })}</time></p>
      {correctable && <label className="agent-note">What should change<textarea value={note} maxLength={2000} onChange={event => setNote(event.target.value)} placeholder="Describe the correction" /></label>}
      {approval.tool === 'create_project_notebook' && <label className="agent-note">Folder<p className="agent-binding">Proposed: {folder}</p><input value={directory} maxLength={240} onChange={event => setDirectory(event.target.value)} placeholder="Another directory inside the workspace" aria-label="Directory inside the workspace" /></label>}
      {unknown && stored ? <p role="status" className="agent-warning">Your decision ({stored}) has an unknown outcome. <button type="button" disabled={busy} onClick={() => void send(stored, storedChanges)}>Retry</button></p>
        : <div className="agent-buttons"><button type="button" className="agent-approve" disabled={busy || !!blocked} aria-describedby={blocked ? reasonId : undefined} onClick={() => void send('approve', correctable ? '' : directory)}>Approve</button>{correctable && <button type="button" className="agent-request-changes" disabled={busy || !note.trim()} onClick={() => void send('approve', note)}>Request changes</button>}{blocked === STALE_TEXT && <button type="button" className="agent-repropose" disabled={busy} onClick={() => void send('repropose')}>Re-propose</button>}<button type="button" disabled={busy} onClick={() => void send('deny')}>Don't do this</button>{blocked && <span id={reasonId} className="agent-blocked">{blocked}</span>}</div>}
    </> : <p className="agent-decided">{approval.reason === 'stale_revision' ? 'Sent back to re-propose (notebook changed)' : ({ pending: '', approved: 'Approved', denied: 'Denied', expired: 'Expired before a decision', invalidated: 'No longer valid' } as const)[approval.state]}</p>}
    {error && <p role="alert" className="agent-error">{error}</p>}
  </section>
}

type PanelProps = { run: RunView; onChanged?: () => void; onRevealCell?: (cellId: string) => void; children?: RunView[]; guard?: EditGuard; quiet?: boolean
  /** Quiet panels only: renders the run's work log in place of the built-in "Worked on" list (the notebook thread). */
  workLog?: (run: RunView) => ReactNode }

/** A run's progress panel. Child runs render as siblings after the parent's <details>, so a
 * collapsed completed parent never hides an active child's approval card. */
export function AgentRunPanel({ run, onChanged, onRevealCell, children = [], guard, quiet = false, workLog }: PanelProps) {
  return <>
    <RunDetails run={run} onChanged={onChanged} onRevealCell={onRevealCell} guard={guard} quiet={quiet} workLog={workLog} />
    {children.map(child => <Fragment key={child.id}><RunDetails run={child} onChanged={onChanged} onRevealCell={onRevealCell} guard={guard} quiet={quiet} workLog={workLog} /></Fragment>)}
  </>
}

function RunDetails({ run, onChanged, onRevealCell, guard, quiet = false, workLog }: Omit<PanelProps, 'children'>) {
  const active = !terminalRunStates.includes(run.state) && run.state !== 'waiting_for_approval'
  const awaiting = run.approvals.some(approval => approval.state === 'pending')
  const [open, setOpen] = useState(active || awaiting)
  const [stopping, setStopping] = useState(false), [error, setError] = useState('')
  useEffect(() => { setOpen(active || awaiting) }, [active, awaiting])
  if (quiet) {
    const awaiting = run.approvals.some(approval => approval.state === 'pending')
    return <div data-run={run.id}>
      {awaiting && run.approvals.filter(approval => approval.state === 'pending').map(approval => <ApprovalCard key={approval.id} approval={approval} onDecided={onChanged} guard={guard} />)}
      {workLog ? workLog(run) : !!run.tool_calls.length && <details className="agent-worked"><summary>Worked on · {run.tool_calls.length} {run.tool_calls.length === 1 ? 'step' : 'steps'}</summary>
        <ul className="agent-calls">{run.tool_calls.map(call => <li key={call.id} data-state={call.state}><span>{toolLabels[call.name] ?? call.name}</span>{call.summary && <p className="tool-detail" title={call.summary}>{call.summary}</p>}</li>)}</ul>
      </details>}
      {run.state === 'failed' && run.error && <p role="alert" className="agent-error">{run.error}</p>}
    </div>
  }
  const done = terminalRunStates.includes(run.state)
  const actions = run.tool_calls.length
  const summary = run.state === 'completed' ? `Completed · ${actions} action${actions === 1 ? '' : 's'}` : runStates[run.state] ?? run.state
  const stop = async () => {
    setStopping(true); setError('')
    try { await cancelRun(run.id); onChanged?.() } catch (e) { setError(`Stopping has an unknown outcome: ${e instanceof Error ? e.message : String(e)}`) }
    finally { setStopping(false) }
  }
  return <details className={`agent-run state-${run.state}`} data-run={run.id} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{summary}</summary>
    {!!run.tool_calls.length && <ul className="agent-calls">{run.tool_calls.map(call => <li key={call.id} data-state={call.state}>
      <span>{toolLabels[call.name] ?? call.name}</span> <small>{call.status === 'conflict' && call.state === 'denied' ? 'Sent back: notebook changed' : callStates[call.state] ?? call.state}</small>
      {call.summary && call.state !== 'awaiting_approval' && <p>{call.summary}</p>}
      {onRevealCell && typeof call.links?.cell_id === 'string' && <button type="button" className="agent-reveal" onClick={() => onRevealCell(call.links!.cell_id as string)}>Show cell</button>}
    </li>)}</ul>}
    {run.approvals.filter(approval => approval.state === 'pending').map(approval => <ApprovalCard key={approval.id} approval={approval} onDecided={onChanged} guard={guard} />)}
    {run.state === 'failed' && run.error && <p role="alert" className="agent-error">{run.error}</p>}
    {run.state === 'interrupted' && <p className="agent-warning">The server restarted while an action was in progress and its outcome could not be verified, so it was not retried. Check the workspace before asking again.</p>}
    {!done && run.state !== 'cancelling' && <div className="agent-stop"><button type="button" disabled={stopping} onClick={() => void stop()}>Stop</button><small>Stopping ends future agent work only; it does not undo applied changes.</small></div>}
    {error && <p role="alert" className="agent-error">{error}</p>}
  </details>
}
