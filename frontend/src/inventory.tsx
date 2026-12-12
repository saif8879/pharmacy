import { lazy, Suspense, useState } from 'react'
import { PackagePlus, Pencil, Plus, Printer, SlidersHorizontal, Upload } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { can, label, pathWith, roles, useApi, useWrite, type Page, type Profile, type RecordRow, type Row } from './api'
import { asText, Badge, Button, dateColumn, dynamicColumns, Empty, ErrorLine, Field, Input, Loading, Modal, moneyColumn, PageTitle, Pagination, SearchBox, Table, Tabs, useDefinitions } from './ui'
import { MasterDrawer } from './directories'
import { MedicineImport, ReorderSuggestions } from './inventory-tools'

const BarcodeLabels = lazy(() => import('./barcode-labels'))
const views = [{ id: 'all', label: 'All items' }, { id: 'batches', label: 'Batch view' }, { id: 'low', label: 'Low stock' }, { id: 'expiry', label: 'Near expiry' }, { id: 'adjust', label: 'Stock adjustment' }, { id: 'reorder', label: 'Reorder suggestions' }]
export function Inventory({ profile }: { profile: Profile }) {
  const [params, setParams] = useSearchParams()
  const [query, setQuery] = useState('')
  const [days, setDays] = useState('90')
  const [batchItem, setBatchItem] = useState('')
  const [offset, setOffset] = useState(0)
  const [editor, setEditor] = useState<'new' | 'edit'>()
  const [adjust, setAdjust] = useState(false)
  const [importing, setImporting] = useState(false)
  const [labels, setLabels] = useState<string>()
  const [message, setMessage] = useState('')
  const view = params.get('view') ?? 'all'
  const id = params.get('id')
  const writable = can(profile.user.role, roles.stock)
  const buying = can(profile.user.role, roles.purchases)
  const viewOptions = views.filter(option => (option.id !== 'adjust' || writable) && (option.id !== 'reorder' || buying))
  const reorderBranch = view === 'reorder' && buying ? profile.active_branch_id : undefined
  const branchName = profile.branches.find(branch => branch.id === profile.active_branch_id)?.name
  const print = (itemId?: string, batchId?: string) => setLabels(pathWith('/inventory/barcode-labels', { item_id: itemId, batch_id: batchId }))
  const batchView = view === 'batches' || view === 'expiry'
  const defs = useDefinitions('item')
  const batchDefs = useDefinitions('batch')
  const list = useApi<Page<RecordRow>>(reorderBranch ? null : pathWith(
    view === 'low' ? '/inventory/low-stock' : view === 'expiry' ? '/inventory/near-expiry' : view === 'batches' ? '/inventory/batches' : '/inventory',
    { q: batchView ? undefined : query, item_id: view === 'batches' ? batchItem : undefined, days: view === 'expiry' ? days : undefined, offset, limit: 20 },
  ))
  const itemOptions = useApi<Page<RecordRow>>(view === 'batches' ? pathWith('/items', { q: query, limit: 25 }) : null)
  const detail = useApi<RecordRow>(id ? `/items/${id}` : null)
  const batches = useApi<Page<RecordRow>>(id ? pathWith('/inventory/batches', { item_id: id, limit: 100 }) : null)
  const history = useApi<Page<Row>>(id ? pathWith('/inventory/stock-history', { item_id: id, limit: 15 }) : null)
  const columns = batchView ? [
    { key: 'batch_no', label: 'Batch' }, dateColumn('expiry_date', 'Expiry'), { key: 'qty_on_hand', label: 'Stock' }, moneyColumn('sale_rate', 'Rate'), ...dynamicColumns(batchDefs.data),
    { key: 'print', label: 'Labels', render: (row: Row) => <Button variant="quiet" aria-label={`Print labels for ${asText(row.batch_no)}`} onClick={event => { event.stopPropagation(); print(undefined, asText(row.id)) }}><Printer size={16} /></Button> },
  ] : [
    { key: 'brand_name', label: 'Medicine', render: (row: Row) => <><strong>{asText(row.brand_name)}</strong><p className="text-xs text-muted">{asText(row.generic_name)}</p></> },
    { key: 'total_stock', label: 'Stock', render: (row: Row) => <Badge value={row.total_stock} tone={Number(row.total_stock) <= Number(row.reorder_level) ? 'red' : 'green'} /> },
    dateColumn('nearest_expiry', 'Nearest expiry'), ...dynamicColumns(defs.data),
  ]
  return <div className="stack">
    <PageTitle title="Inventory" description="Find medicines, check stock and manage batch movement.">
      {writable && <Button variant="primary" onClick={() => setEditor('new')}><PackagePlus size={18} /> Add medicine</Button>}
      {buying && profile.feature_flags.bulk_import_enabled && <Button onClick={() => setImporting(true)}><Upload size={17} /> Import medicines</Button>}
    </PageTitle>
    <Tabs value={view} tabs={viewOptions} onChange={next => { setOffset(0); setParams({ view: next, ...(id ? { id } : {}) }) }} />
    {message && <div className="notice" role="status">{message}</div>}
    {reorderBranch ? <ReorderSuggestions root={`/${profile.tenant.pharmcode}`} branchId={reorderBranch} /> : <div className="split-view inventory-split">
      <section className="panel stack"><div className="toolbar">
        {view !== 'expiry' && <SearchBox value={query} onChange={value => { setQuery(value); setOffset(0) }} placeholder="Search medicine or barcode" />}
        {view === 'batches' && <select aria-label="Filter batches by medicine" className="input toolbar-input" value={batchItem} onChange={event => { setBatchItem(event.target.value); setOffset(0) }}>
          <option value="">All medicines</option>{itemOptions.data?.items.map(row => <option key={row.id} value={row.id}>{asText(row.brand_name)}</option>)}
        </select>}
        {view === 'expiry' && <Field label="Expiry window"><select className="input" value={days} onChange={event => { setDays(event.target.value); setOffset(0) }}>{['30', '60', '90', '180'].map(value => <option key={value} value={value}>{value} days</option>)}</select></Field>}
        {view === 'adjust' && writable && <Button onClick={() => setAdjust(true)} disabled={!id}><SlidersHorizontal size={17} /> Adjust selected item</Button>}
      </div><ErrorLine error={list.error ?? itemOptions.error} />
      {list.isPending ? <Loading /> : <Table rows={list.data?.items} columns={columns} selected={id ?? undefined} onRow={row => setParams({ view, id: asText(batchView ? row.item_id : row.id) })} />}
      <Pagination page={list.data} offset={offset} onChange={setOffset} />
      </section>
      <aside className="panel stack">
        {!id ? <Empty>Select a medicine to see its batches and stock history.</Empty> : detail.isPending ? <Loading /> : detail.error ? <ErrorLine error={detail.error} /> : detail.data && <>
          <div className="section-heading"><div className="grow"><h2>{asText(detail.data.brand_name)}</h2><p>{asText(detail.data.generic_name)}</p></div>{writable && <Button aria-label="Edit medicine" onClick={() => setEditor('edit')}><Pencil size={16} /></Button>}</div>
          <dl className="details-grid">{['item_code', 'barcode', 'rack_location', 'reorder_level', 'gst_rate'].map(key => <div key={key}><dt>{label(key)}</dt><dd>{asText(detail.data?.[key]) || '—'}</dd></div>)}</dl>
          <div className="section-heading"><h3 className="grow">Branch batches</h3>{writable && <Button onClick={() => setAdjust(true)} disabled={!batches.data?.items.length}><Plus size={15} /> Adjustment</Button>}</div>
          <Button onClick={() => print(id)} disabled={!batches.data?.items.length}><Printer size={16} /> Print barcode labels</Button>
          <ErrorLine error={batches.error} /><Table rows={batches.data?.items} columns={[{ key: 'batch_no' }, dateColumn('expiry_date', 'Expiry'), { key: 'qty_on_hand', label: 'Qty' },
            { key: 'print', label: 'Labels', render: row => <Button variant="quiet" aria-label={`Print labels for ${asText(row.batch_no)}`} onClick={() => print(id, row.id)}><Printer size={16} /></Button> }]} />
          <h3>Stock history</h3><ErrorLine error={history.error} /><Table rows={history.data?.items} columns={[dateColumn('created_at', 'Date'), { key: 'movement_type', label: 'Movement', render: row => label(asText(row.movement_type)) }, { key: 'qty_change', label: 'Change' }, { key: 'qty_after', label: 'Balance' }]} />
        </>}
      </aside>
    </div>}
    {importing && <MedicineImport branchName={branchName} onClose={() => setImporting(false)} onDone={setMessage} />}
    {labels && <Suspense fallback={<Loading />}><BarcodeLabels path={labels} onClose={() => setLabels(undefined)} /></Suspense>}
    {editor && <MasterDrawer entity="item" row={editor === 'edit' ? detail.data : undefined} onClose={() => setEditor(undefined)} onSaved={row => setParams({ view: 'all', id: row.id })} />}
    {adjust && batches.data && <Adjustment batches={batches.data.items} onClose={() => setAdjust(false)} onSaved={row => { setMessage(`Adjustment recorded.${Array.isArray(row.warnings) && row.warnings.length ? ' ' + row.warnings.map(item => label(String(item))).join(', ') : ''}`); setAdjust(false) }} />}
  </div>
}

function Adjustment({ batches, onClose, onSaved }: { batches: RecordRow[]; onClose: () => void; onSaved: (row: RecordRow) => void }) {
  const [batch, setBatch] = useState(asText(batches[0]?.id))
  const [mode, setMode] = useState('adjustment_add')
  const [qty, setQty] = useState('1')
  const [reason, setReason] = useState('')
  const write = useWrite()
  return <Modal title="Adjust batch stock" onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    write.mutate({ path: '/inventory/adjustments', body: { batch_id: batch, qty: Number(qty), movement_type: mode, reason } }, { onSuccess: onSaved })
  }}><Field label="Batch" required><select className="input" required value={batch} onChange={event => setBatch(event.target.value)}><option value="">Select batch</option>{batches.map(row => <option key={row.id} value={row.id}>{asText(row.batch_no)} · {asText(row.qty_on_hand)} in stock</option>)}</select></Field>
    <Field label="Movement"><select className="input" value={mode} onChange={event => setMode(event.target.value)}><option value="adjustment_add">Add stock</option><option value="adjustment_deduct">Deduct stock</option><option value="damage_writeoff">Damage write-off</option></select></Field>
    <Field label="Quantity" required><Input inputMode="numeric" type="number" min={1} step={1} required value={qty} onChange={event => setQty(event.target.value)} /></Field>
    <Field label="Reason" required><textarea className="input" required maxLength={1000} rows={3} value={reason} onChange={event => setReason(event.target.value)} /></Field>
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={!batch || write.isPending}>Record adjustment</Button></div></form></Modal>
}
