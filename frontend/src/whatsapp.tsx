import { useState } from 'react'
import { CheckCheck, MessageCircle, Send, ShieldCheck } from 'lucide-react'
import { Link } from 'react-router-dom'
import { isReadOnly, label, localDate, pathWith, useApi, useWrite, type Page, type Profile, type Row } from './api'
import { Badge, Button, Empty, ErrorLine, Field, Input, Loading, Modal, PageTitle, Pagination, SearchBox } from './ui'

type Thread = Row & { preview: string; id: string; name: string; phone: string; status: string; assigned_to: string | null; last_in: string; person_id: string; customer_id: string; pharmacy: string }
type Entry = Row & { id: string; at: string; body: string; direction: string; category: string; status: string; decision: string; estimate: number | null; actual: number | null; due_at: string }
type Agent = { id: string; name: string }
type Detail = Page<Entry> & { redirect: string | null; window_open: boolean; templates: { name: string; purpose: string; body: string; id: string }[]; activity: { action: string; actor: string; at: string }[] }
const root = '/whatsapp/inbox'
const quick = ['Hello, how can I help?', 'Thank you for contacting us.', 'Our team will get back to you shortly.']

export function Inbox({ profile }: { profile: Profile }) {
  const [q, search] = useState('')
  const [filter, setFilter] = useState('open')
  const [offset, setOffset] = useState(0)
  const [id, select] = useState('')
  const list = useApi<Page<Thread> & { staff: Agent[] }>(pathWith(root, { q, status: filter, offset }), 0, 4000)
  const active = list.data?.items.find(row => row.id === id)
  return <div className="stack"><PageTitle title="WhatsApp inbox" description={profile.tenant.name + ' · Shared customer service'} />
    {!profile.whatsapp_enabled && <p className="notice">The platform sender is offline. Contact the Super Admin.</p>}
    <ErrorLine error={list.error} />
    <div className="wa-inbox">
      <section className="panel stack"><SearchBox value={q} onChange={v => { search(v); setOffset(0) }} placeholder="Search name or phone" />
        <div className="flex flex-wrap gap-1">{['open', 'mine', 'closed', 'all'].map(v => <Button key={v} variant={filter === v ? 'primary' : 'quiet'} onClick={() => { setFilter(v); setOffset(0) }}>{label(v)}</Button>)}</div>
        {list.isPending && <Loading />}
        {list.data?.items.length === 0 && <Empty>No matching conversations.</Empty>}
        <div className="wa-list">{list.data?.items.map(row => <button key={row.id} onClick={() => select(row.id)} aria-pressed={row.id === id}>
          <div className="flex items-center justify-between"><strong>{row.name}</strong><small>{row.status}</small></div>
          <span>{row.phone}</span><span className="block truncate text-sm text-muted">{row.preview}</span><small>{localDate(row.last_in)} · {list.data.staff.find(s => s.id === row.assigned_to)?.name ?? 'Unassigned'}</small>
        </button>)}</div><Pagination page={list.data} offset={offset} onChange={setOffset} />
      </section>
      {active ? <Conversation key={active.id} row={active} profile={profile} staff={list.data!.staff} /> :
        <section className="panel grid place-items-center"><div className="stack items-center text-center p-8"><MessageCircle size={36} className="text-brand-hover" /><h2>Select a conversation</h2><p className="text-muted">Only customers linked to this pharmacy appear here.</p></div></section>}
    </div>
  </div>
}

function Conversation({ row, profile, staff }: { row: Thread; profile: Profile; staff: Agent[] }) {
  const [offset, setOffset] = useState(0)
  const [body, write] = useState('')
  const [template, choose] = useState('')
  const [scheduled, schedule] = useState('')
  const [key, setKey] = useState(() => crypto.randomUUID())
  const path = root + '/' + row.id
  const info = useApi<Detail>(pathWith(path, { offset }), 0, 3000)
  const action = useWrite()
  const data = info.data
  const mine = row.assigned_to === profile.user.id
  const manage = !row.assigned_to || mine || profile.user.role === 'owner_admin'
  const patch = (actionName: string, staff_id?: string) => action.mutate({ path, method: 'PATCH', body: { action: actionName, staff_id } })
  return <section className="panel stack">
    <div className="flex flex-wrap gap-3 items-center"><div className="grow">
      <Link className="text-link font-semibold" to={'/' + profile.tenant.pharmcode + '/customers?id=' + row.customer_id}>{row.name}</Link>
      <p>{row.phone} · {row.pharmacy}</p><small className="text-muted break-all">ID {row.person_id}</small>
    </div>
      <Badge tone={data?.window_open ? 'green' : 'gray'} value={data?.window_open ? '24-hour window open' : 'Template required'} />
    </div>
    <div className="flex gap-2 flex-wrap items-center">
      <select aria-label="Assign conversation" className="input max-w-56" value={row.assigned_to ?? ''} disabled={!manage || action.isPending} onChange={e => patch('assign', e.target.value)}>
        <option value="" disabled>Assign staff</option>{staff.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
      {!row.assigned_to && <Button onClick={() => patch('assign')}>Assign to me</Button>}
      {manage && <Button onClick={() => patch(row.status === 'open' ? 'close' : 'reopen')}>{row.status === 'open' ? 'Close' : 'Reopen'}</Button>}
    </div>
    <ErrorLine error={info.error ?? action.error} />
    <div className="wa-stream" aria-label="Conversation history">{data?.items.map(m => <div key={m.id} className={'wa-bubble wa-' + m.direction}>
      <p>{m.body}</p><small>{localDate(m.at)} · {m.category} · {m.status} {m.status === 'read' && <CheckCheck size={14} className="inline" />}
        {m.direction === 'out' && (m.actual != null ? ' · ₹' + m.actual + ' reconciled' : m.estimate != null ? ' · ₹' + m.estimate + ' estimated' : ' · Cost pending')}
        {m.status === 'queued' && ' · ' + localDate(m.due_at)}
        {m.decision && m.decision !== 'allow' && ' · ' + label(m.decision)}</small>
    </div>)}</div>
    <Pagination page={data} offset={offset} onChange={setOffset} />
    {mine && row.status === 'open' && data && <form className="stack" onSubmit={e => {
      e.preventDefault()
      action.mutate({ path, body: { request_id: key, text: data.redirect || (template ? '' : body), template_id: data.redirect ? null : template || null,
        scheduled: !data.redirect && template && scheduled ? new Date(scheduled).toISOString() : null } }, { onSuccess: () => {
        write(''); choose(''); schedule(''); setKey(crypto.randomUUID()); setOffset(0)
      } })
    }}>
      <p className="text-muted text-sm">Administrative support only. Keep medicine, order, payment details and health information in the secure app.</p>
      {data.redirect ? <div className="notice stack">
        <p>This question needs a private review. Continue at the pharmacy counter.</p>
        {data.window_open && <Button type="submit" disabled={action.isPending || !profile.whatsapp_enabled}>{data.redirect}</Button>}
      </div> : <>
      {data.window_open && <div className="flex flex-wrap gap-1">{quick.map(text => <Button key={text} onClick={() => { choose(''); write(text) }}>{text}</Button>)}</div>}
      <select className="input" aria-label="Approved template" value={template} onChange={e => choose(e.target.value)}>
        <option value="">{data.window_open ? 'Type a service reply' : 'Choose an approved template'}</option>
        {data.templates.filter(t => t.purpose === 'service').map(t => <option key={t.id} value={t.id}>{t.name} · {t.body}</option>)}
      </select>
      {template && <Field label="Schedule locally or leave blank to send now"><Input type="datetime-local" value={scheduled} onChange={e => schedule(e.target.value)} /></Field>}
      <div className="flex gap-2">{!template && <Input aria-label="Reply" maxLength={500} placeholder="Type a service reply" disabled={!data.window_open} value={body} onChange={e => write(e.target.value)} />}
        <Button type="submit" variant="primary" disabled={action.isPending || !profile.whatsapp_enabled || !template && (!body.trim() || !data.window_open)}><Send size={16} />{scheduled && template ? 'Schedule' : 'Send'}</Button></div>
      </>}
    </form>}
    <details><summary className="cursor-pointer font-medium">Staff activity</summary>{data?.activity.map((a, i) => <p className="text-sm mt-2" key={i}>{localDate(a.at)} · {staff.find(s => s.id === a.actor)?.name ?? 'Staff'} · {label(a.action.slice(3))}</p>)}</details>
  </section>
}

type Options = { receipt: boolean; payment: boolean; payment_due: boolean; service: boolean; daily_limit: number; delay_minutes: number }
type Contact = { requested: boolean; verified: boolean; consent: boolean; paused: boolean; person_id: string; preferences: Partial<Options> }
export function ContactSettings({ id }: { id: string }) {
  const [open, toggle] = useState(false)
  const path = '/whatsapp/customers/' + id
  const contact = useApi<Contact>(open ? path : null, 0, 4000)
  return <><Button onClick={() => toggle(true)}><MessageCircle size={16} /> WhatsApp preferences</Button>
    {open && <Modal drawer title="Customer communication" onClose={() => toggle(false)}>
      {contact.data ? <Permissions data={contact.data} path={path} /> : contact.error ? <ErrorLine error={contact.error} /> : <Loading />}
    </Modal>}</>
}

function Permissions({ data, path }: { data: Contact; path: string }) {
  const [form, update] = useState({ consent: data.requested, paused: data.paused, receipt: false, payment: false, payment_due: false, service: false, daily_limit: 2, delay_minutes: 0, ...data.preferences })
  const [when, setWhen] = useState('')
  const [purpose, setPurpose] = useState('refill_review')
  const [kind, setKind] = useState('correction')
  const save = useWrite()
  const code = useWrite<{ to: string; command: string; personal_key: string }>()
  return <div className="stack">
    <div><Badge value={data.verified ? 'Phone verified' : 'Verification pending'} tone={data.verified ? 'green' : 'gray'} /><p className="text-xs mt-2 break-all">{data.person_id}</p></div>
    <p className="text-sm text-muted">Record the customer's choices for this pharmacy. Only reviewed administrative notifications may be sent from the platform number.</p>
    {(['consent', 'paused', 'service', 'receipt', 'payment', 'payment_due'] as const).map(key => <label className="check" key={key}>
      <input type="checkbox" checked={form[key]} onChange={e => update({ ...form, [key]: e.target.checked })} />
      {({ consent: 'Customer agrees to WhatsApp support', paused: 'Pause messaging', service: 'Service follow-ups', receipt: 'Receipt notices', payment: 'Payment acknowledgements', payment_due: 'Payment reminders' })[key]}
    </label>)}
    <Field label="Daily template limit"><Input type="number" min={1} max={10} value={form.daily_limit} onChange={e => update({ ...form, daily_limit: Number(e.target.value) })} /></Field>
    <Field label="Event delay in minutes"><Input type="number" min={0} max={1440} value={form.delay_minutes} onChange={e => update({ ...form, delay_minutes: Number(e.target.value) })} /></Field>
    <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate({ path, method: 'PUT', body: form })}>Save permissions</Button>
    <ErrorLine error={save.error ?? code.error} />{save.isSuccess && <p className="notice">Saved</p>}
    <Button disabled={code.isPending || !form.consent} onClick={() => code.mutate({ path: path + '/verify' })}><ShieldCheck size={16} /> Generate private verification code</Button>
    {code.data && <div className="rounded-lg bg-brand-soft p-3 break-words">
      <p>Ask the customer to send this command to {code.data.to} within 10 minutes.</p><strong>{code.data.command}</strong>
      <p>Returning customers append their existing personal key. A different person sharing the phone appends NEW.</p>
      {code.data.personal_key && <p>First or separate identity only · Give the customer this private key in person and ask them to keep it safe. <strong>{code.data.personal_key}</strong></p>}
    </div>}
    <h3>Verified schedule</h3>
    <select className="input" value={purpose} onChange={e => setPurpose(e.target.value)}><option value="refill_review">Pharmacist review · in-app only</option><option value="payment_due">Payment reminder</option></select>
    <Input aria-label="Schedule date" type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} />
    <Button disabled={!when || save.isPending} onClick={() => save.mutate({ path: path + '/reminders', body: { purpose, when: new Date(when).toISOString(), verified_schedule: true } })}>Confirm verified schedule</Button>
    <h3>Privacy review</h3>
    <select className="input" value={kind} onChange={e => setKind(e.target.value)}>{['correction', 'duplicate', 'deletion'].map(k => <option key={k} value={k}>{label(k)}</option>)}</select>
    <Button disabled={save.isPending} onClick={() => save.mutate({ path: path + '/privacy', body: { kind } })}>Request communication record review</Button>
  </div>
}

export function ShareOnWhatsApp({ saleId }: { saleId: string }) {
  const share = useWrite()
  return <div className="grid gap-1"><Button disabled={share.isPending} onClick={e => { e.stopPropagation(); share.mutate({ path: '/sales/' + saleId + '/share-whatsapp' }) }}>
    <MessageCircle size={17} /> Queue receipt notice</Button><ErrorLine error={share.error} />
    {share.isSuccess && <small role="status">Notice queued · no invoice details shared</small>}</div>
}
