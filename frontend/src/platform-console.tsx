import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import {
  ArrowDownRight, ArrowLeft, ArrowRight, ArrowUpRight, Building2, CirclePause, CreditCard, Eye, EyeOff, GitBranch,
  HeartPulse, LayoutDashboard, LogOut, MessageCircle, Plus, Search, ShieldCheck, SlidersHorizontal, Store, UsersRound, X,
} from 'lucide-react'
import { Link, Navigate, NavLink, Route, Routes, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError, endSupport, pathWith, type Branch, type FeatureFlags, type Page, type RecordRow } from './api'
import { Brand } from './auth-screen'
import { platformLogin, platformLogout, usePlatformApi, usePlatformSession, usePlatformWrite } from './platform-api'
import { FeatureSwitches, Plans, SubscriptionCard, SupportButton, type Subscription } from './platform-subscriptions'
import { Badge, Button, Empty, ErrorLine, Field, Input, Loading, Modal, PageTitle, Pagination, Table } from './ui'
const CentralWhatsApp = lazy(() => import('./central-whatsapp').then(mod => ({ default: mod.CentralWhatsApp })))
import './platform-ui.css'

const root = '/super-admin'
type Pharmacy = RecordRow & {
  pharmcode: string; name: string; is_active: boolean; suspended_reason: string | null;
  branch_count: number; user_count: number; whatsapp_enabled: boolean; created_at: string;
}
type Detail = Pharmacy & {
  feature_flags: FeatureFlags; branches: Branch[]; users: RecordRow[];
  subscription: Subscription;
  usage: { active_branches: number; active_users: number; sales: number };
  gst_number: string | null; address: string | null; owner_contact: string | null;
}
type DashboardData = {
  total_pharmacies: number; active_pharmacies: number; disabled_pharmacies: number;
  total_branches: number; total_users: number; whatsapp_enabled_pharmacies: number; recent_signups: Pharmacy[];
}

function AdminBadge() {
  return <span className="platform-badge">
    <ShieldCheck size={15} aria-hidden /> Super Admin
  </span>
}

export function PlatformConsole() {
  const session = usePlatformSession()
  useEffect(() => { endSupport() }, [])
  if (!session) return <Routes>
    <Route path="login" element={<PlatformSignIn />} />
    <Route path="*" element={<Navigate replace to={root + '/login'} />} />
  </Routes>
  return <PlatformLayout>
    <Routes>
      <Route index element={<Dashboard />} />
      <Route path="login" element={<Navigate replace to={root} />} />
      <Route path="tenants" element={<Registry />} />
      <Route path="tenants/new" element={<AddPharmacy />} />
      <Route path="tenants/:tenantId" element={<PharmacyDetail />} />
      <Route path="whatsapp" element={<Suspense fallback={<Loading />}><CentralWhatsApp /></Suspense>} />
      <Route path="plans" element={<Plans />} />
      <Route path="*" element={<Navigate replace to={root} />} />
    </Routes>
  </PlatformLayout>
}

function PlatformSignIn() {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [visible, setVisible] = useState(false)
  const login = useMutation({ mutationFn: () => platformLogin(email.trim(), password), onSuccess: () => setPassword('') })
  const error = login.error instanceof ApiError && login.error.status === 401
    ? new Error('Check your platform email and password, then try again.') : login.error
  return <main className="platform-entry">
    <aside className="platform-entry-cover">
      <Brand />
      <div className="platform-entry-copy"><AdminBadge /><h2>Pharmacy network<br />administration</h2>
        <p>Onboard pharmacies, manage subscriptions, and support owners from one workspace.</p>
      </div>
      <div className="platform-entry-lock"><ShieldCheck size={18} aria-hidden /> Restricted to platform operators</div>
    </aside>
    <div className="platform-entry-main"><div className="platform-entry-card">
      <div className="platform-entry-mobile"><Brand /><AdminBadge /></div>
      <Link className="platform-back" to="/login"><ArrowLeft size={16} aria-hidden /> Pharmacy staff sign-in</Link>
      <div><h1>Super Admin sign-in</h1><p>Use your platform administrator account.</p></div>
      <form className="platform-entry-form" onSubmit={event => { event.preventDefault(); login.mutate() }}>
        <Field label="Platform email" required><Input type="email" autoComplete="username" placeholder="name@company.com" required value={email}
          onChange={event => { setEmail(event.target.value); if (login.isError) login.reset() }} /></Field>
        <div className="platform-password">
          <Field label="Password" required><Input type={visible ? 'text' : 'password'} autoComplete="current-password" maxLength={128} required value={password}
            onChange={event => { setPassword(event.target.value); if (login.isError) login.reset() }} /></Field>
          <button type="button" aria-label={visible ? 'Hide password' : 'Show password'} onClick={() => setVisible(!visible)}>
            {visible ? <EyeOff size={19} aria-hidden /> : <Eye size={19} aria-hidden />}
          </button>
        </div>
        <ErrorLine error={error} /><Button type="submit" variant="primary" disabled={login.isPending}>
          {login.isPending ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} aria-hidden />
        </Button>
      </form>
    </div></div>
  </main>
}

const sections = [
  { title: 'Dashboard', link: root, icon: LayoutDashboard },
  { title: 'Pharmacies', link: root + '/tenants', icon: Store },
  { title: 'WhatsApp', link: root + '/whatsapp', icon: MessageCircle },
  { title: 'Plans', link: root + '/plans', icon: CreditCard },
]

function PlatformLayout({ children }: { children: ReactNode }) {
  const logout = useMutation({ mutationFn: platformLogout })
  return <div className="platform-shell">
    <a className="skip" href="#platform-content">Skip to content</a>
    <aside className="platform-sidebar">
      <Link className="platform-rail-brand" to={root} aria-label="Pharmacy Cloud platform dashboard"><Brand /></Link>
      <nav className="platform-nav" aria-label="Super Admin navigation">
        {sections.map(({ title, link, icon: Icon }) => <NavLink to={link} end={link === root} key={link}>
          <Icon size={19} aria-hidden /><span>{title}</span>
        </NavLink>)}
      </nav>
    </aside>
    <div className="platform-workspace">
      <header className="platform-header"><span className="platform-header-title">Platform console</span><AdminBadge />
        <Button className="platform-signout" variant="quiet" onClick={() => logout.mutate()} disabled={logout.isPending} aria-label="Sign out">
          <LogOut size={17} aria-hidden /><span>{logout.isPending ? 'Signing out…' : 'Sign out'}</span>
        </Button>
      </header>
      <main className="platform-content" id="platform-content"><ErrorLine error={logout.error} />{children}</main>
    </div>
  </div>
}

function AddLink() {
  return <Link className="button button-primary" to={root + '/tenants/new'}><Plus size={17} /> Add pharmacy</Link>
}

function Dashboard() {
  const query = usePlatformApi<DashboardData>('/dashboard')
  const data = query.data
  const cards = data && [
    { label: 'Total pharmacies', value: data.total_pharmacies, detail: 'Includes disabled pharmacies', icon: Store, tone: 'green' },
    { label: 'Total branches', value: data.total_branches, detail: 'Includes inactive branches', icon: GitBranch, tone: 'blue' },
    { label: 'Total users', value: data.total_users, detail: 'Includes inactive users', icon: UsersRound, tone: 'violet' },
    { label: 'WhatsApp enabled', value: data.whatsapp_enabled_pharmacies, detail: 'Pharmacies with inbox access', icon: MessageCircle, tone: 'mint' },
  ]
  const activePercent = data?.total_pharmacies ? Math.round(data.active_pharmacies / data.total_pharmacies * 100) : 0
  return <><PageTitle title="Platform dashboard" description="Monitor your pharmacy network and review recent signups."><AddLink /></PageTitle>
    <ErrorLine error={query.error} />
    {query.isPending && <section className="platform-card"><Loading label="Loading platform overview…" /></section>}
    {data && <>
      <div className="platform-stat-grid">{cards?.map(({ label, value, detail, icon: Icon, tone }) =>
        <section className="platform-card platform-stat" key={label}>
          <span className={`platform-icon platform-icon-${tone}`}><Icon size={21} aria-hidden /></span>
          <h2>{label}</h2><strong>{value.toLocaleString('en-IN')}</strong><p>{detail}</p>
        </section>)}</div>
      <div className="platform-overview-grid">
        <section className="platform-card platform-recent">
          <div className="platform-card-heading"><h2>Recent pharmacy signups</h2>
            <Link className="platform-text-link" to={`${root}/tenants`}>View all <ArrowRight size={16} aria-hidden /></Link></div>
          {data.recent_signups.length ? <ul className="platform-recent-list">{data.recent_signups.map(pharmacy =>
            <li key={pharmacy.id}><Link to={`${root}/tenants/${pharmacy.id}`}>
              <PharmacyIdentity pharmacy={pharmacy} />
              <span className="platform-recent-date">{listedDate(pharmacy.created_at)}</span>
              <PharmacyStatus active={pharmacy.is_active} /><ArrowUpRight size={17} className="platform-recent-arrow" aria-hidden />
            </Link></li>)}</ul> : <Empty>No pharmacies have registered yet.</Empty>}
        </section>
        <section className="platform-card platform-health">
          <div className="platform-card-heading"><div><h2>Pharmacy access</h2><p>Disabled pharmacies cannot sign in.</p></div>
            <span className="platform-icon platform-icon-green"><HeartPulse size={21} aria-hidden /></span></div>
          {data.total_pharmacies ? <>
            <div className="platform-health-value"><strong>{activePercent}%</strong><span>active</span></div>
            <progress className="platform-progress" value={activePercent} max={100} aria-label="Percentage of pharmacies active" />
          </> : <p className="platform-subtle">Access status appears after a pharmacy is registered.</p>}
          <div className="platform-health-links">
            <Link to={`${root}/tenants?status=active`}><span><i /> Active</span><strong>{data.active_pharmacies}</strong><ArrowUpRight size={15} aria-hidden /></Link>
            <Link to={`${root}/tenants?status=disabled`}><span><i /> Disabled</span><strong>{data.disabled_pharmacies}</strong><ArrowDownRight size={15} aria-hidden /></Link>
          </div>
        </section>
      </div>
    </>}
  </>
}

const dateFormat = new Intl.DateTimeFormat('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
const listedDate = (value: string) => dateFormat.format(new Date(value))

function PharmacyStatus({ active }: { active: boolean }) {
  return <span className={`platform-status ${active ? 'is-active' : 'is-disabled'}`}>{active ? 'Active' : 'Disabled'}</span>
}

function PharmacyIdentity({ pharmacy }: { pharmacy: Pharmacy }) {
  return <span className="platform-identity"><span className="platform-icon platform-icon-green"><Store size={18} aria-hidden /></span>
    <span><strong>{pharmacy.name}</strong><small>{pharmacy.pharmcode}</small></span></span>
}

function PharmacyActions({ pharmacy, change }: { pharmacy: Pharmacy; change: (row: Pharmacy) => void }) {
  return <div className="platform-tenant-actions">
    <Button variant="quiet" role="switch" aria-checked={pharmacy.is_active} aria-label={`Access for ${pharmacy.name}`} onClick={() => change(pharmacy)}>
      {pharmacy.is_active ? 'Disable' : 'Enable'}
    </Button>
    <Link className="button button-secondary" to={`${root}/tenants/${pharmacy.id}`}>Manage <ArrowRight size={15} aria-hidden /></Link>
  </div>
}

function PharmacyTable({ rows, change }: { rows: Pharmacy[]; change: (row: Pharmacy) => void }) {
  return <><div className="platform-registry-table"><Table rows={rows} columns={[
    { key: 'name', label: 'Pharmacy', render: row => <PharmacyIdentity pharmacy={row} /> },
    { key: 'is_active', label: 'Status', render: row => <PharmacyStatus active={row.is_active} /> },
    { key: 'branch_count', label: 'Branches' }, { key: 'user_count', label: 'Users' },
    { key: 'whatsapp_enabled', label: 'WhatsApp', render: row => <Badge value={row.whatsapp_enabled ? 'Enabled' : 'Off'} tone={row.whatsapp_enabled ? 'green' : 'gray'} /> },
    { key: 'created_at', label: 'Registered', render: row => listedDate(row.created_at) },
    { key: 'actions', label: 'Actions', render: row => <PharmacyActions pharmacy={row} change={change} /> },
  ]} /></div>
    <ul className="platform-registry-mobile">{rows.map(pharmacy => <li key={pharmacy.id}>
      <div className="platform-mobile-identity"><PharmacyIdentity pharmacy={pharmacy} /><PharmacyStatus active={pharmacy.is_active} /></div>
      <dl className="platform-mobile-facts">
        <div><dt>Branches</dt><dd>{pharmacy.branch_count}</dd></div><div><dt>Users</dt><dd>{pharmacy.user_count}</dd></div>
        <div><dt>WhatsApp</dt><dd>{pharmacy.whatsapp_enabled ? 'Enabled' : 'Off'}</dd></div>
      </dl>
      <PharmacyActions pharmacy={pharmacy} change={change} />
    </li>)}</ul>
  </>
}

function Registry() {
  const [params, setParams] = useSearchParams()
  const search = (params.get('q') ?? '').slice(0, 100)
  const filter = params.get('status')
  const status = filter === 'active' || filter === 'disabled' ? filter : ''
  const pageOffset = Number(params.get('offset'))
  const offset = Number.isSafeInteger(pageOffset) && pageOffset > 0 ? pageOffset : 0
  const [selected, setSelected] = useState<Pharmacy>()
  const query = usePlatformApi<Page<Pharmacy>>(pathWith('/tenants', { q: search, status, offset, limit: 25 }))
  function updateFilters(nextSearch: string, nextStatus: string, nextOffset = 0) {
    setParams(pathWith('', { q: nextSearch, status: nextStatus, offset: nextOffset || undefined }).slice(1))
  }
  return <><PageTitle title="Pharmacies" description="Find a pharmacy and manage its access, subscription, and settings."><AddLink /></PageTitle>
    <section className="platform-card platform-registry">
      <form className="platform-filters" role="search" aria-label="Search pharmacies" onSubmit={event => {
        event.preventDefault()
        updateFilters(String(new FormData(event.currentTarget).get('search') ?? '').trim(), status)
      }}>
        <div className="platform-search"><Search size={18} aria-hidden /><Input name="search" key={search} defaultValue={search}
          aria-label="Pharmacy name or code" placeholder="Search by pharmacy name or code" maxLength={100} />
          {search && <button type="button" onClick={() => updateFilters('', status)} aria-label="Clear search"><X size={17} aria-hidden /></button>}
        </div>
        <Button type="submit" variant="secondary">Search</Button>
        <label className="platform-filter-select"><SlidersHorizontal size={17} aria-hidden />
          <select className="input" aria-label="Status" value={status} onChange={event => updateFilters(search, event.target.value)}>
            <option value="">All statuses</option><option value="active">Active</option><option value="disabled">Disabled</option>
          </select>
        </label>
      </form>
      <ErrorLine error={query.error} />
      {query.isPending && <Loading label="Loading pharmacies…" />}
      {query.data && <>
        <div className="platform-result-count" role="status">{query.data.total.toLocaleString('en-IN')} {query.data.total === 1 ? 'pharmacy' : 'pharmacies'}</div>
        {query.data.items.length ? <PharmacyTable rows={query.data.items} change={setSelected} /> : <div className="platform-empty">
          <Empty>{search || status ? 'No pharmacies match these filters.' : 'No pharmacies found.'}</Empty>
          {(search || status) && <Button onClick={() => updateFilters('', '')}>Clear filters</Button>}
        </div>}
        <Pagination page={query.data} offset={offset} onChange={nextOffset => updateFilters(search, status, nextOffset)} />
      </>}
    </section>
    {selected && <StatusDialog pharmacy={selected} close={() => setSelected(undefined)} />}
  </>
}

function StatusDialog({ pharmacy, close }: { pharmacy: Pharmacy; close: () => void }) {
  const [reason, setReason] = useState('')
  const update = usePlatformWrite()
  const disabling = pharmacy.is_active
  return <Modal className="platform-dialog" title={disabling ? 'Disable pharmacy' : 'Enable pharmacy'} onClose={() => { if (!update.isPending) close() }}>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      update.mutate({ path: `/tenants/${pharmacy.id}/status`, method: 'PATCH',
        body: { is_active: !disabling, suspended_reason: reason.trim() || null },
      }, { onSuccess: close })
    }}>
      <PharmacyIdentity pharmacy={pharmacy} />
      <p className={disabling ? 'platform-warning' : 'platform-info'}>{disabling
        ? 'Staff will be signed out immediately and lose access until this pharmacy is enabled again.'
        : 'Staff will be able to sign in again. Any subscription restrictions will still apply.'}</p>
      {disabling && <Field label="Suspension reason"><textarea className="input" rows={3} value={reason}
        onChange={event => setReason(event.target.value)} maxLength={500} placeholder="Optional. This reason is recorded in the audit log." /></Field>}
      <ErrorLine error={update.error} /><div className="form-actions">
        <Button onClick={close} disabled={update.isPending}>Cancel</Button>
        <Button type="submit" variant={disabling ? 'danger' : 'primary'} disabled={update.isPending}>
          {update.isPending ? 'Saving…' : disabling ? 'Disable pharmacy' : 'Enable pharmacy'}
        </Button>
      </div>
    </form>
  </Modal>
}

function AddPharmacy() {
  const navigate = useNavigate()
  const create = usePlatformWrite<Pharmacy>()
  const [values, setValues] = useState({ pharmacy_name: '', pharmcode: '', branch_name: 'Main Branch', full_name: '', email: '', password: '' })
  const [codeEdited, setCodeEdited] = useState(false)
  const [passwordVisible, setPasswordVisible] = useState(false)
  function patch(field: keyof typeof values, value: string) { setValues(current => ({ ...current, [field]: value })) }
  return <><Link className="platform-back" to={root + '/tenants'}><ArrowLeft size={16} aria-hidden /> All pharmacies</Link>
    <PageTitle title="Add pharmacy" description="Create a workspace, its first branch, and the owner’s sign-in." />
    <form className="platform-card platform-onboarding" onSubmit={event => {
      event.preventDefault()
      create.mutate({ path: '/tenants', body: values }, { onSuccess: data => navigate(`${root}/tenants/${data.id}`) })
    }}>
      <section>
        <div className="platform-section-heading"><span className="platform-icon platform-icon-green"><Store size={21} aria-hidden /></span>
          <h2>Pharmacy details</h2></div>
        <div className="form-grid">
          <Field label="Pharmacy name" required><Input autoComplete="organization" maxLength={255} required value={values.pharmacy_name} onChange={event => {
            const name = event.target.value
            setValues(current => ({ ...current, pharmacy_name: name, pharmcode: codeEdited ? current.pharmcode
              : name.toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 64).replace(/^-|-$/g, '') }))
          }} /></Field>
          <div><Field label="Pharmacy code" required><Input required pattern="[a-z0-9]+(?:\x2D[a-z0-9]+)*" maxLength={64} autoCapitalize="none" spellCheck={false}
            aria-describedby="platform-code-hint" value={values.pharmcode} onChange={event => { setCodeEdited(true); patch('pharmcode', event.target.value.toLowerCase()) }} /></Field>
          <p className="platform-field-hint" id="platform-code-hint">Use lowercase letters, numbers, or hyphens. Staff enter this code at sign-in.</p></div>
          <Field label="Default branch" required><Input required maxLength={255} value={values.branch_name} onChange={event => patch('branch_name', event.target.value)} /></Field>
        </div>
      </section>
      <section>
        <div className="platform-section-heading"><span className="platform-icon platform-icon-violet"><UsersRound size={21} aria-hidden /></span>
          <h2>Owner account</h2></div>
        <div className="form-grid">
          <Field label="Owner name" required><Input required maxLength={255} value={values.full_name} onChange={event => patch('full_name', event.target.value)} /></Field>
          <Field label="Owner email" required><Input type="email" required maxLength={255} value={values.email} onChange={event => patch('email', event.target.value)} /></Field>
          <div><div className="platform-password"><Field label="Initial password" required>
            <Input type={passwordVisible ? 'text' : 'password'} required minLength={8} maxLength={128} autoComplete="new-password"
              aria-describedby="platform-password-hint" value={values.password} onChange={event => patch('password', event.target.value)} />
          </Field><button type="button" aria-label={passwordVisible ? 'Hide password' : 'Show password'} onClick={() => setPasswordVisible(!passwordVisible)}>
            {passwordVisible ? <EyeOff size={19} aria-hidden /> : <Eye size={19} aria-hidden />}
          </button></div><p className="platform-field-hint" id="platform-password-hint">Use at least 8 characters.</p></div>
        </div>
      </section>
      <ErrorLine error={create.error} /><div className="form-actions">
        <Link className="button button-secondary" to={root + '/tenants'}>Cancel</Link>
        <Button type="submit" variant="primary" disabled={create.isPending}>{create.isPending ? 'Creating pharmacy…' : 'Create pharmacy'}</Button>
      </div>
    </form></>
}

const tabs = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard }, { id: 'team', label: 'Branches & users', icon: UsersRound },
  { id: 'features', label: 'Feature flags', icon: SlidersHorizontal }, { id: 'whatsapp', label: 'WhatsApp configuration', icon: MessageCircle },
] as const

function PharmacyDetail() {
  const { tenantId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = tabs.find(item => item.id === params.get('tab'))?.id ?? 'overview'
  const [editingStatus, setEditingStatus] = useState(false)
  const { data, isPending, error } = usePlatformApi<Detail>(`/tenants/${tenantId}`)
  if (isPending) return <Loading label="Loading pharmacy…" />
  if (!data) return <ErrorLine error={error} />
  return <>
    <Link className="platform-back" to={root + '/tenants'}><ArrowLeft size={16} aria-hidden /> All pharmacies</Link>
    <PageTitle title={data.name} description={data.pharmcode}>
      <SupportButton tenantId={data.id} disabled={!data.is_active} />
    </PageTitle>
    <nav className="platform-tabs" aria-label="Pharmacy sections">{tabs.map(({ id, label, icon: Icon }) =>
      <button type="button" key={id} aria-current={tab === id ? 'page' : undefined} onClick={() => setParams(id === 'overview' ? {} : { tab: id })}>
        <Icon size={17} aria-hidden />{label}
      </button>)}</nav>
    {tab === 'overview' && <>
      <div className="platform-detail-grid">
        <SubscriptionCard key={data.id} tenantId={data.id} subscription={data.subscription} flags={data.feature_flags}
          branches={data.branch_count} users={data.usage.active_users} />
        <section className="platform-card platform-access-card">
          <div className="platform-card-heading"><h2>Pharmacy access</h2><PharmacyStatus active={data.is_active} /></div>
          <p className="platform-subtle">{data.is_active ? 'Staff can sign in to this pharmacy.' : 'Staff sign-in is disabled for this pharmacy.'}</p>
          {data.suspended_reason && <p className="platform-warning"><strong>Suspension reason</strong><br />{data.suspended_reason}</p>}
          <div className="platform-access-actions">
            <Button role="switch" aria-checked={data.is_active} aria-label="Pharmacy access" variant={data.is_active ? 'secondary' : 'primary'}
              onClick={() => setEditingStatus(true)}><CirclePause size={17} aria-hidden />{data.is_active ? 'Disable access' : 'Enable access'}</Button>
          </div>
        </section>
      </div>
      <section className="platform-card platform-profile-card">
        <div className="platform-section-heading"><span className="platform-icon platform-icon-blue"><Building2 size={21} aria-hidden /></span><h2>Pharmacy profile</h2></div>
        <dl className="platform-profile-grid">
          <div><dt>Registered</dt><dd>{listedDate(data.created_at)}</dd></div>
          <div><dt>Sales records</dt><dd>{data.usage.sales.toLocaleString('en-IN')}</dd></div>
          <div><dt>GST number</dt><dd>{data.gst_number || 'Not provided'}</dd></div>
          <div><dt>Owner contact</dt><dd>{data.owner_contact || 'Not provided'}</dd></div>
          <div><dt>Address</dt><dd>{data.address || 'Not provided'}</dd></div>
          <div><dt>WhatsApp</dt><dd><Link className="platform-text-link" to="?tab=whatsapp">{data.whatsapp_enabled ? 'Enabled' : 'Off'} <ArrowRight size={15} aria-hidden /></Link></dd></div>
        </dl>
      </section>
    </>}
    {tab === 'team' && <>
      <section className="platform-card platform-team-card"><div className="platform-card-heading"><h2>Branches</h2><span>{data.usage.active_branches} active</span></div>
        <Table rows={data.branches} columns={[{ key: 'name' }, { key: 'code' }, { key: 'is_active', label: 'Status', render: row => <PharmacyStatus active={row.is_active} /> }]} />
      </section>
      <section className="platform-card platform-team-card"><div className="platform-card-heading"><h2>Users</h2><span>{data.usage.active_users} active</span></div>
        <Table rows={data.users} columns={[{ key: 'full_name', label: 'Name' }, { key: 'email' },
          { key: 'role', render: row => <Badge value={row.role} /> },
          { key: 'is_active', label: 'Status', render: row => <PharmacyStatus active={row.is_active === true} /> }]} />
      </section>
    </>}
    {tab === 'features' && <FeatureForm key={data.id} detail={data} />}
    {tab === 'whatsapp' && <section className="platform-card platform-configuration"><h2>Central WhatsApp</h2><p>Enable inbox access under Feature flags. This pharmacy uses the platform sender.</p><Link className="platform-text-link" to={root + '/whatsapp'}>Manage central sender and usage</Link></section>}
    {editingStatus && <StatusDialog key={data.id} pharmacy={data} close={() => setEditingStatus(false)} />}
  </>
}

function FeatureForm({ detail }: { detail: Detail }) {
  const [flags, setFlags] = useState(detail.feature_flags)
  const save = usePlatformWrite<{ feature_flags: FeatureFlags }>()
  return <form className="platform-card platform-configuration stack" onSubmit={event => {
    event.preventDefault()
    save.mutate({ path: `/tenants/${detail.id}/features`, method: 'PATCH', body: flags },
      { onSuccess: result => setFlags(result.feature_flags) })
  }}>
    <div className="platform-card-heading"><div><h2>Feature flags</h2><p>Control which tools this pharmacy can use.</p></div></div>
    <FeatureSwitches value={flags} update={switches => setFlags({ ...flags, ...switches })} />
    <div className="platform-section-heading"><h3>Usage limits</h3></div>
    <div className="form-grid">
      <Field label="Max branches"><Input type="number" required min={1} max={10000} value={flags.max_branches || ''}
        onChange={event => setFlags({ ...flags, max_branches: Number(event.target.value) })} /></Field>
      <Field label="Max active users"><Input type="number" required min={1} max={10000} value={flags.max_users || ''}
        onChange={event => setFlags({ ...flags, max_users: Number(event.target.value) })} /></Field>
    </div>
    <ErrorLine error={save.error} />{save.isSuccess && <p className="platform-info" role="status">Feature flags saved.</p>}
    <div className="form-actions"><Button type="submit" variant="primary" disabled={save.isPending}>Save feature flags</Button></div>
  </form>
}
