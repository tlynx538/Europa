import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ASSISTANT_CHANGED, agentStatus, assistantSettings, demoLabel, saveAssistantSettings, type AgentStatus, type AssistantField, type AssistantProvider, type AssistantSettings, type AssistantSettingsBody } from './agentApi'

const message = (error: unknown) => error instanceof Error ? error.message : String(error)
const LOCKED = 'Set on this computer by an environment variable'
const CHOICES: { value: AssistantProvider; label: string; text: string }[] = [
  { value: 'off', label: 'Off', text: 'No Assistant. Notebooks work as usual.' },
  { value: 'demo', label: 'Practice (no model)', text: 'Try the flow with a scripted helper. No key, and nothing leaves this computer.' },
  { value: 'openrouter', label: 'OpenRouter', text: 'Many hosted models with one OpenRouter key.' },
  { value: 'openai', label: 'OpenAI or compatible', text: 'OpenAI, another service with the same API, or a model server on this computer.' },
]
const DEFAULT_URL: Partial<Record<AssistantProvider, string>> = { openrouter: 'https://openrouter.ai/api/v1', openai: 'https://api.openai.com/v1' }

/** "On · <model>" or "Off · <reason>". */
export function assistantSummary(settings: Pick<AssistantSettings, 'enabled' | 'reason' | 'active'>) {
  if (settings.enabled && settings.active) return `On · ${settings.active.provider === 'demo' ? demoLabel : settings.active.model}`
  return `Off · ${settings.reason ?? 'Not set up yet'}`
}

/** The signed-in account's Assistant status, re-read whenever its settings change. */
export function useAgentStatus(): AgentStatus | null {
  const [status, setStatus] = useState<AgentStatus | null>(null)
  useEffect(() => {
    let alive = true, latest = 0
    const load = () => {
      const call = ++latest
      agentStatus().then(value => { if (alive && call === latest) setStatus(value) }).catch(() => { /* unavailable: keep what we had */ })
    }
    load()
    window.addEventListener(ASSISTANT_CHANGED, load)
    return () => { alive = false; window.removeEventListener(ASSISTANT_CHANGED, load) }
  }, [])
  return status
}

export type FormControls = { busy: boolean; settings: AssistantSettings; save: (body: AssistantSettingsBody) => Promise<void> }

/** Loads and edits this account's Assistant settings. The key is never prefilled: blank keeps the
 * saved one. `actions` renders extra buttons beside the submit button and can save other values. */
export function AssistantSettingsForm({ submitLabel, onSaved, actions, note, autoFocus = false }: {
  submitLabel: string; onSaved: (settings: AssistantSettings) => void; actions?: (controls: FormControls) => ReactNode; note?: ReactNode; autoFocus?: boolean
}) {
  const [settings, setSettings] = useState<AssistantSettings | null>(null), [loadError, setLoadError] = useState('')
  const [provider, setProvider] = useState<AssistantProvider>('off'), [model, setModel] = useState(''), [baseUrl, setBaseUrl] = useState('')
  const [key, setKey] = useState(''), [removing, setRemoving] = useState(false)
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const id = useId(), first = useRef<HTMLInputElement>(null)
  useEffect(() => {
    let alive = true
    assistantSettings().then(value => {
      if (!alive) return
      setSettings(value); setProvider(value.provider); setModel(value.model); setBaseUrl(value.base_url)
    }).catch(e => { if (alive) setLoadError(message(e)) })
    return () => { alive = false }
  }, [])
  useEffect(() => { if (settings && autoFocus) first.current?.focus() }, [settings, autoFocus])
  if (loadError) return <p role="alert" className="assistant-settings-error">Assistant settings are unavailable: {loadError}</p>
  if (!settings) return <p role="status" className="assistant-settings-status">Loading Assistant settings…</p>
  const locked = (field: AssistantField) => settings.locked.includes(field)
  const save = async (body: AssistantSettingsBody) => {
    setBusy(true); setError('')
    try {
      const saved = await saveAssistantSettings(body)
      setSettings(saved); setKey(''); setRemoving(false)
      onSaved(saved)
    } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    void save({ provider, model: model.trim(), base_url: baseUrl.trim(), api_key: removing ? '' : key.trim() || null })
  }
  const lockNote = (field: AssistantField) => locked(field) && <small className="assistant-settings-locked">{LOCKED}</small>
  const hosted = provider === 'openrouter' || provider === 'openai'
  return <form className="assistant-settings" onSubmit={submit} aria-busy={busy}>
    <p className="assistant-settings-status" role="status">{assistantSummary(settings)}</p>
    <fieldset className="assistant-settings-choices">
      <legend>Assistant</legend>
      {CHOICES.map((choice, index) => <label key={choice.value} className="assistant-choice">
        <input ref={index === 0 ? first : undefined} type="radio" name={`${id}-provider`} value={choice.value} checked={provider === choice.value} disabled={busy || locked('provider')} onChange={() => setProvider(choice.value)} />
        <span><strong>{choice.label}</strong><small>{choice.text}</small></span>
      </label>)}
      {lockNote('provider')}
    </fieldset>
    {hosted && <div className="assistant-settings-fields">
      <label>Model<input value={model} maxLength={200} disabled={busy || locked('model')} placeholder="The model id your provider lists" autoComplete="off" spellCheck={false} onChange={event => setModel(event.target.value)} /></label>
      {lockNote('model')}
      <label><span>Base URL <span className="assistant-settings-optional">(optional)</span></span>
        <input value={baseUrl} maxLength={500} disabled={busy || locked('base_url')} placeholder={DEFAULT_URL[provider]} autoComplete="off" spellCheck={false} aria-describedby={`${id}-url-hint`} onChange={event => setBaseUrl(event.target.value)} />
      </label>
      {lockNote('base_url') || <small id={`${id}-url-hint`} className="assistant-settings-hint">Use http:// only for a model server on this computer, such as http://127.0.0.1:11434/v1</small>}
      <label>API key
        <input type="password" autoComplete="off" value={key} maxLength={500} disabled={busy || removing || locked('api_key')} spellCheck={false}
          placeholder={settings.has_key ? 'Saved. Leave blank to keep it' : provider === 'openai' ? 'Not needed for most servers on this computer' : undefined}
          onChange={event => setKey(event.target.value)} />
      </label>
      {lockNote('api_key')}
      {settings.has_key && !locked('api_key') && (removing
        ? <p className="assistant-settings-hint">The saved key will be removed when you save. <button type="button" className="login-link" onClick={() => setRemoving(false)}>Keep it</button></p>
        : <button type="button" className="assistant-settings-remove" disabled={busy} onClick={() => { setKey(''); setRemoving(true) }}>Remove saved key</button>)}
    </div>}
    {error && <p role="alert" className="assistant-settings-error">{error}</p>}
    <div className="assistant-settings-actions">
      <button type="submit" className="login-primary" disabled={busy}>{busy ? 'Saving…' : submitLabel}</button>
      {actions?.({ busy, settings, save })}
    </div>
    {note && <p className="assistant-settings-note">{note}</p>}
  </form>
}

/** Account menu → Assistant settings…: the form in a modal dialog. */
export function AssistantSettingsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => { if (open) ref.current?.showModal(); else if (ref.current?.open) ref.current.close() }, [open])
  return <dialog ref={ref} className="project-settings-dialog assistant-settings-dialog" aria-labelledby="assistant-settings-title" onClose={onClose}>
    <div className="settings-heading">
      <div><p className="settings-eyebrow">Your account</p><h2 id="assistant-settings-title">Assistant settings</h2></div>
      <button type="button" onClick={onClose}>Close</button>
    </div>
    {open && <AssistantSettingsForm submitLabel="Save" autoFocus note="Saving restarts the Assistant. Work in progress stops."
      onSaved={() => { window.dispatchEvent(new Event(ASSISTANT_CHANGED)); onClose() }}
      actions={({ busy }) => <button type="button" disabled={busy} onClick={onClose}>Cancel</button>} />}
  </dialog>
}
