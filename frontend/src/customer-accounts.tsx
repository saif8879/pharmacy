import { lazy, Suspense, useState } from 'react'
import { AlertTriangle, Pencil } from 'lucide-react'
import { isReadOnly, localDate, money, pathWith, useApi, useWrite, type Page, type Profile, type Row } from './api'
import type { Summary } from './customer-families'
import { Badge, Button, ErrorLine, Field, Input, Loading, Modal, Pagination } from './ui'
import { ContactSettings } from './whatsapp'
import { cents } from './documents'

const FamilyPanel = lazy(() => import('./customer-families'))

type Care = { version: number; conditions: string; medical_consent: boolean; credit_consent: boolean }
type Account = {
  name: string; phone: string; outstanding: string; branch_due: string; oldest_days: number | null
  credit_limit: string | null; max_days: number | null; care: Care | null
  medical_flag: boolean; medical_alert: boolean; credit_alert: boolean
}
type Policy = {
  credit_limit: string | null; max_days: number | null
}
type Activity = Row & {
  customer: string; patient: string; family_member_id: string | null; net_total: number
  id: string; branch: string; date: string; invoice: string; status: string; total: string; paid: string; due: string
  items: { name: string; qty: number; returned: number }[]
  payments: { date: string; amount: string; direction: string; mode: string }[]
}

export function useAccount(id: string) {
  return useApi<Account>(id ? `/customers/${id}/account` : null, 0, 2500)
}

export function creditIssue(account: Account | undefined, extra: number) {
  if (!account || extra <= 0) return ''
  if (account.max_days && account.oldest_days !== null && account.oldest_days >= account.max_days)
    return 'Credit paused. Collect overdue payments or take full payment for this bill.'
  if (account.credit_limit !== null && cents(account.outstanding) + extra > cents(account.credit_limit))
    return 'Credit limit exceeded. Collect at least ' + money(Math.min(extra, extra + cents(account.outstanding) - cents(account.credit_limit)) / 100) + ' on this bill.'
  return ''
}

export function AccountSummary({ account, family = false, extra = 0 }: { account: Account; family?: boolean; extra?: number }) {
  const due = cents(account.outstanding)
  const issue = creditIssue(account, extra)
  return <section className="customer-balance stack" aria-label="Customer account" aria-live="polite">
    <div className="flex flex-wrap items-center gap-2">
      <strong className="grow">{account.name} · {account.phone}</strong>
      <Badge value={due ? `${money(account.outstanding)} outstanding` : 'No outstanding dues'} tone={due ? 'red' : 'green'} />
    </div>
    {due > 0 && <p className="text-danger font-medium">Unpaid bills · Oldest {account.oldest_days} days · This branch {money(account.branch_due)} · Other branches {money((due - cents(account.branch_due)) / 100)}</p>}
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted">
      <span>All branches · Credit limit {account.credit_limit === null ? 'not set' : money(account.credit_limit)}</span>
      {account.max_days && <span>Credit stops at {account.max_days} days</span>}
      {extra > 0 && <strong>After this sale {money((due + extra) / 100)}</strong>}
    </div>
    {issue && <p role="alert" className="error-line"><AlertTriangle size={16} />{issue}</p>}
    {!family && account.medical_flag && <div className="rounded-lg bg-white p-3 border border-slate-200">
      <strong>{account.care ? 'Medical conditions · ' + account.care.conditions : 'Medical history recorded · Ask a pharmacist to review'}</strong>
      <p className="text-muted">Review with a pharmacist before checkout. Clinical information stays in this app.</p>
    </div>}
  </section>
}

function CareEditor({ id, initial, close }: { id: string; initial: Care; close: () => void }) {
  const [form, setForm] = useState(initial)
  const save = useWrite()
  return <Modal drawer title="Medical history" onClose={close}><form className="stack" onSubmit={event => {
    event.preventDefault()
    save.mutate({ path: `/customers/${id}/care`, method: 'PUT', body: form }, { onSuccess: close })
  }}>
    <Field label="Existing medical conditions"><textarea rows={4} className="input h-auto" maxLength={500} value={form.conditions}
      placeholder="Enter recorded conditions" onChange={e => setForm({ ...form, conditions: e.target.value })} /></Field>
    <p className="notice">Medical conditions are restricted to authorized staff. WhatsApp cannot be used to send medical history.</p>
    <ErrorLine error={save.error} />
    <div className="form-actions"><Button onClick={close}>Cancel</Button><Button variant="primary" type="submit" disabled={save.isPending}>Save permissions & history</Button></div>
  </form></Modal>
}

export function CustomerAccount({ id, profile, settle }: { id: string; profile: Profile; settle: (balance: number) => void }) {
  const account = useAccount(id)
  const [editing, setEditing] = useState(false)
  const [offset, setOffset] = useState(0)
  const [view, setView] = useState('individual')
  const family = useApi<Summary>(`/customers/${id}/family`, 0, 5000)
  const history = useApi<Page<Activity>>(pathWith(`/customers/${id}/activity`, {
    offset, scope: view === 'individual' ? 'individual' : 'family',
    patient_id: ['individual', 'family'].includes(view) ? undefined : view,
  }), 0, 5000)
  function changeView(next: string) { setView(next); setOffset(0) }
  const data = account.data
  if (!data) return account.error ? <ErrorLine error={account.error} /> : <Loading />
  const finance = ['owner_admin', 'accountant'].includes(profile.user.role)
  return <>
    <AccountSummary account={data} />
    <ErrorLine error={account.error ?? history.error} />
    {!isReadOnly(profile) && <div className="flex flex-wrap gap-2">
      {data.care && profile.feature_flags.whatsapp_enabled && <ContactSettings id={id} />}
      {data.care && <Button onClick={() => setEditing(true)}><Pencil size={15} /> Medical history</Button>}
      {finance && cents(data.branch_due) > 0 && <Button variant="primary" onClick={() => settle(Number(data.branch_due))}>Collect payment · This branch</Button>}
    </div>}
    {editing && data.care && <CareEditor initial={data.care} id={id} close={() => setEditing(false)} />}
    <ErrorLine error={family.error} />
    {family.data && <Suspense fallback={<Loading />}><FamilyPanel id={id} profile={profile} group={family.data} reset={() => changeView('individual')} /></Suspense>}
    <div className="section-heading"><h3>Purchases & payments</h3><Badge value="All branches" /></div>
    {family.data && <Field label="Show history for"><select className="input" value={view} onChange={e => changeView(e.target.value)}>
      <option value="individual">This account including dependents</option>
      <option value="family">Whole family</option>
      {family.data.members.map(member => <optgroup key={member.id} label={member.name + ' · ' + member.phone}>
        <option value={member.id}>{member.name} only</option>
        {member.dependents.map(person => <option key={person.id} value={person.id}>{person.name} · {person.relation || 'Dependent'}</option>)}
      </optgroup>)}
    </select></Field>}
    {history.isPending && <Loading />}
    {!history.data?.total && history.isSuccess && <p className="text-sm text-muted">No completed purchases.</p>}
    {history.data?.items.map(row => <details key={row.id} className="account-entry">
      <summary><strong>{row.branch} · {row.invoice}</strong>
        <span className="block">{row.patient}{row.family_member_id && ' · Billed to ' + row.customer}</span>
        <span className="block text-muted">{localDate(row.date)} · {row.status.replaceAll('_', ' ')}</span>
        <span>Bill {money(row.total)} · {Number(row.total) !== Number(row.net_total) && 'After returns ' + money(row.net_total) + ' · '}Net paid {money(row.paid)} · </span>
        <strong className={cents(row.due) ? 'text-danger' : 'text-brand-deep'}>{cents(row.due) ? 'Due ' + money(row.due) : 'Settled'}</strong>
      </summary>
      {row.items.map((line, i) => <p key={i}>{line.name} × {line.qty}{line.returned > 0 && ' · Returned ' + line.returned}</p>)}
      {row.payments.map((payment, i) => <p key={i}>{localDate(payment.date)} · {payment.mode} · {payment.direction === 'outflow' ? 'Refund' : 'Received'} {money(payment.amount)}</p>)}
      {!row.payments.length && <p>No payments recorded.</p>}
    </details>)}
    <Pagination page={history.data} offset={offset} onChange={setOffset} />
  </>
}

export function CreditSettings({ profile }: { profile: Profile }) {
  const settings = useApi<Policy>('/settings/credit')
  return settings.data ? <PolicyForm initial={settings.data} profile={profile} /> : settings.error ? <ErrorLine error={settings.error} /> : <Loading />
}

function PolicyForm({ initial, profile }: { initial: Policy; profile: Profile }) {
  const [form, setForm] = useState(initial)
  const write = useWrite()
  function update(change: Partial<Policy>) { write.reset(); setForm({ ...form, ...change }) }
  return <form className="stack" onSubmit={e => {
    e.preventDefault()
    write.mutate({ path: '/settings/credit', method: 'PUT', body: form })
  }}>
    <h2>Customer credit & alerts</h2>
    <p className="text-muted text-sm">Limits apply per customer across all branches. Leave a limit blank to disable it. Fully paid purchases remain available.</p>
    <div className="form-grid">
      <Field label="Maximum outstanding (₹)"><Input type="number" min="0" step="0.01" value={form.credit_limit ?? ''} onChange={e => update({ credit_limit: e.target.value || null })} /></Field>
      <Field label="Stop new credit at age (days)"><Input type="number" min="1" max="36500" value={form.max_days ?? ''} onChange={e => update({ max_days: e.target.value ? Number(e.target.value) : null })} /></Field>
    </div>
    <h3>Customer communication</h3>
    <p className="notice">The platform manages one WhatsApp number. Set customer preferences under Customers. Clinical alerts stay inside this app.</p>
    <ErrorLine error={write.error} />
    {write.isSuccess && <p className="notice" role="status">Customer credit and alert settings saved.</p>}
    <div className="form-actions"><Button type="submit" variant="primary" disabled={write.isPending || isReadOnly(profile)}>Save credit & alerts</Button></div>
  </form>
}
