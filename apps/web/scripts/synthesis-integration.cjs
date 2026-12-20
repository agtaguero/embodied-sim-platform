// Run against an isolated, built workbench with the real native runtimes.
// Usage: node synthesis-integration.cjs <local-origin> <token-file> <recipe-id> [episode-count]
// Playwright is provided by the runner, as in smoke.cjs.
'use strict'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { execFileSync } = require('node:child_process')

const methods = {
  SCRIPT_PLANNER: '脚本／运动规划',
  POLICY_ROLLOUT: '专家策略',
  DEMO_AUGMENT: '示范扩增',
  SOURCE_REPLAY: '示范重放',
}
const timeout = 15 * 60 * 1000

async function catalogResponse(response) {
  if (new URL(response.url()).pathname !== '/api/generation-recipes' || response.request().method() !== 'GET')
    return false
  if (!response.ok()) return true
  const value = await response.json()
  return !value.unchanged && (value.items?.length > 0 || value.catalog_status?.state !== 'loading')
}

async function freezePlan(page, form, submit) {
  // A fast check can finish before Playwright has read the original POST body.
  const reads = new Map()
  const observe = (r) => {
    const path = new URL(r.url()).pathname
    if (r.request().method() === 'GET' && /^\/api\/generation-(plans|plan-checks)\//.test(path)) reads.set(path, r)
  }
  const read = async (path, id) => {
    const response = reads.get(path + encodeURIComponent(id))
    assert.ok(response?.ok(), 'Expected a successful browser read of ' + path + id)
    const value = await response.json()
    assert.equal(value.id, id)
    return value
  }
  page.on('response', observe)
  try {
    const result = await submit('/api/generation-plans', '检查并冻结计划')
    if (result.kind !== 'generation_plan_check') return result
    await form
      .locator('.generation-plan-status')
      .or(form.getByRole('status').filter({ hasText: /校验已结束|重读原校验/ }))
      .first()
      .waitFor({ timeout })
    const check = await read('/api/generation-plan-checks/', result.id)
    assert.equal(check.kind, 'generation_plan_check')
    assert.equal(check.status, 'succeeded', check.error)
    assert.ok(check.plan_id)
    return await read('/api/generation-plans/', check.plan_id)
  } finally {
    page.off('response', observe)
  }
}

async function run(origin, tokenFile, recipeId, count = '1') {
  process.env.PLAYWRIGHT_BROWSERS_PATH ||= path.resolve(__dirname, '../../../.cache/ms-playwright')
  const { chromium } = require('playwright')
  const target = Number(count)
  assert.ok(Number.isInteger(target) && target >= 1 && target <= 1000, 'Invalid target episode count')
  const url = new URL(origin)
  assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname), 'Use the local integration instance')
  assert.equal(url.protocol, 'http:')
  const browser = await chromium.launch({
    ...(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {}),
  })
  try {
    const page = await browser.newPage({ acceptDownloads: true })
    page.setDefaultTimeout(60000)
    const errors = []
    page.on('pageerror', (error) => errors.push(error.message))
    await page.goto(url.origin + '/#/data/create')
    await page.getByLabel('访问令牌').fill(fs.readFileSync(tokenFile, 'utf8').trim())
    const response = (path, method) =>
      page.waitForResponse((r) => new URL(r.url()).pathname === path && r.request().method() === method, { timeout })
    const [catalog] = await Promise.all([
      page.waitForResponse(catalogResponse, { timeout }),
      page.getByRole('button', { name: /登录/ }).click(),
    ])
    assert.ok(catalog.ok(), 'Generation catalog failed with HTTP ' + catalog.status())
    const recipe = (await catalog.json()).items.find((item) => item.id === recipeId)
    assert.ok(recipe, 'Recipe must exist in the served catalog')
    const form = page.locator('#generation-recipe-entry')
    const next = form.getByRole('button', { name: '下一步', exact: true })
    await form
      .locator('label')
      .filter({ hasText: /^任务目录/ })
      .locator('select')
      .selectOption(recipe.benchmark_id)
    await form.getByLabel('目标任务').selectOption(recipe.task_id)
    await next.click()
    await form.getByLabel('执行用途').selectOption('NATIVE_VALIDATION')
    await form.getByRole('button', { name: new RegExp(methods[recipe.method]) }).click()
    await form.getByLabel('后端配方').selectOption(recipe.id)
    if (recipe.source_kind === 'official') assert.equal(await form.getByLabel('源示范数据集').count(), 0)
    await form.getByLabel('目标合格轨迹').fill(String(target))
    await form
      .getByLabel('最多尝试候选')
      .fill(
        String(
          Math.min(
            Math.max(target, 8),
            recipe.method === 'SOURCE_REPLAY' ? (recipe.source_episode_count ?? 10000) : 10000,
          ),
        ),
      )
    await next.click()
    async function submit(path, name) {
      const [r] = await Promise.all([response(path, 'POST'), page.getByRole('button', { name, exact: true }).click()])
      const result = await r.json()
      assert.ok(r.ok(), JSON.stringify(result.detail))
      return result
    }
    const plan = await freezePlan(page, form, submit)
    assert.equal(plan.status, 'READY', JSON.stringify(plan.reasons))
    assert.equal(plan.recipe.id, recipe.id)
    await next.click()
    const job = await submit('/api/generations', '开始原生验收')
    assert.equal(job.plan_id, plan.id)
    await page.waitForURL((u) => u.hash.includes('job_id=' + job.id))
    await page.getByRole('button', { name: '运行日志' }).click()
    await page.waitForFunction(
      () => {
        const text = document.querySelector('[aria-label="生成日志"]')?.textContent
        return text?.startsWith('[')
      },
      undefined,
      { timeout },
    )
    await page.getByRole('button', { name: '任务概况与产物' }).click()
    let intermediate = null
    if (target > 1) {
      const observed = await page.waitForFunction(
        (goal) => {
          const value = document.querySelector('progress[aria-label="合格轨迹产出进度"]')?.value
          return value > 0 && value < goal ? value : false
        },
        target,
        { timeout },
      )
      intermediate = await observed.jsonValue()
    }
    const validate = '官方导出、读回并登记验收'
    await page.getByRole('button', { name: validate }).waitFor({ timeout })
    const progress = page.getByRole('progressbar', { name: '合格轨迹产出进度' })
    assert.equal(await progress.getAttribute('value'), String(target))
    await submit('/api/generations/' + job.id + '/validation', validate)
    await page.getByText(`已登记 ${target} / ${target} 条成功轨迹证据`, { exact: false }).waitFor({ timeout })
    await page.getByRole('button', { name: '查看发布数据' }).click()
    const datasetId = 'dataset-' + job.id
    await page.waitForURL((u) => u.hash.includes('dataset_id=' + datasetId))
    await page.getByText('查看数据字段、单位与执行来源', { exact: true }).click()
    const camera = page.locator('label').filter({ hasText: /^相机/ }).locator('select')
    if (await camera.locator('option').count()) {
      const image = page.getByRole('img', { name: /真实轨迹/ })
      await page.waitForFunction(() => document.querySelector('.generation-player img')?.naturalWidth > 0)
      await page.getByLabel('轨迹帧').press('ArrowRight')
      await image.waitFor()
      assert.ok((await image.getAttribute('src')).includes('index=1'))
      await page.waitForFunction(() => {
        const image = document.querySelector('.generation-player img')
        return image?.complete && image.naturalWidth > 0 && image.currentSrc.includes('index=1')
      })
    } else {
      await page.getByText(/帧非图像观测/).waitFor()
    }
    await page.getByText('训练格式导出', { exact: true }).click()
    await page.locator('label').filter({ hasText: /^格式/ }).locator('select').selectOption('lerobot_v3')
    const exported = await submit('/api/datasets/' + datasetId + '/exports', '生成导出文件')
    const link = page.getByRole('link', { name: '流式下载刚生成的文件', exact: true })
    assert.equal(await link.getAttribute('href'), exported.download_url)
    const [download] = await Promise.all([page.waitForEvent('download', { timeout }), link.click()])
    assert.equal(await download.failure(), null)
    const file = await download.path()
    assert.equal(fs.statSync(file).size, exported.size_bytes)
    assert.equal(exported.verification.verified, true)
    const contents = JSON.parse(
      execFileSync(
        process.env.PYTHON || 'python3',
        [
          '-c',
          `
import json, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    info = json.loads(archive.read("meta/info.json"))
    print(json.dumps({
        "damaged": archive.testzip(),
        "episodes": info["total_episodes"],
        "frames": info["total_frames"],
        "data_files": sum(n.startswith("data/") and n.endswith(".parquet") for n in archive.namelist()),
    }))
`,
          file,
        ],
        { encoding: 'utf8' },
      ),
    )
    assert.equal(contents.damaged, null)
    assert.equal(contents.episodes, target)
    assert.equal(contents.episodes, exported.verification.episodes)
    assert.equal(contents.frames, exported.verification.frames)
    assert.ok(contents.frames > 0 && contents.data_files > 0)
    assert.deepEqual(errors, [])
    console.log(
      JSON.stringify({
        recipe: recipe.id,
        plan: plan.id,
        job: job.id,
        dataset: datasetId,
        episodes: contents.episodes,
        frames: contents.frames,
        intermediate_progress: intermediate,
        export_bytes: fs.statSync(file).size,
      }),
    )
  } finally {
    await browser.close()
  }
}
module.exports = { catalogResponse, freezePlan }
if (require.main === module) {
  run(...process.argv.slice(2)).catch((error) => {
    console.error(error.message)
    process.exitCode = 1
  })
}
