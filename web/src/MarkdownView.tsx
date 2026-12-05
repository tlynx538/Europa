import { isValidElement, useEffect, useId, useState, type ReactNode } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import DOMPurify from 'dompurify'

function Mermaid({ chart }: { chart: string }) {
  const id = 'europa' + useId().replace(/:/g, '')
  const [svg, setSvg] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    void import('mermaid').then(async mod => {
      try {
        mod.default.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'neutral' })
        const drawn = await mod.default.render(id, chart)
        const clean = DOMPurify.sanitize(drawn.svg, { USE_PROFILES: { svg: true, svgFilters: true } })
        if (live) setSvg(clean)
      } catch {
        if (live) setSvg('')
      }
    }).catch(() => { if (live) setSvg('') })
    return () => { live = false }
  }, [chart, id])
  if (!svg) return <pre className="mermaid-source">{chart}</pre>
  return <div className="mermaid-block" dangerouslySetInnerHTML={{ __html: svg }} />
}

function mermaidChart(node: ReactNode): string | null {
  if (!isValidElement<{ className?: string; children?: ReactNode }>(node)) return null
  if (!String(node.props.className ?? '').includes('language-mermaid')) return null
  return String(node.props.children ?? '').replace(/\n$/, '')
}

export function MarkdownView({ children }: { children: string }) {
  return <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
    a: ({ children: label }) => <span>{label}</span>,
    img: ({ alt }) => <span>[Image: {alt ?? ''}]</span>,
    pre: ({ children: block }) => {
      const chart = mermaidChart(Array.isArray(block) ? block[0] : block)
      return chart !== null ? <Mermaid chart={chart} /> : <pre>{block}</pre>
    },
  }}>{children}</Markdown>
}
