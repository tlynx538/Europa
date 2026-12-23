import { useEffect, useRef, useState } from 'react'
import { request } from './api'
import { ASSISTANT_CHANGED, type AssistantSettings } from './agentApi'
import { AssistantSettingsForm } from './AssistantSettings'

const POINTS = [
  { title: 'Notebooks in your folders', text: 'Projects and notebooks are ordinary files in folders on this computer.', icon: 'M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z' },
  { title: 'An Assistant that asks first', text: 'It plans with you and starts work only after you approve.', icon: 'M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8zM18 15l.8 2.2L21 18l-2.2.8L18 21l-.8-2.2L15 18l2.2-.8z' },
  { title: 'Everything stays here', text: 'Your work stays on this computer. Only a hosted model you choose sees what the Assistant reads.', icon: 'M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6zM9 12l2 2 4-4' },
]
const OFF = 'The Assistant is off. Turn it on anytime from your account menu → Assistant settings…'

/** What the Finish step says about the Assistant after step 2. */
function outcome(settings: AssistantSettings | null) {
  if (!settings?.enabled || !settings.active) return OFF
  return settings.active.provider === 'demo' ? 'Practice mode is on.' : `The Assistant is on with ${settings.active.model}.`
}

/** First-run setup, once per account: Welcome → Assistant → Finish, then User Home. */
export function Onboarding({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [result, setResult] = useState<AssistantSettings | null>(null)
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [step])
  const finish = async (changed: boolean) => {
    setBusy(true); setError('')
    try {
      await request('/auth/onboarded', { method: 'POST' })
      if (changed) window.dispatchEvent(new Event(ASSISTANT_CHANGED))
      history.replaceState(null, '', '/')
      onDone()
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); setBusy(false) }
  }
  const go = (next: 1 | 2 | 3) => { setError(''); setStep(next) }
  const continueWith = (settings: AssistantSettings) => { setResult(settings); go(3) }
  const title = step === 1 ? 'Welcome to Europa' : step === 2 ? 'Set up the Assistant' : 'You are all set'
  return <section className="onboarding" aria-labelledby="onboarding-title">
    <div className="onboarding-progress">
      <p>Step {step} of 3</p>
      <ol aria-hidden="true">{[1, 2, 3].map(n => <li key={n} data-active={n === step || undefined} data-done={n < step || undefined} />)}</ol>
    </div>
    {step > 1 && <button type="button" className="login-back" disabled={busy} onClick={() => go(step === 3 ? 2 : 1)}>← Back</button>}
    <h1 id="onboarding-title" ref={heading} tabIndex={-1}>{title}</h1>
    {step === 1 && <>
      <p className="welcome-promise">Explore your data in notebooks you can read, run and trust. Here is what to expect.</p>
      <ul className="welcome-features onboarding-points">
        {POINTS.map(point => <li key={point.title}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d={point.icon} /></svg>
          <h2>{point.title}</h2>
          <p>{point.text}</p>
        </li>)}
      </ul>
      <div className="welcome-actions">
        <button type="button" className="login-primary" disabled={busy} onClick={() => go(2)}>Continue</button>
        <button type="button" disabled={busy} onClick={() => void finish(false)}>Skip setup</button>
      </div>
    </>}
    {step === 2 && <>
      <p className="welcome-promise">The Assistant is optional. Pick a model now, try practice mode, or leave it off. You can change this anytime from your account menu → Assistant settings…</p>
      <div className="onboarding-form">
        <AssistantSettingsForm submitLabel="Save and continue" onSaved={continueWith}
          actions={({ busy: saving, settings, save }) => <>
            <button type="button" disabled={saving} onClick={() => void save({ provider: 'demo', model: '', base_url: '', api_key: null })}>Use practice mode</button>
            <button type="button" className="login-link" disabled={saving} onClick={() => continueWith(settings)}>Skip for now</button>
          </>} />
      </div>
    </>}
    {step === 3 && <>
      <p className="welcome-promise" role="status">{outcome(result)}</p>
      <p className="welcome-note">Home is where you start projects, open notebooks and pick up recent work.</p>
      <div className="welcome-actions">
        <button type="button" className="login-primary" disabled={busy} onClick={() => void finish(true)}>Go to Home</button>
      </div>
    </>}
    {error && <p role="alert" className="onboarding-error">{error}</p>}
  </section>
}
