import { useEffect, useMemo, useState } from 'react'
import { previewDocument, rasterData } from './renderSafety'
import { parseControls, WidgetPreview } from './widgetView'

export interface Output { output_type: string; name?: string; text?: string | string[]; traceback?: string[]; data?: Record<string, unknown>; execution_count?: number | null }
const text = (value: unknown): string => Array.isArray(value) ? value.join('') : typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? ''

// The sandboxed frame cannot report its height, so a table frame is sized from its row count (its header stays sticky).
const tableHeight = (markup: string) => {
  const rows = markup.match(/<tr[\s>]/gi)?.length ?? 0
  return rows ? Math.min(460, rows * 29 + 26) : undefined
}

const documentScheme = (): 'light' | 'dark' => getComputedStyle(document.documentElement).colorScheme.includes('dark') ? 'dark' : 'light'
/** The page's resolved color scheme (the theme setting or, for "system", the OS), kept current. */
function useScheme() {
  const [scheme, setScheme] = useState(documentScheme)
  useEffect(() => {
    const update = () => setScheme(documentScheme())
    const observer = new MutationObserver(update)
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    const media = matchMedia('(prefers-color-scheme: dark)')
    media.addEventListener('change', update)
    return () => { observer.disconnect(); media.removeEventListener('change', update) }
  }, [])
  return scheme
}

function Markup({ value, kind }: { value: string; kind: 'html' | 'svg' }) {
  const scheme = useScheme()
  const doc = useMemo(() => previewDocument(value, scheme), [value, scheme])
  const height = kind === 'html' ? tableHeight(value) : undefined
  return <iframe className={`output-${kind}`} title="Isolated notebook output" sandbox="" referrerPolicy="no-referrer" srcDoc={doc} style={height ? { height } : undefined} />
}

// Deliberately small static Plotly subset: data only, no Plotly JS, URLs, templates,
// callbacks or third-party resources. Unsupported traces remain visible as JSON.
function StaticPlot({ value }: { value: unknown }) {
  const data = (value as { data?: unknown[] } | null)?.data
  if (!Array.isArray(data) || data.length > 20) return <pre>{text(value)}</pre>
  const points = data.flatMap((trace: any, group) => {
    if (!['scatter', 'bar', undefined].includes(trace?.type) || !Array.isArray(trace?.y)) return []
    return trace.y.slice(0, 2000).flatMap((y: unknown, i: number) => typeof y === 'number' && Number.isFinite(y)
      ? [{ x: typeof trace.x?.[i] === 'number' && Number.isFinite(trace.x[i]) ? trace.x[i] : i, y, group, bar: trace.type === 'bar' }] : [])
  })
  if (!points.length) return <pre>{text(value)}</pre>
  const xs = points.map(p => p.x), ys = points.map(p => p.y)
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(0, ...ys), maxY = Math.max(0, ...ys)
  const x = (v: number) => 25 + (v - minX) / (maxX - minX || 1) * 450
  const y = (v: number) => 225 - (v - minY) / (maxY - minY || 1) * 200
  return <figure><svg viewBox="0 0 500 250" role="img" aria-label="Static Plotly data preview">
    <path d={`M25 20V${y(0)}H490`} fill="none" stroke="#64748b" />
    {points.map((p, i) => p.bar ? <rect key={i} x={x(p.x) - 4} y={Math.min(y(0), y(p.y))} width="8" height={Math.abs(y(0) - y(p.y))} fill="#2563eb" /> : <circle key={i} cx={x(p.x)} cy={y(p.y)} r="3" fill={['#2563eb', '#b45309', '#047857'][p.group % 3]} />)}
  </svg><figcaption>Static scatter/bar preview. Interactive features and layout are not executed.</figcaption><details><summary>Original plot data</summary><pre>{text(value)}</pre></details></figure>
}

export function Outputs({ outputs, source }: { outputs: Output[]; source?: string }) {
  return <div className="outputs">{outputs.map((output, index) => {
    if (output.output_type === 'stream' || output.output_type === 'error') return <div className="output-entry" key={index}><div className="output-prompt" /><div className="output-content"><pre className={output.output_type === 'error' ? 'error' : undefined}>{output.output_type === 'error' ? text(output.traceback).replace(/\x1b\[[0-9;]*m/g, '') : text(output.text)}</pre></div></div>
    const data = output.data ?? {}
    const widget = Object.keys(data).some(mime => mime.includes('widget'))
    const script = Object.keys(data).some(mime => mime.includes('javascript'))
    const controls = widget ? parseControls(source ?? '') : []
    let rendered
    if ('text/html' in data || 'image/svg+xml' in data) rendered = <Markup value={text(data['text/html'] ?? data['image/svg+xml'])} kind={'text/html' in data ? 'html' : 'svg'} />
    else if ('image/png' in data || 'image/jpeg' in data) {
      const mime = 'image/png' in data ? 'image/png' : 'image/jpeg'
      const url = rasterData(mime, text(data[mime]))
      rendered = url ? <img src={url} alt="Notebook raster output" onError={e => { e.currentTarget.alt = 'Invalid raster output'; e.currentTarget.removeAttribute('src') }} /> : <p>Invalid or oversized raster output.</p>
    } else if ('application/vnd.plotly.v1+json' in data) rendered = <StaticPlot value={data['application/vnd.plotly.v1+json']} />
    else if ('application/json' in data) rendered = <pre>{JSON.stringify(data['application/json'], null, 2)}</pre>
    else if ('text/plain' in data && !controls.length) rendered = <pre>{text(data['text/plain'])}</pre>
    else if (!controls.length) rendered = <p>Unsupported output is preserved in the notebook.</p>
    return <div className="output-entry" key={index}><div className="output-prompt">{output.output_type === 'execute_result' ? `Out [${output.execution_count ?? ' '}]:` : ''}</div><div className="output-content">{rendered}{controls.length > 0 && source && <WidgetPreview source={source} />}{(script || (widget && !controls.length)) && <p>Executable JavaScript/widgets are disabled.</p>}</div></div>
  })}</div>
}
