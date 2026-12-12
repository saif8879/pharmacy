import { lazy, Suspense, useState } from 'react'
import { Plus, Printer, Trash2 } from 'lucide-react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { label, money, pathWith, today, useApi, useWrite, type Custom, type Page, type RecordRow } from './api'
import { asCustom, asRows, asText, Badge, Button, DynamicFieldsForm, dynamicColumns, Empty, ErrorLine, Field, Input, Loading, Modal, moneyColumn, PageTitle, Pagination, SearchBox, Table, Tabs, useDefinitions, dateColumn } from './ui'
import { cents, decimal, DocumentReturn, type Document } from './documents'
import type { PurchasePrefill } from './inventory-tools'

const BarcodeLabels = lazy(() => import('./barcode-labels'))
type Line = { key: string; item_id: string; batch_no: string; expiry_date: string; qty: string; cost_rate: string; mrp: string; tax_rate: string; sale_rate: string; batch_custom_fields: Custom }
const newLine = (): Line => ({ key: crypto.randomUUID(), item_id: '', batch_no: '', expiry_date: '', qty: '1', cost_rate: '', mrp: '', tax_rate: '', sale_rate: '', batch_custom_fields: {} })

function PurchaseLine({ line, change, remove }: { line: Line; change: (line: Line) => void; remove: () => void }) {
  const [query, setQuery] = useState('')
  const items = useApi<Page<RecordRow>>(pathWith('/items', { q: query, limit: 20 }))
  const picked = useApi<RecordRow>(line.item_id ? `/items/${line.item_id}` : null)
  const update = (key: keyof Line, value: string) => change({ ...line, [key]: value })
  const opts = picked.data && !items.data?.items.some(item => item.id === line.item_id) ? [picked.data, ...(items.data?.items ?? [])] : items.data?.items ?? []
  return <section className="purchase-line stack">
    <div className="section-heading"><h3 className="grow">{asText(picked.data?.brand_name) || 'Purchase line'}</h3><Button aria-label="Remove purchase line" variant="quiet" onClick={remove}><Trash2 size={17} /></Button></div>
    <div className="form-grid">
      <Field label="Medicine" required><SearchBox value={query} onChange={setQuery} placeholder="Find medicine" /><select aria-label="Medicine" className="input" required value={line.item_id}
        onChange={event => { const item = opts.find(row => row.id === event.target.value); change({ ...line, item_id: event.target.value, tax_rate: asText(item?.gst_rate) }) }}>
        <option value="">Select medicine</option>{opts.map(item => <option value={item.id} key={item.id}>{asText(item.brand_name)}</option>)}
      </select></Field>
      <Field label="Batch number" required><Input required value={line.batch_no} onChange={event => update('batch_no', event.target.value)} /></Field>
      <Field label="Expiry date" required><Input type="date" required value={line.expiry_date} onChange={event => update('expiry_date', event.target.value)} /></Field>
      {(['qty', 'cost_rate', 'mrp', 'sale_rate', 'tax_rate'] as const).map(field => <Field key={field} required={['qty', 'cost_rate', 'mrp'].includes(field)} label={{ qty: 'Qty', cost_rate: 'Cost rate', mrp: 'MRP', sale_rate: 'Sale rate (defaults to MRP)', tax_rate: 'GST %' }[field]}>
        <Input type="number" min={field === 'qty' ? 1 : 0} step={field === 'qty' ? 1 : '0.01'} required={['qty', 'cost_rate', 'mrp'].includes(field)} value={line[field]} onChange={event => update(field, event.target.value)} />
      </Field>)}
    </div><ErrorLine error={items.error ?? picked.error} />
    <DynamicFieldsForm entityType="batch" value={line.batch_custom_fields} onChange={value => change({ ...line, batch_custom_fields: value })} />
  </section>
}

function PurchaseForm({ draft, prefill, saved }: { draft?: Document; prefill?: PurchasePrefill; saved: (document: Document) => void }) {
  const [supplier, setSupplier] = useState(asText(draft?.supplier_id) || prefill?.supplierId || '')
  const [supplierQ, setSupplierQ] = useState('')
  const [invoice, setInvoice] = useState(asText(draft?.invoice_no))
  const [date, setDate] = useState(asText(draft?.invoice_date) || today())
  const [notes, setNotes] = useState(asText(draft?.notes))
  const [amount, setAmount] = useState('')
  const [mode, setMode] = useState('bank_transfer')
  const [custom, setCustom] = useState<Custom>(asCustom(draft?.custom_fields))
  const [status, setStatus] = useState<'draft' | 'completed'>('draft')
  const [lines, setLines] = useState<Line[]>(() => draft?.lines?.map(row => ({
    key: asText(row.id), item_id: asText(row.item_id), batch_no: asText(row.batch_no), expiry_date: asText(row.expiry_date),
    qty: asText(row.qty), cost_rate: asText(row.cost_rate), mrp: asText(row.mrp), tax_rate: asText(row.tax_rate), sale_rate: asText(row.sale_rate),
    batch_custom_fields: asCustom(row.batch_custom_fields),
  })) ?? prefill?.lines.map(row => ({
    ...newLine(), item_id: row.itemId, qty: String(row.qty), cost_rate: row.costRate, tax_rate: row.gstRate,
  })) ?? [newLine()])
  const suppliers = useApi<Page<RecordRow>>(pathWith('/suppliers', { q: supplierQ, limit: 25 }))
  const picked = useApi<RecordRow>(supplier ? `/suppliers/${supplier}` : null)
  const defs = useDefinitions('purchase')
  const batchDefs = useDefinitions('batch')
  const write = useWrite<Document>()
  const opts = picked.data && !suppliers.data?.items.some(row => row.id === supplier) ? [picked.data, ...(suppliers.data?.items ?? [])] : suppliers.data?.items ?? []
  const total = lines.reduce((sum, line) => { const value = Number(line.qty) * cents(line.cost_rate); return sum + value + Math.round(value * Number(line.tax_rate) / 100) }, 0)
  const filtered = (value: Custom, keys?: string[]) => Object.fromEntries(Object.entries(value).filter(([key]) => keys?.includes(key)))
  return <form className="stack" onSubmit={event => {
    event.preventDefault()
    const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null
    const next = submitter?.value === 'completed' ? 'completed' : 'draft'
    setStatus(next)
    write.mutate({ path: draft ? `/purchases/${draft.id}` : '/purchases', method: draft ? 'PATCH' : 'POST', body: {
      supplier_id: supplier, invoice_no: invoice, invoice_date: date, notes: notes || null, status: next,
      custom_fields: filtered(custom, defs.data?.map(def => def.field_key)),
      lines: lines.map(({ item_id, batch_no, expiry_date, qty, cost_rate, mrp, tax_rate, sale_rate, batch_custom_fields }) =>
        ({ item_id, batch_no, expiry_date, qty: Number(qty), cost_rate, mrp, tax_rate: tax_rate || null, sale_rate: sale_rate || null,
          batch_custom_fields: filtered(batch_custom_fields, batchDefs.data?.map(def => def.field_key)) })),
      payments: next === 'completed' && cents(amount) > 0 ? [{ mode, amount: decimal(cents(amount)) }] : [],
    } }, { onSuccess: saved })
  }}>
    <section className="panel stack"><h2>{draft ? 'Edit draft' : 'Invoice details'}</h2><div className="form-grid">
      <Field label="Supplier" required><SearchBox value={supplierQ} onChange={setSupplierQ} placeholder="Find supplier" /><select aria-label="Supplier" className="input" required value={supplier} onChange={event => setSupplier(event.target.value)}><option value="">Select supplier</option>{opts.map(row => <option key={row.id} value={row.id}>{asText(row.name)}</option>)}</select></Field>
      <Field label="Invoice number" required><Input required value={invoice} onChange={event => setInvoice(event.target.value)} /></Field>
      <Field label="Invoice date" required><Input type="date" required value={date} onChange={event => setDate(event.target.value)} /></Field>
      <Field label="Notes"><Input value={notes} onChange={event => setNotes(event.target.value)} /></Field>
    </div><ErrorLine error={suppliers.error ?? picked.error} /><DynamicFieldsForm entityType="purchase" value={custom} onChange={setCustom} /></section>
    <section className="panel stack"><div className="section-heading"><h2 className="grow">Inward lines</h2><Button onClick={() => setLines([...lines, newLine()])}><Plus size={16} /> Add line</Button></div>
      {lines.map(line => <PurchaseLine key={line.key} line={line} change={next => setLines(current => current.map(row => row.key === next.key ? next : row))}
        remove={() => setLines(current => current.length === 1 ? [newLine()] : current.filter(row => row.key !== line.key))} />)}
    </section>
    <section className="panel stack"><h2>Payment on inward</h2><div className="form-grid">
      <Field label="Initial payment"><Input type="number" min="0" max={total / 100} step="0.01" value={amount} onChange={event => setAmount(event.target.value)} /></Field>
      <Field label="Mode"><select className="input" value={mode} onChange={event => setMode(event.target.value)}>{['bank_transfer', 'cash', 'upi', 'card'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>
    </div><dl className="totals"><div><dt>Estimated total</dt><dd>{money(total / 100)}</dd></div><div><dt>Due after inward</dt><dd>{money(Math.max(0, total - cents(amount)) / 100)}</dd></div></dl>
    <ErrorLine error={write.error} /><div className="form-actions"><Button type="submit" value="draft" disabled={write.isPending || !defs.isSuccess || !batchDefs.isSuccess}>{write.isPending && status === 'draft' ? 'Saving…' : 'Save draft'}</Button><Button type="submit" value="completed" variant="primary" disabled={write.isPending || !defs.isSuccess || !batchDefs.isSuccess}>{write.isPending && status === 'completed' ? 'Completing…' : 'Complete inward'}</Button></div></section>
  </form>
}

export function Purchases({ branchId, readOnly }: { branchId?: string | null; readOnly: boolean }) {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const prefill = location.state as PurchasePrefill | null
  const [offset, setOffset] = useState(0)
  const [status, setStatus] = useState('')
  const [returning, setReturning] = useState(false)
  const [labelPurchase, setLabelPurchase] = useState<string>()
  const [savedWarning, setSavedWarning] = useState('')
  const view = readOnly ? 'history' : params.get('view') ?? 'new'
  const id = params.get('id')
  const list = useApi<Page<Document>>(view === 'history' ? pathWith('/purchases', { status, offset, limit: 25 }) : null)
  const detail = useApi<Document>(id ? `/purchases/${id}` : null)
  const defs = useDefinitions('purchase')
  const saved = (purchase: Document) => {
    setSavedWarning(purchase.warnings?.map(label).join(', ') ?? '')
    setParams({ view: 'history', id: purchase.id })
  }
  return <div className="stack"><PageTitle title="Purchases" description="Receive stock by batch and track supplier invoices.">
    {!readOnly && <Button variant="primary" onClick={() => navigate('?view=new', { state: null })}><Plus size={17} /> New purchase</Button>}</PageTitle>
    {!readOnly && <Tabs value={view} tabs={[{ id: 'new', label: 'New purchase' }, { id: 'history', label: 'Purchase history' }]} onChange={next => setParams({ view: next })} />}
    {view === 'new' ? <PurchaseForm key={location.key} prefill={prefill?.branchId === branchId ? prefill ?? undefined : undefined} saved={saved} /> : <section className="panel stack">
      <div className="section-heading"><h2 className="grow">Purchase history</h2><select aria-label="Filter status" className="input toolbar-input" value={status} onChange={event => { setStatus(event.target.value); setOffset(0) }}><option value="">All statuses</option>{['draft', 'completed', 'returned', 'cancelled'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></div>
      <ErrorLine error={list.error} />{list.isPending ? <Loading /> : <Table rows={list.data?.items} onRow={row => setParams({ view: 'history', id: row.id })} columns={[
        { key: 'invoice_no', label: 'Invoice' }, dateColumn('invoice_date', 'Date'), { key: 'status', render: row => <Badge value={row.status} /> }, moneyColumn('grand_total', 'Total'), moneyColumn('due_amount', 'Due'), ...dynamicColumns(defs.data),
      ]} />}<Pagination page={list.data} offset={offset} onChange={setOffset} />
    </section>}
    {id && (!returning || readOnly) && !labelPurchase && <Modal drawer title={detail.data ? `Purchase · ${detail.data.invoice_no}` : 'Purchase details'} onClose={() => setParams({ view: 'history' })}>
      {detail.isPending ? <Loading /> : detail.error ? <ErrorLine error={detail.error} /> : detail.data && (detail.data.status === 'draft' && !readOnly ? <PurchaseForm key={detail.data.id} draft={detail.data} saved={saved} /> :
        <div className="stack"><Badge value={detail.data.status} />{savedWarning && <p className="notice">{savedWarning}</p>}
          {asRows(detail.data.lines).length ? <Table rows={detail.data.lines} columns={[{ key: 'batch_no' }, { key: 'expiry_date' }, { key: 'qty' }, { key: 'returned_qty' }, moneyColumn('line_total', 'Total')]} /> : <Empty />}
          <dl className="totals"><div><dt>Total</dt><dd>{money(detail.data.grand_total)}</dd></div><div><dt>Paid</dt><dd>{money(detail.data.paid_amount)}</dd></div><div><dt>Due</dt><dd>{money(detail.data.due_amount)}</dd></div></dl>
          {detail.data.status === 'completed' && !readOnly && <Button onClick={() => setReturning(true)}>Return stock</Button>}
          {detail.data.status === 'completed' && <Button onClick={() => setLabelPurchase(detail.data.id)}><Printer size={16} /> Print barcode labels</Button>}
        </div>)}
    </Modal>}
    {!readOnly && returning && detail.data && <DocumentReturn kind="purchases" document={detail.data} onClose={() => setReturning(false)} onSaved={saved} />}
    {labelPurchase && <Suspense fallback={<Loading />}><BarcodeLabels path={`/purchases/${labelPurchase}/barcode-labels`} onClose={() => setLabelPurchase(undefined)} /></Suspense>}
  </div>
}
