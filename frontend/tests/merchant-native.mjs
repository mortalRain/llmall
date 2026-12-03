import { spawn } from 'node:child_process'
import { chromium } from '@playwright/test'
import assert from 'node:assert/strict'
import { setTimeout as delay } from 'node:timers/promises'

const host = 'http://127.0.0.1:17638'
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js','--host','127.0.0.1','--port','17638','--strictPort'], {
  env: {...process.env, AG38_LOGIN_A: '', AG38_LOGIN_B: '', AG38_EXPECT_UNKNOWN: ''}, stdio: 'ignore'
})
let browser
try {
  let responsive = false
  for (let i = 0; i < 50; i++) {
    if (vite.exitCode !== null) throw new Error('vite exited')
    try { responsive = (await fetch(host + '/')).ok } catch {}
    if (responsive) break
    await delay(160)
  }
  assert.equal(responsive, true)
  browser = await chromium.launch({ executablePath: process.env.AG38_EDGE, headless: true })
  const context = await browser.newContext()
  const page = await context.newPage()
  await login(page,'merchant-fixture-a',process.env.AG38_LOGIN_A)
  console.log('AG38_BROWSER existing_login=true')
  await page.getByRole('heading', {name: 'AI 门店经营分析'}).waitFor({ timeout: 12000 })
  if (process.env.AG38_EXPECT_UNKNOWN) {
    await page.getByRole('button', {name:/执行状态待核查/}).first().click()
    assert.equal(await page.getByRole('heading', {name:'经营发现与建议'}).count(), 0)
    await page.getByText(/任务不会自动重跑/).waitFor()
    console.log('AG38_BROWSER unknown_without_report=true')
  } else {
    for (const name of ['测试门店甲','测试门店乙','测试门店丙']) await page.getByText(name, {exact:true}).first().click()
    await page.getByLabel('经营问题').fill('请分析最近七天的流量、支付和优惠券使用')
    const started = Date.now()
    await page.getByRole('button', {name:'开始分析'}).click()
    await page.getByRole('heading', {name:'经营发现与建议'}).waitFor({timeout: 24000})
    await page.getByRole('heading', {name:'分析意图与计划'}).waitFor()
    await page.getByText('流量与交易确认支付',{exact:true}).waitFor()
    await page.getByText('离线演示模型',{exact:false}).waitFor()
    await page.getByText('交易确认金额',{exact:true}).first().waitFor()
    await page.getByText('门店搜索流量',{exact:true}).first().waitFor()
    assert.ok(await page.getByRole('link', {name:'证据 1',exact:true}).count())
    const coverage = page.getByRole('region', {name:'数据覆盖提醒',exact:true})
    await coverage.getByRole('heading', {name:'数据覆盖提醒',exact:true}).waitFor()
    const unavailableUv = coverage.getByRole('listitem').filter({ hasText:'不可用' })
    const uvEvidence = unavailableUv.getByRole('link', {name:'七天去重 UV',exact:true}).first()
    await uvEvidence.waitFor()
    const evidenceTarget = await uvEvidence.getAttribute('href')
    assert.match(evidenceTarget, /^#evidence-/)
    await page.locator(evidenceTarget).getByText('七天去重 UV', {exact:true}).waitFor()
    assert.equal(await page.getByText('部分数据缺失或口径不完整', {exact:true}).count(), 0)
    console.log('AG38_BROWSER coverage_warning_separate=true evidence_anchor=true')
    console.log('AG38_BROWSER report_visible=true end_to_end_ms=' + (Date.now()-started))

    await page.reload()
    await page.getByRole('button', {name:/已完成/}).first().click()
    await page.getByRole('heading', {name:'经营发现与建议'}).waitFor({timeout: 8000})
    console.log('AG38_BROWSER refresh_history=true')

    const other = await browser.newContext()
    const pageB=await other.newPage()
    const list = pageB.waitForResponse(r=>r.url().endsWith('/api/merchant-agent/tasks') && r.status()===200)
    await login(pageB,'merchant-fixture-b',process.env.AG38_LOGIN_B)
    assert.deepEqual(await (await list).json(), [])
    await pageB.getByText('暂无分析任务。').waitFor()
    console.log('AG38_BROWSER other_user_hidden=true')
  }
} finally {
  if (browser) await browser.close()
  vite.kill()
}

async function login(page,name,password) {
  await page.goto(host+'/staff/merchant-agent')
  await page.locator('input[autocomplete=username]').fill(name)
  await page.locator('input[autocomplete=current-password]').fill(password)
  const response=page.waitForResponse(r=>r.url().endsWith('/api/users/login') && r.status()===200)
  await page.locator('button[type=submit]').click()
  await response
}
