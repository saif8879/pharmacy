import { useState } from 'react'
import { Download, Plus, Trash2 } from 'lucide-react'
import { download, label, money, pathWith, useApi, useWrite, type Custom, type Page, type RecordRow, type Row } from './api'
import { asRows, asText, Badge, Button, dateColumn, DynamicFieldsForm, ErrorLine, Field, Input, Loading, Modal, moneyColumn, Pagination, SearchBox, Table } from './ui'
import { cents, decimal } from './documents'

type Child = { root: string; close: () => void }
type Range = { root: string; start: string; end: string }
const methods = ['cash','upi','bank_transfer','card']
const methodName = (k: string) => k === 'upi' ? 'UPI' : label(k)
const categories = ['rent','salaries','inventory','transportation','electricity','other']

function FileButton({ path, filename, title }: { path: string; filename: string; title: string }) {
  const [error, fail] = useState<unknown>()
  return <><Button onClick={() => { fail(undefined); void download(path, filename).catch(fail) }}><Download size={15} />{title}</Button><ErrorLine error={error} /></>
}

export function Register({ root, start, end, customer }: { root: string; start?: string; end?: string; customer?: string }) {
  const [offset, page] = useState(0)
  const bills = useApi<Page<RecordRow>>(pathWith(root + '/sales', { start, end, customer_id: customer, offset }), 0, 15000)
  return <section className="panel stack">
    <h2>{customer ? 'Purchase and payment history' : 'Sales register'}</h2>
    <ErrorLine error={bills.error} />
    {bills.isPending ? <Loading /> : <Table rows={bills.data?.items} columns={[
      { key: 'invoice_no', label: 'Invoice', render: r => <div><strong>{asText(r.invoice_no)}</strong><p>{asText(r.customer)}</p><small>{asText(r.created_by)}</small></div> },
      dateColumn('sold_at'), moneyColumn('total'), moneyColumn('paid'), moneyColumn('pending'),
      { key:'payment_status', label:'Status', render: r => <Badge value={r.payment_status} tone={r.payment_status === 'paid' ? 'green' : 'orange'} /> },
      { key:'details', render: r => <details><summary className="cursor-pointer text-brand-deep">View details</summary>
        {asRows(r.lines).map((line, i) => <p key={i}>{asText(line.name)} · {asText(line.qty)} × {money(line.rate)} · Discount {money(line.discount)} · Returned {asText(line.returned)}</p>)}
        {asRows(r.payments).map((p, i) => <p key={i}>{asText(p.at).slice(0,10)} · {methodName(asText(p.mode))} · {p.direction === 'outflow' ? 'Refund ' : ''}{money(p.amount)}</p>)}
      </details> },
      { key: 'download', render:r => <FileButton path={root + '/sales/' + r.id + '/invoice'} filename={r.invoice_no + '.pdf'} title="Invoice" /> },
    ]} />}
    <Pagination page={bills.data} offset={offset} onChange={page} />
  </section>
}

type Line = { batch_id?: string; title: string; qty: string; rate: string; cost: string; discount: string; tax: string; stock?: number }
const fresh = (): Line => ({ title: '', qty: '1', rate: '', cost: '', discount: '0', tax: '0' })
function lineTotal(x: Line) {
  const taxable = Number(x.qty) * cents(x.rate) - cents(x.discount)
  return taxable + Math.round(taxable * cents(x.tax) / 10000)
}

export function NewSale({ root, close }: Child) {
  const [q, search] = useState('')
  const [buyer, choose] = useState<RecordRow>()
  const [filter, find] = useState('')
  const [lines, setLines] = useState<Line[]>([])
  const [method, setMethod] = useState('cash')
  const [partial, pay] = useState('')
  const [custom, fields] = useState<Custom>({})
  const [adding, add] = useState(false)
  const people = useApi<Page<RecordRow>>(pathWith(root + '/customers', { q, limit: 8 }))
  const stock = useApi<RecordRow[]>(pathWith(root + '/stock', { q: filter }), 0)
  const save = useWrite()
  const total = lines.reduce((sum,x) => sum + lineTotal(x), 0)
  const paid = method === 'credit' ? 0 : partial === '' ? total : cents(partial)
  const invalid = !lines.length || paid > total || total < 0 || (paid < total && !buyer) || lines.some(x => lineTotal(x) < 0 || Number(x.qty) > (x.stock ?? Infinity))
  function patch(i: number, values: Partial<Line>) {
    setLines(lines.map((x,n) => n === i ? { ...x, ...values } : x))
  }
  if (save.data) return <Modal title="Sale recorded" onClose={close}><div className="stack">
    <h2>{asText(save.data.invoice_no)} · {money(save.data.grand_total)}</h2><p>Pending {money(save.data.due_amount)}</p>
    {Array.isArray(save.data.warnings) && save.data.warnings.length > 0 && <p className="notice">{save.data.warnings.map(String).join(', ')}</p>}
    <FileButton path={root + '/sales/' + save.data.id + '/invoice'} filename={save.data.invoice_no + '.pdf'} title="Download invoice" />
    <Button variant="primary" onClick={close}>Done</Button>
  </div></Modal>
  return <Modal drawer title="Record sale" onClose={close}>
    <form className="stack" onSubmit={e => {
      e.preventDefault()
      if (invalid) return
      save.mutate({ path: root + '/sales', body: {
        customer_id: buyer?.id, custom_fields: custom,
        payments: paid > 0 ? [{ mode: method, amount: decimal(paid) }] : [],
        lines: lines.map(x => ({ ...(x.batch_id ? { batch_id: x.batch_id } : { service_name: x.title, unit_cost: x.cost, tax_rate: x.tax || '0' }),
          qty: Number(x.qty), unit_price: x.rate, discount_amount: x.discount || '0' })),
      } })
    }}>
      <div className="section-heading"><h3>Customer</h3><Button onClick={() => add(true)}>New customer</Button></div>
      {buyer ? <div className="notice">{asText(buyer.name)} · {asText(buyer.phone)} <Button variant="quiet" onClick={() => choose(undefined)}>Change</Button></div> : <>
        <SearchBox value={q} onChange={search} placeholder="Customer name or mobile · optional for paid sales" />
        {q && <div className="family-options">{people.data?.items.map(c => <Button key={c.id} onClick={() => choose(c)}>{asText(c.name)} · {asText(c.phone)}</Button>)}{!people.data?.items.length && <small>No matching customer in this business</small>}</div>}
      </>}
      <div className="section-heading"><h3>Products and services</h3><Button onClick={() => setLines([...lines, fresh()])}><Plus size={15} />Add service</Button></div>
      <SearchBox value={filter} onChange={find} placeholder="Find stocked products or batches" />
      <div className="family-options">{stock.data?.map(item => <Button key={item.id} onClick={() => {
        const current = lines.findIndex(x => x.batch_id === item.id)
        if (current >= 0) patch(current, { qty: String(Number(lines[current].qty) + 1) })
        else setLines([...lines, { ...fresh(), batch_id: item.id, title: item.brand_name + ' · ' + item.batch_no, rate: String(item.sale_rate), tax: String(item.gst_rate), stock: Number(item.qty_on_hand) }])
        find('')
      }}>{asText(item.brand_name)} · {asText(item.batch_no)} · {money(item.sale_rate)} · {asText(item.qty_on_hand)} left · Exp {asText(item.expiry_date)}</Button>)}
        {stock.data?.length === 0 && <small>No matching stock. Receive product stock through Purchases.</small>}
      </div>
      <ErrorLine error={stock.error ?? people.error} />
      {lines.map((x,i) => <section key={i} className="panel stack">
        <div className="section-heading"><strong>{x.batch_id ? x.title : 'Service'} · {money(decimal(lineTotal(x)))}</strong>
          <Button aria-label="Remove line" onClick={() => setLines(lines.filter((_,n) => i !== n))}><Trash2 size={15}/></Button></div>
        <div className="form-grid">
          {!x.batch_id && <><Field label="Service name"><Input required value={x.title} onChange={e => patch(i, { title:e.target.value })} /></Field>
            <Field label="Direct cost per unit"><Input required type="number" min="0" step=".01" value={x.cost} onChange={e => patch(i,{cost:e.target.value})} /></Field></>}
          <Field label="Quantity"><Input type="number" min="1" max={x.stock} required value={x.qty} onChange={e => patch(i,{qty:e.target.value})} /></Field>
          <Field label="Selling price"><Input type="number" min=".01" step=".01" required value={x.rate} onChange={e => patch(i,{rate:e.target.value})} /></Field>
          <Field label="Line discount"><Input type="number" min="0" step=".01" value={x.discount} onChange={e => patch(i,{discount:e.target.value})} /></Field>
          <Field label="Tax %"><Input type="number" min="0" max="100" step=".01" value={x.tax} readOnly={!!x.batch_id} onChange={e => patch(i,{tax:e.target.value})} /></Field>
        </div>
        {(lineTotal(x) < 0 || Number(x.qty) > (x.stock ?? Infinity)) && <p role="alert" className="text-danger">Check stock or discount.</p>}
      </section>)}
      <DynamicFieldsForm entityType="sale" value={custom} onChange={fields} />
      <div className="form-grid">
        <Field label="Payment method"><select className="input" value={method} onChange={e => setMethod(e.target.value)}>{[...methods,'credit'].map(k => <option key={k} value={k}>{methodName(k)}</option>)}</select></Field>
        {method !== 'credit' && <Field label="Paid now · blank for full"><Input type="number" min="0" max={decimal(total)} step=".01" placeholder={decimal(total)} value={partial} onChange={e => pay(e.target.value)} /></Field>}
      </div>
      <p className="notice">Total {money(decimal(total))} · Pending {money(decimal(total-paid))}</p>
      {paid < total && !buyer && <p className="text-danger">Select a customer for credit.</p>}
      <ErrorLine error={save.error} />
      <Button type="submit" variant="primary" disabled={invalid || save.isPending}>Complete sale</Button>
    </form>
    {adding && <CustomerForm root={root} close={() => add(false)} saved={c => choose(c)} />}
  </Modal>
}

function CustomerForm({ root, close, existing, saved }: Child & { existing?: RecordRow; saved?: (row:RecordRow) => void }) {
  const save = useWrite()
  const [custom, fields] = useState<Custom>({})
  return <Modal drawer title={existing ? 'Notes and follow-up' : 'Add customer'} onClose={close}>
    <form className="stack" onSubmit={e => {
      e.preventDefault()
      const values = Object.fromEntries(new FormData(e.currentTarget))
      save.mutate({ path: root + '/customers' + (existing ? '/' + existing.id : ''), method: existing ? 'PUT':'POST',
        body: { ...values, follow_up:values.follow_up || null, ...(!existing ? { custom_fields: custom } : {}) } },
      { onSuccess: c => { saved?.({ ...values, id:c.id }); close() } })
    }}>
      {!existing && <>
        <Field label="Customer name"><Input required name="name" /></Field>
        <Field label="Mobile number"><Input type="tel" name="phone" required /></Field>
        <Field label="Address"><Input name="address" /></Field>
        <p className="text-muted text-sm">Owners can link an existing family customer by confirming the same name and number. Existing contact details stay unchanged.</p>
        <DynamicFieldsForm entityType="customer" value={custom} onChange={fields} />
      </>}
      <Field label="Business notes"><textarea className="input" rows={4} maxLength={3000} name="notes" defaultValue={asText(existing?.notes)} /></Field>
      <Field label="Follow-up date · clear when complete"><Input type="date" name="follow_up" defaultValue={asText(existing?.follow_up)} /></Field>
      <ErrorLine error={save.error} /><Button type="submit" variant="primary" disabled={save.isPending}>Save customer</Button>
    </form>
  </Modal>
}

type CRM = { root:string; today:string; due:boolean; toggle:(v:boolean)=>void; create:boolean; collect:boolean; readOnly:boolean }
export function Customers({ root,today,due,toggle,create,collect,readOnly }: CRM) {
  const [q,search] = useState('')
  const [offset,page] = useState(0)
  const [open,select] = useState('')
  const [edit,show] = useState(false)
  const contacts = useApi<Page<RecordRow>>(pathWith(root + '/customers',{ q, offset, due }),0,15000)
  const row = contacts.data?.items.find(c => c.id === open)
  const pay = useWrite()
  return <section className="panel stack">
    <div className="flex flex-wrap gap-3 items-center">
      <SearchBox value={q} onChange={v => {search(v);page(0)}} placeholder="Search customers" />
      <label className="check"><input type="checkbox" checked={due} onChange={e => {toggle(e.target.checked);page(0)}} />Follow-ups due</label>
      {create && <Button onClick={() => show(true)}><Plus size={16}/>Add customer</Button>}
    </div>
    <ErrorLine error={contacts.error} />
    <Table rows={contacts.data?.items} onRow={c => {pay.reset();select(c.id)}} columns={[{key:'name'}, {key:'phone'}, {key:'segment'}, {key:'visits'}, moneyColumn('purchases'), moneyColumn('outstanding'),
      { key:'follow_up',render:c => c.follow_up && String(c.follow_up) <= today ? <Badge tone="orange" value={c.follow_up} /> : asText(c.follow_up) || '—' }]} />
    <Pagination page={contacts.data} offset={offset} onChange={page} />
    {row && <Modal drawer title={asText(row.name)} onClose={() => select('')}><div className="stack">
      <p>{asText(row.phone)} · {asText(row.address)}</p>
      <div className="notice">Total purchases {money(row.purchases)} · Outstanding {money(row.outstanding)}</div>
      <p className="whitespace-pre-wrap break-words">{asText(row.notes) || 'No notes'}</p>
      <p>Follow-up · {asText(row.follow_up) || 'None'}</p>
      {!readOnly && <Button onClick={() => show(true)}>Edit notes and follow-up</Button>}
      {collect && Number(row.outstanding) > 0 && <form className="stack" onSubmit={e => {
        e.preventDefault()
        const f = new FormData(e.currentTarget)
        pay.mutate({path:root+'/payments',body:{ party_type:'customer',party_id:row.id,amount:f.get('amount'),mode:f.get('mode') }})
      }}>
        <div className="form-grid">
          <Field label="Amount received"><Input type="number" name="amount" min=".01" max={asText(row.outstanding)} step=".01" required /></Field>
          <Field label="Method"><select className="input" name="mode">{methods.map(k => <option value={k} key={k}>{methodName(k)}</option>)}</select></Field>
        </div>
        <Button variant="primary" type="submit" disabled={pay.isPending}>Collect oldest dues first</Button>
      </form>}
      <ErrorLine error={pay.error} />{pay.isSuccess && <p role="status" className="notice">Payment recorded</p>}
      <Register root={root} customer={row.id} />
    </div></Modal>}
    {edit && <CustomerForm root={root} existing={row} close={() => show(false)} />}
  </section>
}

function ExpenseForm({ root,close,today }: Child & {today:string}) {
  const save = useWrite()
  return <Modal title="Record expense" drawer onClose={close}><form className="stack" onSubmit={e => {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    if (!(f.get('receipt') as File)?.size) f.delete('receipt')
    save.mutate({ path:root + '/expenses',body:f },{ onSuccess: close })
  }}>
    <Field label="Description"><Input name="description" required maxLength={255} /></Field>
    <div className="form-grid">
      <Field label="Expense date"><Input type="date" name="incurred_on" required defaultValue={today} max={today} /></Field>
      <Field label="Category"><select name="category" className="input">{categories.map(k => <option key={k} value={k}>{label(k)}</option>)}</select></Field>
    </div>
    <Field label="Amount (₹)"><Input type="number" name="amount" min=".01" step=".01" required /></Field>
    <Field label="Receipt · PDF, JPEG or PNG up to 5 MB"><Input type="file" name="receipt" accept="application/pdf,image/jpeg,image/png" /></Field>
    <p className="notice">Only record operating costs here. Stock purchases and service costs already count toward cost of goods sold. Use Inventory for other operating supplies.</p>
    <ErrorLine error={save.error} /><Button type="submit" variant="primary" disabled={save.isPending}>Save expense</Button>
  </form></Modal>
}

function ExpenseList({root,start,end,owner,categories: totals}: Range & { owner:boolean;categories:Row[] }) {
  const [offset,page] = useState(0)
  const expenses = useApi<Page<RecordRow>>(pathWith(root+'/expenses',{ start,end,offset }),0,15000)
  const save = useWrite()
  return <section className="stack panel"><h2>Operating expenses</h2>
    <div className="flex flex-wrap gap-2">{totals.map(t => <span key={asText(t.category)} className="notice">{label(asText(t.category))} · {money(t.expenses)}</span>)}</div>
    <ErrorLine error={expenses.error ?? save.error} />
    <Table rows={expenses.data?.items} columns={[dateColumn('incurred_on'), {key:'description'},{key:'category'}, moneyColumn('amount'),{key:'recorded_by'},
      { key:'receipt',render:r => r.media_type ? <FileButton path={root+'/expenses/'+r.id+'/receipt'} filename={'receipt-'+r.id+'.'+asText(r.media_type).split('/')[1]} title="Receipt"/> : '—' },
      {key:'status',render:r => r.voided_at ? <span className="text-danger">Voided · {asText(r.void_reason)}</span> : owner ? <Button disabled={save.isPending} onClick={() => {
        const reason = window.prompt('Why should this expense be voided? The record will remain in the activity log.')
        if (reason?.trim()) save.mutate({path:root+'/expenses/'+r.id+'/void',body:{reason}})
      }}>Void</Button> : 'Recorded'},
    ]}/>
    <Pagination page={expenses.data} offset={offset} onChange={page}/>
  </section>
}
export const Expenses = { Form:ExpenseForm, List:ExpenseList }

export function Activity({ root }: {root:string}) {
  const [offset,page] = useState(0)
  const activity = useApi<Page<RecordRow>>(pathWith(root+'/activity',{offset}),0,15000)
  return <section className="stack panel"><h2>Business activity</h2><ErrorLine error={activity.error}/>
    <Table rows={activity.data?.items} columns={[dateColumn('created_at','Time'),{key:'member'},{key:'action',render:r=>label(asText(r.action).replaceAll('.',' '))},{key:'entity_id',label:'Record ID'}]}/>
    <Pagination page={activity.data} offset={offset} onChange={page}/>
  </section>
}

