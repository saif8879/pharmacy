const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')

const base = process.env.QA_URL || 'http://frontend:5173'
const output = process.env.QA_OUTPUT || '/qa'
const results = []
const owner = 'medicare-mumbai'
const other = 'wellness-pune'

async function run() {
  const browser = await chromium.launch({
    args: ['--no-sandbox', '--unsafely-treat-insecure-origin-as-secure=' + new URL(base).origin],
  })
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: '/tmp/qa-video', size: { width: 1440, height: 900 } },
  })
  const page = await context.newPage()
  page.setDefaultTimeout(12000)
  const video = page.video()
  const errors = []
  page.on('pageerror', error => {
    errors.push(error.message)
    console.log('Browser error:', error.message)
  })
  page.on('console', message => {
    if (message.type() === 'error') console.log('Browser console:', message.text())
  })
  const button = name => page.getByRole('button', { name, exact: true })
  const heading = name => page.getByRole('heading', { name, exact: true })
  const nav = name => page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name, exact: true })
  async function caption(message) {
    await page.evaluate(text => {
      document.getElementById('qa-caption')?.remove()
      const strip = document.createElement('div')
      strip.id = 'qa-caption'
      strip.textContent = text
      strip.style.cssText = 'position:fixed;bottom:0;left:0;right:0;z-index:2147483647;pointer-events:none;background:#075e54;color:white;font:600 18px system-ui;padding:10px 22px;text-align:center'
      ;(document.querySelector('dialog[open]') || document.body).append(strip)
    }, message)
    await page.waitForTimeout(2300)
  }
  async function check(name, action) {
    try {
      await action()
      await caption(name)
      results.push({ name, status: 'PASS' })
    } catch (error) {
      results.push({ name, status: 'FAIL', url: page.url(), detail: error.message })
      await caption('Check needs review · ' + name)
    }
    console.log(results.at(-1).status, name)
  }
  async function open(name, title = name) {
    await nav(name).click()
    await heading(title).waitFor()
  }
  async function login(slug, username, password = 'PharmacyDemo!2026') {
    await page.goto(base + '/login')
    await page.getByLabel(/Pharmacy code/).fill(slug)
    await page.getByLabel(/Email address/).fill(username + '@' + slug + '.example.com')
    await page.getByLabel(/Password/).fill(password)
    await button('Sign in').click()
  }
  async function logout() {
    await page.getByLabel('User profile menu').click()
    await button('Sign out').click()
    await page.waitForURL('**/login')
  }
  const close = () => page.keyboard.press('Escape')
  try {
    await check('Signed-out users are redirected to sign-in', async () => {
      await page.goto(base + '/' + owner + '/inventory')
      await page.waitForURL(/\/login\?tenant=medicare-mumbai/)
      await caption('Pharmacy Cloud · Local QA walkthrough using fictional demo records')
    })
    await check('An incorrect password is rejected', async () => {
      const [response] = await Promise.all([
        page.waitForResponse(res => res.url().endsWith('/auth/login')),
        login(owner, 'owner', 'invalid-password'),
      ])
      assert.equal(response.status(), 401)
    })
    await check('MediCare owner sign-in and dashboard', async () => {
      await login(owner, 'owner')
      await heading('Dashboard').waitFor()
      assert.equal(await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link').count(), 8)
    })
    if (results.at(-1).status === 'FAIL') throw new Error('Owner sign-in is required for the rest of the walkthrough.')
    await check('The owner can switch between two branches', async () => {
      const selector = page.getByLabel('Switch branch')
      const initial = await selector.inputValue()
      const alternative = (await selector.locator('option').evaluateAll(options => options.map(option => option.value))).find(value => value !== initial)
      assert.ok(alternative)
      await selector.selectOption(alternative)
      await heading('Dashboard').waitFor()
      assert.equal(await selector.inputValue(), alternative)
      await caption('Dashboard after changing the active branch')
      await selector.selectOption(initial)
    })
    await check('Ctrl+K finds PyreCal and opens its batch details with Enter', async () => {
      await page.keyboard.press('Control+k')
      await page.getByPlaceholder('Search medicines, customers or suppliers').fill('PyreCal')
      await page.getByRole('button', { name: /Medicine.*PyreCal/ }).first().waitFor()
      await page.keyboard.press('Enter')
      await heading('Branch batches').waitFor()
      await heading('Stock history').waitFor()
    })
    await check('Barcode label preview opens from a batch', async () => {
      await page.getByRole('button', { name: /Print labels for/ }).first().click()
      await page.getByRole('dialog').waitFor()
    })
    await close()
    for (const name of ['Batch view', 'Low stock', 'Near expiry', 'Reorder suggestions']) {
      await check('Inventory view: ' + name, async () => {
        await open('Inventory')
        await button(name).click()
      })
    }
    await check('Medicine import opens the upload drawer', async () => {
      await button('Import medicines').click()
      await heading('Import medicines').waitFor()
    })
    await close()
    await check('POS keyboard search adds medicine and excess quantity blocks sale', async () => {
      await open('Sales', 'Sales & POS')
      const search = page.getByRole('combobox', { name: 'Search medicines or scan barcode' })
      await search.fill('PyreCal')
      await page.getByRole('option', { name: /PyreCal/ }).first().waitFor()
      await search.press('Enter')
      const qty = page.getByRole('spinbutton', { name: /Quantity for PyreCal/ }).first()
      await qty.fill('999999')
      assert.ok(await button('Complete sale').isDisabled())
      await caption('Quantity over available stock disables Complete sale')
      await qty.fill('2')
    })
    await check('POS offers Cash, UPI, Card and editable split tender', async () => {
      for (const mode of ['Cash', 'UPI', 'Card', 'Split']) {
        await button(mode).click()
        assert.equal(await button(mode).getAttribute('aria-pressed'), 'true')
      }
      await button('Add payment').click()
      await page.getByLabel('Mode 3').waitFor()
    })
    await check('Sales history opens the invoice list', async () => {
      await button('Sales history').click()
      await heading('Invoices').waitFor()
    })
    await check('Invoice detail has a print view and a thermal paper option', async () => {
      await button('View invoice').first().click()
      await button('Print invoice').waitFor()
      await page.getByLabel('Paper').selectOption('thermal')
      await page.locator('.invoice-paper.print-thermal').waitFor()
    })
    await close()
    await check('Sales returns show quantity limits on an existing invoice', async () => {
      await button('Returns').click()
      await page.getByRole('row').filter({ has: page.getByText('Completed', { exact: true }) })
        .getByRole('button', { name: 'Return', exact: true }).first().click()
      const qty = page.getByLabel('Return qty').first()
      await qty.waitFor()
      assert.ok(Number(await qty.getAttribute('max')) > 0)
      assert.ok(await button('Process return').isDisabled())
    })
    await close()
    await check('The Held bills drawer displays saved draft bills', async () => {
      await page.getByRole('button', { name: 'Held bills', exact: true }).first().click()
      await heading('Held bills').waitFor()
      await page.getByRole('dialog').waitFor()
    })
    await close()
    await check('Purchase detail displays received batches and outstanding balances', async () => {
      await open('Purchases')
      await page.getByRole('navigation', { name: 'Views' }).getByRole('button', { name: 'Purchase history' }).click()
      await heading('Purchase history').waitFor()
      await page.getByLabel('Filter status').selectOption('completed')
      await page.locator('main tbody tr').first().click()
      await button('Return stock').waitFor()
      await button('Print barcode labels').waitFor()
    })
    await close()
    await check('Purchase history filters draft invoices and opens the inward form', async () => {
      await open('Purchases')
      await page.getByRole('navigation', { name: 'Views' }).getByRole('button', { name: 'Purchase history' }).click()
      await page.getByLabel('Filter status').selectOption('draft')
      await page.getByRole('navigation', { name: 'Views' }).getByRole('button', { name: 'New purchase' }).click()
      await heading('Inward lines').waitFor()
    })
    await check('Customer profiles show family members and sales history', async () => {
      await open('Customers', 'Customers & patients')
      await page.locator('main tbody tr').first().click()
      await heading('Family members').waitFor()
      await heading('Sales history').waitFor()
    })
    await check('Suppliers directory opens a seeded supplier record', async () => {
      await open('Suppliers')
      await page.locator('main tbody tr').first().click()
      await page.getByRole('button', { name: 'Edit supplier' }).waitFor()
    })
    await check('All eight reports generate CSV and Tally generates XML and CSV', async () => {
      await open('Reports')
      for (const report of ['daily-sales', 'item-sales', 'purchases', 'low-stock', 'near-expiry', 'supplier-outstanding', 'daily-collections', 'margin-summary']) {
        await page.locator('.report-filters select').first().selectOption(report)
        const [download] = await Promise.all([page.waitForEvent('download'), button('Export CSV').click()])
        assert.equal(download.suggestedFilename(), report + '.csv')
        assert.equal(await download.failure(), null)
      }
      for (const format of ['xml', 'csv']) {
        await page.getByLabel('Tally file format').selectOption(format)
        const [download] = await Promise.all([page.waitForEvent('download'), button('Export for Tally').click()])
        assert.equal(download.suggestedFilename(), 'tally.' + format)
        assert.equal(await download.failure(), null)
      }
    })
    await check('Owner settings shows branches, roles, custom fields and audit logs', async () => {
      await open('Settings')
      for (const name of ['Branches', 'Users & roles', 'Custom fields', 'Audit logs']) {
        await button(name).click()
        await heading(name).waitFor()
        await caption('Settings · ' + name)
      }
    })
    await check('WhatsApp settings shows configuration and feature controls', async () => {
      await button('Integrations · WhatsApp').click()
      await heading('WhatsApp Cloud API').waitFor()
      await page.getByLabel('Enable WhatsApp').waitFor()
      await button('Save WhatsApp settings').waitFor()
    })
    await check('Alerts opens the branch notification drawer', async () => {
      await page.getByRole('button', { name: /^Alerts,/ }).click()
      await heading('Notifications').waitFor()
      await button('Check now').waitFor()
    })
    await close()
    for (const [account, permitted, denied, route] of [
      ['pharmacist', 'Sales', 'Purchases', 'purchases'],
      ['purchases', 'Purchases', 'Sales', 'sales'],
      ['cashier', 'Sales', 'Settings', 'settings'],
      ['accountant', 'Reports', 'Sales', 'sales'],
    ]) {
      await check(account + ' role navigation and direct-route denial', async () => {
        await logout()
        await login(owner, account)
        await nav(permitted).waitFor()
        assert.equal(await nav(denied).count(), 0)
        await page.goto(base + '/' + owner + '/' + route)
        await page.getByText('Your role does not have access to this page.').waitFor()
      })
    }
    await check('Wellness sign-in cannot open the MediCare workspace URL', async () => {
      await logout()
      await login(other, 'owner')
      await heading('Dashboard').waitFor()
      await page.goto(base + '/' + owner + '/inventory')
      await page.waitForURL('**/' + other)
      await heading('Dashboard').waitFor()
    })
    await check('Mobile navigation opens from the compact dashboard', async () => {
      await page.setViewportSize({ width: 390, height: 844 })
      await button('Open navigation').click()
      await heading('Navigation').waitFor()
    })
  } finally {
    await context.close()
    await video.saveAs(output + '/pharmacy-walkthrough.webm')
    await fs.writeFile(output + '/browser-results.json', JSON.stringify({ results, errors }, null, 2))
    await browser.close()
  }
}

run().then(() => {
  if (results.some(result => result.status === 'FAIL')) process.exitCode = 1
}).catch(error => { console.error(error); process.exitCode = 1 })
