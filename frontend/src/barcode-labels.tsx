import { useLayoutEffect, useRef, useState } from 'react'
import JsBarcode from 'jsbarcode'
import { Printer } from 'lucide-react'
import { money, useApi } from './api'
import { Button, Empty, ErrorLine, Field, Input, Loading, Modal } from './ui'

type Label = { batch_id: string; brand_name: string; batch_no: string; expiry_date: string; mrp: number; barcode: string | null }
const MAX_LABELS = 500
const copiesFor = (value: string) => /^\d+$/.test(value) ? Number(value) : 0

function Barcode({ value }: { value: string }) {
  const svg = useRef<SVGSVGElement>(null)
  useLayoutEffect(() => {
    if (svg.current) JsBarcode(svg.current, value, { format: 'CODE128', height: 38, width: 2, margin: 0, marginLeft: 20, marginRight: 20, fontSize: 13 })
  }, [value])
  return <svg ref={svg} role="img" aria-label={`Barcode ${value}`} />
}

export default function BarcodeLabels({ path, onClose }: { path: string; onClose: () => void }) {
  const result = useApi<{ items: Label[] }>(path)
  const [copies, setCopies] = useState<Record<string, string>>({})
  const [paper, setPaper] = useState('a4')
  const labels = result.data?.items ?? []
  const count = (row: Label) => row.barcode ? copiesFor(copies[row.batch_id] ?? '1') : 0
  const total = labels.reduce((sum, row) => sum + count(row), 0)
  const invalid = labels.some(row => count(row) > 100) || total > MAX_LABELS
  return <Modal title="Print barcode labels" className="barcode-dialog" onClose={onClose}>
    <div className="stack">
      <div className="barcode-controls stack">
        <ErrorLine error={result.error} />
        {result.isPending ? <Loading /> : !labels.length && !result.error ? <Empty>No batches to print.</Empty> : labels.length > 0 && <>
          <Field label="Paper"><select className="input" value={paper} onChange={event => setPaper(event.target.value)}>
            <option value="a4">A4 label sheet</option><option value="thermal">Thermal (58 mm roll)</option>
          </select></Field>
          <div className="barcode-copy-list">{labels.map(row => <Field key={row.batch_id} label={`${row.brand_name} · ${row.batch_no}`}>
            {row.barcode ? <Input type="number" min="0" max="100" step="1" inputMode="numeric" aria-label={`Copies for ${row.batch_no}`}
              value={copies[row.batch_id] ?? '1'} onChange={event => setCopies({ ...copies, [row.batch_id]: event.target.value })} />
              : <p className="text-sm text-muted">Add a printable barcode or item code to this medicine.</p>}
          </Field>)}</div>
          {invalid && <p role="alert" className="text-sm text-danger">Use up to 100 copies per batch and {MAX_LABELS} per print job.</p>}
          <div className="form-actions"><Button variant="primary" disabled={invalid || !total} onClick={() => window.print()}>
            <Printer size={17} /> Print {total} {total === 1 ? 'label' : 'labels'}
          </Button></div>
        </>}
      </div>
      {!invalid && total > 0 && <div className={`barcode-grid barcode-${paper}`}>
        {labels.flatMap(row => Array.from({ length: count(row) }, (_, index) => <article className="barcode-label" key={`${row.batch_id}-${index}`}>
          <strong>{row.brand_name}</strong>
          <span>Batch {row.batch_no} · Expiry {row.expiry_date}</span>
          <span>MRP {money(row.mrp)}</span>
          <Barcode value={row.barcode!} />
        </article>))}
      </div>}
    </div>
  </Modal>
}
