import { useRef, useState } from 'react'
import { json, request } from './api'
import type { Navigate } from './Navigation'
import './dashboard.css'

export type CreateKind = 'notebook' | 'project' | 'folder' | 'text'
/** One journaled workspace mutation. It is stored before it is sent, so a retry replays the exact operation_id. */
export type Operation = { kind: CreateKind | 'open'; path: string; operation_id: string }

/** Window event: something outside the Files page (the Assistant) changed files or runtimes. */
export const workspaceChanged = 'europa:workspace-changed'
const pendingKey = 'europa.dashboard.operation'
const endpoints: Record<Operation['kind'], string> = { notebook: 'notebooks', open: 'notebooks/open', project: 'projects', folder: 'folders', text: 'files' }

function pendingOperation(): Operation | null {
  try { return JSON.parse(localStorage.getItem(pendingKey) ?? 'null') } catch { return null }
}

/** Create or open workspace items through the journaled endpoints, with the shared name dialog.
 * A result with a notebook opens it; any other success calls `onApplied`. */
export function useWorkspaceOperations(navigate: Navigate, onApplied: (operation: Operation) => void) {
  const [busy, setBusy] = useState(false), [pending, setPending] = useState(pendingOperation), [notice, setNotice] = useState('')
  const [kind, setKind] = useState<CreateKind>('notebook'), [folder, setFolder] = useState(''), [name, setName] = useState('')
  const dialog = useRef<HTMLDialogElement>(null), lock = useRef(false)
  const applied = useRef(onApplied); applied.current = onApplied

  const perform = async (operation: Operation) => {
    if (lock.current) return
    lock.current = true; setBusy(true); setNotice('')
    try {
      const result = await request<{ notebook_id?: string }>(`/workspace/${endpoints[operation.kind]}`, json('POST', { path: operation.path, operation_id: operation.operation_id }))
      localStorage.removeItem(pendingKey); setPending(null)
      dialog.current?.close()
      if (result.notebook_id) {
        if (!await navigate(`/notebooks/${result.notebook_id}`)) setNotice('Notebook saved but the editor could not open. Open it from its directory; do not create it again.')
      } else applied.current(operation)
    } catch (e) { setNotice(`Operation requires review or exact replay: ${String(e)}`) }
    finally { lock.current = false; setBusy(false) }
  }
  const start = (operation: Operation) => {
    if (pendingOperation() || lock.current || localStorage.getItem('europa.workspace.create.pending') || localStorage.getItem('europa.workspace.pending')) { setNotice('Resolve the pending workspace operation before creating or associating another file.'); return }
    try { localStorage.setItem(pendingKey, JSON.stringify(operation)); setPending(operation); void perform(operation) }
    catch { setNotice('Browser operation storage unavailable. No request was sent.') }
  }
  /** Ask for a name, then create `kind` inside `folder` ('' is the workspace root). */
  const create = (value: CreateKind, inFolder: string) => { setKind(value); setFolder(inFolder); setName(''); setNotice(''); dialog.current?.showModal() }

  const status = <>
    {notice && <p role="alert">{notice}</p>}
    {pending && <p role="status">Pending {pending.kind}: {pending.path}. <button disabled={busy} onClick={() => void perform(pending)}>Retry exact operation</button></p>}
  </>
  const nameDialog = <dialog ref={dialog} className="dashboard-dialog" aria-labelledby="workspace-create-title"><form onSubmit={event => {
    event.preventDefault()
    let value = name.trim()
    if (!value || value.startsWith('.') || /[/\\]/.test(value)) { setNotice('Choose a plain file or folder name.'); return }
    if (kind === 'notebook' && !value.toLowerCase().endsWith('.ipynb')) value += '.ipynb'
    if (kind === 'text' && value.toLowerCase().endsWith('.ipynb')) { setNotice('Use New Notebook to create .ipynb files.'); return }
    start({ kind, path: [folder, value].filter(Boolean).join('/'), operation_id: crypto.randomUUID() })
  }}><h2 id="workspace-create-title">New {kind === 'text' ? 'text file' : kind}</h2><p>Files{folder ? ` / ${folder.split('/').join(' / ')}` : ''}</p><label>Name<input autoFocus required value={name} disabled={busy || !!pending} onChange={event => setName(event.target.value)} /></label>{notice && <p role="alert">{notice}</p>}<button type="button" onClick={() => dialog.current?.close()}>Cancel</button> <button type="submit" disabled={busy || !!pending}>Create</button></form></dialog>

  return { busy, pending, start, create, setNotice, status, dialog: nameDialog }
}
