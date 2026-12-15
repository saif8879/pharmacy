import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { Banknote, Barcode, CreditCard, History, Plus, ReceiptText, Search, Smartphone, Split, Trash2 } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { isReadOnly, label, money, pathWith, queryClient, today, useApi, useAuth, useWrite, api, type Custom, type Page, type Profile, type RecordRow, type Row } from './api'
import { asRow, asRows, asText, Badge, Button, DynamicFieldsForm, dynamicColumns, Empty, ErrorLine, Field, Input, Loading, Modal, moneyColumn, PageTitle, Pagination, Table, Tabs, dateColumn, useDefinitions } from './ui'
import { MasterDrawer } from './directories'
import { cents, decimal, DocumentReturn, Invoice, type Document } from './documents'
import { ShareOnWhatsApp } from './whatsapp'
import { AccountSummary, creditIssue, useAccount } from './customer-accounts'

function phoneKey(value: string) {
  const digits = value.replace(/\D/g, '')
  if (!/^\+?[0-9() .-]+$/.test(value.trim()) || digits.length < 8 || digits.length > 15) return ''
  return /^91[6-9]\d{9}$/.test(digits) ? digits.slice(2) : digits
}

type Batch = RecordRow & { batch_no: string; expiry_date: string; qty_on_hand: number; sale_rate: number }
type Medicine = RecordRow & { brand_name: string; generic_name?: string; barcode?: string; total_stock: number }
type Cart = { item: Medicine; batch: Batch; qty: string; price: string; discount: string; tax: string }
type Tender = { mode: string; amount: string; external_ref: string }
const batchPath = (item: string) => pathWith('/inventory/batches', { item_id: item, limit: 100 })
const sellable = (batch: Batch) => batch.qty_on_hand > 0 && batch.expiry_date >= today()
const paymentModes = [{ id: 'cash', title: 'Cash', icon: Banknote }, { id: 'upi', title: 'UPI', icon: Smartphone }, { id: 'card', title: 'Card', icon: CreditCard }, { id: 'bank_transfer', title: 'Bank transfer', icon: Banknote }, { id: 'split', title: 'Split', icon: Split }, { id: 'credit', title: 'Credit / Udhaar', icon: ReceiptText }]
const newTender = (mode: string, amount = ''): Tender => ({ mode, amount, external_ref: '' })
const payable = (tenders: Tender[]) => tenders.filter(tender => tender.mode !== 'credit').reduce((sum, tender) => sum + cents(tender.amount), 0)
const tendersBody = (tenders: Tender[]) => tenders.filter(tender => cents(tender.amount) > 0).map(tender => ({ ...tender, external_ref: tender.external_ref || null }))

function Totals({ total, paid, subtotal, discount, tax }: { total: number; paid: number; subtotal: number; discount: number; tax: number }) {
  return <dl className="totals">{[['Subtotal', subtotal], ['Discount', discount], ['GST', tax], ['Grand total', total], ['Paid', paid], ['Due', Math.max(0, total - paid)]].map(([key, value]) =>
    <div key={key} className={key === 'Grand total' ? 'grand-total' : ''}><dt>{key}</dt><dd>{money(Number(value) / 100)}</dd></div>)}</dl>
}

function TenderEditor({ total, tenders, setTenders }: { total: number; tenders: Tender[]; setTenders: (tenders: Tender[]) => void }) {
  const [mode, setMode] = useState(tenders.length > 1 ? 'split' : tenders[0]?.mode ?? '')
  function patch(index: number, value: Partial<Tender>) { setTenders(tenders.map((row, i) => i === index ? { ...row, ...value } : row)) }
  return <div className="stack">
    <div className="payment-grid">{paymentModes.map(option => <Button key={option.id} className={mode === option.id ? 'selected' : ''} aria-pressed={mode === option.id}
      onClick={() => { setMode(option.id); setTenders(option.id === 'split' ? [newTender('cash'), newTender('upi')] : [newTender(option.id, decimal(total))]) }}><option.icon size={17} />{option.title}</Button>)}</div>
    {tenders.map((tender, index) => <div className="tender-line" key={index}>
      {mode === 'split' && <Field label={`Mode ${index + 1}`}><select className="input" value={tender.mode} onChange={event => patch(index, { mode: event.target.value })}>{['cash', 'upi', 'card', 'bank_transfer', 'credit'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>}
      <Field label="Amount"><Input type="number" min="0" step="0.01" value={tender.amount} onChange={event => patch(index, { amount: event.target.value })} /></Field>
      {tender.mode !== 'cash' && tender.mode !== 'credit' && <Field label="Reference"><Input value={tender.external_ref} onChange={event => patch(index, { external_ref: event.target.value })} /></Field>}
      {mode === 'split' && <Button aria-label={`Remove tender ${index + 1}`} variant="quiet" onClick={() => setTenders(tenders.filter((_, i) => i !== index))}><Trash2 size={16} /></Button>}
    </div>)}
    {mode === 'split' && tenders.length < 20 && <Button variant="quiet" onClick={() => setTenders([...tenders, newTender('card')])}><Plus size={15} /> Add payment</Button>}
  </div>
}

function lineValues(line: Cart) {
  const subtotal = Math.max(0, Number(line.qty) * cents(line.price))
  const discount = cents(line.discount)
  const tax = Math.round(Math.max(0, subtotal - discount) * Number(line.tax) / 100)
  return { subtotal, discount, tax, total: Math.max(0, subtotal - discount) + tax }
}

function CartLine({ line, update, remove }: { line: Cart; update: (line: Cart) => void; remove: () => void }) {
  const batches = useApi<Page<Batch>>(batchPath(line.item.id), 2000)
  const available = batches.data?.items.find(batch => batch.id === line.batch.id) ?? line.batch
  const mismatch = Number(line.qty) > available.qty_on_hand || !sellable(available)
  return <tr><td><strong>{line.item.brand_name}</strong><p className="text-xs text-muted">{line.item.generic_name}</p></td>
    <td><select className="input cart-batch" aria-label={`Batch for ${line.item.brand_name}`} value={line.batch.id} onChange={event => {
      const batch = batches.data?.items.find(candidate => candidate.id === event.target.value)
      if (batch) update({ ...line, batch, price: String(batch.sale_rate) })
    }}>
      {(!batches.data?.items.some(batch => batch.id === line.batch.id) ? [line.batch, ...(batches.data?.items ?? [])] : batches.data.items).map(batch =>
        <option key={batch.id} value={batch.id} disabled={!sellable(batch) && batch.id !== line.batch.id}>{batch.batch_no} · {batch.expiry_date}</option>)}
    </select><span className={mismatch ? 'text-danger text-xs' : 'text-brand-deep text-xs'}>{mismatch ? 'Insufficient stock · ' : ''}{available.qty_on_hand} available</span></td>
    <td><Input className="cart-input" aria-label={`Quantity for ${line.item.brand_name}`} required min={1} step={1} type="number" value={line.qty} onChange={event => update({ ...line, qty: event.target.value })} /></td>
    <td><Input className="cart-input" aria-label={`Rate for ${line.item.brand_name}`} required min={0} step="0.01" type="number" value={line.price} onChange={event => update({ ...line, price: event.target.value })} /></td>
    <td><Input className="cart-input" aria-label={`Discount for ${line.item.brand_name}`} min={0} step="0.01" type="number" value={line.discount} onChange={event => update({ ...line, discount: event.target.value })} /></td>
    <td><Input className="cart-input" aria-label={`GST for ${line.item.brand_name}`} min={0} max={100} step="0.01" type="number" value={line.tax} onChange={event => update({ ...line, tax: event.target.value })} /></td>
    <td className="font-semibold">{money(lineValues(line).total / 100)}</td><td><Button variant="quiet" aria-label={`Remove ${line.item.brand_name}`} onClick={remove}><Trash2 size={16} /></Button></td></tr>
}

export function Sales({ profile }: { profile: Profile }) {
  const [params, setParams] = useSearchParams()
  const readOnly = isReadOnly(profile)
  const requestedView = params.get('view')
  const view = readOnly && requestedView !== 'held' ? 'history' : requestedView ?? 'new'
  const invoiceId = params.get('id')
  const [invoice, setInvoice] = useState<Document>()
  const [heldDrawer, setHeldDrawer] = useState(false)
  const [resumeId, setResumeId] = useState<string>()
  const [returnId, setReturnId] = useState<string>()
  const [historyOffset, setHistoryOffset] = useState(0)
  const detail = useApi<Document>(invoiceId ? `/sales/${invoiceId}` : null)
  const returns = useApi<Document>(returnId ? `/sales/${returnId}` : null)
  const resume = useApi<Document>(resumeId ? `/sales/${resumeId}` : null)
  const definitions = useDefinitions('sale')
  const printer = asRow(profile.branches.find(branch => branch.id === profile.active_branch_id)?.printer_config)
  const paper = asText(printer.paper).toLowerCase() === 'thermal' ? 'thermal' : 'a4'
  const history = useApi<Page<Document>>(view === 'history' || view === 'returns' ? pathWith('/sales', { limit: 25, offset: historyOffset }) : null)
  const tabs = [{ id: 'new', label: 'New sale' }, { id: 'held', label: 'Held bills' }, { id: 'history', label: 'Sales history' }, { id: 'returns', label: 'Returns' }]
    .filter(tab => !readOnly || ['held', 'history'].includes(tab.id))
  const canShare = !readOnly && profile.whatsapp_enabled
  return <div className="stack">
    <PageTitle title="Sales & POS" description={`${profile.branches.find(branch => branch.id === profile.active_branch_id)?.name ?? 'Active branch'} · Counter workspace`}>
      <Button onClick={() => setHeldDrawer(true)}><History size={17} /> Held bills</Button>
      {!readOnly && <Button onClick={() => setParams({ view: 'returns' })}><ReceiptText size={17} /> Return</Button>}
    </PageTitle>
    <Tabs tabs={tabs} value={view} onChange={next => { setHistoryOffset(0); setParams({ view: next }) }} />
    {!readOnly && <div hidden={view !== 'new'}><Pos active={view === 'new'} onInvoice={setInvoice} /></div>}
    {view === 'held' && <section className="panel"><HeldBills onResume={readOnly ? undefined : setResumeId} /></section>}
    {(view === 'history' || view === 'returns') && <section className="panel stack"><h2>{view === 'returns' ? 'Select an invoice to return' : 'Invoices'}</h2><ErrorLine error={history.error} />
      {history.isPending ? <Loading /> : <Table rows={history.data?.items.filter(row => view !== 'returns' || ['completed', 'partially_returned'].includes(asText(row.status)))} columns={[
        { key: 'invoice_no', label: 'Invoice' }, dateColumn('created_at', 'Date'), { key: 'status', render: row => <Badge value={row.status} /> },
        moneyColumn('grand_total', 'Total'), moneyColumn('due_amount', 'Due'), ...dynamicColumns(definitions.data),
        { key: 'action', label: '', render: row => view === 'returns' ? <Button onClick={() => setReturnId(row.id)}>Return</Button> : <Button onClick={() => setParams({ view, id: row.id })}>View invoice</Button> },
        ...(view === 'history' && canShare ? [{ key: 'whatsapp', label: 'WhatsApp', render: (row: Document) => row.customer_id ? <ShareOnWhatsApp saleId={row.id} /> : null }] : []),
      ]} />}<Pagination page={history.data} offset={historyOffset} onChange={setHistoryOffset} /></section>}
    {heldDrawer && <Modal drawer title="Held bills" onClose={() => setHeldDrawer(false)}><HeldBills onResume={readOnly ? undefined : id => { setHeldDrawer(false); setResumeId(id) }} /></Modal>}
    {!readOnly && resumeId && (resume.data ? <Resume sale={resume.data} onClose={() => setResumeId(undefined)} onInvoice={setInvoice} /> : <Modal title="Held bill" onClose={() => setResumeId(undefined)}>{resume.error ? <ErrorLine error={resume.error} /> : <Loading />}</Modal>)}
    {!readOnly && returnId && (returns.data ? <DocumentReturn kind="sales" document={returns.data} onClose={() => setReturnId(undefined)} onSaved={setInvoice} /> : <Modal title="Sale return" onClose={() => setReturnId(undefined)}>{returns.error ? <ErrorLine error={returns.error} /> : <Loading />}</Modal>)}
    {invoice && <Invoice sale={invoice} initialPaper={paper} whatsappEnabled={canShare} onClose={() => setInvoice(undefined)} />}
    {invoiceId && !invoice && (detail.data ? <Invoice sale={detail.data} initialPaper={paper} whatsappEnabled={canShare} onClose={() => setParams({ view })} /> : <Modal title="Invoice" onClose={() => setParams({ view })}>{detail.error ? <ErrorLine error={detail.error} /> : <Loading />}</Modal>)}
  </div>
}

function Pos({ active, onInvoice }: { active: boolean; onInvoice: (sale: Document) => void }) {
  const session = useAuth()
  const searchRef = useRef<HTMLInputElement>(null)
  const resultsRef = useRef<HTMLDivElement>(null)
  const [search, setSearch] = useState('')
  const [highlight, setHighlight] = useState(0)
  const [cart, setCart] = useState<Cart[]>([])
  const [customerQ, setCustomerQ] = useState('')
  const [customer, setCustomer] = useState('')
  const [family, setFamily] = useState('')
  const [drawer, setDrawer] = useState<'customer' | 'family_member'>()
  const [custom, setCustom] = useState<Custom>({})
  const [tenders, setTenders] = useState<Tender[]>([])
  const [error, setError] = useState<unknown>()
  const [notice, setNotice] = useState('')
  const query = useApi<{ items: Medicine[] }>(active && search.trim() ? pathWith('/search/medicines', { q: search.trim() }) : null, 0)
  const customers = useApi<Page<RecordRow>>(active ? pathWith('/customers', { q: customerQ, limit: 30 }) : null, 0)
  const selectedCustomer = useApi<RecordRow>(customer ? `/customers/${customer}` : null)
  const related = asRows(selectedCustomer.data?.family_accounts)
  const account = useAccount(active ? customer : '')
  useEffect(() => {
    const digits = phoneKey(customerQ)
    if (!digits || customers.isFetching || customers.error || !customers.data || customers.data.total > customers.data.items.length) return
    const exact = customers.data.items.filter(row => phoneKey(asText(row.phone)) === digits)
    if (!customer && exact.length === 1) { setCustomer(exact[0].id); setFamily('') }
  }, [customerQ, customer, customers.data, customers.error, customers.isFetching])
  const families = useApi<Row[]>(customer ? `/customers/${customer}/family-members` : null)
  const fields = useDefinitions('sale')
  const write = useWrite<Document>()
  const hits = query.data?.items ?? []
  const paid = payable(tenders)
  const totals = cart.map(lineValues).reduce((sum, next) => ({ subtotal: sum.subtotal + next.subtotal, discount: sum.discount + next.discount, tax: sum.tax + next.tax, total: sum.total + next.total }), { subtotal: 0, discount: 0, tax: 0, total: 0 })
  const excess = cart.some(line => Number(line.qty) > (queryClient.getQueryData<Page<Batch>>(['api', session?.scope, session?.branch, batchPath(line.item.id)])?.items.find(batch => batch.id === line.batch.id)?.qty_on_hand ?? line.batch.qty_on_hand))
  useEffect(() => { if (active) searchRef.current?.focus() }, [active])
  useEffect(() => { resultsRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' }) }, [highlight])
  async function add(item: Medicine) {
    setError(undefined)
    try {
      const [page, details] = await Promise.all([
        queryClient.fetchQuery<Page<Batch>>({ queryKey: ['api', session?.scope, session?.branch, batchPath(item.id)], queryFn: ({ signal }) => api(batchPath(item.id), { signal }), staleTime: 0 }),
        queryClient.fetchQuery<RecordRow>({ queryKey: ['api', session?.scope, session?.branch, `/items/${item.id}`], queryFn: ({ signal }) => api(`/items/${item.id}`, { signal }) }),
      ])
      const batch = page.items.find(sellable)
      if (!batch) throw new Error('No sellable stock at this branch.')
      setCart(current => current.some(line => line.item.id === item.id)
        ? current.map(line => line.item.id === item.id ? { ...line, qty: String(Number(line.qty || 0) + 1) } : line)
        : [...current, { item, batch, qty: '1', price: String(batch.sale_rate), discount: '', tax: asText(details.gst_rate ?? 0) }])
      setSearch('')
      setHighlight(0)
    } catch (failure) { setError(failure) }
    searchRef.current?.focus()
  }
  async function keyboard(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!hits.length) return
      setHighlight(index => (index + (event.key === 'ArrowDown' ? 1 : -1) + hits.length) % hits.length)
    } else if (event.key === 'Enter') {
      event.preventDefault()
      const term = search.trim()
      if (!term) return
      try {
        const path = pathWith('/search/medicines', { q: term })
        const matches = hits.length ? hits : (await queryClient.fetchQuery<{ items: Medicine[] }>({
          queryKey: ['api', session?.scope, session?.branch, path], queryFn: ({ signal }) => api(path, { signal }),
        })).items
        const found = matches.find(hit => hit.barcode === term) ?? matches[Math.min(highlight, matches.length - 1)]
        if (found) await add(found)
      } catch (failure) { setError(failure) }
    } else if (event.key === 'Escape') setSearch('')
  }
  const newDue = Math.max(0, totals.total - paid)
  const unresolved = !!customerQ.trim() && !customer
  const blocked = !!customer && (!account.data || !!account.error || !!creditIssue(account.data, newDue))
  function submit(status: 'held' | 'completed') {
    if (write.isPending || unresolved || status === 'completed' && blocked) return
    setError(undefined)
    setNotice('')
    if (!cart.length) return
    if (cart.some(line => !Number.isInteger(Number(line.qty)) || Number(line.qty) < 1 || cents(line.discount) > Number(line.qty) * cents(line.price))) {
      setError(new Error('Check quantities and line discounts.')); return
    }
    if (status === 'completed' && (excess || paid > totals.total || paid < totals.total && !customer)) {
      setError(new Error(excess ? 'Reduce quantities to match available stock.' : paid > totals.total ? 'Payment exceeds the total.' : 'Select a customer for any unpaid balance.')); return
    }
    const custom_fields = Object.fromEntries(Object.entries(custom).filter(([key]) => fields.data?.some(field => field.field_key === key)))
    write.mutate({ path: '/sales', body: {
      status, customer_id: customer || null, family_member_id: family || null, custom_fields,
      lines: cart.map(line => ({ batch_id: line.batch.id, qty: Number(line.qty), discount_amount: line.discount || '0', unit_price: line.price, tax_rate: line.tax || '0' })),
      payments: status === 'held' ? [] : tendersBody(tenders),
    } }, { onSuccess: sale => {
      setCart([]); setTenders([]); setCustom({}); setCustomer(''); setCustomerQ(''); setFamily('')
      if (status === 'completed') onInvoice(sale)
      else { setNotice('Bill held. Open Held Bills to complete it.'); searchRef.current?.focus() }
    } })
  }
  return <form className="stack" onSubmit={event => { event.preventDefault(); submit('completed') }}>
    <section className="panel pos-top">
      <div className="relative"><label className="field"><span>Medicine search</span></label><div className="search-field"><Search size={19} /><input className="input" ref={searchRef} role="combobox" aria-label="Search medicines or scan barcode" aria-autocomplete="list" aria-expanded={hits.length > 0}
        aria-controls="pos-results" aria-activedescendant={hits.length ? `medicine-hit-${Math.min(highlight, hits.length - 1)}` : undefined}
        value={search} onKeyDown={event => void keyboard(event)} onChange={event => { setSearch(event.target.value); setHighlight(0) }} placeholder="Search medicine or scan barcode" /><Barcode size={18} /></div>
        {search.trim() && <div className="suggestions" ref={resultsRef} id="pos-results" role="listbox" aria-label="Medicine results">
          {query.isPending ? <Loading /> : query.error ? <ErrorLine error={query.error} /> : !hits.length ? <Empty>No matching medicine.</Empty> : hits.map((hit, index) => <button type="button" role="option" id={`medicine-hit-${index}`} aria-selected={index === Math.min(highlight, hits.length - 1)} key={hit.id} onClick={() => void add(hit)}>
            <span><strong>{hit.brand_name}</strong><small>{hit.generic_name} {hit.barcode}</small></span><Badge value={`${hit.total_stock} in stock`} tone={hit.total_stock ? 'green' : 'red'} />
          </button>)}</div>}
      </div>
      <div className="pos-customer"><Field label="Customer / patient"><Input placeholder="Find by name or phone" disabled={write.isPending} value={customerQ} onChange={event => { setCustomerQ(event.target.value); setCustomer(''); setFamily(''); write.reset() }} />
        <select className="input" aria-label="Customer" disabled={write.isPending} value={customer} onChange={event => { setCustomer(event.target.value); if (!event.target.value) setCustomerQ(''); setFamily(''); write.reset() }}><option value="">{unresolved ? 'Select customer' : 'Walk-in customer'}</option>
          {selectedCustomer.data && !customers.data?.items.some(row => row.id === customer) && <option value={customer}>{asText(selectedCustomer.data.name)}</option>}
          {customers.data?.items.map(row => <option key={row.id} value={row.id}>{asText(row.name)} · {asText(row.phone)}</option>)}
        </select></Field><Button aria-label="Add customer" onClick={() => setDrawer('customer')}><Plus size={17} /></Button></div>
      {customer && related.length > 0 && <Field label="Switch billing account"><select className="input" value="" disabled={write.isPending} onChange={event => {
        if (!event.target.value) return
        setCustomer(event.target.value); setCustomerQ(''); setFamily(''); write.reset()
      }}><option value="">Other registered family members</option>{related.map(row =>
        <option key={asText(row.id)} value={asText(row.id)}>{asText(row.name)} · {asText(row.phone)}</option>)}</select></Field>}
      {customer && <div className="pos-customer"><Field label="Family member"><select className="input" value={family} onChange={event => setFamily(event.target.value)}><option value="">Customer themself</option>{families.data?.map(row => <option key={asText(row.id)} value={asText(row.id)}>{asText(row.name)}</option>)}</select></Field><Button aria-label="Add family member" onClick={() => setDrawer('family_member')}><Plus size={17} /></Button></div>}
    </section>
    {unresolved && <p className="notice">{customers.isFetching ? 'Finding customer…' : 'Select a customer or clear the search for a walk-in sale.'}</p>}
    {customer && account.data && <AccountSummary account={account.data} family={!!family} extra={newDue} />}
    <ErrorLine error={error ?? write.error ?? account.error ?? customers.error ?? families.error} />{notice && <p role="status" className="notice">{notice}</p>}
    <div className="pos-layout">
      <section className="panel stack"><div className="section-heading"><h2>Current bill</h2><Badge value={`${cart.length} lines`} /></div>
        {!cart.length ? <Empty>Search or scan a medicine to add it to the bill.</Empty> : <div className="table-wrap" onKeyDown={event => {
          if (event.key === 'Enter' && event.target instanceof HTMLInputElement) { event.preventDefault(); searchRef.current?.focus() }
        }}><table><thead><tr>{['Medicine', 'Batch / expiry', 'Qty', 'Rate', 'Discount', 'GST %', 'Total', ''].map((cell, index) => <th key={index}>{cell}</th>)}</tr></thead><tbody>
          {cart.map(line => <CartLine key={line.item.id} line={line} update={next => setCart(current => current.map(row => row.item.id === next.item.id ? next : row))} remove={() => setCart(current => current.filter(row => row.item.id !== line.item.id))} />)}
        </tbody></table></div>}
        {cart.length > 0 && <DynamicFieldsForm entityType="sale" value={custom} onChange={setCustom} />}
      </section>
      <aside className="panel stack bill-summary"><h2>Bill summary</h2><Totals {...totals} paid={paid} />
        <TenderEditor total={totals.total} tenders={tenders} setTenders={setTenders} />
        {paid < totals.total && !customer && <small className="text-muted">Select a customer to leave a balance due.</small>}
        <Button variant="primary" type="submit" className="w-full" disabled={!cart.length || unresolved || blocked || write.isPending || excess || !fields.isSuccess}><ReceiptText size={17} />Complete sale</Button>
        <Button className="w-full" disabled={!cart.length || unresolved || write.isPending || !fields.isSuccess} onClick={() => submit('held')}>Hold bill</Button>
      </aside>
    </div>
    {drawer && <MasterDrawer entity={drawer} customerId={customer} onClose={() => setDrawer(undefined)} onSaved={row => {
      if (drawer === 'customer') { setCustomer(row.id); setCustomerQ(asText(row.name)); setFamily('') }
      else setFamily(row.id)
    }} />}
  </form>
}

function HeldBills({ onResume }: { onResume?: (id: string) => void }) {
  const [offset, setOffset] = useState(0)
  const [discard, setDiscard] = useState<string>()
  const query = useApi<Page<Document>>(pathWith('/sales/held', { limit: 20, offset }))
  const definitions = useDefinitions('sale')
  const write = useWrite()
  return <div className="stack"><ErrorLine error={query.error ?? write.error} />{query.isPending ? <Loading /> : <Table rows={query.data?.items} columns={[
    dateColumn('created_at', 'Held since'), moneyColumn('grand_total', 'Total'), ...dynamicColumns(definitions.data),
    { key: 'source', label: 'Source', render: row => row.source === 'whatsapp' ? <span className="badge badge-green">WhatsApp</span> : 'Counter' },
    ...(onResume ? [{ key: 'actions', label: '', render: (row: Document) => <div className="actions"><Button variant="primary" onClick={() => onResume(row.id)}>Resume</Button><Button variant="quiet" onClick={() => setDiscard(row.id)}>Discard</Button></div> }] : []),
  ]} empty="No held bills at this branch." />}
    <Pagination page={query.data} offset={offset} onChange={setOffset} />
    {onResume && discard && <Modal title="Discard held bill?" onClose={() => setDiscard(undefined)}><div className="stack"><p>Discard this draft bill from the active branch.</p><ErrorLine error={write.error} /><div className="form-actions"><Button onClick={() => setDiscard(undefined)}>Cancel</Button><Button variant="danger" disabled={write.isPending} onClick={() => write.mutate({ path: `/sales/${discard}`, method: 'DELETE' }, { onSuccess: () => setDiscard(undefined) })}>Discard bill</Button></div></div></Modal>}
  </div>
}

function Resume({ sale, onClose, onInvoice }: { sale: Document; onClose: () => void; onInvoice: (sale: Document) => void }) {
  const [tenders, setTenders] = useState<Tender[]>([])
  const write = useWrite<Document>()
  const total = cents(sale.grand_total)
  const account = useAccount(asText(sale.customer_id))
  const extra = Math.max(0, total - payable(tenders))
  const blocked = !!sale.customer_id && (!account.data || !!account.error || !!creditIssue(account.data, extra))
  function complete() {
    if (blocked || write.isPending) return
    write.mutate({ path: `/sales/${sale.id}/resume`, body: { payments: tendersBody(tenders) } }, { onSuccess: result => { onClose(); onInvoice(result) } })
  }
  return <Modal drawer title="Resume held bill" onClose={onClose}><form className="stack" onSubmit={event => { event.preventDefault(); complete() }}>
    {account.data && <AccountSummary account={account.data} family={!!sale.family_member_id} extra={extra} />}
    <ErrorLine error={account.error} />
    <Table rows={sale.lines} columns={[{ key: 'brand_name', label: 'Medicine' }, { key: 'batch_no' }, { key: 'qty' }, moneyColumn('line_total', 'Total')]} />
    <Totals total={total} paid={payable(tenders)} subtotal={cents(sale.subtotal)} discount={cents(sale.discount_total)} tax={cents(sale.tax_total)} />
    <TenderEditor total={total} tenders={tenders} setTenders={setTenders} /><ErrorLine error={write.error} />
    <div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={blocked || write.isPending || payable(tenders) > total || payable(tenders) < total && !sale.customer_id}>Complete sale</Button></div>
  </form></Modal>
}
