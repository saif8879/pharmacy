import { useState } from 'react'
import { Download, FileSpreadsheet } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { can, download, label, money, pathWith, roles, today, useApi, type Profile, type Row } from './api'
import { asRow, Button, ErrorLine, Field, Input, Loading, moneyColumn, PageTitle, Table } from './ui'

const reports = [
  { id: 'daily-sales', name: 'Daily sales', buying: false }, { id: 'item-sales', name: 'Item sales', buying: false },
  { id: 'family-sales', name: 'Family sales', buying: false },
  { id: 'purchases', name: 'Purchases', buying: true }, { id: 'low-stock', name: 'Low stock', buying: true },
  { id: 'near-expiry', name: 'Near expiry', buying: true }, { id: 'supplier-outstanding', name: 'Supplier outstanding', buying: true },
  { id: 'daily-collections', name: 'Daily collections', buying: false }, { id: 'margin-summary', name: 'Margin summary', buying: false },
]
const monetary = new Set(['subtotal', 'discount_total', 'tax_total', 'grand_total', 'paid_amount', 'due_amount', 'gross_sales', 'tax', 'net_revenue', 'stock_value_at_risk', 'purchase_rate', 'total_purchases', 'paid', 'net_payable', 'inflows', 'outflows', 'net', 'cost', 'gross_profit'])
const countFields = new Set(['invoice_count', 'qty_sold', 'qty_on_hand', 'current_stock', 'shortfall'])
const hiddenFields = new Set(['item_id', 'branch_id', 'batch_id', 'supplier_id', 'primary_customer_id'])

export function Reports({ profile }: { profile: Profile }) {
  const [url, setUrl] = useSearchParams()
  const choices = reports.filter(report => (profile.user.role !== 'purchase_manager' || report.buying)
    && !(profile.support_mode && report.id === 'family-sales'))
  const current = choices.find(report => report.id === url.get('report')) ?? choices[0]
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [branch, setBranch] = useState(profile.user.role === 'owner_admin' && !profile.user.branch_id ? '' : profile.active_branch_id ?? '')
  const [days, setDays] = useState('90')
  const [pending, setPending] = useState(false)
  const [failure, setFailure] = useState<unknown>()
  const [tally, setTally] = useState<'csv' | 'xml'>('xml')
  const asOf = current.id === 'low-stock'
  const invalid = !!from && !!to && from > to
  const params = { from_date: asOf ? undefined : from, to_date: asOf ? undefined : to, branch_id: branch, days: current.id === 'near-expiry' ? days : undefined }
  const query = useApi<{ items: Row[]; cash_book?: Row }>(invalid ? null : pathWith(`/reports/${current.id}`, params))
  const rows = query.data?.items ?? []
  const columns = Object.keys(rows[0] ?? {}).filter(key => !hiddenFields.has(key)).map(key => {
    if (key === 'family') return { key, label: 'Family', render: (row: Row) =>
      <Link className="text-link" to={`/${profile.tenant.pharmcode}/customers?id=${row.primary_customer_id}`}>{String(row.family)}</Link> }
    if (monetary.has(key)) return moneyColumn(key, label(key))
    return { key, label: label(key), align: countFields.has(key) ? 'right' as const : undefined,
      render: key === 'margin_pct' ? (row: Row) => row[key] == null ? '—' : `${row[key]}%` : undefined }
  })
  const totals = query.data?.cash_book ? Object.entries(asRow(query.data.cash_book)) :
    columns.filter(column => monetary.has(column.key) || countFields.has(column.key)).slice(0, 3).map(column => [column.key, rows.reduce((sum, row) => sum + Number(row[column.key] ?? 0), 0)])
  async function exportFile(path: string, filename: string) {
    setPending(true); setFailure(undefined)
    try { await download(path, filename) } catch (error) { setFailure(error) } finally { setPending(false) }
  }
  return <div className="stack">
    <PageTitle title="Reports" description="Review branch performance, stock and accounts.">
      <Button onClick={() => void exportFile(pathWith(`/reports/${current.id}`, { ...params, format: 'csv' }), `${current.id}.csv`)} disabled={pending || invalid}><Download size={17} /> Export CSV</Button>
      {profile.feature_flags.tally_export_enabled && can(profile.user.role, roles.finances) && <div className="actions"><select className="input toolbar-input" aria-label="Tally file format" value={tally} onChange={event => setTally(event.target.value === 'csv' ? 'csv' : 'xml')}><option value="xml">XML</option><option value="csv">CSV</option></select>
        <Button variant="primary" disabled={pending || invalid || (!!from && !to && from > today())} onClick={() => void exportFile(pathWith('/exports/tally', {
          format: tally, branch_id: branch, from_date: from || to || today(), to_date: to || today(),
        }), `tally.${tally}`)}><FileSpreadsheet size={17} /> Export for Tally</Button></div>}
    </PageTitle>
    <section className="panel stack"><div className="report-filters">
      <Field label="Report"><select className="input" value={current.id} onChange={event => setUrl({ report: event.target.value })}>{choices.map(report => <option key={report.id} value={report.id}>{report.name}</option>)}</select></Field>
      <Field label="From"><Input type="date" value={from} disabled={asOf} onChange={event => setFrom(event.target.value)} /></Field>
      <Field label="To"><Input type="date" value={to} disabled={asOf} onChange={event => setTo(event.target.value)} /></Field>
      <Field label="Branch"><select className="input" value={branch} disabled={profile.user.role !== 'owner_admin' || !!profile.user.branch_id} onChange={event => setBranch(event.target.value)}>
        <option value="">{profile.user.role === 'owner_admin' && !profile.user.branch_id ? 'All branches' : 'Active branch'}</option>{profile.branches.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
      </select></Field>
      {current.id === 'near-expiry' && <Field label="Expiry window (days)"><Input type="number" min={0} max={3650} value={days} onChange={event => setDays(event.target.value)} /></Field>}
    </div><ErrorLine error={invalid ? new Error('The start date must be on or before the end date.') : failure ?? query.error} />
    {current.id === 'family-sales' && <p className="text-sm text-muted">Registered customers grouped by current family. Purchases are net of returns. Paid and due reflect the latest balances on invoices in this period.</p>}
    {totals.length > 0 && <div className="report-summary">{totals.map(([key, value]) => <div key={String(key)}><span>{label(String(key))}</span><strong>{monetary.has(String(key)) ? money(value) : String(value)}</strong></div>)}</div>}
    {!invalid && (query.isPending ? <Loading /> : <Table rows={rows} columns={columns} />)}
    </section>
  </div>
}
