import { AlertTriangle, Inbox, Loader2, RefreshCw } from 'lucide-react'
import { useCallback, useEffect, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { Link, type LinkProps } from 'react-router-dom'

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger'

const VARIANTS: Record<Variant, string> = {
  primary: 'bg-veil-500 text-white hover:bg-veil-400 shadow-[0_8px_30px_-12px_rgb(139_99_246/0.8)]',
  secondary: 'border border-ink-600 bg-ink-850 text-mist-100 hover:border-veil-500/70 hover:bg-ink-800',
  ghost: 'text-mist-200 hover:bg-ink-800 hover:text-mist-100',
  danger: 'border border-risk-400/40 bg-risk-400/10 text-risk-400 hover:bg-risk-400/20',
}
const BASE =
  'inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-50'

export function Button({
  variant = 'primary', loading, className = '', children, ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; loading?: boolean }) {
  return (
    <button {...rest} disabled={rest.disabled || loading} className={`${BASE} ${VARIANTS[variant]} ${className}`}>
      {loading && <Loader2 className="size-4 animate-spin" aria-hidden />}
      {children}
    </button>
  )
}

export function LinkButton({ variant = 'primary', className = '', ...rest }: LinkProps & { variant?: Variant }) {
  return <Link {...rest} className={`${BASE} ${VARIANTS[variant]} ${className}`} />
}

export function ExternalLink({ href, children, className = '' }: { href: string; children: ReactNode; className?: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" referrerPolicy="no-referrer"
      className={`text-glow-300 underline decoration-glow-400/30 underline-offset-4 hover:decoration-glow-300 ${className}`}>
      {children}
    </a>
  )
}

export function PageHeader({ eyebrow, title, children }: { eyebrow: string; title: string; children?: ReactNode }) {
  return (
    <header className="animate-rise mb-10 max-w-3xl">
      <p className="eyebrow">{eyebrow}</p>
      <h1 className="mt-3 font-display text-4xl font-medium tracking-tight sm:text-5xl">{title}</h1>
      {children && <div className="mt-4 text-base leading-relaxed text-mist-300">{children}</div>}
    </header>
  )
}

export function Card({ className = '', children }: { className?: string; children: ReactNode }) {
  return <div className={`card ${className}`}>{children}</div>
}

export function Loading({ label = 'Loading' }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-3 py-16 text-mist-400">
      <Loader2 className="size-5 animate-spin text-veil-400" aria-hidden /> {label}…
    </div>
  )
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="card flex flex-col items-start gap-4 border-risk-400/30 p-6 sm:flex-row sm:items-center">
      <AlertTriangle className="size-6 shrink-0 text-risk-400" aria-hidden />
      <div className="flex-1">
        <p className="font-semibold text-mist-100">Something went wrong</p>
        <p className="text-sm text-mist-300">{message}</p>
      </div>
      {onRetry && (
        <Button variant="secondary" onClick={onRetry}>
          <RefreshCw className="size-4" aria-hidden /> Try again
        </Button>
      )}
    </div>
  )
}

export function EmptyState({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="card flex flex-col items-center px-6 py-14 text-center">
      <div className="mb-4 rounded-2xl border border-ink-600 bg-ink-850 p-3 text-veil-300">{icon ?? <Inbox className="size-6" aria-hidden />}</div>
      <p className="font-display text-xl text-mist-100">{title}</p>
      {children && <div className="mt-2 max-w-md text-sm text-mist-300">{children}</div>}
    </div>
  )
}

export function Notice({ tone = 'info', title, children }: { tone?: 'info' | 'warn' | 'demo'; title: string; children?: ReactNode }) {
  const tones = {
    info: 'border-glow-400/30 bg-glow-400/5 text-glow-300',
    warn: 'border-warn-400/35 bg-warn-400/5 text-warn-400',
    demo: 'border-veil-400/40 bg-veil-500/10 text-veil-300',
  }
  return (
    <div className={`rounded-xl border px-4 py-3 text-sm ${tones[tone]}`}>
      <p className="font-semibold">{title}</p>
      {children && <div className="mt-1 text-mist-300">{children}</div>}
    </div>
  )
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="card p-5">
      <p className="text-xs font-medium uppercase tracking-wider text-mist-400">{label}</p>
      <p className="mt-2 font-display text-3xl text-mist-100">{value}</p>
      {hint && <p className="mt-1 text-xs text-mist-400">{hint}</p>}
    </div>
  )
}

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: true })
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(fn, deps)
  const reload = useCallback(() => {
    let active = true
    setState((s) => ({ ...s, loading: true, error: undefined }))
    run()
      .then((data) => active && setState({ data, loading: false }))
      .catch((e: Error) => active && setState({ error: e.message, loading: false }))
    return () => { active = false }
  }, [run])
  useEffect(() => reload(), [reload])
  return { ...state, reload }
}
