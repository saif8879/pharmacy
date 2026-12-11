import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Activity, CircleCheck, CircleX, Cross, RefreshCw } from 'lucide-react'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import './index.css'

const serviceNames = { postgres: 'PostgreSQL', redis: 'Redis', typesense: 'Typesense' } as const
type Service = keyof typeof serviceNames
type Health = { status: 'healthy' | 'unhealthy'; services: Record<Service, 'healthy' | 'unhealthy'> }

async function readHealth(signal: AbortSignal): Promise<Health> {
  const response = await fetch('/api/v1/health', { signal, cache: 'no-store' })
  if (!response.ok && response.status !== 503) throw new Error('The backend is unreachable.')
  return response.json()
}

function HealthShell() {
  const health = useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => readHealth(signal),
    refetchInterval: 15_000,
    retry: false,
  })

  return (
    <>
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-4xl items-center gap-3 px-6 py-5 font-semibold">
          <Cross aria-hidden size={22} className="text-brand-deep" />
          Pharmacy Cloud
        </div>
      </header>
      <main className="mx-auto max-w-4xl px-6 py-12">
        <section className="rounded-2xl border border-line bg-surface p-6 shadow-sm sm:p-8">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <h1 className="flex items-center gap-3 text-2xl font-semibold">
              <Activity aria-hidden className="text-brand-deep" /> System health
            </h1>
            <button type="button" disabled={health.isFetching} onClick={() => void health.refetch()}
              className="inline-flex items-center gap-2 rounded-lg bg-brand px-4 py-2 text-sm font-semibold hover:bg-brand-deep hover:text-white disabled:opacity-60">
              <RefreshCw aria-hidden size={16} /> Refresh
            </button>
          </div>
          <p role="status" className="mt-4 text-sm text-muted">
            {health.isPending ? 'Checking services…' : health.isError ? 'The health endpoint is unreachable.' :
              health.data.status === 'healthy' ? 'All services are operational.' : 'One or more services are unavailable.'}
          </p>
          <ul className="mt-6 divide-y divide-line rounded-xl border border-line">
            {(Object.keys(serviceNames) as Service[]).map((service) => {
              const status = health.isError ? undefined : health.data?.services[service]
              return (
                <li key={service} className="flex items-center justify-between gap-3 px-4 py-3">
                  <span className="font-medium">{serviceNames[service]}</span>
                  <span className="inline-flex items-center gap-2 text-sm text-muted">
                    {status === 'healthy' && <CircleCheck aria-hidden size={16} className="text-success" />}
                    {status === 'unhealthy' && <CircleX aria-hidden size={16} className="text-danger" />}
                    {status === 'healthy' ? 'Healthy' : status === 'unhealthy' ? 'Unavailable' : 'Unknown'}
                  </span>
                </li>
              )
            })}
          </ul>
        </section>
      </main>
    </>
  )
}

const queryClient = new QueryClient()
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<HealthShell />} />
          <Route path="/:pharmcode" element={<HealthShell />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
)
