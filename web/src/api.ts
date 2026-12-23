export class ApiError extends Error {
  constructor(public status: number, message: string, public recoveryNotebookId?: string, public detail?: unknown) { super(message) }
}

type RequestOptions = RequestInit & { timeout?: number }
/** Window event: a request found no valid session. The app returns to the sign-in view. */
export const SIGN_IN_REQUIRED = 'europa:sign-in-required'

export async function request<T>(path: string, init?: RequestOptions): Promise<T> {
  const timeout = init?.timeout ?? 15_000
  const { timeout: _timeout, ...rest } = init ?? {}
  const response = await fetch(`/api${path}`, {
    ...rest,
    // Expiring a browser waiter does not cancel server-owned execution/mutations.
    signal: AbortSignal.any([AbortSignal.timeout(timeout), ...(rest.signal ? [rest.signal] : [])]),
    cache: 'no-store',
    headers: { ...(rest.body ? { 'Content-Type': 'application/json' } : {}), ...rest.headers },
  })
  if (!response.ok) {
    let message = `HTTP ${response.status}`
    let recoveryNotebookId: string | undefined
    let detail: unknown
    try {
      const body = await response.json()
      detail = body.detail
      message = typeof detail === 'string' ? detail : typeof (detail as { message?: unknown })?.message === 'string' ? (detail as { message: string }).message : message
      if (response.status === 503 && path === '/notebooks' && rest.method === 'POST' && typeof (detail as { notebook_id?: unknown })?.notebook_id === 'string' && /^[a-f0-9]{32}$/.test((detail as { notebook_id: string }).notebook_id) && (detail as { recovery?: unknown }).recovery === `/api/notebooks/${(detail as { notebook_id: string }).notebook_id}/conversation`) recoveryNotebookId = (detail as { notebook_id: string }).notebook_id
    } catch { /* preserve status */ }
    // Sign-in endpoints answer 401 for a wrong password; that must not loop back here.
    if (response.status === 401 && !path.startsWith('/auth/')) window.dispatchEvent(new Event(SIGN_IN_REQUIRED))
    throw new ApiError(response.status, message, recoveryNotebookId, detail)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export function json(method: string, body: unknown): RequestInit {
  return { method, body: JSON.stringify(body) }
}

export interface Receipt { notebook_id?: string; execution_id: string; cell_id: string; state: string; created_at?: number; source_hash?: string; result?: { status: string; outputs?: import('./Output').Output[]; execution_count?: number } }
export const terminalReceipt = (state: string) => ['applied', 'conflict', 'uncertain'].includes(state)

// A transport failure is not a terminal result and must never imply cancellation.
export async function pollReceipt(notebook: string, execution: string, signal: AbortSignal,
  onReceipt: (receipt: Receipt) => void, delay = 1000): Promise<void> {
  while (!signal.aborted) {
    const receipt = await request<Receipt>(`/notebooks/${encodeURIComponent(notebook)}/executions/${encodeURIComponent(execution)}`, { signal })
    onReceipt(receipt)
    if (terminalReceipt(receipt.state)) return
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => { signal.removeEventListener('abort', abort); resolve() }, delay)
      const abort = () => { clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError')) }
      signal.addEventListener('abort', abort, { once: true })
      if (signal.aborted) abort()
    })
  }
}
