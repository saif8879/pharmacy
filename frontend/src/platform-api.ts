import { useSyncExternalStore } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ApiError, queryClient } from './api'

type Tokens = { access_token: string; refresh_token: string }
type Session = { tokens: Tokens; scope: string }
const storageKey = 'pharmacy.super-admin'
let session: Session | null = null
try { session = JSON.parse(sessionStorage.getItem(storageKey) || 'null') as Session | null } catch { /* storage unavailable */ }
const listeners = new Set<() => void>()
let rotation: { scope: string; pending: Promise<boolean> } | undefined

function publish(value: Session | null) {
  if (value?.scope !== session?.scope) queryClient.removeQueries({ queryKey: ['super-admin'] })
  session = value
  try {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value))
    else sessionStorage.removeItem(storageKey)
  } catch { /* use the in-memory session */ }
  listeners.forEach(listener => listener())
}

export function usePlatformSession() {
  return useSyncExternalStore(listener => {
    listeners.add(listener)
    return () => { listeners.delete(listener) }
  }, () => session)
}

async function send(path: string, method: string, body?: object, token?: string, signal?: AbortSignal) {
  return fetch('/api/v1/super-admin' + path, {
    method, signal, cache: 'no-store',
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  })
}

async function read<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const failure = await response.json().catch(() => null)
    throw new ApiError(response.status, failure?.detail ?? response.statusText)
  }
  return response.status === 204 ? undefined as T : await response.json() as T
}

async function refresh(snapshot: Session) {
  if (session?.scope !== snapshot.scope) return false
  if (session.tokens.access_token !== snapshot.tokens.access_token) return true
  if (rotation?.scope === snapshot.scope) return rotation.pending
  const pending = (async () => {
    const response = await send('/auth/refresh', 'POST', { refresh_token: snapshot.tokens.refresh_token })
    if (session?.scope !== snapshot.scope) return false
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) publish(null)
      return false
    }
    const tokens = await read<Tokens>(response)
    if (session?.scope !== snapshot.scope) return false
    publish({ tokens, scope: snapshot.scope })
    return true
  })()
  rotation = { scope: snapshot.scope, pending }
  try { return await pending }
  finally { if (rotation?.pending === pending) rotation = undefined }
}

export async function platformLogin(email: string, password: string) {
  const tokens = await read<Tokens>(await send('/auth/login', 'POST', { email, password }))
  publish({ tokens, scope: crypto.randomUUID() })
}

export async function platformRequest<T>(path: string, method = 'GET', body?: object, signal?: AbortSignal) {
  const snapshot = session
  if (!snapshot) throw new ApiError(401, 'Sign in to continue.')
  let response = await send(path, method, body, snapshot.tokens.access_token, signal)
  if (response.status === 401 && await refresh(snapshot) && session?.scope === snapshot.scope) {
    response = await send(path, method, body, session.tokens.access_token, signal)
  }
  return read<T>(response)
}

export async function platformLogout() {
  const scope = session?.scope
  try {
    if (scope) await platformRequest('/auth/logout', 'POST')
  } finally {
    if (session?.scope === scope) publish(null)
  }
}

export function usePlatformApi<T>(path: string) {
  const current = usePlatformSession()
  return useQuery({
    queryKey: ['super-admin', current?.scope, path],
    enabled: !!current,
    queryFn: ({ signal }) => platformRequest<T>(path, 'GET', undefined, signal),
  })
}

export function usePlatformWrite<T = unknown>() {
  return useMutation({
    mutationFn: ({ path, method = 'POST', body }: { path: string; method?: string; body?: object }) =>
      platformRequest<T>(path, method, body),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ['super-admin'] }) },
  })
}
