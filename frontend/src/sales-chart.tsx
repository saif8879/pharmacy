import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { money } from './api'

type Point = { date: string; sales_total: number; invoice_count: number }

export default function SalesChart({ points }: { points: Point[] }) {
  return <div className="sales-chart" role="group" aria-label={`Sales trend over ${points.length} days`}>
    <ResponsiveContainer width="100%" height={190} minWidth={0}>
      <BarChart data={points} margin={{ top: 10, right: 5, bottom: 1, left: 0 }}>
        <CartesianGrid stroke="#E2E8F0" vertical={false} />
        <XAxis dataKey="date" tickFormatter={value => String(value).slice(5)} tick={{ fontSize: 10, fill: '#475569' }} minTickGap={18} tickLine={false} axisLine={false} />
        <YAxis width={48} tickFormatter={value => new Intl.NumberFormat('en-IN', { notation: 'compact' }).format(value)} tick={{ fontSize: 10, fill: '#475569' }} tickLine={false} axisLine={false} />
        <Tooltip formatter={value => [money(value), 'Sales']} cursor={{ fill: '#ECFDF5' }} />
        <Bar dataKey="sales_total" fill="#25D366" radius={[5, 5, 0, 0]} minPointSize={1} isAnimationActive={false} />
      </BarChart>
    </ResponsiveContainer>
    <ul className="sr-only">{points.map(point => <li key={point.date}>{point.date}, {money(point.sales_total)}, {point.invoice_count} invoices</li>)}</ul>
  </div>
}
