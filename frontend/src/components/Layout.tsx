import { Menu, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router-dom'

export const NAV = [
  { to: '/explore', label: 'Explore' },
  { to: '/veil-id', label: 'VEIL ID' },
  { to: '/impact', label: 'Impact' },
  { to: '/transparency', label: 'Transparency' },
  { to: '/organizations', label: 'Verification' },
]

const FOOTER = [
  { heading: 'Give', links: [{ to: '/explore', label: 'Campaign explorer' }, { to: '/wallet', label: 'Wallet connection' }, { to: '/transparency#receipt', label: 'Verify a receipt' }] },
  { heading: 'Privacy', links: [{ to: '/veil-id', label: 'VEIL ID' }, { to: '/beneficiary-privacy', label: 'Beneficiary privacy' }, { to: '/settings', label: 'Privacy settings' }] },
  { heading: 'Trust', links: [{ to: '/organizations', label: 'Organization verification' }, { to: '/impact', label: 'Impact dashboard' }, { to: '/about', label: 'About VEILCARE' }] },
]

export function Logo() {
  return (
    <Link to="/" className="group flex items-center gap-2.5" aria-label="VEILCARE home">
      <svg viewBox="0 0 32 32" className="size-8" aria-hidden>
        <defs>
          <linearGradient id="lg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0" stopColor="#a98bff" />
            <stop offset="1" stopColor="#3fd4e6" />
          </linearGradient>
        </defs>
        <path d="M16 3c5 4 9 5 12 5 0 10-4 17-12 21C8 25 4 18 4 8c3 0 7-1 12-5Z" fill="none" stroke="url(#lg)" strokeWidth="2" />
        <path d="M10 13c2 4 4 6 6 9 2-3 4-5 6-9" fill="none" stroke="#eef0f9" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <span className="font-display text-xl tracking-[0.08em] text-mist-100">VEILCARE</span>
    </Link>
  )
}

export function Layout() {
  const [open, setOpen] = useState(false)
  const { pathname } = useLocation()
  useEffect(() => { setOpen(false); window.scrollTo(0, 0) }, [pathname])

  const linkCls = ({ isActive }: { isActive: boolean }) =>
    `rounded-lg px-3 py-2 text-sm font-medium transition-colors ${isActive ? 'text-mist-100 bg-ink-800' : 'text-mist-300 hover:text-mist-100'}`

  return (
    <div className="flex min-h-screen flex-col">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-veil-500 focus:px-3 focus:py-2 focus:text-white">
        Skip to content
      </a>
      <div className="border-b border-veil-500/20 bg-veil-500/10 px-4 py-1.5 text-center text-xs text-veil-300">
        Hackathon build · Zcash <strong>testnet</strong> only · No real funds are processed by VEILCARE
      </div>
      <header className="sticky top-0 z-40 border-b border-ink-700/70 bg-ink-950/85 backdrop-blur">
        <nav className="mx-auto flex h-16 max-w-7xl items-center justify-between px-4 sm:px-6" aria-label="Main">
          <Logo />
          <div className="hidden items-center gap-1 md:flex">
            {NAV.map((n) => <NavLink key={n.to} to={n.to} className={linkCls}>{n.label}</NavLink>)}
          </div>
          <div className="hidden items-center gap-2 md:flex">
            <NavLink to="/settings" className={linkCls}>Privacy</NavLink>
            <Link to="/explore?type=demonstration" className="rounded-xl bg-veil-500 px-4 py-2 text-sm font-semibold text-white hover:bg-veil-400">
              Give privately
            </Link>
          </div>
          <button className="rounded-lg p-2 text-mist-200 md:hidden" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label="Toggle menu">
            {open ? <X className="size-6" /> : <Menu className="size-6" />}
          </button>
        </nav>
        {open && (
          <div className="border-t border-ink-700 px-4 py-3 md:hidden">
            {[...NAV, { to: '/wallet', label: 'Wallet' }, { to: '/settings', label: 'Privacy settings' }, { to: '/about', label: 'About' }].map((n) => (
              <NavLink key={n.to} to={n.to} className={({ isActive }) => `block ${linkCls({ isActive })}`}>{n.label}</NavLink>
            ))}
          </div>
        )}
      </header>

      <main id="main" className="mx-auto w-full max-w-7xl flex-1 px-4 py-12 sm:px-6">
        <Outlet />
      </main>

      <footer className="mt-16 border-t border-ink-700/70 bg-ink-950">
        <div className="mx-auto grid max-w-7xl gap-10 px-4 py-12 sm:px-6 md:grid-cols-4">
          <div>
            <Logo />
            <p className="mt-4 font-display text-lg italic text-mist-300">Privacy is a right. Helping is a choice.</p>
          </div>
          {FOOTER.map((col) => (
            <div key={col.heading}>
              <p className="eyebrow">{col.heading}</p>
              <ul className="mt-4 space-y-2 text-sm">
                {col.links.map((l) => <li key={l.to}><Link to={l.to} className="text-mist-300 hover:text-mist-100">{l.label}</Link></li>)}
              </ul>
            </div>
          ))}
        </div>
        <div className="veil-rule" />
        <p className="mx-auto max-w-7xl px-4 py-6 text-xs leading-relaxed text-mist-400 sm:px-6">
          Organizations listed on VEILCARE are not partners and have not endorsed this project. Names are used only to
          identify public programs, with links to their official sources. Demonstration campaigns are fictional.
        </p>
      </footer>
    </div>
  )
}
