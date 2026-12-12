import { useState } from 'react'
import { ArrowRight, Bell, Check, RefreshCw } from 'lucide-react'
import { Link } from 'react-router-dom'
import { pathWith, useApi, useWrite, type Page, type Row } from './api'
import { Button, Empty, ErrorLine, Loading, Modal, Pagination } from './ui'

type Notice = Row & { id: string; kind: string; title: string; detail: string; read: boolean; href: string }
type Feed = Page<Notice> & { unread_count: number }

export function NotificationBell({ root, activeBranch }: { root: string; activeBranch?: string | null }) {
  const [open, setOpen] = useState(false)
  const [offset, setOffset] = useState(0)
  const feed = useApi<Feed>(activeBranch ? pathWith('/notifications', { offset, limit: 20 }) : null, 30_000, 60_000)
  const action = useWrite()
  const unread = feed.data?.unread_count ?? 0
  const read = (notice: Notice) => { if (!notice.read) action.mutate({ path: `/notifications/${notice.id}/read`, method: 'PATCH' }) }
  return <>
    <Button className="bell" variant="quiet" aria-label={`Alerts, ${unread} unread`} onClick={() => setOpen(true)}>
      <Bell size={21} />{unread > 0 && <span className="notification-count" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}
    </Button>
    {open && <Modal title="Notifications" drawer className="alerts-dialog" onClose={() => { setOpen(false); setOffset(0) }}>
      {!activeBranch ? <Empty>Select an active branch to see alerts.</Empty> : <div className="stack">
        <div className="section-heading"><p className="grow text-sm text-muted">{unread} unread</p>
          <Button disabled={action.isPending} onClick={() => action.mutate({ path: '/notifications/check' })}><RefreshCw size={16} /> Check now</Button>
        </div>
        <ErrorLine error={feed.error ?? action.error} />
        {feed.isPending ? <Loading /> : !feed.data?.items.length ? <Empty>No active notifications for this branch.</Empty> :
          <ul className="notification-list">{feed.data.items.map(notice => <li key={notice.id} data-unread={!notice.read}>
            <div className="grow"><Link className="text-link" to={root + notice.href} onClick={() => { read(notice); setOpen(false); setOffset(0) }}>
              <strong>{notice.title}</strong><ArrowRight size={15} />
            </Link><p className="text-sm text-muted">{notice.detail}</p></div>
            {!notice.read && <Button variant="quiet" aria-label={`Mark ${notice.title} as read`} disabled={action.isPending} onClick={() => read(notice)}><Check size={18} /></Button>}
          </li>)}</ul>}
        <Pagination page={feed.data} offset={offset} onChange={setOffset} />
      </div>}
    </Modal>}
  </>
}
