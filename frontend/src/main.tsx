import { lazy, Suspense, StrictMode, useEffect, useState, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import {
  ArrowDownUp, ArrowRight, Boxes, Building2, ChartNoAxesCombined, ChevronDown, House, LogOut, Menu, MessageCircle,
  PackagePlus, Plus, ReceiptText, Search, Settings2, ShoppingBag, UsersRound,
} from 'lucide-react'
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom'
import { can, isReadOnly, label, logout, pathWith, queryClient, roles, switchBranch, useApi, useAuth, type Profile, type Role, type Row } from './api'
import { Brand, Entry } from './auth-screen'
import { Dashboard } from './dashboard'
import { Directory } from './directories'
import { Inventory } from './inventory'
import { NotificationBell } from './notifications'
import { Purchases } from './purchases'
import { PlatformConsole } from './platform-console'
import { Reports } from './reports'
import { Inbox } from './whatsapp'
import { Sales } from './sales'
import { Settings } from './settings'
import { PharmacyForm } from './setting-forms'
import { asText, Button, Empty, ErrorLine, Loading, Modal, SearchBox } from './ui'
import './index.css'

const FamilyBusiness = lazy(() => import('./family'))

const nav = [
  { label: 'Dashboard', path: '', icon: House },
  { label: 'Sales', path: '/sales', icon: ReceiptText, roles: roles.sales },
  { label: 'Purchases', path: '/purchases', icon: ShoppingBag, roles: roles.purchases },
  { label: 'Inventory', path: '/inventory', icon: Boxes },
  { label: 'WhatsApp', path: '/whatsapp', icon: MessageCircle, roles: ['owner_admin', 'pharmacist'] as const },
  { label: 'Customers', path: '/customers', icon: UsersRound, roles: [...roles.sales, 'accountant'] as const },
  { label: 'Suppliers', path: '/suppliers', icon: Building2, roles: [...roles.purchases, 'accountant'] as const },
  { label: 'Reports', path: '/reports', icon: ChartNoAxesCombined, roles: roles.reports },
  { label: 'Family business', path: '/family', icon: Building2, roles: ['owner_admin', 'family_member'] as const },
  { label: 'Settings', path: '/settings', icon: Settings2, roles: ['owner_admin'] as const },
] as const

function Allowed({ role, roles: allowed, children }: { role: Role; roles: readonly Role[]; children: ReactNode }) {
  const { pharmcode } = useParams()
  return can(role, allowed) ? children : <Navigate replace to={`/${pharmcode}`} />
}

function Navigation({ profile, onNavigate }: { profile: Profile; onNavigate?: () => void }) {
  return <nav className="side-nav" aria-label="Main navigation">
    {nav.filter(item => (profile.user.role !== 'family_member' || item.path === '/family') && (item.path !== '/family' || !profile.support_mode) && (item.path !== '/whatsapp' || profile.feature_flags.whatsapp_enabled && !isReadOnly(profile)) && (!('roles' in item) || can(profile.user.role, item.roles))).map(item =>
      <NavLink key={item.label} end={!item.path} to={`/${profile.tenant.pharmcode}${item.path}`} onClick={onNavigate}><item.icon size={19} strokeWidth={1.8} /><span>{item.label}</span></NavLink>)}
  </nav>
}

function Workspace() {
  const session = useAuth()
  const me = useApi<Profile>(session ? '/auth/me' : null, 15_000, 60_000)
  const slug = useParams().pharmcode
  const location = useLocation()
  const navigate = useNavigate()
  const support = session?.support
  useEffect(() => {
    if (!support) return
    const timer = window.setTimeout(() => navigate(support.returnTo, { replace: true }), Math.max(0, Date.parse(support.expiresAt) - Date.now()))
    return () => window.clearTimeout(timer)
  }, [support, navigate])
  if (!session) return <Navigate replace to={pathWith('/login', { tenant: slug })} />
  if (me.isPending) return <main className="center-screen"><div className="stack">
    {session.support && <SupportBanner />}
    <Loading label="Loading your workspace…" />
  </div></main>
  if (me.error || !me.data) return <main className="center-screen"><div className="panel stack"><Brand /><ErrorLine error={me.error} />
    {session.support && <SupportBanner />}
    <Button onClick={() => { if (session.branch) switchBranch(); else void me.refetch() }}>{session.branch ? 'Reset branch selection' : 'Try again'}</Button>
    {!session.support && <Button onClick={() => void logout().catch(() => {})}>Sign out</Button>}</div></main>
  const profile = me.data
  if (slug !== profile.tenant.pharmcode) return <Navigate replace to={`/${profile.tenant.pharmcode}`} />
  const role = profile.user.role
  const key = `${session.scope}:${profile.active_branch_id ?? ''}`
  const family = <Suspense fallback={<Loading />}><FamilyBusiness profile={profile} /></Suspense>
  if (role === 'family_member') return <Shell profile={profile}><Routes key={key}>
    <Route path="family" element={family} /><Route path="*" element={<Navigate replace to={`/${slug}/family`} />} />
  </Routes></Shell>
  return <Shell profile={profile}><Routes location={location} key={key}>
    <Route index element={<Dashboard profile={profile} />} />
    {role === 'owner_admin' && !profile.support_mode && <Route path="family" element={family} />}
    <Route path="sales" element={<Allowed role={role} roles={roles.sales}><Sales profile={profile} /></Allowed>} />
    <Route path="purchases" element={<Allowed role={role} roles={roles.purchases}><Purchases branchId={profile.active_branch_id} readOnly={isReadOnly(profile)} /></Allowed>} />
    <Route path="inventory" element={<Inventory profile={profile} />} />
    {profile.feature_flags.whatsapp_enabled && !isReadOnly(profile) && <Route path="whatsapp" element={<Allowed role={role} roles={['owner_admin', 'pharmacist']}><Inbox profile={profile} /></Allowed>} />}
    <Route path="customers" element={<Allowed role={role} roles={[...roles.sales, 'accountant']}><Directory key="customer" kind="customer" profile={profile} /></Allowed>} />
    <Route path="suppliers" element={<Allowed role={role} roles={[...roles.purchases, 'accountant']}><Directory key="supplier" kind="supplier" profile={profile} /></Allowed>} />
    <Route path="reports" element={<Allowed role={role} roles={roles.reports}><Reports profile={profile} /></Allowed>} />
    <Route path="settings" element={<Allowed role={role} roles={['owner_admin']}><Settings profile={profile} /></Allowed>} />
    <Route path="onboarding" element={<Allowed role={role} roles={['owner_admin']}><PharmacyForm profile={profile} mode="wizard" /></Allowed>} />
    <Route path="*" element={<Navigate replace to={`/${profile.tenant.pharmcode}`} />} />
  </Routes></Shell>
}

function SupportBanner() {
  const navigate = useNavigate()
  const session = useAuth()
  return <div role="status" className="flex flex-wrap items-center justify-between gap-3 bg-brand-deep px-4 py-3 text-white">
    <strong>Support mode · Read-only owner view</strong>
    <Button onClick={() => navigate(session?.support?.returnTo ?? '/super-admin', { replace: true })}>Exit Support Mode</Button>
  </div>
}

function Shell({ profile, children }: { profile: Profile; children: ReactNode }) {
  const [overlay, setOverlay] = useState<'search' | 'menu'>()
  const navigate = useNavigate()
  const root = `/${profile.tenant.pharmcode}`
  const role = profile.user.role
  const readOnly = isReadOnly(profile)
  useEffect(() => {
    function handle(event: globalThis.KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault(); setOverlay(current => current === 'search' ? undefined : 'search')
      }
    }
    window.addEventListener('keydown', handle)
    return () => window.removeEventListener('keydown', handle)
  }, [])
  const activeBranch = profile.branches.find(branch => branch.id === profile.active_branch_id)
  async function exit() {
    try { await logout() } catch { /* local session is cleared even when the API is unavailable */ }
    navigate('/login', { replace: true })
  }
  return <div className="app-shell">
    <a href="#workspace-content" className="skip">Skip to content</a>
    <aside className="sidebar"><Link to={root} aria-label="Pharmacy Cloud dashboard"><Brand /></Link>
      <div className="sidebar-group"><Navigation profile={profile} /></div>
      <div className="sidebar-foot"><span className="status-dot" /><span>{profile.tenant.name}</span></div>
    </aside>
    <div className="app-column">
      {profile.support_mode && <SupportBanner />}
      {profile.subscription_status === 'expired' && <p role="status" className="border-l-4 border-[#EA580C] bg-orange-50 px-4 py-3 text-sm text-ink">
        <strong>Subscription expired.</strong> This workspace is read-only. Reports and exports are available.
      </p>}
      <header className="topbar">
        <Button className="mobile-menu" variant="quiet" aria-label="Open navigation" onClick={() => setOverlay('menu')}><Menu size={22} /></Button>
        <div className="branch-control">
          <span className="tenant-caption" title={profile.tenant.name}>{profile.tenant.name}</span>
          {(role === 'owner_admin' || role === 'family_member') && !profile.user.branch_id && profile.branches.length ? <label className="branch-select">
            <select value={profile.active_branch_id ?? ''} aria-label="Switch branch" onChange={event => switchBranch(event.target.value)}>{profile.branches.map(branch => <option key={branch.id} value={branch.id}>{branch.name}</option>)}</select><ChevronDown size={13} />
          </label> : <strong>{activeBranch?.name ?? 'No active branch'}</strong>}
        </div>
        <button className="global-search" aria-label="Open global search" type="button" onClick={() => setOverlay('search')}><Search size={18} /><span>Search anything…</span><kbd>Ctrl K</kbd></button>
        <div className="top-actions">
          {!readOnly && can(role, roles.sales) && <Link className="button button-primary top-quick" to={`${root}/sales`}><Plus size={17} /> New sale</Link>}
          {!readOnly && can(role, roles.purchases) && <Link className="button button-secondary top-quick purchase-action" to={`${root}/purchases`}><PackagePlus size={17} /> New purchase</Link>}
          {!readOnly && role !== 'family_member' && <NotificationBell key={profile.active_branch_id} root={root} activeBranch={profile.active_branch_id} />}
          <details className="user-menu"><summary aria-label="User profile menu"><span className="avatar">{profile.user.full_name.trim().slice(0, 1).toUpperCase()}</span><span className="user-meta"><strong>{profile.user.full_name}</strong><small>{label(role)}</small></span><ChevronDown size={14} className="user-meta" /></summary>
            <div className="user-popover"><div className="menu-account"><strong>{profile.user.full_name}</strong><small>{profile.user.email}</small></div>
              {role === 'owner_admin' && !profile.support_mode && <Button variant="quiet" onClick={() => void exit()}><ArrowDownUp size={16} /> Switch pharmacy</Button>}
              {!profile.support_mode && <Button variant="quiet" onClick={() => void exit()}><LogOut size={16} /> Sign out</Button>}</div>
          </details>
        </div>
      </header>
      <main className="content" id="workspace-content">{children}</main>
    </div>
    {overlay === 'menu' && <Modal drawer title="Navigation" onClose={() => setOverlay(undefined)}><Navigation profile={profile} onNavigate={() => setOverlay(undefined)} /></Modal>}
    {overlay === 'search' && <CommandPalette profile={profile} close={() => setOverlay(undefined)} />}
  </div>
}

function CommandPalette({ profile, close }: { profile: Profile; close: () => void }) {
  const [search, setSearch] = useState('')
  const [active, setActive] = useState(0)
  const navigate = useNavigate()
  const root = `/${profile.tenant.pharmcode}`
  const familyOnly = profile.user.role === 'family_member'
  const result = useApi<{ medicines: Row[]; customers: Row[]; suppliers: Row[] }>(search.trim() && !familyOnly ? pathWith('/search/global', { q: search.trim(), limit: 6 }) : null)
  const choices = search.trim() && !familyOnly ? [
    ...(result.data?.medicines ?? []).map(row => ({ title: asText(row.brand_name), group: 'Medicine', to: `/inventory?id=${row.id}` })),
    ...(can(profile.user.role, [...roles.sales, 'accountant']) ? result.data?.customers ?? [] : []).map(row => ({ title: asText(row.name), group: 'Customer', to: `/customers?id=${row.id}` })),
    ...(can(profile.user.role, [...roles.purchases, 'accountant']) ? result.data?.suppliers ?? [] : []).map(row => ({ title: asText(row.name), group: 'Supplier', to: `/suppliers?id=${row.id}` })),
  ] : nav.filter(item => (profile.user.role !== 'family_member' || item.path === '/family') && (item.path !== '/family' || !profile.support_mode) && (item.path !== '/whatsapp' || profile.feature_flags.whatsapp_enabled && !isReadOnly(profile)) && (!('roles' in item) || can(profile.user.role, item.roles))).map(item => ({ title: item.label, group: 'Go to', to: item.path }))
  function go(path: string) { close(); navigate(root + path) }
  return <Modal title="Search workspace" onClose={close} className="command-palette">
    <div className="stack" onKeyDown={event => {
      if (!choices.length) return
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault(); setActive(index => (index + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % choices.length)
      } else if (event.key === 'Enter' && event.target instanceof HTMLInputElement) { event.preventDefault(); go(choices[Math.min(active, choices.length - 1)].to) }
    }}>
      <SearchBox value={search} onChange={value => { setSearch(value); setActive(0) }} placeholder="Search medicines, customers or suppliers" autoFocus />
      <ErrorLine error={result.error} />
      {search.trim() && result.isPending ? <Loading /> : choices.length ? <ul className="command-results">{choices.map((choice, i) =>
        <li key={choice.to}><button type="button" className={i === active ? 'selected' : ''} onClick={() => go(choice.to)}><span><small>{choice.group}</small><strong>{choice.title}</strong></span><ArrowRight size={17} /></button></li>)}</ul> : !result.error && <Empty>No results found.</Empty>}
    </div>
  </Modal>
}

function Home() {
  const session = useAuth()
  const profile = useApi<Profile>(session ? '/auth/me' : null)
  if (!session || profile.error) return <Navigate to="/login" replace />
  return profile.data ? <Navigate to={`/${profile.data.tenant.pharmcode}`} replace /> : <main className="center-screen"><Loading /></main>
}

createRoot(document.getElementById('root')!).render(
  <StrictMode><QueryClientProvider client={queryClient}><BrowserRouter><Routes>
    <Route path="/" element={<Home />} />
    <Route path="/login" element={<Entry key="login" />} />
    <Route path="/signup" element={<Entry key="signup" signup />} />
    <Route path="/super-admin/*" element={<PlatformConsole />} />
    <Route path="/platform-admin" element={<Navigate replace to="/super-admin" />} />
    <Route path="/:pharmcode/*" element={<Workspace />} />
  </Routes></BrowserRouter></QueryClientProvider></StrictMode>,
)
