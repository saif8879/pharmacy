const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const { chromium } = require('playwright')

const base = 'http://localhost:5173'
const api = base + '/api/v1'
const slug = process.env.QA_PHARMACY
const output = '/qa'
const results = []

async function run() {
  const browser = await chromium.launch({ args: ['--no-sandbox'] })
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: '/tmp/platform-video', size: { width: 1440, height: 900 } },
  })
  const page = await context.newPage()
  const video = page.video()
  page.setDefaultTimeout(12000)
  async function caption(text) {
    results.push(text)
    console.log(text)
    await page.evaluate(message => {
      document.getElementById('qa-platform-caption')?.remove()
      const banner = document.createElement('div')
      banner.id = 'qa-platform-caption'
      banner.textContent = message
      banner.style.cssText = 'position:fixed;bottom:0;left:0;right:0;z-index:2147483647;pointer-events:none;background:#075e54;color:white;font:600 19px system-ui;padding:12px 22px;text-align:center'
      const container = document.querySelector('dialog[open]') ?? document.body
      container.append(banner)
    }, text)
    await page.waitForTimeout(3000)
  }
  const button = name => page.getByRole('button', { name, exact: true })
  let success = false
  try {
    const created = await context.request.post(api + '/auth/signup', {
      data: { pharmcode: slug, pharmacy_name: 'QA Sample Pharmacy', branch_name: 'Main',
        full_name: 'QA Pharmacy Owner', email: 'owner@example.com', password: process.env.QA_ADMIN_PASSWORD },
    })
    assert.equal(created.status(), 201)
    const owner = await created.json()
    const ownerHeaders = { Authorization: `Bearer ${owner.access_token}` }
    assert.equal((await context.request.get(api + '/platform/tenants', { headers: ownerHeaders })).status(), 401)

    await page.goto(base + '/platform-admin')
    await page.getByRole('heading', { name: 'Super Admin sign-in' }).waitFor()
    await caption('Super Admin has a dedicated sign-in. Pharmacy owner credentials cannot open the registry.')
    await page.getByLabel(/Platform email/).fill(process.env.PLATFORM_ADMIN_EMAIL)
    await page.getByLabel(/Password/).fill(process.env.QA_ADMIN_PASSWORD)
    await button('Sign in').click()
    await page.getByRole('heading', { name: 'Super Admin', exact: true }).waitFor()
    await page.getByRole('row', { name: /QA Sample Pharmacy/ }).waitFor()
    await caption('The registry shows pharmacies across the platform, with status and registration date.')
    await page.getByLabel('Pharmacy name or code').fill(slug)
    await button('Search').click()
    await page.getByText('1 pharmacy', { exact: true }).waitFor()
    await caption('Search by pharmacy name or code. This recording uses a disposable QA pharmacy.')
    await button('Suspend ' + slug).click()
    assert.ok(await button('Suspend pharmacy').isDisabled())
    await page.getByLabel(/Reason/).fill('Scheduled QA maintenance')
    await caption('Suspension requires a reason. The change and reason are saved to the pharmacy audit log.')
    await button('Suspend pharmacy').click()
    await page.getByText('QA Sample Pharmacy suspended.', { exact: true }).waitFor()
    assert.equal((await context.request.get(api + '/auth/me', { headers: ownerHeaders })).status(), 401)
    await page.getByLabel('Status', { exact: true }).selectOption('false')
    await button('Activate ' + slug).waitFor()
    await caption('Suspended pharmacies appear in the status filter. The sample owner now receives HTTP 401.')
    await button('Activate ' + slug).click()
    await page.getByLabel(/Reason/).fill('QA maintenance complete')
    await button('Activate pharmacy').click()
    await page.getByText('QA Sample Pharmacy activated.', { exact: true }).waitFor()
    assert.equal((await context.request.get(api + '/auth/me', { headers: ownerHeaders })).status(), 200)
    await page.getByLabel('Status', { exact: true }).selectOption('true')
    await button('Suspend ' + slug).waitFor()
    await caption('Reactivation restores access. The sample owner now receives HTTP 200.')
    await button('Sign out').click()
    await page.getByRole('heading', { name: 'Super Admin sign-in' }).waitFor()
    await caption('Signing out revokes the Super Admin session and returns to the sign-in screen.')
    success = true
  } finally {
    await context.close()
    if (success) await video.saveAs(output + '/super-admin-walkthrough.webm')
    await fs.writeFile(output + '/super-admin-browser-results.json', JSON.stringify({ success, results }, null, 2))
    await browser.close()
  }
}

run().catch(error => { console.error(error); process.exitCode = 1 })
