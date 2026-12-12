import { expect, test } from '@playwright/test'
import {
  batchStock, button, distantDate, identifier, keyboardAdd, login, medicine, mumbai, navigation, posted,
  pune, rupees, stocked, supplier, tenantApi, type Items, type Sale,
} from './fixtures'

test('owners see Settings and Reports while a cashier is redirected from restricted pages', async ({ page, browser }) => {
  await login(page)
  const nav = navigation(page)
  await expect(nav.getByRole('link', { name: 'Settings' })).toBeVisible()
  await expect(nav.getByRole('link', { name: 'Reports' })).toBeVisible()
  await nav.getByRole('link', { name: 'Settings' }).click()
  await button(page, 'Users & roles').click()
  await expect(page.getByRole('heading', { name: 'Users & roles', exact: true })).toBeVisible()
  const owner = await tenantApi(page)
  expect((await owner.raw('/users')).status()).toBe(200)

  const context = await browser.newContext({ baseURL: new URL(page.url()).origin })
  try {
    const cashier = await context.newPage()
    await login(cashier, mumbai, 'cashier')
    await expect(navigation(cashier).getByRole('link', { name: 'Settings' })).toHaveCount(0)
    await expect(navigation(cashier).getByRole('link', { name: 'Reports' })).toHaveCount(0)
    const restricted = await tenantApi(cashier)
    expect((await restricted.raw('/users')).status()).toBe(403)
    for (const route of ['settings', 'settings/users']) {
      await cashier.goto(`/${mumbai}/${route}`)
      await expect(cashier).toHaveURL(new RegExp(`/${mumbai}/?$`))
      await expect(cashier.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible()
    }
  } finally {
    await context.close()
  }

  await login(page, pune)
  const wellness = await tenantApi(page)
  const profile = await wellness.get<{ tenant: { pharmcode: string } }>('/auth/me')
  expect(profile.tenant.pharmcode).toBe(pune)
  await expect(navigation(page).getByRole('link', { name: 'Reports' })).toBeVisible()
})

test('keyboard POS adds two medicines, bills a family member and takes split cash and UPI', async ({ page }) => {
  await login(page)
  const api = await tenantApi(page)
  const first = await stocked(api, `POSA-${identifier()}`)
  const second = await stocked(api, `POSB-${identifier()}`)
  const patients = await api.get<Items<{ id: string; name: string }>>('/customers?q=919001000101')
  const patient = patients.items[0]
  expect(patient).toBeDefined()
  const family = await api.get<{ id: string; name: string }[]>(`/customers/${patient.id}/family-members`)
  expect(family.length).toBeGreaterThan(0)

  await navigation(page).getByRole('link', { name: 'Sales', exact: true }).click()
  await expect(page.getByRole('combobox', { name: 'Search medicines or scan barcode' })).toBeFocused()
  await keyboardAdd(page, first.item.brand_name)
  await keyboardAdd(page, second.item.brand_name)
  await page.getByPlaceholder('Find by name or phone').fill(patient.name)
  await page.getByRole('combobox', { name: 'Customer', exact: true }).selectOption(patient.id)
  await page.getByRole('combobox', { name: /^Family member/ }).selectOption(family[0].id)
  await button(page, 'Split').click()
  const tenders = page.getByRole('spinbutton', { name: 'Amount', exact: true })
  await expect(page.getByLabel('Mode 1')).toHaveValue('cash')
  await expect(page.getByLabel('Mode 2')).toHaveValue('upi')
  await tenders.nth(0).fill('10.00')
  await tenders.nth(1).fill('20.00')
  await page.getByLabel('Reference', { exact: true }).fill('E2E-UPI')
  const submitted = posted(page, '/sales')
  await button(page, 'Complete sale').click()
  const response = await submitted
  expect(response.status(), await response.text()).toBe(201)
  const sale = await response.json() as Sale
  expect(sale.customer_id).toBe(patient.id)
  expect(sale.family_member_id).toBe(family[0].id)
  expect(sale.payments.map(({ mode, amount }) => [mode, Number(amount)]).sort()).toEqual([['cash', 10], ['upi', 20]])
  const invoice = page.getByRole('dialog', { name: `Invoice ${sale.invoice_no}` })
  await expect(invoice).toBeVisible()
  for (const { item, batchId, qty } of [first, second]) {
    await expect(invoice.getByText(item.brand_name, { exact: true })).toBeVisible()
    expect(await batchStock(api, item, batchId)).toBe(qty - 1)
  }
})

test('holding preserves stock and completing from the drawer deducts it once', async ({ page }) => {
  await login(page)
  const api = await tenantApi(page)
  const { item, batchId, qty } = await stocked(api, `HOLD-${identifier()}`, 42.09)
  await navigation(page).getByRole('link', { name: 'Sales', exact: true }).click()
  await keyboardAdd(page, item.brand_name)

  const heldRequest = posted(page, '/sales')
  await button(page, 'Hold bill').click()
  const heldResponse = await heldRequest
  expect(heldResponse.status(), await heldResponse.text()).toBe(201)
  const held = await heldResponse.json() as Sale
  expect(held.status).toBe('held')
  await expect(page.getByText(/Bill held/)).toBeVisible()
  expect(await batchStock(api, item, batchId)).toBe(qty)

  await button(page, 'Held bills').first().click()
  const drawer = page.getByRole('dialog', { name: 'Held bills', exact: true })
  await drawer.getByRole('row').filter({ hasText: rupees(42.09) }).first().getByRole('button', { name: 'Resume' }).click()
  const resume = page.getByRole('dialog', { name: 'Resume held bill' })
  await expect(resume.getByText(item.brand_name, { exact: true })).toBeVisible()
  await resume.getByRole('button', { name: 'Cash', exact: true }).click()
  const resumedRequest = posted(page, `/sales/${held.id}/resume`)
  await resume.getByRole('button', { name: 'Complete sale', exact: true }).click()
  const response = await resumedRequest
  expect(response.status(), await response.text()).toBe(200)
  const sale = await response.json() as Sale
  expect(sale.id).toBe(held.id)
  expect(sale.status).toBe('completed')
  await expect(page.getByRole('dialog', { name: `Invoice ${sale.invoice_no}` })).toBeVisible()
  expect(await batchStock(api, item, batchId)).toBe(qty - 1)
})

test('an item custom field appears without a migration and persists on the medicine', async ({ page }) => {
  await login(page)
  const api = await tenantApi(page)
  const id = identifier()
  const fieldLabel = `QA shelf note ${id}`
  const fieldKey = `qa_shelf_note_${id}`
  const brand = `QA Field Medicine ${id}`
  await navigation(page).getByRole('link', { name: 'Settings' }).click()
  await button(page, 'Custom fields').click()
  await button(page, 'New field').click()
  const editor = page.getByRole('dialog', { name: 'New custom field' })
  await editor.getByLabel('Label').fill(fieldLabel)
  await expect(editor.getByLabel('Field key')).toHaveValue(fieldKey)
  await editor.getByRole('checkbox', { name: 'Show in lists' }).check()
  const fieldPosted = posted(page, '/custom-fields')
  await editor.getByRole('button', { name: 'Save field' }).click()
  const fieldResponse = await fieldPosted
  expect(fieldResponse.status(), await fieldResponse.text()).toBe(201)
  const field = await fieldResponse.json() as { id: string }

  try {
    await navigation(page).getByRole('link', { name: 'Inventory' }).click()
    await button(page, 'Add medicine').click()
    const add = page.getByRole('dialog', { name: 'New medicine' })
    await add.getByLabel('Brand name').fill(brand)
    await add.getByLabel('Item code').fill(`QA-${id}`)
    await add.getByLabel(fieldLabel).fill('Shelf 11')
    const itemPosted = posted(page, '/items')
    await add.getByRole('button', { name: 'Save', exact: true }).click()
    const itemResponse = await itemPosted
    expect(itemResponse.status(), await itemResponse.text()).toBe(201)
    const entry = await itemResponse.json() as { id: string }
    const stored = await api.get<{ custom_fields: Record<string, string> }>(`/items/${entry.id}`)
    expect(stored.custom_fields[fieldKey]).toBe('Shelf 11')
    await expect(page.getByRole('heading', { name: brand, exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Edit medicine' }).click()
    await expect(page.getByRole('dialog', { name: 'Edit medicine' }).getByLabel(fieldLabel)).toHaveValue('Shelf 11')
  } finally {
    await api.remove(`/custom-fields/${field.id}`)
  }
})

test('completed inward updates inventory and appears in the Purchases report', async ({ page }) => {
  await login(page)
  const api = await tenantApi(page)
  const suffix = `IN-${identifier()}`
  const vendor = await supplier(api, suffix)
  const item = await medicine(api, suffix)
  const qty = 7
  await navigation(page).getByRole('link', { name: 'Purchases' }).click()
  await page.getByPlaceholder('Find supplier').fill(vendor.name)
  await page.getByRole('combobox', { name: 'Supplier', exact: true }).selectOption(vendor.id)
  await page.getByLabel('Invoice number').fill(`QA-${suffix}`)
  await page.getByPlaceholder('Find medicine').fill(item.brand_name)
  await page.getByRole('combobox', { name: 'Medicine', exact: true }).selectOption(item.id)
  await page.getByLabel('Batch number').fill(suffix)
  await page.getByLabel('Expiry date').fill(distantDate())
  await page.getByRole('spinbutton', { name: /^Qty/ }).fill(String(qty))
  await page.getByRole('spinbutton', { name: /^Cost rate/ }).fill('11.00')
  await page.getByRole('spinbutton', { name: /^MRP/ }).fill('23.00')
  const inwardRequest = posted(page, '/purchases')
  await button(page, 'Complete inward').click()
  const inwardResponse = await inwardRequest
  expect(inwardResponse.status(), await inwardResponse.text()).toBe(201)
  const purchase = await inwardResponse.json() as { status: string; invoice_no: string; lines: { batch_id: string }[] }
  expect(purchase.status).toBe('completed')
  const detail = page.getByRole('dialog', { name: new RegExp(purchase.invoice_no) })
  await expect(detail).toBeVisible()
  await detail.getByRole('button', { name: 'Close dialog' }).click()

  await navigation(page).getByRole('link', { name: 'Inventory' }).click()
  await page.getByPlaceholder('Search medicine or barcode').fill(item.brand_name)
  const stock = page.getByRole('row').filter({ hasText: item.brand_name })
  await expect(stock.getByRole('cell', { name: String(qty), exact: true })).toBeVisible()
  expect(await batchStock(api, item, purchase.lines[0].batch_id)).toBe(qty)

  await navigation(page).getByRole('link', { name: 'Reports' }).click()
  await page.getByRole('combobox', { name: /^Report/ }).selectOption('purchases')
  const reportRow = page.getByRole('row').filter({ hasText: vendor.name })
  await expect(reportRow).toBeVisible()
  await expect(reportRow.getByRole('cell', { name: rupees(77), exact: true }).first()).toBeVisible()
})
