import { lazy, Suspense, useState } from 'react'
import { ArrowRight, ArrowUpRight, Boxes, CalendarClock, CreditCard, PackagePlus, ReceiptText, TrendingUp, Wallet } from 'lucide-react'
import { Link } from 'react-router-dom'
import { can, isReadOnly, label, localDate, money, roles, useApi, type Page, type Profile, type Row } from './api'
import { asRows, asText, Badge, Button, Empty, ErrorLine, Loading, moneyColumn, PageTitle, Table } from './ui'

const SalesChart = lazy(() => import('./sales-chart'))
type Trend = { date: string; sales_total: number; invoice_count: number }
type Summary = {
  today: Trend & { collections: Record<string, { inflows: number; outflows: number }> }
  low_stock_count: number; near_expiry_count: number; supplier_dues: number
  sales_trend_7d: Trend[]; sales_trend_30d: Trend[]; top_items: Row[]; top_items_by_revenue: Row[]
  recent_activity: Row[]; alerts: { low_stock: Row[]; near_expiry: Row[] }
}

export function Dashboard({ profile }: { profile: Profile }) {
  const finance = can(profile.user.role, roles.finances)
  const summary = useApi<Summary>(finance ? '/dashboard/summary' : null, 30_000)
  const operationalLow = useApi<Page<Row>>(finance ? null : '/inventory/low-stock?limit=5', 30_000)
  const operationalExpiry = useApi<Page<Row>>(finance ? null : '/inventory/near-expiry?limit=5', 30_000)
  const [days, setDays] = useState<7 | 30>(7)
  const [top, setTop] = useState<'qty' | 'revenue'>('qty')
  const root = `/${profile.tenant.pharmcode}`
  const branch = profile.branches.find(row => row.id === profile.active_branch_id)
  const actions = [
    { title: 'Start new sale', to: '/sales', icon: ReceiptText, visible: !isReadOnly(profile) && can(profile.user.role, roles.sales) },
    { title: 'Receive purchase', to: '/purchases', icon: PackagePlus, visible: !isReadOnly(profile) && can(profile.user.role, roles.purchases) },
    { title: 'Check inventory', to: '/inventory', icon: Boxes, visible: true },
    { title: 'View low stock', to: '/inventory?view=low', icon: TrendingUp, visible: true },
    { title: 'View near expiry', to: '/inventory?view=expiry', icon: CalendarClock, visible: true },
    { title: 'Family sales', to: '/reports?report=family-sales', icon: Wallet, visible: finance && !profile.support_mode },
  ].filter(row => row.visible)
  const data = summary.data
  const trend = (days === 7 ? data?.sales_trend_7d : data?.sales_trend_30d) ?? []
  const cards = data ? [
    { name: "Today's sales", value: money(data.today.sales_total), sub: `${data.today.invoice_count} ${data.today.invoice_count === 1 ? 'invoice' : 'invoices'}`, icon: ReceiptText, tone: 'green', to: '/sales?view=history', visible: can(profile.user.role, roles.sales) },
    { name: "Today's collections", value: money(Object.values(data.today.collections).reduce((sum, row) => sum + Number(row.inflows), 0)), sub: 'Payments received', icon: CreditCard, tone: 'green', to: '/reports?report=daily-collections', visible: true },
    { name: 'Low stock', value: data.low_stock_count, sub: 'Items at reorder level', icon: Boxes, tone: 'red', to: '/inventory?view=low', visible: true },
    { name: 'Near expiry', value: data.near_expiry_count, sub: 'Batches in the next 90 days', icon: CalendarClock, tone: 'orange', to: '/inventory?view=expiry', visible: true },
    { name: 'Pending supplier dues', value: money(data.supplier_dues), sub: 'Outstanding payable', icon: Wallet, tone: 'green', to: '/reports?report=supplier-outstanding', visible: true },
  ] : []
  return <div className="stack dashboard">
    <PageTitle title="Dashboard" description={`${branch?.name ?? profile.tenant.name} · ${new Intl.DateTimeFormat('en-IN', { dateStyle: 'full' }).format(new Date())}`} />
    <section className="launchpad">
      <div><h2>Quick actions</h2><p>Jump into your next task.</p></div>
      <div className="launch-actions">{actions.map(action => <Link key={action.to} to={root + action.to}><action.icon size={18} />{action.title}<ArrowRight size={14} className="ml-auto" /></Link>)}</div>
    </section>
    {!finance && <section className="panel stack"><h2>Inventory alerts</h2><ErrorLine error={operationalLow.error ?? operationalExpiry.error} />
      {operationalLow.isPending || operationalExpiry.isPending ? <Loading /> : <AlertLists root={root} low={operationalLow.data?.items ?? []} expiry={operationalExpiry.data?.items ?? []} />}</section>}
    {finance && <>{summary.isPending ? <Loading label="Loading dashboard…" /> : <ErrorLine error={summary.error} />}
      {data && <>
        <section className="kpi-grid" aria-label="Branch KPIs">{cards.map(card => {
          const contents = <><div className="kpi-heading"><span className={`kpi-icon tone-${card.tone}`}><card.icon size={18} /></span>{card.visible && <ArrowUpRight size={15} className="text-muted" />}</div><span className="kpi-label">{card.name}</span><strong>{card.value}</strong><small>{card.sub}</small></>
          return card.visible ? <Link className="panel kpi" key={card.name} to={root + card.to}>{contents}</Link> : <div className="panel kpi" key={card.name}>{contents}</div>
        })}</section>
        <div className="dashboard-grid"><section className="panel stack">
          <div className="section-heading"><div className="grow"><h2>Sales trend</h2><p>Posted invoice totals</p></div><div className="actions">{([7, 30] as const).map(value => <Button key={value} className={days === value ? 'selected' : ''} aria-pressed={days === value} onClick={() => setDays(value)}>{value} days</Button>)}</div></div>
          {trend.length ? <Suspense fallback={<Loading label="Loading chart…" />}><SalesChart points={trend} /></Suspense> : <Empty>No sales for this period.</Empty>}
        </section><section className="panel stack">
          <div className="section-heading"><h2 className="grow">Top selling items</h2><select className="input toolbar-input" aria-label="Rank top items by" value={top} onChange={event => setTop(event.target.value === 'revenue' ? 'revenue' : 'qty')}><option value="qty">Quantity</option><option value="revenue">Revenue</option></select></div>
          <Table rows={top === 'qty' ? data.top_items : data.top_items_by_revenue} columns={[{ key: 'brand_name', label: 'Medicine' }, { key: 'qty_sold', label: 'Qty' }, moneyColumn('net_revenue', 'Revenue')]} />
        </section></div>
        <div className="dashboard-grid"><section className="panel stack"><h2>Recent activity</h2>
          {data.recent_activity.length ? <ul className="activity-list">{data.recent_activity.map(row => <li key={asText(row.id)}><span className="kpi-icon tone-green"><HistoryIcon /></span><div><strong>{label(asText(row.type))} · {asText(row.label)}</strong><p>{localDate(row.created_at)}</p></div></li>)}</ul> : <Empty>No activity yet.</Empty>}
        </section><section className="panel stack"><h2>Alerts</h2><AlertLists low={asRows(data.alerts.low_stock)} expiry={asRows(data.alerts.near_expiry)} root={root} /></section></div>
      </>}
    </>}
  </div>
}
function HistoryIcon() { return <ReceiptText size={17} /> }

export function AlertLists({ low, expiry, root, onNavigate }: { low: Row[]; expiry: Row[]; root: string; onNavigate?: () => void }) {
  return <div className="stack">
    <div className="section-heading"><Badge value="Low stock" tone="red" /><Link className="text-link ml-auto" onClick={onNavigate} to={`${root}/inventory?view=low`}>View all</Link></div>
    {low.length ? <ul className="alert-list">{low.slice(0, 5).map(row => <li key={asText(row.id ?? row.item_id)}><Link className="text-link" to={`${root}/inventory?view=low&id=${row.id ?? row.item_id}`} onClick={onNavigate}>{asText(row.brand_name)}</Link><span>{asText(row.current_stock ?? row.total_stock)} left</span></li>)}</ul> : <p className="text-sm text-muted">No low-stock alerts.</p>}
    <div className="section-heading"><Badge value="Near expiry" tone="orange" /><Link className="text-link ml-auto" onClick={onNavigate} to={`${root}/inventory?view=expiry`}>View all</Link></div>
    {expiry.length ? <ul className="alert-list">{expiry.slice(0, 5).map(row => <li key={asText(row.id ?? row.batch_id)}><Link className="text-link" to={`${root}/inventory?view=expiry&id=${row.item_id}`} onClick={onNavigate}>{asText(row.brand_name ?? row.batch_no)}</Link><span>{asText(row.expiry_date)}</span></li>)}</ul> : <p className="text-sm text-muted">No near-expiry alerts.</p>}
  </div>
}
