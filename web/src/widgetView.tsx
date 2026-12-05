import { useEffect, useMemo, useRef, useState } from 'react'

// A coordinator cell can display ipywidgets only as a text repr plus a model id.
// This view rebuilds the controls from the cell source (the owner's own code) and,
// when that source is a sine/cosine of slider parameters, draws the curve in the page.
// It does not execute notebook JavaScript.

export type SliderControl = { kind: 'slider'; name: string; description: string; value: number; min: number; max: number; step: number }
export type ToggleControl = { kind: 'toggle'; name: string; description: string; value: string; options: string[] }
export type Control = SliderControl | ToggleControl
export type WavePlot = { amplitude: string; frequency: string; phase: string; shape: string }

const CALL = /(\w+)\s*=\s*widgets\.(FloatSlider|IntSlider|ToggleButtons|Dropdown)\s*\(/g

function parseNumber(raw: string): number | null {
  const text = raw.trim().replace(/\s+/g, '')
  if (text === 'np.pi' || text === 'math.pi') return Math.PI
  if (text === '-np.pi' || text === '-math.pi') return -Math.PI
  const scaled = text.match(/^(-?\d+(?:\.\d+)?)(?:\*np\.pi|\*math\.pi)$/)
  if (scaled) return Number(scaled[1]) * Math.PI
  return /^-?\d+(?:\.\d+)?$/.test(text) ? Number(text) : null
}

function callBody(source: string, open: number): string | null {
  let depth = 0
  for (let i = open; i < source.length; i++) {
    if (source[i] === '(') depth += 1
    else if (source[i] === ')') {
      depth -= 1
      if (depth === 0) return source.slice(open + 1, i)
    }
  }
  return null
}

function field(body: string, name: string): string | null {
  const matched = body.match(new RegExp(`(?:^|,|\\n)\\s*${name}\\s*=\\s*`))
  if (!matched || matched.index == null) return null
  const rest = body.slice(matched.index + matched[0].length)
  const pairs: Record<string, string> = { '[': ']', '(': ')', '{': '}' }
  if (pairs[rest[0]]) {
    let depth = 0
    for (let i = 0; i < rest.length; i++) {
      if (rest[i] === rest[0]) depth += 1
      else if (rest[i] === pairs[rest[0]]) {
        depth -= 1
        if (depth === 0) return rest.slice(0, i + 1)
      }
    }
    return null
  }
  const end = rest.search(/,|\n/)
  return (end < 0 ? rest : rest.slice(0, end)).trim()
}

function quoted(value: string | null): string | null {
  if (!value) return null
  const matched = value.match(/^(['"])(.*)\1$/)
  return matched ? matched[2] : null
}

function optionsOf(value: string | null): string[] {
  if (!value) return []
  return [...value.matchAll(/['"]([^'"]+)['"]/g)].map(item => item[1])
}

export function parseControls(source: string): Control[] {
  const controls: Control[] = []
  for (const found of source.matchAll(CALL)) {
    const open = (found.index ?? 0) + found[0].length - 1
    const body = callBody(source, open)
    if (body == null) continue
    const description = quoted(field(body, 'description')) ?? found[1].replaceAll('_', ' ')
    if (found[2] === 'FloatSlider' || found[2] === 'IntSlider') {
      const value = parseNumber(field(body, 'value') ?? '')
      const min = parseNumber(field(body, 'min') ?? '')
      const max = parseNumber(field(body, 'max') ?? '')
      const step = parseNumber(field(body, 'step') ?? '') ?? (found[2] === 'IntSlider' ? 1 : 0.1)
      if (value == null || min == null || max == null || !(max > min)) continue
      controls.push({ kind: 'slider', name: found[1], description, value, min, max, step })
    } else {
      const options = optionsOf(field(body, 'options'))
      const value = quoted(field(body, 'value')) ?? options[0]
      if (!options.length || !value) continue
      controls.push({ kind: 'toggle', name: found[1], description, value, options })
    }
  }
  return controls
}

export function parseWave(source: string, controls: Control[]): WavePlot | null {
  const interactive = source.match(/widgets\.interactive_output\s*\(\s*(\w+)\s*,\s*\{([^}]*)\}/)
  if (!interactive) return null
  const mapping = new Map([...interactive[2].matchAll(/['"](\w+)['"]\s*:\s*(\w+)/g)].map(item => [item[1], item[2]]))
  const sine = source.match(/(\w+)\s*\*\s*np\.sin\(\s*(\w+)\s*\*\s*x\s*\+\s*(\w+)\s*\)/)
  const cosine = source.match(/(\w+)\s*\*\s*np\.cos\(\s*(\w+)\s*\*\s*x\s*\+\s*(\w+)\s*\)/)
  const expression = sine ?? cosine
  if (!expression) return null
  const control = (parameter: string) => mapping.get(parameter) ?? ''
  const amplitude = control(expression[1])
  const frequency = control(expression[2])
  const phase = control(expression[3])
  const names = new Set(controls.map(item => item.name))
  if (![amplitude, frequency, phase].every(name => names.has(name))) return null
  const shape = [...mapping.entries()].find(([, target]) => controls.find(item => item.name === target)?.kind === 'toggle')?.[1] ?? ''
  return { amplitude, frequency, phase, shape }
}

function Wave({ amplitude, frequency, phase, shape }: { amplitude: number; frequency: number; phase: number; shape: string }) {
  const sine = shape !== 'cosine'
  const caption = `${amplitude.toFixed(1)}·${sine ? 'sin' : 'cos'}(${frequency.toFixed(1)}x + ${phase.toFixed(2)})`
  const canvas = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const context = canvas.current?.getContext('2d')
    if (!context || !canvas.current) return
    const width = canvas.current.width, height = canvas.current.height
    context.clearRect(0, 0, width, height)
    context.strokeStyle = '#94a3b8'
    context.beginPath(); context.moveTo(28, 12); context.lineTo(28, height - 24); context.lineTo(width - 8, height - 24); context.stroke()
    context.strokeStyle = '#2563eb'
    context.lineWidth = 2
    context.beginPath()
    for (let i = 0; i <= 360; i++) {
      const x = (i / 360) * Math.PI * 2
      const y = amplitude * (sine ? Math.sin(frequency * x + phase) : Math.cos(frequency * x + phase))
      const px = 28 + (i / 360) * (width - 40)
      const py = height / 2 - y * ((height - 48) / 2) / Math.max(3, amplitude)
      if (i === 0) context.moveTo(px, py)
      else context.lineTo(px, py)
    }
    context.stroke()
  }, [amplitude, frequency, phase, sine])
  return <figure className="widget-wave-figure"><canvas ref={canvas} className="widget-wave" width={640} height={280} role="img" aria-label={caption} /><figcaption>{caption}</figcaption></figure>
}

export function WidgetPreview({ source }: { source?: string }) {
  const controls = useMemo(() => source ? parseControls(source) : [], [source])
  const wave = useMemo(() => source && controls.length ? parseWave(source, controls) : null, [source, controls])
  const [values, setValues] = useState<Record<string, number | string>>({})
  if (!controls.length) return null
  const value = (control: Control) => values[control.name] ?? control.value
  const amplitude = wave ? Number(value(controls.find(item => item.name === wave.amplitude)!)) : 0
  const frequency = wave ? Number(value(controls.find(item => item.name === wave.frequency)!)) : 0
  const phase = wave ? Number(value(controls.find(item => item.name === wave.phase)!)) : 0
  const shape = wave?.shape ? String(value(controls.find(item => item.name === wave.shape)!)) : 'sine'
  return <div className="widget-preview">
    {controls.map(control => control.kind === 'slider'
      ? <label key={control.name}>{control.description}
          <input type="range" min={control.min} max={control.max} step={control.step} value={Number(value(control))}
            aria-label={control.description} onChange={event => setValues(current => ({ ...current, [control.name]: Number(event.target.value) }))} />
          <span>{Number(value(control)).toFixed(control.step < 1 ? 2 : 0)}</span>
        </label>
      : <div key={control.name} className="widget-toggle" role="group" aria-label={control.description}>
          <span>{control.description}</span>
          {control.options.map(option => <button type="button" key={option} aria-pressed={value(control) === option}
            onClick={() => setValues(current => ({ ...current, [control.name]: option }))}>{option}</button>)}
        </div>)}
    {wave && <Wave amplitude={amplitude} frequency={frequency} phase={phase} shape={shape} />}
  </div>
}
