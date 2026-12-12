import { useState } from 'react'
import { Download, PackagePlus, Upload } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { download, label, pathWith, useApi, useWrite, type Page, type Row } from './api'
import { Button, Empty, ErrorLine, Loading, Modal, moneyColumn, Pagination, SearchBox, Table } from './ui'

type ImportRow = Row & { row: number; item_code: string; brand_name: string; status: string; batch_status?: string; errors?: { field?: string; message: string }[] }
type ImportResult = { preview: boolean; valid_rows: number; invalid_rows: number; rows: ImportRow[]; warnings: string[] }
const errorText = (row: ImportRow) => row.errors?.map(issue => [issue.field, issue.message].filter(Boolean).join(' — ')).join(' / ') ?? ''
const validRows = (count: number) => `${count} valid ${count === 1 ? 'row' : 'rows'}`

function downloadErrors(rows: ImportRow[]) {
  const csvCell = (value: string | number) => {
    let text = String(value)
    if (/^[=+@\-\t\r\n]/.test(text)) text = "'" + text
    return '"' + text.replaceAll('"', '""') + '"'
  }
  const lines = [['Row', 'Item code', 'Medicine', 'Error'], ...rows.filter(row => row.status === 'error')
    .map(row => [row.row, row.item_code, row.brand_name, errorText(row)])]
  const url = URL.createObjectURL(new Blob([lines.map(line => line.map(csvCell).join(',')).join('\r\n')], { type: 'text/csv' }))
  const link = Object.assign(document.createElement('a'), { href: url, download: 'medicine-import-errors.csv' })
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function MedicineImport({ branchName, onClose, onDone }: { branchName?: string; onClose: () => void; onDone: (message: string) => void }) {
  const [file, setFile] = useState<File>()
  const [dragging, setDragging] = useState(false)
  const [templateError, setTemplateError] = useState<unknown>()
  const [showErrors, setShowErrors] = useState(false)
  const submit = useWrite<ImportResult>()
  const result = submit.data
  const previewRows = (result?.rows ?? []).filter(row => !showErrors || row.status === 'error')
  function choose(next: File | undefined) {
    if (submit.isPending || !next) return
    setFile(next)
    setShowErrors(false)
    submit.reset()
  }
  function send(preview: boolean) {
    if (!file) return
    const body = new FormData()
    body.append('file', file)
    submit.mutate({ path: pathWith('/imports/items', { preview }), body }, { onSuccess: data => {
      if (!data.preview) onDone(`Import finished. ${validRows(data.valid_rows)} processed and ${data.invalid_rows} with errors.`)
    } })
  }

  return <Modal drawer title="Import medicines" onClose={() => { if (!submit.isPending) onClose() }}>
    <div className="stack">
      <p className="text-sm text-muted">Upload a CSV or Excel workbook. Opening stock applies to {branchName ?? 'the active branch'}. Keep item codes and barcodes as text in Excel.</p>
      <Button onClick={() => { setTemplateError(undefined); void download('/imports/items/template', 'medicine-import-template.csv').catch(setTemplateError) }}>
        <Download size={16} /> Download CSV template
      </Button>
      <ErrorLine error={templateError} />
      <label className={`import-drop ${dragging ? 'dragging' : ''}`} onDragOver={event => { event.preventDefault(); setDragging(true) }}
        onDragLeave={() => setDragging(false)} onDrop={event => { event.preventDefault(); setDragging(false); choose(event.dataTransfer.files[0]) }}>
        <Upload size={24} /><strong>{file ? file.name : 'Drop a CSV or XLSX file here'}</strong>
        <span className="text-sm">Or choose a file · up to 5 MB</span>
        <input type="file" aria-label="Choose medicine import file" accept=".csv,.xlsx" disabled={submit.isPending}
          onChange={event => choose(event.target.files?.[0])} />
      </label>
      <div className="form-actions">
        <Button disabled={!file || submit.isPending} onClick={() => send(true)}>Preview rows</Button>
        <Button variant="primary" disabled={!result?.preview || !result.valid_rows || submit.isPending} onClick={() => send(false)}>
          {result?.preview ? `Import ${validRows(result.valid_rows)}` : 'Import valid rows'}
        </Button>
      </div>
      {submit.isPending && <Loading label="Validating medicines…" />}
      <ErrorLine error={submit.error} />
      {result && <>
        <p role="status" className="notice">{validRows(result.valid_rows)} · {result.invalid_rows} with errors{result.preview ? ' · Preview' : ' · Import finished'}</p>
        {result.warnings.map(warning => <p key={warning} className="notice">{label(warning)}</p>)}
        {result.invalid_rows > 0 && <div className="toolbar">
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={showErrors} onChange={event => setShowErrors(event.target.checked)} /> Show errors only</label>
          <Button onClick={() => downloadErrors(result.rows)}><Download size={16} /> Download errors</Button>
        </div>}
        {previewRows.length > 30 && <p className="text-sm text-muted">Showing the first 30 rows. The error download includes all invalid rows.</p>}
        <Table rows={previewRows.slice(0, 30)} columns={[
          { key: 'row' }, { key: 'item_code' }, { key: 'brand_name', label: 'Medicine' },
          { key: 'status', render: row => row.status === 'error' ? 'Invalid' : label(row.status) },
          { key: 'batch_status', label: 'Opening batch', render: row => row.batch_status ? label(row.batch_status) : '—' },
          { key: 'errors', label: 'Issues', render: errorText },
        ]} />
      </>}
    </div>
  </Modal>
}

type Suggestion = Row & {
  item_id: string; brand_name: string; recommended_qty: number; last_supplier_id: string | null
  last_supplier_name: string | null; last_supplier_active: boolean | null; last_cost_rate: number | null
  gst_rate: number
}
export type PurchasePrefill = { branchId: string; supplierId: string; lines: { itemId: string; qty: number; costRate: string; gstRate: string }[] }

export function ReorderSuggestions({ root, branchId }: { root: string; branchId: string }) {
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState<Suggestion[]>([])
  const supplier = selected[0]
  const navigate = useNavigate()
  const result = useApi<Page<Suggestion> & { coverage_days: number; velocity_days: number }>(
    pathWith('/inventory/reorder-suggestions', { q: query, limit: 20, offset }),
  )
  function draft() {
    if (!supplier?.last_supplier_id) return
    const state: PurchasePrefill = { branchId, supplierId: supplier.last_supplier_id, lines: selected.map(row => ({
      itemId: row.item_id, qty: row.recommended_qty, costRate: String(row.last_cost_rate ?? ''), gstRate: String(row.gst_rate),
    })) }
    navigate(`${root}/purchases?view=new`, { state })
  }
  return <section className="panel stack">
    <div className="toolbar">
      <SearchBox value={query} onChange={value => { setQuery(value); setOffset(0) }} placeholder="Find a medicine to reorder" />
      <Button variant="primary" disabled={!selected.length} onClick={draft}><PackagePlus size={17} /> Create draft purchase</Button>
      {selected.length > 0 && <Button onClick={() => setSelected([])}>Clear selection ({selected.length})</Button>}
    </div>
    <p className="text-sm text-muted">Select medicines from one active supplier. Suggestions use {result.data?.velocity_days ?? 30} days of net sales and target {result.data?.coverage_days ?? 14} days of supply or the reorder level plus one, whichever is higher.</p>
    {supplier && <p className="notice">Draft supplier · {supplier.last_supplier_name}</p>}
    <ErrorLine error={result.error} />
    {result.isPending ? <Loading /> : !result.data?.total ? <Empty>No reorder suggestions found.</Empty> :
      <Table rows={result.data.items} columns={[
        { key: 'select', render: row => <input type="checkbox" aria-label={`Select ${row.brand_name}`}
          disabled={!row.last_supplier_active || !!supplier && supplier.last_supplier_id !== row.last_supplier_id}
          checked={selected.some(item => item.item_id === row.item_id)}
          onChange={event => setSelected(event.target.checked ? [...selected, row] : selected.filter(item => item.item_id !== row.item_id))} /> },
        { key: 'brand_name', label: 'Medicine' }, { key: 'current_stock', label: 'Sellable stock' }, { key: 'reorder_level' },
        { key: 'average_daily_sales', label: 'Units per day' }, { key: 'days_of_stock_remaining', label: 'Days left' },
        { key: 'recommended_qty', label: 'Order qty' }, { key: 'last_supplier_name', label: 'Last supplier' },
        { ...moneyColumn('last_cost_rate', 'Last cost'), render: row => row.last_cost_rate === null ? '—' : moneyColumn('last_cost_rate').render?.(row) },
      ]} />}
    <Pagination page={result.data} offset={offset} onChange={setOffset} />
  </section>
}
