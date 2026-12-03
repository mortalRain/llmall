const assert = require('node:assert/strict')
const fs = require('node:fs')
const { chromium } = require('playwright')

const origin = 'http://127.0.0.1:8080'
const mode = process.argv[2]
const loginPath = '/api/users/login'
const output = '/session/SCREENSHOTS'
const args = ['--disable-background-networking', '--disable-component-update', '--no-first-run', '--no-default-browser-check']

async function main() {
  fs.mkdirSync(output, { recursive: true })
  const browser = await chromium.launch({ executablePath:'/tmp/chrome/chromium', headless:true, args })
  try {
    const context = await browser.newContext({ viewport:{width:1380, height:1000} })
    const page = await context.newPage()
    const traffic = []
    const failures = []
    page.on('pageerror', error => failures.push(error.name))
    page.on('response', response => {
      const url = new URL(response.url())
      if (url.origin === origin && url.pathname.startsWith('/api/'))
        traffic.push({ method:response.request().method(), path:url.pathname, status:response.status() })
    })
    const read = name => JSON.parse(fs.readFileSync('/session/' + name, 'utf8'))
    const task = mode === 'create' ? null : read('REPORT.json').task_id
    const path = '/staff/merchant-agent' + (task ? '?task=' + task : '')
    for (let attempt = 0; attempt < 35; attempt++) {
      try {
        await page.goto(origin + path, {timeout:3000})
        break
      } catch (error) {
        if (attempt === 34) throw error
        await new Promise(resolve => setTimeout(resolve, 500))
      }
    }
    await page.locator('input[autocomplete=username]').fill('next56-fixture-owner')
    await page.locator('input[autocomplete=current-password]').fill('123456')
    const logged = page.waitForResponse(response => new URL(response.url()).pathname === loginPath)
    await page.locator('button[type=submit]').click()
    assert.equal((await logged).status(),200)
    await page.getByRole('heading',{name:'AI 门店经营分析'}).waitFor()
    if (mode === 'create') {
      assert.equal(await page.evaluate(() => Boolean(globalThis.crypto?.subtle)),true)
      for (const shop of ['707','708','709']) await page.locator('input[type=checkbox][value="'+shop+'"]').check()
      await page.getByLabel(/使用双窗口合成营销数据/).check()
      await page.getByLabel('经营问题').fill('请比较最近七天的门店流量、支付和优惠券使用，分析经营差异')
      await page.screenshot({ path:output+'/00-merchant-goal.png',fullPage:true })
      const created = page.waitForResponse(response => response.request().method()==='POST'
          && new URL(response.url()).pathname==='/api/merchant-agent/tasks')
      await page.getByRole('button',{name:'开始分析'}).click()
      const result = await created
      assert.equal(result.status(),202, 'Task Gateway response ' + (await result.text()).slice(0,250))
      const { taskId } = await result.json()
      assert.match(taskId,/^[0-9a-f-]{36}$/)
      fs.writeFileSync('/session/BROWSER-TASK.json',JSON.stringify({taskId,traffic}))
      await page.waitForURL(url => url.searchParams.get('task')===taskId)
      await page.screenshot({ path:output+'/01-task-created.png',fullPage:true })
      return
    }

    const execution = read('CAMPAIGN-EXECUTION.json')
    const review = read('CAMPAIGN-REVIEW.json')
    assert.equal(execution.publication.taskBinding.taskId,task)
    const diagnosis = page.getByRole('heading',{name:'关键指标与证据'})
    await diagnosis.scrollIntoViewIfNeeded()
    await page.screenshot({ path:output+'/02-diagnosis-and-evidence.png',animations:'disabled',timeout:12000 })
    const card=page.locator('[data-proposal-id="'+execution.publication.proposalId+'"]')
    await card.getByRole('status').filter({hasText:'SIMULATED_EXECUTION_RECORDED'}).waitFor()
    const fetchReview = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/synthetic-campaign'))
    await card.getByRole('button',{name:'读取活动复盘'}).click()
    const response = await fetchReview
    assert.equal(response.status(),200)
    const loaded=await response.json()
    assert.equal(loaded.reviewId,review.reviewId)
    await card.getByText(/核销 1 笔/).waitFor()
    await card.getByText('复盘证据与执行轨迹').click()
    await card.getByText(/核销 1 笔/).scrollIntoViewIfNeeded()
    await page.screenshot({ path:output+'/03-campaign-review.png',animations:'disabled',timeout:12000 })
    await page.reload()
    await card.getByRole('status').filter({hasText:'SIMULATED_EXECUTION_RECORDED'}).waitFor()
    assert.equal(traffic.filter(row => row.method==='POST' && row.path.includes('/merchant-agent/')).length,0)
    assert.deepEqual(failures,[])
    fs.writeFileSync('/session/BROWSER-REVIEW.json',JSON.stringify({taskId:task,browser:browser.version(),
         reviewId:review.reviewId,traffic},null,2))
  } finally {
    await browser.close()
  }
}
main().catch(error => { console.error(error.message); process.exitCode=1 })
