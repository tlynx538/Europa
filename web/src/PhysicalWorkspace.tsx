import { useEffect, useState } from 'react'
import { request } from './api'
import { Dashboard, type DashboardEntry } from './Dashboard'
import { useDashboardData } from './useDashboardData'
import { useWorkspaceOperations, workspaceChanged } from './workspaceCreate'
import type { Navigate } from './Navigation'

type Entry = { name: string; type: 'directory' | 'file'; modified: number; size: number | null; project_id?: string }
type Listing = { path: string; items: Entry[]; next_cursor: string | null }
/** The Files page for a workspace directory ('' is the root), optionally on its Running tab. */
export const workspaceUrl = (path: string, tab: 'files' | 'running' = 'files') => `/browse${path ? `?path=${encodeURIComponent(path)}` : ''}${tab === 'running' ? `${path ? '&' : '?'}view=running` : ''}`
const typeFor = (entry: Entry): DashboardEntry['kind'] => entry.type === 'directory' ? entry.project_id ? 'project' : 'folder' : entry.name.toLowerCase().endsWith('.ipynb') ? 'notebook' : entry.name.toLowerCase().endsWith('.py') ? 'python' : /\.(md|markdown)$/i.test(entry.name) ? 'markdown' : /\.(txt|csv|json|ya?ml|toml|ini|cfg|log|rst|sql|sh|js|ts|css|html|xml)$/i.test(entry.name) ? 'text' : 'file'

export function PhysicalWorkspace({ path, tab, navigate }: { path: string; tab: 'files' | 'running'; navigate: Navigate }) {
  const data = useDashboardData(tab === 'running')
  const [items, setItems] = useState<Entry[]>([]), [cursor, setCursor] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false), [loading, setLoading] = useState(true), [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const operations = useWorkspaceOperations(navigate, () => setRefresh(value => value + 1))
  useEffect(() => {
    let alive = true
    setLoading(true); setLoaded(false); setError(''); setItems([]); setCursor(null)
    void request<Listing>(`/workspace?path=${encodeURIComponent(path)}`).then(page => {
      if (alive) { setItems(page.items); setCursor(page.next_cursor); setLoaded(true) }
    }).catch(e => { if (alive) setError(String(e)) }).finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [path, refresh])
  // The Assistant created a project or stopped a runtime: list it again (useDashboardData refreshes the rest).
  useEffect(() => {
    const changed = () => setRefresh(value => value + 1)
    addEventListener(workspaceChanged, changed)
    return () => removeEventListener(workspaceChanged, changed)
  }, [])
  const open = (entry: DashboardEntry) => {
    const target = [path, entry.name].filter(Boolean).join('/')
    if (entry.kind === 'project' || entry.kind === 'folder') void navigate(workspaceUrl(target))
    else if (entry.kind === 'notebook') operations.start({ kind: 'open', path: target, operation_id: crypto.randomUUID() })
    else if (entry.kind === 'file') operations.setNotice('This file type is not supported by the text editor.')
    else void navigate(`/text?path=${encodeURIComponent(target)}`)
  }
  const more = async () => {
    if (!cursor || loading) return
    setLoading(true)
    try {
      const page = await request<Listing>(`/workspace?path=${encodeURIComponent(path)}&cursor=${encodeURIComponent(cursor)}`)
      setItems(previous => [...previous, ...page.items]); setCursor(page.next_cursor)
    } catch (e) { operations.setNotice(String(e)) } finally { setLoading(false) }
  }
  return <><Dashboard path={path ? path.split('/') : []} tab={tab} onTab={value => void navigate(workspaceUrl(path, value))} onHome={() => void navigate('/')} onDirectory={parts => void navigate(workspaceUrl(parts.join('/')))} onCatalog={value => void navigate(`/${value}`)}
    entries={items.map(entry => ({ name: entry.name, kind: typeFor(entry), modified: Number.isFinite(entry.modified) ? new Date(entry.modified * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }) : null, size: entry.size === null ? null : entry.size < 1024 ? `${entry.size} B` : `${(entry.size / 1024).toFixed(1)} KB` }))}
    sessions={data.sessions.map(item => ({ ...item, activity: item.last_activity === null ? null : new Date(item.last_activity * 1000).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' }), observedAt: item.observed_at }))} recents={data.recent.map(item => ({ ...item, openedAt: item.opened_at }))} recentError={data.recentError} onRecentMenu={data.refreshRecent}
    onSession={id => void navigate(`/notebooks/${id}`)} onRecent={id => void navigate(`/notebooks/${id}`)} sessionError={data.sessionError} sessionNotice={data.sessionNotice} onSessionsMore={data.next} onSessionsPrevious={data.previous} loading={tab === 'files' ? loading : data.loading} error={tab === 'files' ? error : undefined} onOpen={open}
    actionsDisabled={operations.busy || !!operations.pending || !loaded || !!error || loading}
    onRefresh={() => { data.refreshRecent(); if (tab === 'running') data.refreshSessions(); else setRefresh(value => value + 1) }} onMore={cursor ? () => void more() : undefined}
    notice={operations.status}
    onCreate={kind => operations.create(kind, path)} />
    {operations.dialog}
  </>
}
