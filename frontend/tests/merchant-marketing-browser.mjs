// Runs against a real isolated gateway with fixture login and the marketing feature enabled.
// The recovery test drops the browser-facing response after forwarding the real request.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdir, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, expect } from '@playwright/test'

const settings = process.env
const gateway = new URL(settings.WP53_CHROME_GATEWAY ?? '')
assert.equal(gateway.protocol, 'http:')
assert.equal(gateway.hostname, '127.0.0.1')
assert.ok(settings.WP53_CHROME_PASSWORD, 'Set the isolated OWNER login password')
assert.ok(settings.WP53_CHROME_EVIDENCE, 'Set a fresh evidence output directory')
const output = resolve(settings.WP53_CHROME_EVIDENCE)
await mkdir(output, { recursive: true })
const host = `http://127.0.0.1:${settings.WP53_CHROME_VITE_PORT ?? '17653'}`
const shops = (settings.WP53_CHROME_SHOPS ?? '101,202,303').split(',')
assert.ok(shops.length >= 2 && shops.length <= 3 && shops.every(id => /^[1-9][0-9]*$/.test(id)))
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', new URL(host).port, '--strictPort'], {
  env: { ...settings, LLMALL_API_TARGET: gateway.origin, VITE_MERCHANT_MARKETING: 'true' }, stdio: 'inherit',
})
const attempts = []
const screenshot = (page, filename) => page.screenshot({ path: resolve(output, filename), fullPage: true })
const urlPath = url => new URL(url).pathname
let browser

async function signIn(page, username, password) {
  await page.goto(host + '/staff/merchant-agent')
  await page.locator('input[autocomplete=username]').fill(username)
  await page.locator('input[autocomplete=current-password]').fill(password)
  const [login] = await Promise.all([
    page.waitForResponse(response => urlPath(response.url()) === '/api/users/login'),
    page.locator('button[type=submit]').click(),
  ])
  assert.equal(login.status(), 200, 'Real isolated fixture login')
  await expect(page.getByRole('heading', { name: 'AI 门店经营分析' })).toBeVisible()
}

try {
  for (let retry = 0; retry < 60; retry++) {
    assert.equal(vite.exitCode, null)
    if ((await fetch(host).catch(() => undefined))?.ok) break
    if (retry === 59) assert.fail('Vite did not become available')
    await delay(250)
  }
  browser = await chromium.launch({
    executablePath: settings.WP53_CHROME_EXECUTABLE || 'C:/Program Files/Google/Chrome/Application/chrome.exe', headless: true,
  })
  const page = await browser.newPage({ viewport: { width: 1360, height: 900 } })
  const failedPages = []
  page.on('pageerror', error => failedPages.push(error.name))
  await signIn(page, settings.WP53_CHROME_USERNAME || 'merchant_amber', settings.WP53_CHROME_PASSWORD)
  for (const shop of shops) await page.locator(`input[type=checkbox][value="${shop}"]`).check()
  await page.getByLabel(/使用双窗口合成营销数据/).check()
  await page.getByLabel('经营问题').fill('请分析最近七天门店流量、支付和优惠券使用，查看合成营销证据。')
  const [submission] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST' && urlPath(response.url()) === '/api/merchant-agent/tasks'),
    page.getByRole('button', { name: '开始分析' }).click(),
  ])
  assert.ok(submission.ok(), `Analysis submission returned HTTP ${submission.status()}`)
  assert.equal(submission.request().postDataJSON().marketingFixture, 'NEXT53-SYNTHETIC-V1')
  const { taskId } = await submission.json()
  const workspace = page.getByRole('region', { name: '营销提案与模拟审批' })
  const proposalsPath = `/api/merchant-agent/tasks/${taskId}/proposals`
  await expect(workspace.getByRole('heading', { name: '已发布双窗口证据' })).toBeVisible({ timeout: 110_000 })
  await expect(workspace.getByText('SYNTHETIC / ISOLATED / SIMULATION_ONLY', { exact: true })).toBeVisible()
  await expect(workspace.getByText(/原始 JavaParityStatus.*BLOCKED/).first()).toBeVisible()
  await expect(workspace.getByText(/WP9 数据质量.*NOT_VERIFIED/).first()).toBeVisible()
  await screenshot(page, '01-published-dual-window.png')
  const [generation] = await Promise.all([
    page.waitForResponse(response => response.request().method() === 'POST' && urlPath(response.url()) === proposalsPath),
    workspace.getByRole('button', { name: '生成模拟提案', exact: true }).click(),
  ])
  assert.ok(generation.ok(), `Proposal generation returned HTTP ${generation.status()}`)
  const { proposals, portfolioBudgetCents } = await generation.json()
  await expect(workspace.getByRole('heading', { name: '组合预算' })).toBeVisible()
  await screenshot(page, '02-portfolio-budget.png')
  const initial = proposals.map(({ proposalId, shopId, status, amountCents }) => ({ proposalId, shopId, status, amountCents }))
  const available = initial.filter(row => row.status === 'WAITING_SIMULATED_REVIEW')

  if (settings.WP53_CHROME_MODE === 'COLLECT_EVIDENCE') {
    const insufficient = initial.find(row => row.status === 'COLLECT_EVIDENCE')
    assert.ok(insufficient, 'H2 expects a sample-insufficient store')
    assert.equal(insufficient.amountCents, 0)
    assert.ok(available.length > 0)
    const row = workspace.locator(`[data-proposal-id="${insufficient.proposalId}"]`)
    await expect(row.getByRole('status')).toContainText('COLLECT_EVIDENCE')
    await expect(row.getByRole('button', { name: '模拟批准' })).toHaveCount(0)
    await screenshot(page, '03-insufficient-sample.png')
    assert.deepEqual(failedPages, [])
    await writeFile(resolve(output, 'chrome-evidence.json'), JSON.stringify({ chrome: browser.version(), taskId, portfolioBudgetCents, initial, scenario: 'H2' }, null, 2))
  } else {
    assert.ok(available.length >= 2, 'H1 expects two independently approvable stores')
    const [approval, rejection] = available
    const proposal = ({ proposalId }) => workspace.locator(`[data-proposal-id="${proposalId}"]`)
    const approve = proposal(approval)
    const reject = proposal(rejection)
    const approvePath = `/api/merchant-agent/proposals/${approval.proposalId}/decision`
    const rejectPath = `/api/merchant-agent/proposals/${rejection.proposalId}/decision`
    const simulationPath = `/api/merchant-agent/proposals/${approval.proposalId}/simulate`
    await dropFirstResponse(page, approvePath, 'APPROVE')
    await approve.getByRole('button', { name: '模拟批准', exact: true }).click()
    await expect(approve.getByRole('button', { name: '确认模拟批准' })).toBeDisabled()
    await approve.getByRole('checkbox').check()
    await approve.getByRole('button', { name: '确认模拟批准' }).click()
    await expect(workspace.getByRole('alert')).toContainText('操作结果未确认')
    await page.reload()
    await approve.getByRole('button', { name: '重试模拟批准' }).click()
    await approve.getByRole('checkbox').check()
    await approve.getByRole('button', { name: '确认模拟批准' }).click()
    await expect(approve.getByRole('status')).toContainText('SIMULATED_APPROVED')
    await expect(workspace.getByText(/^有待确认操作/)).toHaveCount(0)
    await expect(workspace.getByText('已模拟批准占用').locator('..')).toContainText(`${approval.amountCents} 分`)
    await screenshot(page, '03-owner-simulated-approval.png')

    const reason = '模拟审核选择保留预算'
    await dropFirstResponse(page, rejectPath, 'REJECT')
    await reject.getByRole('button', { name: '模拟驳回', exact: true }).click()
    await reject.getByLabel('驳回原因', { exact: true }).fill(reason)
    await reject.getByRole('checkbox').check()
    await reject.getByRole('button', { name: '确认模拟驳回' }).click()
    await expect(workspace.getByRole('alert')).toContainText('操作结果未确认')
    await page.reload()
    await reject.getByRole('button', { name: '重试模拟驳回' }).click()
    await expect(reject.getByLabel('驳回原因', { exact: true })).toHaveValue(reason)
    await reject.getByLabel('驳回原因', { exact: true }).fill('已改动的原因')
    await reject.getByRole('checkbox').check()
    await reject.getByRole('button', { name: '确认模拟驳回' }).click()
    await expect(workspace.getByRole('alert')).toContainText('请求内容不同')
    assert.equal(attempts.filter(row => row.operation === 'REJECT').length, 1)
    await reject.getByLabel('驳回原因', { exact: true }).fill(reason)
    await reject.getByRole('button', { name: '确认模拟驳回' }).click()
    await expect(reject.getByRole('status')).toContainText('SIMULATED_REJECTED')
    await expect(workspace.getByText(/^有待确认操作/)).toHaveCount(0)
    await expect(reject.getByText(`驳回原因 ${reason}`, { exact: true })).toBeVisible()

    await dropFirstResponse(page, simulationPath, 'SIMULATE')
    await approve.getByRole('button', { name: '执行 Dry Run', exact: true }).click()
    await expect(workspace.getByRole('alert')).toContainText('操作结果未确认')
    await page.reload()
    await approve.getByRole('button', { name: '重试执行 Dry Run' }).click()
    await expect(approve.getByRole('status')).toContainText('SIMULATED_EXECUTION_RECORDED')
    await expect(workspace.getByText(/^有待确认操作/)).toHaveCount(0)
    await expect(approve.getByText(/Dry Run Java 模拟校验.*PASS/)).toBeVisible()
    await approve.getByText('事件明细与预算快照', { exact: true }).last().click()
    await expect(approve.getByText(/executionResultHash/)).toBeVisible()
    const disclosure = workspace.getByText('SYNTHETIC / ISOLATED / SIMULATION_ONLY', { exact: true })
    await expect(disclosure).toBeInViewport()
    assert.equal(await disclosure.evaluate(element => {
      const box = element.getBoundingClientRect()
      return element.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2))
    }), true, 'Simulation disclosure must remain unobscured while reviewing audit history')
    await screenshot(page, '04-dry-run-and-audit.png')
    const [loaded] = await Promise.all([
      page.waitForResponse(response => response.request().method() === 'GET' && urlPath(response.url()) === proposalsPath),
      page.reload(),
    ])
    assert.equal(loaded.status(), 200)
    const replay = await loaded.json()
    assert.equal(replay.reservedCents, approval.amountCents)
    assert.deepEqual(replay.proposals.find(row => row.proposalId === approval.proposalId).audit.map(row => row.eventType),
      ['SIMULATED_APPROVED', 'SIMULATED_EXECUTION_RECORDED'])
    assert.deepEqual(replay.proposals.find(row => row.proposalId === rejection.proposalId).audit.map(row => row.eventType), ['SIMULATED_REJECTED'])
    assert.equal(await page.evaluate(() => sessionStorage.getItem('llmall.merchant.pending-marketing')), null)
    for (const operation of ['APPROVE', 'REJECT', 'SIMULATE']) {
      const pair = attempts.filter(row => row.operation === operation)
      assert.equal(pair.length, 2)
      assert.match(pair[0].key, /^[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/)
      assert.deepEqual(pair[0], pair[1])
    }
    assert.deepEqual(failedPages, [])
    let managerReadOnly = false
    if (settings.WP53_CHROME_MANAGER_USERNAME && settings.WP53_CHROME_MANAGER_PASSWORD) {
      const manager = await browser.newPage({ viewport: { width: 1360, height: 900 } })
      await signIn(manager, settings.WP53_CHROME_MANAGER_USERNAME, settings.WP53_CHROME_MANAGER_PASSWORD)
      await manager.getByLabel('共享分析任务编号').fill(taskId)
      await manager.getByRole('button', { name: '只读查看已生成提案' }).click()
      const readOnly = manager.getByRole('region', { name: '营销提案与模拟审批' })
      await expect(readOnly.getByText('已生成提案 · 只读查看')).toBeVisible()
      await expect(readOnly.getByRole('heading', { name: '门店提案' })).toBeVisible()
      await expect(readOnly.getByRole('button', { name: /模拟批准|模拟驳回|执行 Dry Run|生成模拟提案/ })).toHaveCount(0)
      await expect(manager.getByRole('heading', { name: '分析报告' })).toHaveCount(0)
      await screenshot(manager, '05-manager-read-only.png')
      managerReadOnly = true
    }
    await writeFile(resolve(output, 'chrome-evidence.json'), JSON.stringify({ chrome: browser.version(), taskId, portfolioBudgetCents,
      initial, scenario: 'H1 + browser-side H5', attempts, managerReadOnly, audited: replay.proposals.map(({ proposalId, status, audit }) => ({ proposalId, status, audit })) }, null, 2))
  }
  console.log(`NEXT53 Chrome fixture evidence saved to ${output}`)
} catch (failure) {
  const message = [settings.WP53_CHROME_PASSWORD, settings.WP53_CHROME_MANAGER_PASSWORD].filter(Boolean)
    .reduce((diagnostic, secret) => diagnostic.replaceAll(secret, '[redacted]'), String(failure?.stack ?? failure))
  await writeFile(resolve(output, 'chrome-failure.json'), JSON.stringify({ message, completedRequests: attempts.map(({ operation, status }) => ({ operation, status })) }, null, 2))
  throw new Error(message)
} finally {
  if (browser) await browser.close()
  vite.kill()
}

async function dropFirstResponse(page, pathname, operation) {
  let swallowed = false
  await page.route(url => url.pathname === pathname, async route => {
    const request = route.request()
    const response = await route.fetch({ maxRedirects: 0 })
    attempts.push({ operation, key: request.headers()['idempotency-key'], body: request.postDataJSON(), status: response.status() })
    if (!swallowed) {
      swallowed = true
      await route.abort('connectionreset')
    } else {
      await route.fulfill({ response })
    }
  })
}
