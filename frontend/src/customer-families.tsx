import { useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle, ArrowRightLeft, Unlink, UsersRound } from 'lucide-react'
import { isReadOnly, money, pathWith, useApi, useWrite, type Page, type Profile } from './api'
import { Badge, Button, ErrorLine, Loading, Modal, Pagination, SearchBox } from './ui'

type Person = { id: string; name: string; phone: string | null }
type Totals = { invoices: number; purchases: number; paid: number; outstanding: number }
type Dependent = Person & { relation: string | null }
type Primary = Person & { family_name: string }
type Family = Primary & { members: (Person & { dependents: Dependent[] })[] }
type Account = Person & {
  totals: Totals; personal: Totals; dependents: (Dependent & { totals: Totals })[]
}
export type Summary = Primary & { members: Account[]; totals: Totals }
type Review = {
  customer: Account & Primary; previous: Primary | null; destination: Summary | null
  warnings: string[]; review_token: string
}

function Figures({ totals }: { totals: Totals }) {
  return <dl className="grid grid-cols-[repeat(auto-fit,minmax(96px,1fr))] gap-2 rounded-lg bg-brand-soft p-3 text-sm">
    <div><dt className="text-muted">Purchases</dt><dd className="font-semibold break-words">{money(totals.purchases)}</dd></div>
    <div><dt className="text-muted">Paid</dt><dd className="font-semibold break-words">{money(totals.paid)}</dd></div>
    <div><dt className="text-muted">Outstanding</dt><dd className={Number(totals.outstanding) ? 'font-semibold text-danger break-words' : 'font-semibold'}>{money(totals.outstanding)}</dd></div>
  </dl>
}

function Roster({ group }: { group: Family }) {
  return <div className="space-y-1 text-sm break-words">
    <strong className="text-brand-deep">{group.family_name}</strong>
    {group.members.map(member => <div key={member.id}>
      <span>{member.name} · {member.phone}</span> {group.id === member.id && <Badge value="Primary" tone="green" />}
      {member.dependents.map(person => <p key={person.id} className="pl-3 text-muted">
        {person.name} · {person.relation || 'Dependent'}{person.phone && ' · ' + person.phone}
      </p>)}
    </div>)}
    <p className="text-xs text-muted break-all">Primary ID {group.id}</p>
  </div>
}

function FamilyDialog({ id, unlink, close, saved }: {
  id: string; unlink: boolean; close: () => void; saved: (message: string) => void
}) {
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const [target, setTarget] = useState('')
  const [accepted, setAccepted] = useState('')
  const write = useWrite()
  const reviewing = unlink || !!target
  const matches = useApi<Page<Family>>(reviewing ? null : pathWith('/customer-families', {
    q: search, exclude: id, offset, limit: 5,
  }), 0)
  const path = `/customers/${id}/family`
  const preview = useApi<Review>(reviewing ? pathWith(path + '/review', { destination_id: target }) : null, 0)
  const data = preview.data
  const title = unlink ? 'Unlink from family' : reviewing ? 'Review family move' : 'Move to Existing Family'
  const acknowledged = !!data && accepted === data.review_token
  function confirm(review: Review) {
    write.mutate({ path, method: 'PUT', body: {
      destination_id: target || null, review_token: review.review_token, acknowledge_warnings: acknowledged,
    } }, { onSuccess: () => saved(review.destination
      ? `${review.customer.name} joined ${review.destination.family_name}.`
      : `${review.customer.name} is now on a separate account.`) })
  }
  return <Modal title={title} drawer onClose={() => { if (!write.isPending) close() }}>
    {!reviewing ? <div className="stack">
      <SearchBox value={search} autoFocus placeholder="Family, customer, mobile or customer ID"
        onChange={value => { setSearch(value); setOffset(0) }} />
      <p className="text-sm text-muted">Choose a primary customer. A standalone customer can also start a family.</p>
      <ErrorLine error={matches.error} />
      {matches.isPending && <Loading />}
      {matches.data?.total === 0 && <p className="notice">No other families found. Try a different name, mobile or ID.</p>}
      {matches.data?.items.map(group => <button type="button" key={group.id}
        className="rounded-xl border border-line p-4 text-left hover:border-brand-hover hover:bg-brand-soft focus-visible:outline-brand-deep"
        onClick={() => setTarget(group.id)}>
        <Roster group={group} />
        <span className="mt-2 block text-sm font-semibold text-brand-hover">Review move →</span>
      </button>)}
      <Pagination page={matches.data} offset={offset} onChange={setOffset} />
      <div className="form-actions"><Button onClick={close}>Cancel</Button></div>
    </div> : <div className="stack">
      {preview.isFetching && <Loading />}
      <ErrorLine error={preview.error} />
      {data && !preview.error && <>
        <div className="space-y-1">
          <h3>{data.customer.name} · {data.customer.phone}</h3>
          <p className="text-xs text-muted break-all">Customer ID {data.customer.id}</p>
          <p className="text-sm">Current family · {data.previous?.family_name ?? data.customer.family_name}</p>
          {data.customer.dependents.length > 0 && <p className="text-sm">Dependents staying with this account · {data.customer.dependents.map(d => d.name).join(', ')}</p>}
        </div>
        <div className="space-y-2">
          <p className="text-sm font-medium">Customer account · {data.customer.totals.invoices} posted invoices · All branches</p>
          <Figures totals={data.customer.totals} />
        </div>
        <div className="space-y-2 rounded-xl border border-line p-4">
          {data.destination ? <>
            <h3>Destination family</h3><Roster group={data.destination} />
            <p className="text-sm text-muted">Family totals before this move</p>
            <Figures totals={data.destination.totals} />
          </> : <><h3>Separate account</h3><p>{data.customer.name} will become the primary for {data.customer.family_name}.</p></>}
        </div>
        <p className="text-sm text-muted">Family totals will follow the new membership. Invoices, payments, credit, medical records and reminders stay with the original account.</p>
        {!!data.warnings.length && <div className="space-y-2 rounded-lg border border-warning p-3 text-sm">
          <strong className="flex items-center gap-2"><AlertTriangle size={16} className="text-warning" /> Verify before continuing</strong>
          {data.warnings.map(warning => <p key={warning}>{warning}</p>)}
          <label className="check"><input type="checkbox" checked={acknowledged}
            onChange={e => setAccepted(e.target.checked ? data.review_token : '')} />I reviewed these warnings and verified the customer</label>
        </div>}
      </>}
      <ErrorLine error={write.error} />
      {(write.error || preview.error) && <Button onClick={() => { write.reset(); setAccepted(''); void preview.refetch() }}>Refresh review</Button>}
      <div className="form-actions">
        <Button disabled={write.isPending} onClick={() => {
          if (unlink) close()
          else { setTarget(''); setAccepted(''); write.reset() }
        }}>{unlink ? 'Cancel' : 'Back to search'}</Button>
        {data && <Button variant="primary" disabled={write.isPending || !!write.error || !!preview.error || preview.isFetching || (!!data.warnings.length && !acknowledged)}
          onClick={() => confirm(data)}>{write.isPending ? 'Saving…' : unlink ? 'Confirm unlink' : 'Confirm move'}</Button>}
      </div>
    </div>}
  </Modal>
}

function PatientAmounts({ totals }: { totals: Totals }) {
  return <span className="block text-sm text-muted">{money(totals.purchases)} purchased · {money(totals.paid)} paid · {money(totals.outstanding)} due</span>
}

export default function FamilyPanel({ id, profile, group, reset }: {
  id: string; profile: Profile; group: Summary; reset: () => void
}) {
  const [dialog, setDialog] = useState<'move' | 'unlink'>()
  const [message, setMessage] = useState('')
  const admin = profile.user.role === 'owner_admin' && !isReadOnly(profile)
  const linked = group.id !== id
  const hasAccounts = !linked && group.members.length > 1
  return <section className="stack rounded-xl border border-line p-4 [overflow-wrap:anywhere]" aria-label="Family members">
    <div className="flex flex-wrap items-center gap-2">
      <UsersRound className="text-brand-deep" size={19} /><h3 className="grow">{group.family_name}</h3>
      {admin && !hasAccounts && <Button onClick={() => setDialog('move')}><ArrowRightLeft size={15} /> Move to Existing Family</Button>}
      {admin && linked && <Button onClick={() => setDialog('unlink')}><Unlink size={15} /> Unlink</Button>}
    </div>
    {message && <p role="status" className="notice">{message}</p>}
    <div className="space-y-2">
      <p className="text-sm text-muted">Family totals · All branches · Net of returns</p>
      <Figures totals={group.totals} />
    </div>
    <div className="divide-y divide-line">
      {group.members.map(member => <div key={member.id} className="space-y-2 py-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            {member.id === id ? <strong>{member.name}</strong> :
              <Link className="text-link font-semibold" to={`/${profile.tenant.pharmcode}/customers?id=${member.id}`}>{member.name}</Link>}
            {member.id === group.id && <Badge value="Primary" tone="green" />}
            <span className="text-sm text-muted">{member.phone}</span>
          </div>
          {member.dependents.length > 0 && <span className="text-xs text-muted">Personal purchases</span>}
          <PatientAmounts totals={member.personal} />
        </div>
        {member.dependents.map(d => <div key={d.id} className="ml-3 border-l-2 border-line pl-3 text-sm">
          <strong>{d.name}</strong> · {d.relation || 'Dependent'}
          <PatientAmounts totals={d.totals} />
        </div>)}
      </div>)}
    </div>
    <p className="break-all text-xs text-muted">Customer ID {id}</p>
    {admin && hasAccounts && <p className="text-sm text-muted">Open a linked profile to move or unlink it. Reassign linked customers before moving this primary.</p>}
    {dialog && <FamilyDialog id={id} unlink={dialog === 'unlink'} close={() => setDialog(undefined)}
      saved={text => { setMessage(text); setDialog(undefined); reset() }} />}
  </section>
}
