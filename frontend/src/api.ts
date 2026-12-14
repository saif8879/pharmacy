import { useSyncExternalStore } from 'react'
import { QueryClient, useMutation, useQuery } from '@tanstack/react-query'

export type Role = 'owner_admin' | 'pharmacist' | 'purchase_manager' | 'cashier' | 'accountant' | 'family_member'
export type Entity = 'item' | 'batch' | 'customer' | 'family_member' | 'supplier' | 'doctor' | 'sale' | 'purchase'
export type Value = string | number | boolean | string[] | null
export type Custom = Record<string, Value>
export type Row = Record<string, unknown>
export type RecordRow = Row & { id: string; custom_fields?: Custom }
export type Page<T> = { items: T[]; total: number; limit: number; offset: number }
export type Branch = RecordRow & { name: string; is_active: boolean }
export type FeatureFlags = {
  whatsapp_enabled: boolean; bulk_import_enabled: boolean; tally_export_enabled: boolean;
  custom_fields_enabled: boolean; max_branches: number; max_users: number;
}
export type SubscriptionStatus = 'trial' | 'active' | 'past_due' | 'expired'
export type Profile = {
  user: { id: string; full_name: string; email: string; role: Role; branch_id: string | null }
  tenant: { id: string; pharmcode: string; name: string; gst_number: string | null; address: string | null; owner_contact: string | null; settings: Row }
  branches: Branch[]
  active_branch_id: string | null
  feature_flags: FeatureFlags
  whatsapp_enabled: boolean
  subscription_status: SubscriptionStatus
  subscription_ends_at: string | null
  support_mode: boolean
}

type Tokens = { access_token: string; refresh_token: string }
export type SupportGrant = { access_token: string; expires_at: string; pharmcode: string }
type Auth = {
  tokens: Pick<Tokens, 'access_token'> & Partial<Tokens>; branch?: string; scope: string;
  support?: { expiresAt: string; returnTo: string };
}
const storageKey = 'pharmacy.session'
let auth: Auth | null = null
let priorTenantSession: Auth | null = null
try { auth = JSON.parse(sessionStorage.getItem(storageKey) ?? 'null') as Auth | null } catch { /* storage unavailable */ }
const listeners = new Set<() => void>()
export const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000, retry: false } } })

function publish(value: Auth | null) {
  auth = value
  if (!value?.support) {
    try {
      if (value) sessionStorage.setItem(storageKey, JSON.stringify(value))
      else sessionStorage.removeItem(storageKey)
    } catch { /* in-memory session remains usable */ }
  }
  listeners.forEach(listener => listener())
}

export function useAuth() {
  return useSyncExternalStore(listener => {
    listeners.add(listener)
    return () => { listeners.delete(listener) }
  }, () => auth)
}

export function signIn(tokens: Tokens) {
  if (auth?.support) endSupport()
  queryClient.clear()
  publish({ tokens, scope: crypto.randomUUID() })
}

export function switchBranch(branch?: string) {
  if (auth) publish({ ...auth, branch })
}

export function beginSupport(grant: SupportGrant, returnTo: string) {
  if (auth?.support) endSupport()
  priorTenantSession = auth
  publish({ tokens: { access_token: grant.access_token }, scope: crypto.randomUUID(),
    support: { expiresAt: grant.expires_at, returnTo } })
}

export function endSupport() {
  const snapshot = auth
  if (!snapshot?.support) return
  publish(priorTenantSession)
  priorTenantSession = null
  queryClient.removeQueries({ queryKey: ['api', snapshot.scope] })
  void fetch('/api/v1/auth/support/exit', { method: 'POST', keepalive: true,
    headers: { Authorization: `Bearer ${snapshot.tokens.access_token}` },
  }).catch(() => {})
}

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(errorText(detail) || `Request failed (${status})`)
  }
}

function errorText(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.map(entry => {
    const path = Array.isArray(entry?.loc) ? entry.loc.filter((part: string) => part !== 'body').join('.') : ''
    return [path, entry?.msg].filter(Boolean).join(' · ')
  }).join(' / ')
  if (value && typeof value === 'object') {
    const row = value as Row
    if (row.message) {
      const expected = row.refund ?? row.refundable
      return expected === undefined ? String(row.message) : `${row.message} (${money(expected)})`
    }
    return Object.entries(row).map(([key, detail]) => `${label(key)} · ${errorText(detail)}`).join(' / ')
  }
  return ''
}

let refresh: { scope: string; promise: Promise<boolean> } | undefined
async function renew(snapshot: Auth) {
  if (!snapshot.tokens.refresh_token) return false
  if (auth?.scope !== snapshot.scope) return false
  if (auth.tokens.access_token !== snapshot.tokens.access_token) return true
  if (refresh?.scope === snapshot.scope) return refresh.promise
  const promise = (async () => {
    try {
      const response = await fetch('/api/v1/auth/refresh', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: snapshot.tokens.refresh_token }),
      })
      if (auth?.scope !== snapshot.scope) return false
      if (!response.ok) {
        if (response.status === 401) { publish(null); queryClient.clear() }
        return false
      }
      const tokens = await response.json() as Tokens
      if (auth?.scope !== snapshot.scope) return false
      publish({ ...auth, tokens })
      return true
    } finally {
      if (refresh?.scope === snapshot.scope) refresh = undefined
    }
  })()
  refresh = { scope: snapshot.scope, promise }
  return promise
}

type Options = { method?: string; body?: unknown; signal?: AbortSignal; anonymous?: boolean; branch?: string; scope?: string }
async function responseFor(path: string, options: Options = {}): Promise<Response> {
  const snapshot = options.anonymous ? null : auth
  if (options.scope && snapshot?.scope !== options.scope) throw new ApiError(401, 'This session has ended.')
  const branch = options.branch ?? snapshot?.branch
  const multipart = options.body instanceof FormData ? options.body : undefined
  const send = (tokens?: Auth['tokens']) => fetch(`/api/v1${path}`, {
    method: options.method ?? 'GET', signal: options.signal, cache: snapshot?.support ? 'no-store' : undefined,
    headers: {
      ...(options.body === undefined || multipart ? {} : { 'Content-Type': 'application/json' }),
      ...(tokens ? { Authorization: `Bearer ${tokens.access_token}` } : {}),
      ...(tokens && branch ? { 'X-Branch-ID': branch } : {}),
    },
    body: multipart ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
  })
  let response = await send(snapshot?.tokens)
  if (response.status === 401 && snapshot && await renew(snapshot) && auth?.scope === snapshot.scope) {
    response = await send(auth.tokens)
  }
  if (!response.ok) {
    const error = await response.json().catch(() => null) as { detail?: unknown } | null
    throw new ApiError(response.status, error?.detail ?? response.statusText)
  }
  return response
}

export async function api<T = unknown>(path: string, options?: Options): Promise<T> {
  const response = await responseFor(path, options)
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

export function useApi<T>(path: string | null, staleTime?: number, refetchInterval?: number) {
  const session = useAuth()
  return useQuery({
    queryKey: ['api', session?.scope, session?.branch, path],
    queryFn: ({ signal }) => api<T>(path!, { signal, branch: session?.branch, scope: session?.scope }),
    enabled: !!path && !!session, staleTime, refetchInterval,
  })
}

type Command = { path: string; method?: string; body?: unknown }
export function useWrite<T = RecordRow>() {
  const session = useAuth()
  return useMutation({
    mutationFn: ({ path, method = 'POST', body }: Command) => api<T>(path, { method, body, branch: session?.branch, scope: session?.scope }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ['api', session?.scope] }) },
  })
}

export async function logout() {
  if (auth?.support) { endSupport(); return }
  if (refresh?.scope === auth?.scope) await refresh?.promise.catch(() => false)
  const snapshot = auth
  if (!snapshot) return
  try {
    await api('/auth/logout', { method: 'POST', body: { refresh_token: snapshot.tokens.refresh_token }, anonymous: true })
  } finally {
    if (auth?.scope === snapshot.scope) { publish(null); queryClient.clear() }
  }
}

export function isReadOnly(profile: Profile) {
  return profile.support_mode || profile.subscription_status === 'expired'
}

export function pathWith(path: string, params: Record<string, string | number | boolean | null | undefined>) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  return query.size ? `${path}?${query}` : path
}

export async function download(path: string, filename: string) {
  const response = await responseFor(path)
  const url = URL.createObjectURL(await response.blob())
  const link = Object.assign(document.createElement('a'), { href: url, download: filename })
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

const currency = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 })
export const money = (value: unknown) => currency.format(Number(value ?? 0))
export const label = (value: string) => value.replaceAll('_', ' ').replace(/\b\w/g, character => character.toUpperCase())
export const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
export const localDate = (value: unknown) => !value ? '—' : String(value).includes('T') ? new Date(String(value)).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : String(value)
export const can = (role: Role, allowed: readonly Role[]) => allowed.includes(role)
export const roles = {
  sales: ['owner_admin', 'pharmacist', 'cashier'],
  purchases: ['owner_admin', 'purchase_manager'],
  stock: ['owner_admin', 'pharmacist', 'purchase_manager'],
  finances: ['owner_admin', 'accountant'],
  reports: ['owner_admin', 'accountant', 'purchase_manager'],
} as const
