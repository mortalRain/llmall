import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, expect } from '@playwright/test'

const [approvalPath, reportPath, tradeEvidence, output, executablePath] = process.argv.slice(2)
assert.ok(executablePath && output, 'Pass historical approval/report and NEXT56 trade evidence paths')
const readJson = async path => JSON.parse(await readFile(path, 'utf8'))
const [approval, report, publication, review] = await Promise.all([
  readJson(approvalPath), readJson(reportPath), readJson(resolve(tradeEvidence, 'publication.json')),
  readJson(resolve(tradeEvidence, 'campaign-review.json')),
])
const proposal = approval.proposals.find(row => row.shopId === publication.shopId)
assert.equal(proposal.status, 'SIMULATED_EXECUTION_RECORDED')
assert.equal(review.proposalId, publication.proposalId)
const taskId = report.task_id
const task = { taskId, state: 'SUCCEEDED', createdAt: new Date().toISOString(), report }
const user = { userId: '7001', username: 'merchant_amber', nickName: '合成门店 OWNER' }
const rendered = {
  ...approval,
  proposals: [{ ...proposal, proposalId: publication.proposalId, canDecide: true,
    content: { ...proposal.content, eligibilityGuard: { eligible: true, decision: 'WAITING_APPROVAL' } } }],
}
const port = process.env.NEXT56_CHROME_PORT || '17656'
const site = 'http://127.0.0.1:' + port
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', port, '--strictPort'], {
  env: { ...process.env, VITE_MERCHANT_MARKETING: 'true', VITE_NEXT56_ISOLATED_CAMPAIGN: 'true' },
  stdio: ['ignore', 'ignore', 'inherit'],
})
let browser
const fixtureCalls = []
try {
  for (let n = 0; n < 60; n++) {
    assert.equal(vite.exitCode, null)
    if ((await fetch(site).catch(() => null))?.ok) break
    assert.ok(n < 59, 'Vite did not start')
    await delay(250)
  }
  await mkdir(output, { recursive: true })
  browser = await chromium.launch({ executablePath, headless: true })
  const page = await browser.newPage({ viewport: { width: 1380, height: 940 } })
  page.on('pageerror', error => console.error(error.message))
  await page.addInitScript(session => {
    localStorage.setItem('llmall.user', JSON.stringify(session))
    localStorage.setItem('llmall.accessToken', 'next56-rendered-fixture')
  }, user)
  await page.route(url => url.origin === site && url.pathname.startsWith('/api/'), async route => {
    const { pathname } = new URL(route.request().url())
    let json
    if (pathname === '/api/users/me') json = user
    if (pathname === '/api/merchant-agent/shops') json = report.shops.map(shop => ({ shopId: shop.shop_id, name: shop.shop_name }))
    if (pathname === '/api/merchant-agent/tasks') json = [{ ...task, report: null }]
    if (pathname === '/api/merchant-agent/tasks/' + taskId) json = task
    if (pathname === '/api/merchant-agent/tasks/' + taskId + '/proposals') json = rendered
    if (pathname === '/api/merchant-agent/proposals/' + publication.proposalId + '/synthetic-campaign') {
      const verb = route.request().method()
      fixtureCalls.push(verb)
      if (verb === 'POST') assert.deepEqual(route.request().postDataJSON(), { version: proposal.version })
      json = verb === 'POST' ? publication : review
    }
    if (json === undefined) return route.fulfill({ status: 404, json: {} })
    return route.fulfill({ json })
  })
  await page.goto(site + '/staff/merchant-agent?task=' + encodeURIComponent(taskId))
  await expect(page.getByRole('heading', { name: 'AI 门店经营分析' })).toBeVisible({ timeout: 30000 })
  const section = page.getByRole('region', { name: '营销提案与模拟审批' })
  const card = section.locator('[data-proposal-id="' + publication.proposalId + '"]')
  await page.addStyleTag({ content: '.simulation-notice { position: static !important; }' })
  await expect(card.getByRole('button', { name: '发布隔离活动券' })).toBeVisible()
  await card.screenshot({ path: resolve(output, 'NEXT56-campaign-ready.png') })
  await section.getByRole('button', { name: '发布隔离活动券' }).click()
  await expect(section.getByText('活动券 ' + publication.voucherId, { exact: false })).toBeVisible()
  await section.getByRole('button', { name: '读取活动复盘' }).click()
  await expect(section.getByText('核销 1 笔', { exact: false })).toBeVisible()
  await section.getByText('复盘证据与执行轨迹').click()
  await expect(section.getByText('monitor → evaluate → finish')).toBeVisible()
  assert.deepEqual(fixtureCalls, ['POST', 'GET'])
  await card.screenshot({ path: resolve(output, 'NEXT56-campaign-review.png') })
  await writeFile(resolve(output, 'chrome-evidence.json'), JSON.stringify({
    scope: 'FRONTEND_RENDER_WITH_FIXTURE_HTTP', browser: browser.version(), calls: fixtureCalls,
    campaignEvidence: review.proposalId, actualTransactionMetrics: review.metrics,
  }, null, 2) + '\n')
} finally {
  if (browser) await browser.close()
  vite.kill()
}
