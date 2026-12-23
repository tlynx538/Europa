import { useState } from 'react'
import { ProfileMenu, useProfile } from './Login'
import { AssistantSettingsDialog, useAgentStatus } from './AssistantSettings'
import { isDark, setTheme, useTheme } from './theme'
import { workspaceUrl } from './PhysicalWorkspace'
import { useDashboardData, type RecentNotebook } from './useDashboardData'
import { useWorkspaceOperations } from './workspaceCreate'
import type { Navigate } from './Navigation'
import './userhome.css'

export type RecentProject = { path: string; title: string; openedAt: number }
const LIMIT = 6

export function recentProjects(recent: RecentNotebook[]): RecentProject[] {
  const projects = new Map<string, RecentProject>()
  for (const item of recent) {
    if (!item.project) continue
    const known = projects.get(item.project.path)
    if (!known || known.openedAt < item.opened_at) projects.set(item.project.path, { path: item.project.path, title: item.project.path.split('/').at(-1)!, openedAt: item.opened_at })
  }
  return [...projects.values()].sort((a, b) => b.openedAt - a.openedAt).slice(0, LIMIT)
}

const ICONS = {
  project: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5zM12 10.5v5M9.5 13h5',
  notebook: 'M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h5',
  files: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z',
  library: 'M5 4h4v16H5zM10 4h4v16h-4zM15.5 4.5l3.8 1 -3.9 15-3.8-1',
  folder: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5zM8 12h8',
  plan: 'M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8zM18 15l.8 2.2L21 18l-2.2.8L18 21l-.8-2.2L15 18l2.2-.8z',
  correct: 'M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4',
  assistant: 'M12 3.5l1.9 4.6 4.6 1.9-4.6 1.9L12 16.5l-1.9-4.6L5.5 10l4.6-1.9zM18.5 15.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z',
  people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM3 20c0-3.3 2.7-6 6-6s6 2.7 6 6M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14.3c1.8.9 3 2.7 3 4.7',
} as const
const Icon = ({ name }: { name: keyof typeof ICONS }) => <svg viewBox="0 0 24 24" aria-hidden="true"><path d={ICONS[name]} /></svg>

const NEWS: { icon: keyof typeof ICONS; title: string; text: string }[] = [
  { icon: 'plan', title: 'The Assistant plans with your approval', text: 'Ask for an analysis and it proposes a plan first. Nothing runs until you approve it.' },
  { icon: 'correct', title: 'Correct work while it runs', text: 'Send a message mid-run to change the plan, or attach a cell and say what to fix.' },
  { icon: 'people', title: 'Each person has their own files', text: 'Profiles keep projects and notebooks separate. Sign in to see only your own work.' },
  { icon: 'folder', title: 'Your work lives in your folders', text: 'Projects and notebooks are ordinary files in your workspace. Find them anytime in Files.' },
]

const greeting = (hour: number) => hour < 5 ? 'Good evening' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening'

export function UserHome({ navigate }: { navigate: Navigate }) {
  const profile = useProfile()?.profile
  const data = useDashboardData(false)
  const operations = useWorkspaceOperations(navigate, operation => void navigate(workspaceUrl(operation.path)))
  const projects = recentProjects(data.recent)
  const notebooks = data.recent.slice(0, LIMIT)
  const creating = operations.busy || !!operations.pending
  const hello = greeting(new Date().getHours())
  // "vinayak-jaiwant-mooliyil" greets as "Vinayak": usernames are handles, the greeting wants a name.
  const handle = profile?.username.split(/[-_.]/)[0] ?? ''
  const name = handle.charAt(0).toUpperCase() + handle.slice(1)
  const dark = isDark(useTheme())
  const assistantOff = useAgentStatus()?.enabled === false
  const [settingUp, setSettingUp] = useState(false)

  return <div className="dashboard user-home">
    <header className="dashboard-header"><div>
      <a href="/" className="notebook-wordmark dashboard-wordmark" aria-current="page" onClick={event => event.preventDefault()}>Europa</a>
      <span className="dashboard-header-actions">
        <button type="button" className="user-home-theme" aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'} title={dark ? 'Light mode' : 'Dark mode'} onClick={() => setTheme(dark ? 'light' : 'dark')}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d={dark ? 'M12 4V2M12 22v-2M4 12H2M22 12h-2M5.6 5.6 4.2 4.2M19.8 19.8l-1.4-1.4M5.6 18.4l-1.4 1.4M19.8 4.2l-1.4 1.4M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z' : 'M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z'} /></svg>
        </button>
        <a href={workspaceUrl('')} className="user-home-files" onClick={event => { event.preventDefault(); void navigate(workspaceUrl('')) }}>Files</a>
        <ProfileMenu />
      </span>
    </div></header>
    <main className="user-home-main" aria-labelledby="user-home-title">
      <h1 id="user-home-title">{name ? `${hello}, ${name}` : hello}</h1>
      <p className="user-home-lede">Pick up where you left off, or start something new.</p>
      <div className="user-home-grid">
        <div>
          <section className="user-home-section" aria-labelledby="user-home-start">
            <h2 id="user-home-start">Start</h2>
            <ul className="user-home-list">
              <li><button className="user-home-action" disabled={creating} onClick={() => operations.create('project', '')}><Icon name="project" />New project…</button></li>
              <li><button className="user-home-action" disabled={creating} onClick={() => operations.create('notebook', '')}><Icon name="notebook" />New notebook…</button></li>
              <li><button className="user-home-action" onClick={() => void navigate(workspaceUrl(''))}><Icon name="files" />Open files</button></li>
              <li><button className="user-home-action" onClick={() => void navigate('/notebooks')}><Icon name="library" />Browse notebooks</button></li>
              {assistantOff && <li><button className="user-home-action" onClick={() => setSettingUp(true)}><Icon name="assistant" />Set up the Assistant…</button></li>}
            </ul>
            <div className="user-home-status">{operations.status}</div>
          </section>
          <section className="user-home-section" aria-labelledby="user-home-recent">
            <h2 id="user-home-recent">Recent</h2>
            {!data.recentLoaded ? <p role="status" className="user-home-muted">Loading recent work…</p>
              : data.recentError ? <p className="user-home-muted">Recent work is unavailable right now. <button className="user-home-link" onClick={data.refreshRecent}>Try again</button></p>
              : !notebooks.length ? <div className="user-home-empty">
                <p>Nothing here yet. Projects and notebooks you open will show up here.</p>
                <button className="login-primary" disabled={creating} onClick={() => operations.create('project', '')}>New project…</button>
              </div>
              : <>
                {projects.length > 0 && <>
                  <h3 className="user-home-subhead">Projects</h3>
                  <ul className="user-home-list" aria-label="Recent projects">{projects.map(project => <li key={project.path}>
                    <button className="user-home-item" title={project.path} onClick={() => void navigate(workspaceUrl(project.path))}>
                      <Icon name="files" /><span><span className="user-home-title">{project.title}</span>{' '}<small>{['Files', ...project.path.split('/').slice(0, -1)].join(' / ')}</small></span>
                    </button>
                  </li>)}</ul>
                </>}
                <h3 className="user-home-subhead">Notebooks</h3>
                <ul className="user-home-list" aria-label="Recent notebooks">{notebooks.map(notebook => <li key={notebook.id}>
                  <button className="user-home-item" disabled={!notebook.available} title={notebook.available ? undefined : 'This notebook is no longer available'} onClick={() => void navigate(`/notebooks/${notebook.id}`)}>
                    <Icon name="notebook" /><span><span className="user-home-title">{notebook.title}</span>{' '}<small>{notebook.location}</small></span>
                  </button>
                </li>)}</ul>
              </>}
          </section>
        </div>
        <aside className="user-home-section user-home-news" aria-labelledby="user-home-news">
          <h2 id="user-home-news">What's new</h2>
          <ul>{NEWS.map(item => <li key={item.title}><Icon name={item.icon} /><h3>{item.title}</h3><p>{item.text}</p></li>)}</ul>
        </aside>
      </div>
    </main>
    {operations.dialog}
    <AssistantSettingsDialog open={settingUp} onClose={() => setSettingUp(false)} />
  </div>
}
