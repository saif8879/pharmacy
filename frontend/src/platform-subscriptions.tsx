import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { CalendarDays, Check, CreditCard, GitBranch, Minus, Pencil, Plus, ShieldCheck, UsersRound } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { beginSupport, label, localDate, money, type FeatureFlags, type Row, type SubscriptionStatus, type SupportGrant } from './api'
import { platformRequest, usePlatformApi, usePlatformWrite } from './platform-api'
import { PlatformSwitch } from './platform-controls'
import { Badge, Button, Empty, ErrorLine, Field, Input, Loading, Modal, PageTitle } from './ui'

type Switches = Omit<FeatureFlags, 'max_branches' | 'max_users'>
type Plan = Row & {
  id: string; name: string; monthly_price: string; max_branches: number; max_users: number;
  default_feature_flags: Switches; is_active: boolean;
}
export type Subscription = {
  plan_id: string | null; plan: Plan | null; subscription_status: SubscriptionStatus;
  effective_subscription_status: SubscriptionStatus; subscription_ends_at: string | null;
}

const featureOptions = [
  ['whatsapp_enabled', 'WhatsApp', 'Grants access to the central inbox and approved administrative notices.'],
  ['bulk_import_enabled', 'Bulk import', 'Upload medicines from a CSV or spreadsheet.'],
  ['tally_export_enabled', 'Tally export', 'Download accounting data for Tally.'],
  ['custom_fields_enabled', 'Custom fields', 'Add extra fields to pharmacy records and forms.'],
] as const
const defaultSwitches: Switches = {
  whatsapp_enabled: false, bulk_import_enabled: true, tally_export_enabled: true, custom_fields_enabled: true,
}
const statusOptions: SubscriptionStatus[] = ['trial', 'active', 'past_due', 'expired']

export function FeatureSwitches({ value, update }: { value: Switches; update: (flags: Switches) => void }) {
  return <div className="platform-toggle-grid">{featureOptions.map(([key, title, detail]) =>
    <PlatformSwitch key={key} title={title} detail={detail} checked={value[key]} onChange={checked => update({ ...value, [key]: checked })} />)}</div>
}

export function Plans() {
  const query = usePlatformApi<Plan[]>('/plans')
  const [editing, setEditing] = useState<Plan | 'new'>()
  const [notice, setNotice] = useState('')
  return <><PageTitle title="Subscription plans" description="Set monthly prices, usage limits, and default features for pharmacies.">
    <Button variant="primary" onClick={() => setEditing('new')}><Plus size={17} aria-hidden /> Add plan</Button></PageTitle>
    <ErrorLine error={query.error} />
    {notice && <p className="platform-info" role="status"><Check size={17} aria-hidden />{notice}</p>}
    {query.isPending && <section className="platform-card"><Loading label="Loading plans…" /></section>}
    {query.data && (query.data.length ? <div className="platform-plan-grid">{query.data.map((plan, index) => <article className="platform-card platform-plan" key={plan.id}>
      <div className="platform-card-heading"><span className={`platform-icon platform-icon-${['green', 'blue', 'violet'][index % 3]}`}>
        <CreditCard size={21} aria-hidden />
      </span><Badge value={plan.is_active ? 'active' : 'inactive'} /></div>
      <h2>{plan.name}</h2><p className="platform-price"><strong>{money(plan.monthly_price)}</strong><span>/ month</span></p>
      <ul className="platform-plan-limits">
        <li><GitBranch size={17} aria-hidden /> <strong>{plan.max_branches.toLocaleString('en-IN')}</strong> {plan.max_branches === 1 ? 'branch' : 'branches'}</li>
        <li><UsersRound size={17} aria-hidden /> <strong>{plan.max_users.toLocaleString('en-IN')}</strong> active users</li>
      </ul>
      <ul className="platform-plan-features" aria-label="Default features">{featureOptions.map(([key, title]) => <li key={key}>
        {plan.default_feature_flags[key] ? <Check size={16} className="platform-included" aria-hidden /> : <Minus size={16} aria-hidden />}
        {title}<span className="sr-only">{plan.default_feature_flags[key] ? ' included' : ' unavailable'}</span>
      </li>)}</ul>
      <Button aria-label={`Edit ${plan.name}`} onClick={() => { setNotice(''); setEditing(plan) }}><Pencil size={16} aria-hidden /> Edit plan</Button>
    </article>)}</div> : <section className="platform-card"><Empty>No subscription plans yet.</Empty></section>)}
    {editing && <PlanEditor plan={editing === 'new' ? undefined : editing} close={() => setEditing(undefined)} saved={name => {
      setEditing(undefined); setNotice(`${name} saved.`)
    }} />}
  </>
}

function PlanEditor({ plan, close, saved }: { plan?: Plan; close: () => void; saved: (name: string) => void }) {
  const [values, setValues] = useState({
    name: plan?.name ?? '', monthly_price: plan?.monthly_price ?? '',
    max_branches: plan?.max_branches ?? 5, max_users: plan?.max_users ?? 20,
    default_feature_flags: plan?.default_feature_flags ?? defaultSwitches, is_active: plan?.is_active ?? true,
  })
  const save = usePlatformWrite<Plan>()
  return <Modal className="platform-dialog" drawer title={plan ? 'Edit plan' : 'Add plan'} onClose={() => { if (!save.isPending) close() }}>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      save.mutate({ path: plan ? `/plans/${plan.id}` : '/plans', method: plan ? 'PATCH' : 'POST', body: values }, { onSuccess: result => saved(result.name) })
    }}>
      <div className="form-grid">
        <Field label="Plan name" required><Input data-autofocus required maxLength={100} value={values.name}
          onChange={event => setValues({ ...values, name: event.target.value })} /></Field>
        <Field label="Monthly price (INR)" required><Input type="number" required min={0} max="9999999999.99" step="0.01" value={values.monthly_price}
          onChange={event => setValues({ ...values, monthly_price: event.target.value })} /></Field>
        <Field label="Max branches" required><Input type="number" required min={1} max={10000} value={values.max_branches || ''}
          onChange={event => setValues({ ...values, max_branches: Number(event.target.value) })} /></Field>
        <Field label="Max active users" required><Input type="number" required min={1} max={10000} value={values.max_users || ''}
          onChange={event => setValues({ ...values, max_users: Number(event.target.value) })} /></Field>
      </div>
      <fieldset className="platform-fieldset"><legend>Default features</legend>
        <FeatureSwitches value={values.default_feature_flags} update={flags => setValues({ ...values, default_feature_flags: flags })} />
      </fieldset>
      <PlatformSwitch title="Available for assignment" detail="Allow admins to select this plan for a pharmacy." checked={values.is_active}
        onChange={is_active => setValues({ ...values, is_active })} />
      <ErrorLine error={save.error} /><div className="form-actions">
        <Button onClick={close} disabled={save.isPending}>Cancel</Button><Button type="submit" variant="primary" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save plan'}</Button>
      </div>
    </form>
  </Modal>
}

function dateInput(value: string | null) {
  if (!value) return ''
  const date = new Date(value)
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16)
}

function UsageBar({ title, count, limit }: { title: string; count: number; limit: number }) {
  return <label className="platform-usage"><span>{title} <strong>{count} / {limit}</strong></span>
    <progress className={`platform-progress${count >= limit ? ' is-at-limit' : ''}`} value={Math.min(count, limit)} max={limit} />
  </label>
}

export function SubscriptionCard({ tenantId, subscription, branches, users, flags }: {
  tenantId: string; subscription: Subscription; branches: number; users: number; flags: FeatureFlags;
}) {
  const query = usePlatformApi<Plan[]>('/plans')
  const [editing, setEditing] = useState(false)
  const [saved, setSaved] = useState(false)
  const state = subscription.effective_subscription_status
  return <section className="platform-card platform-subscription">
    <div className="platform-card-heading"><div className="platform-section-heading">
      <span className="platform-icon platform-icon-green"><CreditCard size={21} aria-hidden /></span><h2>Subscription</h2>
    </div><Badge value={state} tone={state === 'expired' ? 'red' : state === 'past_due' ? 'orange' : undefined} /></div>
    <dl className="platform-subscription-facts"><div><dt>Current plan</dt><dd>{subscription.plan?.name ?? 'Unassigned'}</dd></div>
      <div><dt>Expires</dt><dd><CalendarDays size={15} aria-hidden />{subscription.subscription_ends_at ? localDate(subscription.subscription_ends_at) : 'No expiry set'}</dd></div></dl>
    <div className="platform-usage-grid"><UsageBar title="Branches" count={branches} limit={flags.max_branches} />
      <UsageBar title="Active users" count={users} limit={flags.max_users} /></div>
    <ErrorLine error={query.error} />
    {saved && <p className="platform-info" role="status"><Check size={17} aria-hidden /> Subscription saved.</p>}
    <div className="platform-access-actions"><Button onClick={() => { setSaved(false); setEditing(true) }} disabled={!query.data}>
      <Pencil size={16} aria-hidden /> Edit subscription
    </Button></div>
    {editing && <SubscriptionEditor tenantId={tenantId} subscription={subscription} plans={query.data ?? []}
      close={() => setEditing(false)} saved={() => { setEditing(false); setSaved(true) }} />}
  </section>
}

function SubscriptionEditor({ tenantId, subscription, plans, close, saved }: {
  tenantId: string; subscription: Subscription; plans: Plan[]; close: () => void; saved: () => void;
}) {
  const [plan, setPlan] = useState(subscription.plan_id ?? '')
  const [status, setStatus] = useState(subscription.subscription_status)
  const initialExpiry = dateInput(subscription.subscription_ends_at)
  const [expiry, setExpiry] = useState(initialExpiry)
  const save = usePlatformWrite()
  return <Modal className="platform-dialog" title="Edit subscription" onClose={() => { if (!save.isPending) close() }}>
    <form className="stack" onSubmit={event => {
      event.preventDefault()
      save.mutate({ path: `/tenants/${tenantId}/subscription`, method: 'PATCH', body: {
        plan_id: plan || null, subscription_status: status,
        ...(expiry !== initialExpiry ? { subscription_ends_at: expiry ? new Date(expiry).toISOString() : null } : {}),
      } }, { onSuccess: saved })
    }}>
      <Field label="Plan"><select aria-label="Plan" className="input" value={plan} onChange={event => setPlan(event.target.value)}>
        <option value="">Unassigned</option>{plans.filter(row => row.is_active || row.id === subscription.plan_id).map(row =>
          <option key={row.id} value={row.id}>{row.name}{row.is_active ? '' : ' (inactive)'}</option>)}
      </select></Field>
      {plan && plan !== subscription.plan_id && <p className="platform-info">Assigning this plan applies its default features and limits to the pharmacy.</p>}
      <Field label="Subscription status"><select aria-label="Subscription status" className="input" value={status} onChange={event => setStatus(event.target.value as SubscriptionStatus)}>
        {statusOptions.map(option => <option key={option} value={option}>{label(option)}</option>)}
      </select></Field>
      <Field label="Expires at (local time)"><Input type="datetime-local" value={expiry} onChange={event => setExpiry(event.target.value)} /></Field>
      <ErrorLine error={save.error} /><div className="form-actions"><Button onClick={close} disabled={save.isPending}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save subscription'}</Button></div>
    </form>
  </Modal>
}

export function SupportButton({ tenantId, disabled }: { tenantId: string; disabled: boolean }) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const navigate = useNavigate()
  const start = useMutation({
    gcTime: 0,
    mutationFn: () => platformRequest<SupportGrant>(`/tenants/${tenantId}/impersonate`, 'POST', { reason: reason.trim() }),
    onSuccess: grant => {
      beginSupport(grant, `/super-admin/tenants/${tenantId}`)
      setOpen(false)
      navigate(`/${grant.pharmcode}`)
    },
  })
  function close() { if (!start.isPending) { setOpen(false); start.reset() } }
  return <><Button onClick={() => { setReason(''); setOpen(true) }} disabled={disabled}><ShieldCheck size={17} aria-hidden /> Login as Support</Button>
    {open && <Modal className="platform-dialog" title="Start support session" onClose={close}>
      <form className="stack" onSubmit={event => { event.preventDefault(); start.mutate() }}>
        <p className="platform-info">Open a read-only owner view for up to 15 minutes. The reason is recorded in the audit log.</p>
        <Field label="Support reason" required><textarea className="input" data-autofocus rows={3} required maxLength={500} value={reason}
          onChange={event => setReason(event.target.value)} /></Field>
        <ErrorLine error={start.error} /><div className="form-actions"><Button onClick={close} disabled={start.isPending}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!reason.trim() || start.isPending}>Start read-only session</Button></div>
      </form>
    </Modal>}
  </>
}
