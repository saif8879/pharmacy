import { useState } from 'react'
import { MessageCircle, RefreshCw } from 'lucide-react'
import { label, localDate, pathWith, type Row } from './api'
import { usePlatformApi, usePlatformWrite } from './platform-api'
import { asText, Badge, Button, ErrorLine, Field, Input, Loading, PageTitle, Table, Tabs } from './ui'

type Policy = { purposes: string[]; markets: string[]; daily_limit: number; per_second: number; retention_days: number; monthly_budget: number | null }
type Config = { phone_number_id?: string; waba_id?: string; display_phone?: string; zone: string; is_enabled: boolean; policy: Policy; verified_at?: string; last_event?: string; synced_at?: string }
type Data = { account: Config; templates: Row[]; rates: Row[]; privacy: Row[] }
type Usage = { total: Row; items: Row[]; groups: Row[]; pharmacies: Row[]; budget_alert: boolean; registered: number; active: number; customers: number; identities: number; free_used: number; dead_events: number }
const root = '/whatsapp'
const cards = (values: Record<string, string | number>) => <div className="wa-metrics">{Object.entries(values).map(([title, value]) => <div key={title}><small>{title}</small><strong>{value}</strong></div>)}</div>
const amount = (n: unknown) => n == null ? '—' : '₹' + Number(n).toLocaleString('en-IN', { maximumFractionDigits: 6 })
const cols = (fields: string[]) => fields.map(key => ({ key, render: (row: Row) =>
  ['estimate', 'actual', 'variance', 'rate', 'estimated_tax', 'actual_tax', 'price'].includes(key) ? amount(row[key]) :
    row[key] == null ? '—' : typeof row[key] === 'boolean' ? row[key] ? 'Yes' : 'No' : asText(row[key]) }))

export function CentralWhatsApp() {
  const query = usePlatformApi<Data>(root)
  const [tab, setTab] = useState('usage')
  const data = query.data
  const mutation = usePlatformWrite()
  if (!data) return query.error ? <ErrorLine error={query.error} /> : <Loading />
  const account = data.account
  const tabs = ['usage', 'connection', 'templates', 'pricing', 'privacy']
  return <div className="stack">
    <PageTitle title="Central WhatsApp" description="One business number across the pharmacy network">
      <Badge tone={account.is_enabled ? 'green' : 'gray'} value={account.is_enabled ? (account.verified_at && account.synced_at && Date.now() - Date.parse(account.synced_at) <= 86400000 ? 'Sender verified' : 'Verification required') : 'Sender offline'} />
    </PageTitle>
    <div className="panel flex flex-wrap gap-5 items-center"><MessageCircle size={24} className="text-brand-deep" />
      <div className="grow"><h2>{account.display_phone || 'No sender configured'}</h2><small>WABA {account.waba_id || 'not configured'}</small></div>
      <div><strong>{account.verified_at ? 'Webhook verified' : 'Webhook pending'}</strong><p className="text-sm text-muted">Last event · {localDate(account.last_event)}</p></div>
      <div><strong>{data.templates.filter(t => t.reviewed).length} reviewed templates</strong><p className="text-sm text-muted">Last sync · {localDate(account.synced_at)}</p></div>
    </div>
    <Tabs tabs={tabs.map(id => ({ id, label: label(id) }))} value={tab} onChange={setTab} />
    <ErrorLine error={mutation.error ?? query.error} />
    {tab === 'connection' && <Connection initial={account} />}
    {tab === 'usage' && <UsagePanel />}
    {tab === 'templates' && <section className="panel stack">
      <div className="section-heading"><h2>Template approvals</h2><Button disabled={mutation.isPending} onClick={() => mutation.mutate({ path: root + '/sync' })}><RefreshCw size={16} />Sync from Meta</Button></div>
      <p>Assign a purpose only after verifying the complete static text. Never approve medical information, commerce, promotions or payment details. The worker verifies the sender and refreshes templates every 12 hours.</p>
      <Table rows={data.templates} columns={[...cols(['name', 'language', 'category', 'status', 'body']), { key: 'purpose', render: row =>
        <select className="input min-w-40" aria-label={'Purpose for ' + row.name} disabled={!row.usable || row.status !== 'APPROVED' || mutation.isPending}
          value={asText(row.purpose)} onChange={e => mutation.mutate({ path: root + '/templates/' + row.id, method: 'PUT', body: { purpose: e.target.value || null } })}>
          <option value="">Disabled</option>{['service', 'receipt', 'payment', 'payment_due'].map(v => <option key={v} value={v}>{label(v)}</option>)}</select> }]} />
    </section>}
    {tab === 'pricing' && <section className="panel stack"><h2>Rates & invoice allocations</h2>
      <a className="text-link" href="https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing" target="_blank" rel="noreferrer">Open Meta rate cards ↗</a>
      <p>Import the effective INR card and applicable tax. Reconcile only delivered messages from a verified invoice allocation. Each file must contain a JSON array.</p>
      <Upload kind="rates" fields="market, currency, category, effective, tier, price, tax, source" />
      <Upload kind="reconcile" fields="wamid, invoice, actual, tax" />
      <Table rows={data.rates} columns={cols(['market', 'currency', 'category', 'effective', 'tier', 'price', 'tax', 'source', 'updated_at'])} />
    </section>}
    {tab === 'privacy' && <section className="panel stack"><h2>Pending privacy reviews</h2>
      <p>Verify identity and legal retention obligations first. Approval unlinks the communication identity and clears thread content. Financial and clinical records require separate review.</p>
      <Table rows={data.privacy} columns={[...cols(['kind', 'tenant_id', 'link_id', 'created_at']), { key: 'review', render: row => <div className="flex gap-2">
        {['approve', 'reject'].map(decision => <Button key={decision} disabled={mutation.isPending} onClick={() => {
          if (window.confirm(label(decision) + ' this verified privacy request?')) mutation.mutate({ path: root + '/privacy/' + row.id, body: { decision } })
        }}>{label(decision)}</Button>)}</div> }]} />
    </section>}
  </div>
}

function Upload({ kind, fields }: { kind: string; fields: string }) {
  const write = usePlatformWrite()
  const [error, setError] = useState('')
  return <div className="stack"><Field label={label(kind) + ' · ' + fields}><Input type="file" accept=".json" disabled={write.isPending}
    onChange={async e => {
      const file = e.target.files?.[0]
      if (!file) return
      e.target.value = ''
      setError('')
      try {
        const rows = JSON.parse(await file.text())
        if (!Array.isArray(rows)) throw new Error()
        if (window.confirm('Apply ' + rows.length + ' entries to ' + kind + '?')) write.mutate({ path: root + '/' + kind, body: rows })
      } catch { setError('Choose a valid JSON array.') }
    }} /></Field><ErrorLine error={write.error} />{error && <p role="alert">{error}</p>}{write.isSuccess && <p className="notice">Import complete</p>}</div>
}

function Connection({ initial }: { initial: Config }) {
  const [form, set] = useState(initial)
  const [token, access] = useState('')
  const [verify, verification] = useState('')
  const save = usePlatformWrite()
  function policy(change: Partial<Policy>) { set({ ...form, policy: { ...form.policy, ...change } }) }
  return <form className="panel stack" onSubmit={e => {
    e.preventDefault()
    const { phone_number_id, waba_id, display_phone, zone, policy, is_enabled } = form
    save.mutate({ method: 'PUT', path: root, body: { phone_number_id, waba_id, display_phone, zone, policy, is_enabled, access_token: token || null, verify_token: verify || null } },
      { onSuccess: () => { access(''); verification('') } })
  }}>
    <h2>Platform connection</h2><p>Webhook · {window.location.origin}/api/v1/webhooks/whatsapp</p>
    <div className="form-grid">{(['phone_number_id', 'waba_id', 'display_phone', 'zone'] as const).map(k => <Field key={k} label={label(k)}><Input required value={form[k] ?? ''} onChange={e => set({ ...form, [k]: e.target.value })} /></Field>)}
      <Field label="Access token"><Input type="password" autoComplete="new-password" placeholder="Leave blank to keep" value={token} onChange={e => access(e.target.value)} /></Field>
      <Field label="Webhook verify token"><Input type="password" autoComplete="new-password" placeholder="Leave blank to keep" value={verify} onChange={e => verification(e.target.value)} /></Field>
    </div>
    <label className="check"><input type="checkbox" checked={form.is_enabled} onChange={e => set({ ...form, is_enabled: e.target.checked })} /> Enable central sender</label>
    <h2>Messaging policy · India</h2><p>Regulated commerce, drug messaging, prescriptions and marketing stay blocked. All other markets are disabled.</p>
    <div className="flex gap-4 flex-wrap">{['routing', 'service', 'receipt', 'payment', 'payment_due'].map(k => <label key={k} className="check">
      <input type="checkbox" checked={form.policy.purposes.includes(k)} onChange={e => policy({ purposes: e.target.checked ? [...form.policy.purposes, k] : form.policy.purposes.filter(v => v !== k) })} />{label(k)}
    </label>)}</div>
    <div className="form-grid">{(['daily_limit', 'per_second', 'retention_days', 'monthly_budget'] as const).map(k => <Field key={k} label={label(k)}><Input type="number" min="0" step={k === 'monthly_budget' ? '0.01' : '1'} value={form.policy[k] ?? ''} onChange={e => policy({ [k]: e.target.value ? Number(e.target.value) : null })} /></Field>)}</div>
    <ErrorLine error={save.error} />{save.isSuccess && <p className="notice">Central configuration saved</p>}
    <div className="form-actions"><Button variant="primary" type="submit" disabled={save.isPending}>Save connection & policy</Button></div>
  </form>
}

function UsagePanel() {
  const [filters, set] = useState<Record<string, string>>({})
  const [offset, page] = useState(0)
  const query = usePlatformApi<Usage>(pathWith(root + '/usage', { ...filters, offset }))
  const data = query.data
  const total = data?.total
  const change = (key: string, value: string) => { set({ ...filters, [key]: value }); page(0) }
  return <>
    <section className="panel stack">
      <div className="flex gap-2 flex-wrap items-end">
        {['start', 'end', 'customer_id', 'tenant_id', 'category', 'status'].map(key => <Field key={key} label={key === 'tenant_id' ? 'Pharmacy ID' : label(key)}>
          <Input type={['start', 'end'].includes(key) ? 'date' : 'text'} className="max-w-44" value={filters[key] ?? ''} onChange={e => change(key, e.target.value)} />
        </Field>)}
        <Button onClick={() => change('monthly', filters.monthly === 'true' ? 'false' : 'true')}>{filters.monthly === 'true' ? 'Monthly' : 'Daily'}</Button>
        <Button onClick={() => { void query.refetch() }}><RefreshCw size={16} /> Refresh</Button>
      </div>
      <ErrorLine error={query.error} />{query.isPending && <Loading />}
      {data && total && <>
        {data.budget_alert && <p role="alert" className="error-line">Monthly spend threshold reached.</p>}
        {cards({ 'Pharmacies': data.registered, 'Local profiles': data.customers, 'Global IDs': data.identities, 'Open chats': data.active, 'Free service this month': data.free_used + ' / 1,000', 'Dead events': data.dead_events })}
        <h2>Selected usage · INR</h2>
        {cards({ Incoming: Number(total.incoming), Outgoing: Number(total.outgoing), Delivered: Number(total.delivered), Failed: Number(total.failed), Blocked: Number(total.blocked), Billable: Number(total.billable), 'Known estimates': amount(total.estimate), 'Estimated GST': amount(total.estimated_tax), Reconciled: amount(total.actual), 'Actual GST': amount(total.actual_tax), 'Matched variance': amount(total.variance) })}
        <p className="text-muted">Unpriced deliveries · {asText(total.unpriced)} &nbsp; Unreconciled · {asText(total.unreconciled)}. Missing rates and invoices are excluded from amounts.</p>
      </>}
    </section>
    {data && <section className="panel stack">
      <h2>Allocation by pharmacy</h2><Table rows={data.groups} columns={[{ key: 'name', label: 'Pharmacy', render: row => asText(row.name) || 'Unallocated' }, ...cols(['period', 'category', 'incoming', 'outgoing', 'delivered', 'billable', 'estimate', 'estimated_tax', 'actual', 'actual_tax', 'variance'])]} />
      <h2>Network · select a pharmacy to filter</h2><Table rows={data.pharmacies} columns={cols(['name', 'id', 'patients', 'open', 'assigned'])} onRow={row => change('tenant_id', asText(row.id))} />
      <h2>Message ledger</h2><Table rows={data.items} columns={cols(['created_at', 'wamid', 'tenant_id', 'customer_id', 'phone_number_id', 'direction', 'category', 'purpose', 'status', 'decision', 'billable', 'free_tier', 'pricing_type', 'rate', 'estimate', 'estimated_tax', 'actual', 'actual_tax', 'invoice'])} />
      <div className="form-actions"><Button disabled={!offset} onClick={() => page(offset - 100)}>Previous</Button><Button disabled={Math.max(data.items.length, data.groups.length, data.pharmacies.length) < 100} onClick={() => page(offset + 100)}>Next 100</Button></div>
    </section>}
  </>
}
