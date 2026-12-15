import { useState } from 'react'
import { Plus } from 'lucide-react'
import { label, localDate, pathWith, useApi, useWrite, type Branch, type Entity, type Profile, type RecordRow, type Role, type Row, type Value } from './api'
import { asText, Badge, Button, dateColumn, ErrorLine, Field, Input, Loading, Modal, PageTitle, Pagination, Table, useDefinitions, type Definition } from './ui'
import { PharmacyForm } from './setting-forms'
import { CreditSettings } from './customer-accounts'

const sections = [{ id: 'profile', label: 'Pharmacy profile' }, { id: 'branches', label: 'Branches' }, { id: 'users', label: 'Users & roles' }, { id: 'fields', label: 'Custom fields' }, { id: 'taxes', label: 'Taxes & billing' }, { id: 'credit', label: 'Credit & alerts' }, { id: 'printers', label: 'Devices & printers' }, { id: 'audit', label: 'Audit logs' }] as const
const allRoles: Role[] = ['owner_admin', 'pharmacist', 'purchase_manager', 'cashier', 'accountant']
const entities: Entity[] = ['item', 'batch', 'customer', 'family_member', 'supplier', 'doctor', 'sale', 'purchase']

export function Settings({ profile }: { profile: Profile }) {
  const [selected, setSection] = useState<typeof sections[number]['id']>('profile')
  const customFields = profile.feature_flags.custom_fields_enabled
  const section = selected === 'fields' && !customFields ? 'profile' : selected
  return <div className="stack"><PageTitle title="Settings" description="Manage your pharmacy, staff and preferences." />
    <div className="settings-layout"><nav className="panel settings-nav" aria-label="Settings sections">{sections.filter(row => customFields || row.id !== 'fields').map(row =>
      <button key={row.id} onClick={() => setSection(row.id)} aria-current={row.id === section ? 'page' : undefined}>{row.label}</button>)}</nav>
      <section className="panel stack">{section === 'credit' ? <CreditSettings profile={profile} /> : section === 'branches' ? <Branches /> : section === 'users' ? <Users profile={profile} /> : section === 'fields' ? <FieldBuilder /> : section === 'audit' ? <Audit /> : <PharmacyForm key={section} profile={profile} mode={section} />}</section>
    </div>
  </div>
}

function Branches() {
  const query = useApi<Branch[]>('/branches')
  const [edit, setEdit] = useState<Row | null>()
  return <><div className="section-heading"><h2 className="grow">Branches</h2><Button variant="primary" onClick={() => setEdit(null)}><Plus size={16} /> Add branch</Button></div>
    <ErrorLine error={query.error} />{query.isPending ? <Loading /> : <Table rows={query.data} onRow={setEdit} columns={[
      { key: 'name' }, { key: 'code' }, { key: 'phone' }, { key: 'is_active', label: 'Status', render: row => <Badge value={row.is_active ? 'Active' : 'Inactive'} tone={row.is_active ? 'green' : 'gray'} /> },
    ]} />}
    {edit !== undefined && <BranchEditor row={edit} onClose={() => setEdit(undefined)} />}</>
}

function BranchEditor({ row, onClose }: { row: Row | null; onClose: () => void }) {
  const [branch, setBranch] = useState({ name: asText(row?.name), code: asText(row?.code), phone: asText(row?.phone), address: asText(row?.address), is_active: row?.is_active !== false })
  const write = useWrite()
  return <Modal drawer title={row ? 'Edit branch' : 'New branch'} onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    write.mutate({ path: row ? `/branches/${row.id}` : '/branches', method: row ? 'PATCH' : 'POST', body: { ...branch, code: branch.code || null, phone: branch.phone || null, address: branch.address || null } }, { onSuccess: onClose })
  }}><div className="form-grid">{(['name', 'code', 'phone', 'address'] as const).map(key => <Field key={key} label={label(key)} required={key === 'name'}><Input required={key === 'name'} value={branch[key]} onChange={event => setBranch({ ...branch, [key]: event.target.value })} /></Field>)}</div>
    <label className="check"><input type="checkbox" checked={branch.is_active} onChange={event => setBranch({ ...branch, is_active: event.target.checked })} /> Active branch</label>
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={write.isPending}>Save branch</Button></div>
  </form></Modal>
}

function Users({ profile }: { profile: Profile }) {
  const users = useApi<RecordRow[]>('/users')
  const branches = useApi<Branch[]>('/branches')
  const [edit, setEdit] = useState<Row | null>()
  return <><div className="section-heading"><h2 className="grow">Users & roles</h2><Button variant="primary" onClick={() => setEdit(null)}><Plus size={16} /> Add staff</Button></div>
    <ErrorLine error={users.error ?? branches.error} />{users.isPending ? <Loading /> : <Table rows={users.data} onRow={setEdit} columns={[
      { key: 'full_name', label: 'Name' }, { key: 'email' }, { key: 'role', render: row => <Badge value={row.role} /> },
      { key: 'branch_id', label: 'Branch', render: row => branches.data?.find(branch => branch.id === row.branch_id)?.name ?? 'All branches' },
      { key: 'is_active', label: 'Status', render: row => row.is_active ? 'Active' : 'Inactive' },
    ]} />}
    {edit !== undefined && <UserEditor row={edit} profile={profile} branches={branches.data ?? []} onClose={() => setEdit(undefined)} />}</>
}

function UserEditor({ row, branches, profile, onClose }: { row: Row | null; branches: Branch[]; profile: Profile; onClose: () => void }) {
  const [user, setUser] = useState({ full_name: asText(row?.full_name), email: asText(row?.email), phone: asText(row?.phone), password: '',
    role: (row?.role ?? 'cashier') as Role, branch_id: asText(row?.branch_id), is_active: row?.is_active !== false })
  const write = useWrite()
  const self = row?.id === profile.user.id
  return <Modal drawer title={row ? 'Edit staff member' : 'New staff member'} onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    const { password, ...values } = user
    write.mutate({ path: row ? `/users/${row.id}` : '/users', method: row ? 'PATCH' : 'POST', body: { ...values, phone: user.phone || null, branch_id: user.branch_id || null, ...(password ? { password } : {}) } }, { onSuccess: onClose })
  }}><div className="form-grid">
    <Field label="Full name" required><Input required value={user.full_name} onChange={event => setUser({ ...user, full_name: event.target.value })} /></Field>
    <Field label="Email" required><Input required type="email" value={user.email} onChange={event => setUser({ ...user, email: event.target.value })} /></Field>
    <Field label="Phone"><Input type="tel" value={user.phone} onChange={event => setUser({ ...user, phone: event.target.value })} /></Field>
    <Field label={row ? 'New password (optional)' : 'Password'} required={!row}><Input type="password" autoComplete="new-password" minLength={8} required={!row} value={user.password} onChange={event => setUser({ ...user, password: event.target.value })} /></Field>
    <Field label="Role"><select className="input" disabled={self} value={user.role} onChange={event => setUser({ ...user, role: event.target.value as Role })}>{allRoles.map(role => <option key={role} value={role}>{label(role)}</option>)}</select></Field>
    <Field label="Branch" required={user.role !== 'owner_admin'}><select className="input" disabled={self} required={user.role !== 'owner_admin'} value={user.branch_id} onChange={event => setUser({ ...user, branch_id: event.target.value })}><option value="">{user.role === 'owner_admin' ? 'All branches' : 'Select branch'}</option>{branches.map(branch => <option key={branch.id} value={branch.id} disabled={!branch.is_active && branch.id !== user.branch_id}>{branch.name}</option>)}</select></Field>
    </div><label className="check"><input type="checkbox" disabled={self} checked={user.is_active} onChange={event => setUser({ ...user, is_active: event.target.checked })} /> Active staff member</label>
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={write.isPending}>Save staff member</Button></div>
  </form></Modal>
}

function FieldBuilder() {
  const [entity, setEntity] = useState<Entity>('item')
  const [edit, setEdit] = useState<Definition | null>()
  const fields = useDefinitions(entity, true)
  const toggle = useWrite()
  return <><div className="section-heading"><h2 className="grow">Custom fields</h2><Button variant="primary" onClick={() => setEdit(null)}><Plus size={16} /> New field</Button></div>
    <Field label="Entity"><select className="input toolbar-input" value={entity} onChange={event => setEntity(event.target.value as Entity)}>{entities.map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>
    <ErrorLine error={fields.error ?? toggle.error} />{fields.isPending ? <Loading /> : <Table rows={fields.data as Array<Definition & Row> | undefined} onRow={setEdit} columns={[
      { key: 'field_label', label: 'Label' }, { key: 'field_type', label: 'Type', render: row => label(row.field_type) }, { key: 'is_required', label: 'Required' },
      { key: 'display_order', label: 'Order' }, { key: 'toggle', label: 'Status', render: row => <Button variant="quiet" aria-pressed={row.is_active} onClick={event => {
        event.stopPropagation(); toggle.mutate({ path: `/custom-fields/${row.id}`, method: row.is_active ? 'DELETE' : 'PATCH', body: row.is_active ? undefined : { is_active: true } })
      }}>{row.is_active ? 'Active' : 'Inactive'}</Button> },
    ]} />}
    {edit !== undefined && <FieldEditor entity={entity} field={edit} onClose={() => setEdit(undefined)} />}</>
}

function FieldEditor({ entity, field, onClose }: { entity: Entity; field: Definition | null; onClose: () => void }) {
  const [kind, setKind] = useState<Definition['field_type']>(field?.field_type ?? 'text')
  const [name, setName] = useState(field?.field_label ?? '')
  const [key, setKey] = useState(field?.field_key ?? '')
  const [options, setOptions] = useState(field?.options.join('\n') ?? '')
  const [defaultValue, setDefault] = useState(field?.default_value == null ? '' : Array.isArray(field.default_value) ? field.default_value.join('\n') : String(field.default_value))
  const [order, setOrder] = useState(String(field?.display_order ?? 0))
  const [flags, setFlags] = useState({ is_required: !!field?.is_required, is_searchable: !!field?.is_searchable, show_in_list: !!field?.show_in_list })
  const write = useWrite()
  const choices = kind === 'select' || kind === 'multi_select'
  return <Modal drawer title={field ? 'Edit custom field' : 'New custom field'} onClose={onClose}><form className="stack" onSubmit={event => {
    event.preventDefault()
    const value: Value = defaultValue === '' ? null : kind === 'number' ? Number(defaultValue) : kind === 'boolean' ? defaultValue === 'true' : kind === 'multi_select' ? defaultValue.split('\n').map(entry => entry.trim()).filter(Boolean) : defaultValue
    write.mutate({ path: field ? `/custom-fields/${field.id}` : '/custom-fields', method: field ? 'PATCH' : 'POST', body: {
      ...(!field && { entity_type: entity, field_key: key }), field_label: name, field_type: kind, options: choices ? options.split('\n').map(entry => entry.trim()).filter(Boolean) : [],
      display_order: Number(order), default_value: value, ...flags,
    } }, { onSuccess: onClose })
  }}>
    <div className="form-grid"><Field label="Label" required><Input required value={name} onChange={event => { setName(event.target.value); if (!field) setKey(event.target.value.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/_+$/, '')) }} /></Field>
      <Field label="Field key" required><Input required disabled={!!field} pattern="[a-z][a-z0-9_]*" value={key} onChange={event => setKey(event.target.value)} /></Field>
      <Field label="Type"><select className="input" value={kind} onChange={event => { setKind(event.target.value as Definition['field_type']); setDefault('') }}>{['text', 'number', 'boolean', 'date', 'select', 'multi_select'].map(value => <option key={value} value={value}>{label(value)}</option>)}</select></Field>
      <Field label="Display order"><Input type="number" min={0} step={1} required value={order} onChange={event => setOrder(event.target.value)} /></Field></div>
    {choices && <Field label="Options (one per line)" required><textarea className="input" rows={4} required value={options} onChange={event => setOptions(event.target.value)} /></Field>}
    <Field label={kind === 'multi_select' ? 'Default choices (one per line)' : 'Default value'}>{kind === 'boolean' || kind === 'select'
      ? <select className="input" value={defaultValue} onChange={event => setDefault(event.target.value)}><option value="">None</option>{(kind === 'boolean' ? ['true', 'false'] : [...new Set(options.split('\n').map(value => value.trim()).filter(Boolean))]).map(value => <option key={value} value={value}>{kind === 'boolean' ? value === 'true' ? 'Yes' : 'No' : value}</option>)}</select>
      : kind === 'multi_select' ? <textarea className="input" rows={3} value={defaultValue} onChange={event => setDefault(event.target.value)} /> : <Input type={kind} step={kind === 'number' ? 'any' : undefined} value={defaultValue} onChange={event => setDefault(event.target.value)} />}</Field>
    <div className="check-group">{(Object.keys(flags) as (keyof typeof flags)[]).map(value => <label key={value} className="check"><input type="checkbox" checked={flags[value]} onChange={event => setFlags({ ...flags, [value]: event.target.checked })} />{({ is_required: 'Required', is_searchable: 'Searchable', show_in_list: 'Show in lists' })[value]}</label>)}</div>
    <ErrorLine error={write.error} /><div className="form-actions"><Button onClick={onClose}>Cancel</Button><Button type="submit" variant="primary" disabled={write.isPending}>Save field</Button></div>
  </form></Modal>
}

function Audit() {
  const [action, setAction] = useState('')
  const [entity, setEntity] = useState('')
  const [date, setDate] = useState('')
  const [offset, setOffset] = useState(0)
  const [selected, setSelected] = useState<Row>()
  const logs = useApi<{ items: Row[]; total: number; limit: number }>(pathWith('/audit-logs', { action, entity_type: entity, date_from: date, offset, limit: 20 }))
  return <><h2>Audit logs</h2><div className="form-grid">
    <Field label="Action"><Input value={action} placeholder="sale.completed" onChange={event => { setAction(event.target.value); setOffset(0) }} /></Field>
    <Field label="Entity type"><Input value={entity} placeholder="sale" onChange={event => { setEntity(event.target.value); setOffset(0) }} /></Field>
    <Field label="From date"><Input type="date" value={date} onChange={event => { setDate(event.target.value); setOffset(0) }} /></Field>
  </div><ErrorLine error={logs.error} />{logs.isPending ? <Loading /> : <Table rows={logs.data?.items} onRow={setSelected} columns={[dateColumn('created_at', 'Time'), { key: 'action' }, { key: 'entity_type' }, { key: 'actor_type' }]} />}
    <Pagination page={logs.data} offset={offset} onChange={setOffset} />
    {selected && <Modal title={asText(selected.action)} onClose={() => setSelected(undefined)}><div className="stack">
      <p>{asText(selected.entity_type)} · {asText(selected.entity_id)}</p>
      <p className="text-muted break-words">{localDate(selected.created_at)} · {label(asText(selected.actor_type))} {asText(selected.platform_admin_id ?? selected.user_id)}</p>
      <h3>Before</h3><pre>{JSON.stringify(selected.old_values, null, 2)}</pre>
      <h3>After</h3><pre>{JSON.stringify(selected.new_values, null, 2)}</pre>
    </div></Modal>}
  </>
}
