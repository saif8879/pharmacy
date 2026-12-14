import { useState } from 'react'
import { Printer } from 'lucide-react'
import { label, localDate, money, useWrite, type RecordRow, type Row } from './api'
import { asRow, asRows, asText, Badge, Button, ErrorLine, Field, Input, Modal, moneyColumn, Table } from './ui'
import { ShareOnWhatsApp } from './whatsapp'

export type Document = RecordRow & { lines?: Row[]; payments?: Row[]; warnings?: string[] }
export const cents = (value: unknown) => Math.round(Number(value || 0) * 100)
export const decimal = (amount: number) => (amount / 100).toFixed(2)

export function Invoice({ sale, onClose, initialPaper = 'a4', whatsappEnabled }: { sale: Document; onClose: () => void; initialPaper?: 'a4' | 'thermal'; whatsappEnabled: boolean }) {
  const seller = asRow(sale.seller)
  const customer = asRow(sale.customer)
  const [paper, setPaper] = useState<string>(initialPaper)
  return <Modal title={`Invoice ${sale.invoice_no}`} onClose={onClose} className="invoice-dialog">
    <div className={`invoice-paper print-${paper}`}><header className="invoice-heading">
      <div><h2>{asText(seller.name) || 'Pharmacy Cloud'}</h2><p>{asText(seller.branch_name)}</p><p>{asText(seller.branch_address ?? seller.address)}</p>{seller.gst_number != null && <p>GSTIN {asText(seller.gst_number)}</p>}</div>
      <div><strong>{asText(sale.invoice_no)}</strong><p>{localDate(sale.created_at)}</p><Badge value={sale.status} /></div>
    </header><p className="mb-4 text-sm">Customer · {asText(customer.name) || 'Walk-in customer'}{sale.family_member ? ` / ${asText(asRow(sale.family_member).name)}` : ''}</p>
    <Table rows={sale.lines} columns={[{ key: 'brand_name', label: 'Item / service', render: row => <><strong>{asText(row.brand_name) || 'Item'}</strong><br /><small>{asText(row.batch_no)}</small></> }, { key: 'qty', label: 'Qty' }, moneyColumn('unit_price', 'Rate'), moneyColumn('tax_amount', 'GST'), moneyColumn('line_total', 'Total')]} />
    <dl className="totals invoice-totals">{[['Subtotal', 'subtotal'], ['Discount', 'discount_total'], ['GST', 'tax_total'], ['Total', 'grand_total'], ['Paid', 'paid_amount'], ['Due', 'due_amount']].map(([title, key]) => <div key={key}><dt>{title}</dt><dd>{money(sale[key])}</dd></div>)}</dl>
    {!!sale.payments?.length && <div className="text-sm text-muted">{sale.payments.map(row => <div key={asText(row.id)}>{label(asText(row.mode))} {money(row.amount)}{row.direction === 'outflow' ? ' refund' : ''}</div>)}</div>}
    </div>
    {sale.warnings?.length ? <p className="notice mt-3">Sale saved. {sale.warnings.map(label).join(', ')}.</p> : null}
    {whatsappEnabled && !!sale.customer_id && <div className="form-actions"><ShareOnWhatsApp saleId={sale.id} /></div>}
    <div className="form-actions"><Field label="Paper"><select className="input" value={paper} onChange={event => setPaper(event.target.value)}><option value="a4">A4</option><option value="thermal">Thermal 80 mm</option></select></Field><Button variant="primary" onClick={() => window.print()}><Printer size={17} /> Print invoice</Button></div>
  </Modal>
}

export function DocumentReturn({ document, kind, onClose, onSaved }: { document: Document; kind: 'sales' | 'purchases'; onClose: () => void; onSaved?: (data: Document) => void }) {
  const [quantities, setQuantities] = useState<Record<string, string>>({})
  const [reason, setReason] = useState('')
  const [mode, setMode] = useState('cash')
  const [takeRefund, setTakeRefund] = useState(true)
  const write = useWrite<Document>()
  const available = (row: Row) => Number(row.qty) - Number(row.returned_qty ?? 0)
  const lines = asRows(document.lines).filter(row => available(row) > 0)
  const selected = lines.filter(row => Number(quantities[asText(row.id)]) > 0)
  const reduced = selected.reduce((total, line) => {
    const already = Number(line.returned_qty ?? 0)
    const totalCents = cents(line.line_total)
    const qty = Number(line.qty)
    return total + Math.round(totalCents * (already + Number(quantities[asText(line.id)])) / qty) - Math.round(totalCents * already / qty)
  }, 0)
  const previousReturns = asRows(document.lines).reduce((total, line) => total + Math.round(cents(line.line_total) * Number(line.returned_qty ?? 0) / Number(line.qty)), 0)
  const due = kind === 'sales' ? cents(document.due_amount) : cents(document.grand_total) - previousReturns - cents(document.paid_amount)
  const refund = Math.max(0, Math.min(cents(document.paid_amount), reduced - due))
  return <Modal drawer title={`Return · ${document.invoice_no}`} onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    write.mutate({ path: `/${kind}/${document.id}/return`, body: {
      reason, lines: selected.map(row => ({ line_id: row.id, qty: Number(quantities[asText(row.id)]) })),
      payments: refund && (takeRefund || kind === 'sales') ? [{ mode, amount: decimal(refund) }] : [],
    } }, { onSuccess: saved => { onSaved?.(saved); onClose() } })
  }}>
    <div className="stack">{lines.map(line => <div className="return-line" key={asText(line.id)}><div><strong>{asText(line.brand_name ?? line.batch_no) || 'Invoice line'}</strong><p>{available(line)} available to return · {money(line.line_total)}</p></div>
      <Field label="Return qty"><Input type="number" min={0} max={available(line)} step={1} value={quantities[asText(line.id)] ?? ''} onChange={event => setQuantities({ ...quantities, [asText(line.id)]: event.target.value })} /></Field></div>)}</div>
    <Field label="Reason" required><Input required maxLength={1000} value={reason} onChange={event => setReason(event.target.value)} /></Field>
    <dl className="totals"><div><dt>Return value</dt><dd>{money(reduced / 100)}</dd></div><div><dt>Refund</dt><dd>{money(refund / 100)}</dd></div></dl>
    {refund > 0 && kind === 'purchases' && <label className="check"><input type="checkbox" checked={takeRefund} onChange={event => setTakeRefund(event.target.checked)} />Record supplier refund now</label>}
    {refund > 0 && (takeRefund || kind === 'sales') && <Field label="Refund mode"><select className="input" value={mode} onChange={event => setMode(event.target.value)}>{['cash', 'upi', 'card', 'bank_transfer'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>}
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button variant="primary" type="submit" disabled={!selected.length || write.isPending}>Process return</Button></div>
  </form></Modal>
}
