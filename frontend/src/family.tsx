import { useState } from 'react'
import { ArrowDownRight, ArrowUpRight, Bell, Building2, CalendarDays, Download, FilePlus2, Plus, Users } from 'lucide-react'
import { Bar, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { download, isReadOnly, label, money, pathWith, switchBranch, useApi, useWrite, type Profile, type Row } from './api'
import { asText, Badge, Button, ErrorLine, Field, Input, Loading, Modal, PageTitle, Table, Tabs } from './ui'
import { Customers, Expenses, NewSale, Register, Activity } from './family-records'
import './family.css'

type Business = { name: string; id: string; address: string | null; code: string | null; role: string; financial: boolean; active: boolean }
type Network = { items: Business[]; manage: boolean; today: string }
type Report = {
  start: string; end: string; previous_start: string; previous_end: string; current: Row; previous: Row
  trend: Row[]; categories?: Row[]; businesses: Row[]; customers?: Row[]; products: Row[]
  customer_count: number; follow_ups?: number; outstanding?: number; today?: number; month?: number
}
const periods = ['day', 'week', 'month', 'year']
const names: Record<string, string> = { cogs: 'Cost of goods sold', invoices: 'Sales count', sales: 'Sales incl. tax', collected: 'Net collections' }
const title = (k: string) => names[k] ?? label(k)
const values = (k: string, n: unknown) => n == null ? '—' : ['quantity', 'invoices'].includes(k) ? String(n) : money(n)
const columns = (keys: string[]) => keys.map(key => ({ key, label: title(key), render: (r: Row) => ['category', 'name', 'date'].includes(key) ? asText(r[key]) : values(key, r[key]) }))

export default function FamilyBusiness({ profile }: { profile: Profile }) {
  const network = useApi<Network>('/family/businesses', 0, 15000)
  const [manage, open] = useState(false)
  const data = network.data
  if (!data || network.error) return network.error ? <ErrorLine error={network.error} /> : <Loading />
  const selected = data.items.find(b => b.active && b.id === profile.active_branch_id) ?? data.items.find(b => b.active)
  const canManage = data.manage && !isReadOnly(profile)
  return <div className="stack family">
    <PageTitle title="Family business" description={selected ? selected.name + ' · ' + (selected.role === 'owner' ? 'Business owner' : label(selected.role)) : 'No active businesses'}>
      {canManage && <Button onClick={() => open(true)}><Building2 size={16} /> Manage businesses</Button>}
    </PageTitle>
    {manage && <Businesses items={data.items} active={selected?.id} close={() => open(false)} />}
    {selected ? <Workspace key={selected.id + selected.role + String(selected.financial)} business={selected} today={data.today} owner={canManage} readOnly={isReadOnly(profile)} />
      : <p className="notice">{canManage ? 'Add or reactivate a business to start.' : 'Ask the owner for access to an active business.'}</p>}
  </div>
}

function Workspace({ business: b, owner, today, readOnly }: { business: Business; owner: boolean; today: string; readOnly: boolean }) {
  const [tab, view] = useState('overview')
  const [period, setPeriod] = useState('month')
  const [anchor, select] = useState(today)
  const [modal, open] = useState('')
  const [error, fail] = useState<unknown>()
  const [due, setDue] = useState(false)
  const root = '/family/' + b.id
  const query = useApi<Report>(pathWith(root + '/report', { period, anchor }), 0, 15000)
  const r = query.data
  const staff = b.role !== 'viewer'
  const canSell = !readOnly && ['owner', 'manager'].includes(b.role)
  const books = staff && b.financial
  const tabs = ['overview', ...(staff ? ['sales', 'customers'] : []), ...(books ? ['expenses'] : []), 'reports', ...(books ? ['activity'] : []), ...(owner ? ['members'] : [])]
  const range = { start: r?.start ?? today, end: r?.end ?? today }
  return <>
    <div className="flex flex-wrap items-center gap-2">
      <div className="family-period">{periods.map(p => <button key={p} aria-pressed={p === period} onClick={() => setPeriod(p)}>{label(p)}</button>)}</div>
      <div className="flex gap-2 items-center"><CalendarDays size={17} className="text-muted" /><Input type="date" aria-label="Date in reporting period" max={today} min="1901-01-01" value={anchor} onChange={e => select(e.target.value || today)} /></div>
      <span className="grow text-muted text-sm">{r && r.start + ' – ' + r.end}</span>
      {books && !readOnly && <Button onClick={() => open('expense')}><FilePlus2 size={16} /> Add expense</Button>}
      {canSell && <Button variant="primary" onClick={() => open('sale')}><Plus size={16} /> Record sale</Button>}
    </div>
    <Tabs tabs={tabs.map(id => ({ id, label: label(id) }))} value={tab} onChange={id => { view(id); setDue(false) }} />
    {modal === 'sale' && <NewSale root={root} close={() => open('')} />}
    {modal === 'expense' && <Expenses.Form root={root} today={today} close={() => open('')} />}
    <ErrorLine error={query.error ?? error} />
    {query.isPending && <Loading />}
    {r && !query.error && <>
      {tab === 'overview' && <>
        {!!r.follow_ups && <button className="notice flex items-center gap-2 text-left" onClick={() => { setDue(true); view('customers') }}><Bell size={16} />{r.follow_ups} customer follow-up{r.follow_ups > 1 ? 's' : ''} due · Review list</button>}
        <section className="family-strip">
          {r.today != null && <><div>Sales today<strong>{money(r.today)}</strong></div><div>Sales this month<strong>{money(r.month)}</strong></div></>}
          {r.outstanding != null && <div>Pending payments now<strong>{money(r.outstanding)}</strong></div>}
          <div>Total customers<strong>{r.customer_count}</strong></div>
        </section>
        <div className="family-cards">{Object.keys(r.current).map(k => {
          const n = Number(r.current[k]), prev = Number(r.previous[k]), diff = n - prev
          return <section className="panel" data-metric={k} key={k}><p>{title(k)}</p><strong className={n < 0 ? 'text-danger' : ''}>{values(k, n)}</strong>
            <small>{diff !== 0 && (diff < 0 ? <ArrowDownRight size={14} /> : <ArrowUpRight size={14} />)}{prev ? (diff / Math.abs(prev) * 100).toFixed(1) + '%' : values(k, prev)} · prior {period}</small>
          </section>
        })}</div>
        <section className="panel stack"><div className="section-heading justify-between"><h2>{r.current.sales == null ? 'Sales count' : b.financial ? 'Sales and net profit' : 'Sales trend'}</h2>
          <span className="text-sm text-muted">{r.start} – {r.end}</span></div>
          <ResponsiveContainer height={240} width="100%" minWidth={0}>
            <ComposedChart data={r.trend} margin={{ left: 8, right: 12, top: 8 }}>
              <CartesianGrid stroke="#E2E8F0" vertical={false} /><XAxis dataKey="date" tickFormatter={v => String(v).slice(5)} fontSize={11} tickLine={false} />
              <YAxis width={55} tickFormatter={v => new Intl.NumberFormat('en-IN', { notation: 'compact' }).format(v)} fontSize={11} axisLine={false} />
              <Tooltip formatter={(v, k) => [values(String(k), v), title(String(k))]} cursor={{ fill: '#ECFDF5' }} />
              <Bar dataKey={r.current.sales != null ? 'sales' : 'invoices'} fill="#25D366" maxBarSize={70} radius={[4,4,0,0]} isAnimationActive={false} />
              {b.financial && <Line type="linear" dataKey="net_profit" stroke="#075E54" strokeWidth={2.5} dot={{ r: 2 }} isAnimationActive={false} />}
            </ComposedChart>
          </ResponsiveContainer>
          <p className="text-sm text-muted">Bars show {r.current.sales == null ? 'invoice count' : 'sales including tax'}.{b.financial && ' The line shows net profit after direct costs and expenses.'}</p>
        </section>
        <div className="grid gap-4 xl:grid-cols-2">
          {r.customers && <section className="panel stack"><h2>Top customers</h2><Table rows={r.customers} columns={columns(['name', 'invoices', 'sales'])} /></section>}
          <section className="panel stack"><h2>Best sellers</h2><Table rows={r.products} columns={columns(['name', 'quantity', ...(r.current.sales == null ? [] : ['revenue'])])} /></section>
        </div>
      </>}
      {tab === 'sales' && <Register key={r.start} root={root} {...range} />}
      {tab === 'customers' && <Customers root={root} today={today} due={due} toggle={setDue} create={canSell} collect={books && !readOnly} readOnly={readOnly} />}
      {tab === 'expenses' && <Expenses.List key={r.start} root={root} {...range} categories={r.categories ?? []} owner={b.role === 'owner' && !readOnly} />}
      {tab === 'activity' && <Activity root={root} />}
      {tab === 'members' && <Members business={b} />}
      {tab === 'reports' && <>
        <section className="panel stack"><div className="section-heading"><h2>Period comparison</h2>
          {books && <div className="flex gap-2">{['xlsx', 'pdf'].map(f => <Button key={f} onClick={() => { fail(null); void download(pathWith(root + '/export/' + f, { period, anchor }), b.name + '-' + r.start + '.' + f).catch(fail) }}><Download size={15} />{f === 'pdf' ? 'PDF' : 'Excel'}</Button>)}</div>}
        </div>
          <p className="text-muted text-sm">Current {r.start} – {r.end} · Previous {r.previous_start} – {r.previous_end}</p>
          <Table rows={Object.keys(r.current).map(k => ({ metric: title(k), current: values(k, r.current[k]), previous: values(k, r.previous[k]), change: values(k, Number(r.current[k]) - Number(r.previous[k])) }))} columns={['metric', 'current', 'previous', 'change'].map(key => ({ key }))} />
          {b.financial && <p className="text-sm text-muted">Revenue excludes tax and reflects discounts and returns on the original sale date. Collections use payment dates and deduct refunds. Pending payments cover all open invoices.</p>}
        </section>
        <section className="panel stack"><h2>Business comparison</h2><Table rows={r.businesses} columns={columns(['name', ...Object.keys(r.current)])} /></section>
        <section className="panel stack"><h2>{period === 'year' ? 'Monthly' : 'Daily'} breakdown</h2><Table rows={r.trend} columns={columns(['date', ...Object.keys(r.current)])} /></section>
        {r.customers && <section className="panel stack"><h2>Customer sales · top 8</h2><Table rows={r.customers} columns={columns(['name', 'invoices', 'sales', ...(b.financial ? ['pending_now'] : [])])} /></section>}
        <section className="panel stack"><h2>Product and service sales · top 8</h2><Table rows={r.products} columns={columns(['name', 'quantity', ...(r.current.sales != null ? ['revenue'] : []), ...(b.financial ? ['gross_profit'] : [])])} />{books && <p className="text-sm text-muted">Download the report for all customers, products, services and invoices.</p>}</section>
      </>}
    </>}
  </>
}

function Businesses({ items, active, close }: { items: Business[]; active?: string; close: () => void }) {
  const [edit, select] = useState<Business>()
  const save = useWrite()
  return <Modal drawer title="Manage businesses" onClose={close}><div className="stack">
    <p className="text-sm text-muted">Each business uses its own branch ledger. The business switcher in the top bar also selects the branch for counter sales.</p>
    {items.map(b => <div key={b.id} className="flex flex-wrap gap-2 items-center border-b border-line pb-2">
      <strong className="grow">{b.name}</strong>{b.id === active && <Badge value="Selected" tone="green" />}
      <Button onClick={() => select(b)}>Edit</Button>
      {b.active && b.id !== active && <Button onClick={() => { switchBranch(b.id); close() }}>Open</Button>}
      {b.id !== active && <Button disabled={save.isPending} onClick={() => {
        if (!b.active || window.confirm('Deactivate this business and suspend access to its branch?')) save.mutate({ path: '/branches/' + b.id, method: 'PATCH', body: { is_active: !b.active } })
      }}>{b.active ? 'Deactivate' : 'Reactivate'}</Button>}
    </div>)}
    <form className="stack" key={edit?.id ?? 'new'} onSubmit={e => {
      e.preventDefault()
      const values = new FormData(e.currentTarget)
      save.mutate({ path: '/branches' + (edit ? '/' + edit.id : ''), method: edit ? 'PATCH' : 'POST', body: { name: values.get('name'), code: values.get('code') || null, address: values.get('address') || null } }, { onSuccess: res => { close(); if (!edit) switchBranch(res.id) } })
    }}>
      <h3>{edit ? 'Edit business' : 'Add a business'}</h3>
      <Field label="Business name"><Input name="name" required defaultValue={edit?.name} /></Field>
      <Field label="Business code"><Input name="code" defaultValue={edit?.code ?? ''} /></Field>
      <Field label="Address"><Input name="address" defaultValue={edit?.address ?? ''} /></Field>
      <ErrorLine error={save.error} /><div className="form-actions">{edit && <Button onClick={() => select(undefined)}>Cancel</Button>}<Button type="submit" variant="primary" disabled={save.isPending}>{edit ? 'Save changes' : 'Create business'}</Button></div>
    </form>
  </div></Modal>
}

type Member = { id: string; name: string; email: string; grants: { branch_id: string; role: string; financial: boolean }[] }
function Members({ business }: { business: Business }) {
  const members = useApi<Member[]>('/family/members')
  const [edit, select] = useState<Member | null>()
  const save = useWrite()
  const path = '/family/' + business.id + '/members'
  const grant = edit?.grants.find(g => g.branch_id === business.id)
  const [role, setRole] = useState('viewer')
  return <section className="panel stack">
    <div className="section-heading"><h2>Access to {business.name}</h2><Button onClick={() => { select(null); setRole('viewer') }}><Users size={16} /> Add family member</Button></div>
    <p className="text-sm text-muted">The account owner controls access. Members sign in with your pharmacy code and their own email and password.</p>
    <ErrorLine error={members.error ?? save.error} />
    {members.data?.map(m => {
      const g = m.grants.find(a => a.branch_id === business.id)
      return <div key={m.id} className="flex flex-wrap gap-3 items-center border-t border-line pt-3">
        <div className="grow"><strong>{m.name}</strong><p className="text-sm text-muted">{m.email}</p></div>
        <Badge value={g ? g.role + (g.financial ? ' · finance' : '') : 'No access'} />
        <Button onClick={() => { setRole(g?.role ?? 'viewer'); select(m) }}>{g ? 'Edit permissions' : 'Grant access'}</Button>
        {g && <Button disabled={save.isPending} variant="danger" onClick={() => { if (window.confirm('Remove access to ' + business.name + '?')) save.mutate({ path: path + '/' + m.id, method: 'DELETE' }) }}>Revoke</Button>}
      </div>
    })}
    {edit !== undefined && <Modal drawer title={edit?.name ?? 'New family member'} onClose={() => select(undefined)}>
      <form className="stack" onSubmit={e => {
        e.preventDefault()
        const f = new FormData(e.currentTarget)
        save.mutate({ path: path + (edit ? '/' + edit.id : ''), method: edit ? 'PUT' : 'POST', body: { ...(!edit ? { name: f.get('name'), email: f.get('email'), password: f.get('password') } : {}), role, financial: role === 'accountant' || f.has('financial') } }, { onSuccess: () => select(undefined) })
      }}>
        {!edit && <><Field label="Full name"><Input required name="name" /></Field><Field label="Email"><Input type="email" name="email" required /></Field><Field label="Password"><Input type="password" name="password" autoComplete="new-password" minLength={8} required /></Field></>}
        <Field label="Role"><select className="input" value={role} onChange={e => setRole(e.target.value)}>{['viewer','manager','accountant'].map(r => <option key={r} value={r}>{label(r)}</option>)}</select></Field>
        {role !== 'accountant' && <label className="check"><input type="checkbox" name="financial" defaultChecked={grant?.financial} /> Allow financial access</label>}
        <p className="notice">{role === 'viewer' ? 'Viewers see aggregate counts. Financial access adds sales, collections, dues, expenses and profit totals.' : role === 'manager' ? 'Managers can sell and see customer records and invoice totals. Financial access adds expenses, collections, margin and exports.' : 'Accountants can review sales, manage expenses, collect dues and export financial reports. They cannot create sales.'}</p>
        <ErrorLine error={save.error} /><Button variant="primary" type="submit" disabled={save.isPending}>Save access</Button>
      </form>
    </Modal>}
  </section>
}
