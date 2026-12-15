import { useState, type FormEvent } from 'react'
import { CustomerAccount } from './customer-accounts'
import { ArrowUpRight, Building2, Pencil, Plus, UsersRound } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { can, label, money, pathWith, roles, useApi, useWrite, type Custom, type Entity, type Page, type Profile, type RecordRow, type Row } from './api'
import { asCustom, asRows, asText, Badge, Button, DynamicFieldsForm, dynamicColumns, Empty, ErrorLine, Field, Input, Loading, Modal, moneyColumn, PageTitle, Pagination, SearchBox, Table, useDefinitions, dateColumn } from './ui'

type Spec = { key: string; label: string; type?: 'number' | 'check' | 'email'; required?: boolean; default?: string | number | boolean }
const specs: Record<'item' | 'customer' | 'family_member' | 'supplier', Spec[]> = {
  item: [
    { key: 'brand_name', label: 'Brand name', required: true }, { key: 'generic_name', label: 'Generic name' },
    { key: 'item_code', label: 'Item code' }, { key: 'barcode', label: 'Barcode' }, { key: 'company_name', label: 'Company' },
    { key: 'category', label: 'Category' }, { key: 'schedule', label: 'Schedule' }, { key: 'hsn_code', label: 'HSN code' },
    { key: 'gst_rate', label: 'GST %', type: 'number', default: 0 }, { key: 'reorder_level', label: 'Reorder level', type: 'number', default: 10 },
    { key: 'rack_location', label: 'Rack location' }, { key: 'is_active', label: 'Active', type: 'check', default: true },
  ],
  customer: [
    { key: 'name', label: 'Full name', required: true }, { key: 'phone', label: 'Phone', required: true },
    { key: 'family_name', label: 'Family name (when primary)' },
    { key: 'age', label: 'Age', type: 'number' }, { key: 'gender', label: 'Gender' }, { key: 'address', label: 'Address' },
    { key: 'whatsapp_opt_in', label: 'WhatsApp opt-in', type: 'check', default: false },
  ],
  family_member: [
    { key: 'name', label: 'Full name', required: true }, { key: 'relation', label: 'Relationship' }, { key: 'phone', label: 'Phone' },
    { key: 'age', label: 'Age', type: 'number' }, { key: 'gender', label: 'Gender' },
  ],
  supplier: [
    { key: 'name', label: 'Supplier name', required: true }, { key: 'contact_name', label: 'Contact name' }, { key: 'phone', label: 'Phone' },
    { key: 'email', label: 'Email', type: 'email' }, { key: 'gst_number', label: 'GST number' }, { key: 'payment_terms', label: 'Payment terms' },
    { key: 'address', label: 'Address' }, { key: 'is_active', label: 'Active', type: 'check', default: true },
  ],
}
type Master = keyof typeof specs

export function MasterDrawer({ entity, row, customerId, onClose, onSaved }: { entity: Master; row?: Row; customerId?: string; onClose: () => void; onSaved?: (row: RecordRow) => void }) {
  const [fields, setFields] = useState<Row>(() => Object.fromEntries(specs[entity].map(spec => [spec.key, row?.[spec.key] ?? spec.default ?? ''])))
  const [custom, setCustom] = useState<Custom>(() => asCustom(row?.custom_fields))
  const definitions = useDefinitions(entity)
  const write = useWrite()
  const path = entity === 'family_member' ? `/customers/${customerId}/family-members` : ({ item: '/items', customer: '/customers', supplier: '/suppliers' })[entity]
  const name = entity === 'item' ? 'medicine' : entity === 'family_member' ? 'family member' : entity
  async function submit(event: FormEvent) {
    event.preventDefault()
    const body = Object.fromEntries(specs[entity].map(spec => {
      const raw = fields[spec.key]
      return [spec.key, spec.type === 'check' ? Boolean(raw) : raw === '' ? null : spec.type === 'number' ? Number(raw) : raw]
    }))
    const activeKeys = new Set(definitions.data?.map(def => def.field_key))
    const custom_fields = Object.fromEntries(Object.entries(custom).filter(([key]) => activeKeys.has(key)))
    try {
      const saved = await write.mutateAsync({ path: row ? `${path}/${row.id}` : path, method: row ? 'PATCH' : 'POST', body: { ...body, custom_fields } })
      onSaved?.(saved)
      onClose()
    } catch { /* rendered next to the submit button */ }
  }
  return <Modal drawer title={`${row ? 'Edit' : 'New'} ${name}`} onClose={onClose}>
    <form className="stack" onSubmit={submit}><div className="form-grid">{specs[entity].map(spec => spec.type === 'check'
      ? <label key={spec.key} className="check"><input type="checkbox" checked={Boolean(fields[spec.key])} onChange={event => setFields({ ...fields, [spec.key]: event.target.checked })} />{spec.label}</label>
      : <Field key={spec.key} label={spec.label} required={spec.required}><Input type={spec.type ?? 'text'} min={spec.type === 'number' ? 0 : undefined}
        step={spec.key === 'gst_rate' ? '0.01' : undefined} required={spec.required} value={asText(fields[spec.key])}
        onChange={event => setFields({ ...fields, [spec.key]: event.target.value })} /></Field>)}</div>
      <DynamicFieldsForm entityType={entity} value={custom} onChange={setCustom} />
      <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" disabled={write.isPending || !definitions.isSuccess}>{write.isPending ? 'Saving…' : 'Save'}</Button></div>
    </form>
  </Modal>
}

export function Directory({ kind, profile }: { kind: 'customer' | 'supplier'; profile: Profile }) {
  const [params, setParams] = useSearchParams()
  const id = params.get('id')
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const [drawer, setDrawer] = useState<{ entity: Master; row?: Row }>()
  const [settle, setSettle] = useState<number>()
  const customer = kind === 'customer'
  const path = customer ? '/customers' : '/suppliers'
  const canEdit = can(profile.user.role, customer ? roles.sales : roles.purchases)
  const canSettle = !customer && can(profile.user.role, roles.finances)
  const list = useApi<Page<RecordRow>>(pathWith(path, { q: search, offset, limit: 20 }))
  const detail = useApi<RecordRow>(id ? `${path}/${id}` : null)
  const definitions = useDefinitions(kind)
  const familyDefs = useDefinitions('family_member')
  const history = useApi<Page<Row>>(customer && id && can(profile.user.role, roles.sales) ? pathWith('/sales', { customer_id: id, limit: 10 }) : null)
  const outstanding = useApi<{ items: Row[] }>(!customer && id && can(profile.user.role, roles.reports) ? pathWith('/reports/supplier-outstanding', { branch_id: profile.active_branch_id }) : null)
  const ledger = useApi<{ balance: number; items: Row[] }>(canSettle && id ? pathWith('/ledger', { party_type: 'supplier', party_id: id }) : null)
  const balance = ledger.data?.balance ?? outstanding.data?.items.find(row => row.supplier_id === id)?.net_payable ?? 0
  const write = useWrite()
  function select(rowId: string) { setParams({ id: rowId }) }
  return <div className="stack">
    <PageTitle title={customer ? 'Customers & patients' : 'Suppliers'} description={customer ? 'Manage patient profiles and their families.' : 'Manage supplier details and account balances.'}>
      {canEdit && <Button variant="primary" onClick={() => setDrawer({ entity: kind })}><Plus size={17} /> New {kind}</Button>}
    </PageTitle>
    <div className="split-view">
      <section className="panel stack">
        <SearchBox value={search} onChange={value => { setSearch(value); setOffset(0) }} placeholder={customer ? 'Search name or phone' : 'Search supplier'} />
        <ErrorLine error={list.error} />{list.isPending ? <Loading /> : <Table rows={list.data?.items} selected={id ?? undefined} onRow={row => select(row.id)} columns={[
          { key: 'name', render: row => <strong>{asText(row.name)}</strong> }, { key: 'phone' }, ...dynamicColumns(definitions.data),
        ]} />}
        <Pagination page={list.data} offset={offset} onChange={setOffset} />
      </section>
      <section className="panel stack">
        {!id ? <Empty>Select a {kind} to see details.</Empty> : detail.isPending ? <Loading /> : detail.error ? <ErrorLine error={detail.error} /> : detail.data && <>
          <div className="section-heading"><div className="avatar"><span>{customer ? <UsersRound size={19} /> : <Building2 size={19} />}</span></div><div className="grow"><h2>{asText(detail.data.name)}</h2><p>{asText(detail.data.phone) || 'No phone recorded'}</p></div>
            {canEdit && <Button aria-label={`Edit ${kind}`} onClick={() => setDrawer({ entity: kind, row: detail.data })}><Pencil size={16} /></Button>}</div>
          <dl className="details-grid">
            {(customer ? ['address', 'age', 'gender', 'whatsapp_opt_in'] : ['contact_name', 'email', 'gst_number', 'payment_terms', 'address']).map(key =>
              <div key={key}><dt>{label(key)}</dt><dd>{typeof detail.data?.[key] === 'boolean' ? detail.data[key] ? 'Yes' : 'No' : asText(detail.data?.[key]) || '—'}</dd></div>)}
          </dl>
          {customer ? <>
            {!profile.support_mode && <CustomerAccount key={id} id={id} profile={profile} settle={setSettle} />}
            <div className="section-heading"><h3 className="grow">Dependents on this account</h3>{canEdit && <Button onClick={() => setDrawer({ entity: 'family_member' })}><Plus size={16} /> Add family member</Button>}</div>
            <Table rows={asRows(detail.data.family_members)} columns={[
              { key: 'name' }, { key: 'relation', label: 'Relationship' }, { key: 'phone' }, ...dynamicColumns(familyDefs.data),
              ...(canEdit ? [{ key: 'edit', label: '', render: (row: Row) => <Button aria-label={`Edit ${row.name}`} onClick={() => setDrawer({ entity: 'family_member', row })}><Pencil size={15} /></Button> }] : []),
            ]} empty="No dependents on this account." />
            {can(profile.user.role, roles.sales) && <><h3>Sales history</h3><ErrorLine error={history.error} /><Table rows={history.data?.items} columns={[
              { key: 'invoice_no', render: row => <Link className="text-link" to={`/${profile.tenant.pharmcode}/sales?view=history&id=${row.id}`}>{asText(row.invoice_no)} <ArrowUpRight size={13} /></Link> },
              dateColumn('created_at', 'Date'), moneyColumn('grand_total', 'Total'),
            ]} /></>}
          </> : <>
            <div className="account-card"><div><span>Outstanding payable</span><strong>{money(balance)}</strong></div>
              {canSettle && <Button variant="primary" onClick={() => setSettle(Number(balance))} disabled={Number(balance) <= 0}>Settle payment</Button>}</div>
            <ErrorLine error={ledger.error ?? outstanding.error} />
            {ledger.data && <Table rows={ledger.data.items} columns={[dateColumn('entry_date', 'Date'), { key: 'reference_type', label: 'Entry' }, moneyColumn('debit'), moneyColumn('credit'), moneyColumn('running_balance', 'Balance')]} />}
            {canEdit && <Button variant="quiet" disabled={write.isPending} onClick={() => write.mutate({ path: `${path}/${id}`, method: detail.data?.is_active ? 'DELETE' : 'PATCH', body: detail.data?.is_active ? undefined : { is_active: true } })}>{detail.data.is_active ? 'Deactivate supplier' : 'Reactivate supplier'}</Button>}
          </>}
          <ErrorLine error={write.error} />
        </>}
      </section>
    </div>
    {drawer && <MasterDrawer key={`${drawer.entity}:${drawer.row?.id ?? 'new'}`} entity={drawer.entity} row={drawer.row} customerId={id ?? undefined} onClose={() => setDrawer(undefined)} onSaved={saved => { if (drawer.entity !== 'family_member') select(saved.id) }} />}
    {settle !== undefined && id && <Settlement kind={kind} partyId={id} balance={settle} onClose={() => setSettle(undefined)} />}
  </div>
}

function Settlement({ kind, partyId, balance, onClose }: { kind: 'customer' | 'supplier'; partyId: string; balance: number; onClose: () => void }) {
  const [amount, setAmount] = useState(String(balance))
  const [mode, setMode] = useState('bank_transfer')
  const [ref, setRef] = useState('')
  const write = useWrite()
  return <Modal title={kind === 'customer' ? 'Collect customer payment' : 'Settle supplier payment'} onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    write.mutate({ path: '/payments/settle', body: { party_type: kind, party_id: partyId, amount, mode, external_ref: ref || null } }, { onSuccess: onClose })
  }}><Badge value={`Outstanding ${money(balance)}`} /><Field label="Amount" required><Input type="number" step="0.01" min="0.01" max={balance} required value={amount} onChange={event => setAmount(event.target.value)} /></Field>
    <Field label="Payment mode"><select className="input" value={mode} onChange={event => setMode(event.target.value)}>{['bank_transfer', 'cash', 'upi', 'card'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>
    <Field label="Payment reference"><Input value={ref} onChange={event => setRef(event.target.value)} /></Field>
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={write.isPending}>Record payment</Button></div></form></Modal>
}
