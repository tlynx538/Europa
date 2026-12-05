import { useEffect, useRef, useState } from 'react'
import { ApiError, json, request } from './api'

export type InstalledPackage = { name: string; version: string; source: string }
export type InstallRecord = {
  id: string; env_id: string; operation_id: string; specs: string[]; state: string
  exit_code: number | null; output_tail: string; error: string | null; requested_by: string; notice?: string
}
export type PackageView = {
  env_id: string; scope: 'project' | 'workspace' | string; installed: InstalledPackage[]
  running: { id: string; state: string; specs: string[] }[]; history: InstallRecord[]; warning: string
}

const pendingKey = (notebookId: string) => `europa.packages.pending.${notebookId}`
const terminal = new Set(['succeeded', 'failed', 'uncertain'])

export function parseSpecs(value: string) {
  // Commas belong inside a specifier (`pandas>=2,<3`). Separate requirements with whitespace.
  return value.split(/\s+/).map(item => item.trim()).filter(Boolean)
}

function conflictNotebooks(error: unknown) {
  if (!(error instanceof ApiError) || error.status !== 409 || !error.detail || typeof error.detail !== 'object') return null
  const detail = error.detail as { notebooks?: unknown; installs?: unknown }
  const notebooks = Array.isArray(detail.notebooks) ? detail.notebooks.filter((id): id is string => typeof id === 'string') : []
  const installs = Array.isArray(detail.installs) ? detail.installs : []
  return { notebooks, installs }
}

/** Owner Packages dialog (Kernel → Packages…). Works with agents disabled. */
export function PackagesDialog({ notebookId, onClose }: { notebookId: string; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [view, setView] = useState<PackageView | null>(null)
  const [unsupported, setUnsupported] = useState('')
  const [error, setError] = useState('')
  const [specs, setSpecs] = useState('')
  const [record, setRecord] = useState<InstallRecord | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const node = dialog.current
    if (!node || node.open) return
    try { node.showModal() } catch { /* jsdom without modal dialogs */ }
    if (!node.open) node.open = true
  }, [])

  useEffect(() => {
    let live = true
    const load = async () => {
      try {
        const body = await request<PackageView>(`/notebooks/${notebookId}/packages`, { timeout: 70_000 })
        if (!live) return
        setView(body)
        setUnsupported('')
        const active = body.running[0]
        if (active) setRecord(await request<InstallRecord>(`/package-installs/${active.id}`))
      } catch (e) {
        if (!live) return
        if (e instanceof ApiError && e.status === 501) { setUnsupported(e.message); setView(null) }
        else setError(e instanceof Error ? e.message : String(e))
      }
    }
    void load()
    return () => { live = false }
  }, [notebookId])

  useEffect(() => {
    if (!record || terminal.has(record.state)) return
    let live = true
    const poll = () => {
      void request<InstallRecord>(`/package-installs/${record.id}`).then(next => { if (live) setRecord(next) }).catch(e => { if (live) setError(e instanceof Error ? e.message : String(e)) })
    }
    poll()
    const timer = setInterval(poll, 1000)
    return () => { live = false; clearInterval(timer) }
  }, [record])

  const install = async () => {
    const parsed = parseSpecs(specs)
    if (!parsed.length) { setError('Enter one package requirement.'); return }
    setBusy(true); setError('')
    const key = pendingKey(notebookId)
    let operation = sessionStorage.getItem(key)
    if (!operation) { operation = crypto.randomUUID(); sessionStorage.setItem(key, operation) }
    try {
      const accepted = await request<InstallRecord>(`/notebooks/${notebookId}/packages`, json('POST', { operation_id: operation, specs: parsed }))
      setRecord(accepted)
      if (terminal.has(accepted.state)) sessionStorage.removeItem(key)
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500 && e.status !== 409) sessionStorage.removeItem(key)
      setError(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  useEffect(() => {
    if (record && terminal.has(record.state)) sessionStorage.removeItem(pendingKey(notebookId))
  }, [record, notebookId])

  const reset = async () => {
    if (!confirm('Delete this project environment? Installed packages are removed. The next kernel start creates a new environment.')) return
    setBusy(true); setError('')
    try {
      await request(`/notebooks/${notebookId}/environment/reset`, json('POST', {}))
      setView(view ? { ...view, installed: view.installed.filter(item => item.source !== 'environment'), history: view.history } : view)
      setRecord(null)
      setError('')
      const body = await request<PackageView>(`/notebooks/${notebookId}/packages`, { timeout: 70_000 })
      setView(body)
    } catch (e) {
      const conflict = conflictNotebooks(e)
      if (conflict) {
        const notebooks = conflict.notebooks.length ? ` Notebooks with a live runtime: ${conflict.notebooks.join(', ')}.` : ''
        const installs = conflict.installs.length ? ' A package install is still running.' : ''
        setError(`${e instanceof Error ? e.message : 'Environment is in use.'}${notebooks}${installs}`)
      } else setError(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const scope = view?.scope === 'workspace' ? 'shared workspace environment' : 'project environment'
  return <dialog ref={dialog} className="editor-dialog packages-dialog" aria-label="Packages" onClose={onClose} onCancel={onClose}>
    <h2>Packages</h2>
    {unsupported ? <p role="status">{unsupported}</p> : <>
      {view && <p className="packages-scope">{scope} <code>{view.env_id}</code></p>}
      {view && <p role="note" className="packages-warning">{view.warning}</p>}
      {view && <table className="packages-table"><caption>Installed packages</caption><thead><tr><th>Package</th><th>Version</th><th>Source</th></tr></thead>
        <tbody>{view.installed.length ? view.installed.map(item => <tr key={`${item.source}-${item.name}`}><td>{item.name}</td><td>{item.version}</td><td>{item.source}</td></tr>) : <tr><td colSpan={3}>No packages listed yet. The environment is created on the first install or kernel start.</td></tr>}</tbody></table>}
      {!unsupported && <form onSubmit={event => { event.preventDefault(); void install() }}>
        <label htmlFor="package-specs">Requirements <input id="package-specs" value={specs} disabled={busy || (!!record && !terminal.has(record.state))} onChange={event => setSpecs(event.target.value)} placeholder="pandas>=2,&lt;3 numpy" autoComplete="off" /></label>
        <button type="submit" disabled={busy || (!!record && !terminal.has(record.state))}>Install</button>
      </form>}
      {record && <section aria-label="Install status"><p role="status">Install {record.state}{record.notice ? ` — ${record.notice}` : ''}{record.error ? ` — ${record.error}` : ''}</p>
        {record.output_tail && <pre className="packages-output">{record.output_tail}</pre>}</section>}
      {view && view.history.filter(item => item.id !== record?.id).slice(0, 5).map(item => <p key={item.id} className="packages-history">{item.specs.join(', ')} · {item.state}{item.notice ? ` — ${item.notice}` : ''}</p>)}
      <button type="button" disabled={busy || (!!record && !terminal.has(record.state))} onClick={() => void reset()}>Reset project environment</button>
    </>}
    {error && <p role="alert">{error}</p>}
    <button type="button" onClick={() => { dialog.current?.close(); onClose() }}>Close</button>
  </dialog>
}
