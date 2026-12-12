import { randomUUID } from 'node:crypto'
import { expect, type APIResponse, type Page, type Request } from '@playwright/test'

export const mumbai = 'medicare-mumbai'
export const pune = 'wellness-pune'
const password = process.env.E2E_DEMO_PASSWORD ?? 'PharmacyDemo!2026'

export function button(page: Page, name: string) {
  return page.getByRole('button', { name, exact: true })
}

export const navigation = (page: Page) => page.getByRole('navigation', { name: 'Main navigation' })

export const identifier = () => randomUUID().slice(0, 8)
export const distantDate = () => new Date(Date.now() + 120 * 86_400_000).toISOString().slice(0, 10)
export const rupees = (amount: number) => new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: 'INR', maximumFractionDigits: 2,
}).format(amount)

export async function login(page: Page, tenant = mumbai, role = 'owner') {
  await page.goto('/login')
  await page.getByLabel('Pharmacy code').fill(tenant)
  await page.getByLabel('Email address').fill(`${role}@${tenant}.example.com`)
  await page.getByLabel('Password').fill(password)
  await button(page, 'Sign in').click()
  await expect(page).toHaveURL(new RegExp(`/${tenant}/?$`))
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible()
}

export async function json<T>(response: APIResponse, expected: number): Promise<T> {
  expect(response.status(), await response.text()).toBe(expected)
  return await response.json() as T
}

export async function tenantApi(page: Page) {
  const session = await page.evaluate(() => JSON.parse(sessionStorage.getItem('pharmacy.session') ?? 'null') as {
    tokens: { access_token: string }; branch?: string
  } | null)
  if (!session) throw new Error('Sign in before preparing tenant data.')
  const headers: Record<string, string> = { Authorization: `Bearer ${session.tokens.access_token}` }
  if (session.branch) headers['X-Branch-ID'] = session.branch
  return {
    raw: (path: string) => page.request.get(`/api/v1${path}`, { headers }),
    get: async <T>(path: string) => json<T>(await page.request.get(`/api/v1${path}`, { headers }), 200),
    create: async <T>(path: string, data: object) => json<T>(await page.request.post(`/api/v1${path}`, { headers, data }), 201),
    remove: async (path: string) => expect((await page.request.delete(`/api/v1${path}`, { headers })).status()).toBe(204),
  }
}

type TenantApi = Awaited<ReturnType<typeof tenantApi>>
type Item = { id: string; brand_name: string; custom_fields?: Record<string, unknown> }
type Batch = { id: string; qty_on_hand: number }
export type Items<T> = { items: T[] }
export type Sale = {
  id: string; invoice_no: string; status: string; customer_id: string; family_member_id: string;
  lines: { item_id: string; qty: number }[];
  payments: { mode: string; amount: string | number }[];
}

export async function supplier(api: TenantApi, suffix: string) {
  return api.create<{ id: string; name: string }>('/suppliers', { name: `QA Supplier ${suffix}` })
}

export async function medicine(api: TenantApi, suffix: string) {
  return api.create<Item>('/items', { brand_name: `QA Medicine ${suffix}`, item_code: `QA-${suffix}`, gst_rate: 0 })
}

export async function stocked(api: TenantApi, suffix: string, price = 15) {
  const vendor = await supplier(api, suffix)
  const item = await medicine(api, suffix)
  const qty = 4
  const document = await api.create<{ lines: { batch_id: string }[] }>('/purchases', {
    supplier_id: vendor.id,
    invoice_no: `QA-${suffix}`,
    invoice_date: new Date().toISOString().slice(0, 10),
    status: 'completed',
    lines: [{ item_id: item.id, batch_no: `QA-${suffix}`, expiry_date: distantDate(), qty, cost_rate: 10, sale_rate: price, mrp: price }],
  })
  return { item, batchId: document.lines[0].batch_id, qty }
}

export async function batchStock(api: TenantApi, item: Item, batchId: string) {
  const list = await api.get<Items<Batch>>(`/inventory/batches?item_id=${item.id}`)
  return list.items.find(batch => batch.id === batchId)?.qty_on_hand
}

export async function keyboardAdd(page: Page, brand: string) {
  const search = page.getByRole('combobox', { name: 'Search medicines or scan barcode' })
  await search.fill(brand)
  const found = page.getByRole('listbox', { name: 'Medicine results' }).getByRole('option').filter({ hasText: brand })
  await expect(found).toBeVisible()
  // Exercise both navigation keys and confirm that Enter will choose the intended result.
  await search.press('ArrowDown')
  await search.press('ArrowUp')
  await expect(found).toHaveAttribute('aria-selected', 'true')
  await search.press('Enter')
  await expect(page.getByRole('row').filter({ hasText: brand })).toBeVisible()
  await expect(search).toBeFocused()
}

export function posted(page: Page, path: string) {
  return page.waitForResponse(response => {
    const request: Request = response.request()
    return request.method() === 'POST' && new URL(response.url()).pathname === `/api/v1${path}`
  })
}
