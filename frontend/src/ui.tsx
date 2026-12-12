import { useEffect, useRef, type ReactNode, type InputHTMLAttributes, type ButtonHTMLAttributes } from 'react'
import { createPortal } from 'react-dom'
import { AlertCircle, ChevronLeft, ChevronRight, CircleHelp, Inbox, LoaderCircle, Search, X } from 'lucide-react'
import { ApiError, label, localDate, money, pathWith, useApi, type Custom, type Entity, type Page, type Profile, type Row, type Value } from './api'

export function Button({ variant = 'secondary', className = '', type = 'button', ...props }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'danger' | 'quiet' }) {
  return <button {...props} type={type} className={`button button-${variant} ${className}`} />
}

export function Field({ label: title, children, required }: { label: string; children: ReactNode; required?: boolean }) {
  return <label className="field"><span>{title}{required && <span className="ml-1 text-danger" aria-hidden>*</span>}</span>{children}</label>
}

export function Input({ className = '', ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input {...props} className={`input ${className}`} />
}

export function SearchBox({ value, onChange, placeholder = 'Search', autoFocus = false }: { value: string; onChange: (value: string) => void; placeholder?: string; autoFocus?: boolean }) {
  return <div className="search-field"><Search size={17} aria-hidden /><Input data-autofocus={autoFocus || undefined} aria-label={placeholder} placeholder={placeholder} value={value} onChange={event => onChange(event.target.value)} /></div>
}

export function ErrorLine({ error }: { error: unknown }) {
  if (!error) return null
  return <div className="error-line" role="alert"><AlertCircle size={18} /><span>{error instanceof ApiError && error.status === 403 ? `Access denied. ${error.message}` : error instanceof Error ? error.message : String(error)}</span></div>
}

export function Loading({ label: title = 'Loading…' }: { label?: string }) {
  return <div className="loading" role="status"><LoaderCircle size={18} className="animate-spin" />{title}</div>
}

export function Empty({ children = 'No records found.' }: { children?: ReactNode }) {
  return <div className="empty"><Inbox size={24} aria-hidden /> <span>{children}</span></div>
}

export function PageTitle({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <div className="page-title"><div><h1>{title}</h1>{description && <p>{description}</p>}</div><div className="actions">{children}</div></div>
}

export function Tabs({ value, onChange, tabs }: { value: string; onChange: (value: string) => void; tabs: { id: string; label: string }[] }) {
  return <nav className="tabs" aria-label="Views">{tabs.map(tab => <button type="button" aria-current={tab.id === value ? 'page' : undefined} key={tab.id} onClick={() => onChange(tab.id)}>{tab.label}</button>)}</nav>
}

export function Badge({ value, tone }: { value: unknown; tone?: 'green' | 'orange' | 'red' | 'gray' }) {
  const text = String(value ?? '—')
  const color = tone ?? (['active', 'completed', 'paid'].includes(text) ? 'green' : ['draft', 'held', 'partially_returned'].includes(text) ? 'orange' : 'gray')
  return <span className={`badge badge-${color}`}>{label(text)}</span>
}

function valueText(value: unknown): ReactNode {
  if (value == null || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (Array.isArray(value)) return value.join(', ') || '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

export type Column<T> = { key: string; label?: string; render?: (row: T) => ReactNode; align?: 'right' }
export function Table<T extends Row>({ rows, columns, onRow, selected, empty }: { rows?: T[]; columns: Column<T>[]; onRow?: (row: T) => void; selected?: string; empty?: string }) {
  if (!rows?.length) return <Empty>{empty ?? 'No records found.'}</Empty>
  return <div className="table-wrap" tabIndex={0} aria-label="Scrollable table"><table><thead><tr>{columns.map(column => <th className={column.align === 'right' ? 'text-right' : ''} key={column.key}>{column.label ?? label(column.key)}</th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={String(row.id ?? row.item_id ?? row.batch_id ?? index) + ':' + index} data-selected={row.id === selected ? true : undefined}
      onClick={onRow ? () => onRow(row) : undefined} onKeyDown={onRow ? event => {
        if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); onRow(row) }
      } : undefined} tabIndex={onRow ? 0 : undefined} className={onRow ? 'click-row' : ''}>
      {columns.map(column => <td className={column.align === 'right' ? 'text-right' : ''} key={column.key}>{column.render ? column.render(row) : valueText(row[column.key])}</td>)}
    </tr>)}</tbody>
  </table></div>
}

export function moneyColumn(key: string, title?: string): Column<Row> {
  return { key, label: title, align: 'right', render: row => money(row[key]) }
}

export function dateColumn(key: string, title?: string): Column<Row> {
  return { key, label: title, render: row => localDate(row[key]) }
}

export function Pagination({ page, offset, onChange }: { page?: Pick<Page<Row>, 'total' | 'limit' | 'items'>; offset: number; onChange: (offset: number) => void }) {
  if (!page || (page.total <= page.limit && !offset)) return null
  return <div className="pagination"><span>{page.items.length ? offset + 1 : 0}–{offset + page.items.length} of {page.total}</span><Button aria-label="Previous page" disabled={!offset} onClick={() => onChange(Math.max(0, offset - page.limit))}><ChevronLeft size={16} /></Button><Button aria-label="Next page" disabled={offset + page.limit >= page.total} onClick={() => onChange(offset + page.limit)}><ChevronRight size={16} /></Button></div>
}

export function Modal({ title, onClose, drawer = false, children, className = '' }: { title: string; onClose: () => void; drawer?: boolean; children: ReactNode; className?: string }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    element?.querySelector<HTMLElement>('[data-autofocus]')?.focus()
    return () => element?.close()
  }, [])
  return createPortal(<dialog ref={dialog} className={`modal ${drawer ? 'drawer' : ''} ${className}`} aria-label={title}
    onSubmit={event => event.stopPropagation()}
    onCancel={event => { event.preventDefault(); onClose() }} onClick={event => { if (event.target === event.currentTarget) onClose() }}>
    <section className="modal-surface">
      <div className="modal-heading"><h2>{title}</h2><Button variant="quiet" aria-label="Close dialog" onClick={onClose}><X size={20} /></Button></div>
      <div className="modal-body">{children}</div>
    </section>
  </dialog>, document.body)
}

export type Definition = {
  id: string; field_key: string; field_label: string; field_type: 'text' | 'number' | 'boolean' | 'date' | 'select' | 'multi_select'
  options: string[]; default_value: Value; is_required: boolean; is_searchable: boolean; show_in_list: boolean; display_order: number; is_active: boolean
}
export function useDefinitions(entity: Entity, includeInactive = false) {
  const profile = useApi<Profile>('/auth/me')
  const disabled = profile.data?.feature_flags.custom_fields_enabled === false
  const query = useApi<Definition[]>(disabled ? null : pathWith('/custom-fields', {
    entity_type: entity, include_inactive: includeInactive || undefined,
  }))
  return disabled ? { ...query, data: [] as Definition[], error: null, isPending: false, isSuccess: true } : query
}

export function dynamicColumns(entityDefs?: Definition[]): Column<Row>[] {
  return (entityDefs ?? []).filter(def => def.show_in_list && def.is_active).map(def => ({
    key: `cf_${def.field_key}`, label: def.field_label, render: row => valueText((row.custom_fields as Custom | undefined)?.[def.field_key]),
  }))
}

export function DynamicFieldsForm({ entityType, value, onChange }: { entityType: Entity; value: Custom; onChange: (value: Custom) => void }) {
  const fields = useDefinitions(entityType)
  if (fields.isPending) return <Loading label="Loading custom fields…" />
  if (fields.error) return <ErrorLine error={fields.error} />
  if (!fields.data?.length) return null
  return <fieldset className="form-grid custom-fields"><legend>Custom fields</legend>{fields.data.map(field => {
    const current = field.field_key in value ? value[field.field_key] : field.default_value
    const update = (next: Value) => onChange({ ...value, [field.field_key]: next })
    return <Field key={field.id} label={field.field_label} required={field.is_required}>
      {field.field_type === 'boolean' ? <select className="input" required={field.is_required} value={current == null ? '' : String(current)} onChange={event => update(event.target.value === '' ? null : event.target.value === 'true')}>
        <option value="">Select</option><option value="true">Yes</option><option value="false">No</option>
      </select> : field.field_type === 'select' || field.field_type === 'multi_select' ? <select className="input" multiple={field.field_type === 'multi_select'} required={field.is_required}
        value={field.field_type === 'multi_select' ? (Array.isArray(current) ? current : []) : typeof current === 'string' ? current : ''}
        onChange={event => update(field.field_type === 'multi_select' ? Array.from(event.target.selectedOptions, option => option.value) : event.target.value || null)}>
        {field.field_type === 'select' && <option value="">Select</option>}{field.options.map(option => <option key={option}>{option}</option>)}
      </select> : <Input type={field.field_type} step={field.field_type === 'number' ? 'any' : undefined} required={field.is_required}
        value={typeof current === 'number' || typeof current === 'string' ? current : ''}
        onChange={event => update(event.target.value === '' ? null : field.field_type === 'number' ? Number(event.target.value) : event.target.value)} />}
    </Field>
  })}</fieldset>
}

export function Notice({ children }: { children: ReactNode }) {
  return <div className="notice"><CircleHelp size={18} />{children}</div>
}

export const asRow = (value: unknown): Row => value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {}
export const asRows = (value: unknown): Row[] => Array.isArray(value) ? value as Row[] : []
export const asText = (value: unknown) => String(value ?? '')
export const asCustom = (value: unknown) => asRow(value) as Custom
