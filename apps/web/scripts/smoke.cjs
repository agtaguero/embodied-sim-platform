#!/usr/bin/env node
// Browser smoke check: the built workbench, a throwaway data root and token login,
// then every workspace section/view from the live navigation must render.
//
//   npm --prefix apps/web run build && npm --prefix apps/web run smoke
//
// The CI bootstrap installs the project's locked Chromium headless shell.
// Set PLAYWRIGHT_CHROMIUM to a browser binary when the runner keeps it elsewhere,
// and PYTHON to the control-plane interpreter (default: <root>/.venv/bin/python).
'use strict'
const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const crypto = require('node:crypto')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const root = path.resolve(__dirname, '../../..')
const timeoutMs = 30000
process.env.PLAYWRIGHT_BROWSERS_PATH ||= path.join(root, '.cache/ms-playwright')

function startServer(data, token) {
  const python = process.env.PYTHON || path.join(root, '.venv/bin/python')
  // Cancel a hung request before the outer 10s kill so lifespan can reap catalog workers.
  const server = spawn(
    python,
    [
      '-m',
      'uvicorn',
      'local_platform.server:app',
      '--host',
      '127.0.0.1',
      '--port',
      '0',
      '--timeout-graceful-shutdown',
      '2',
    ],
    {
      cwd: root,
      env: {
        ...process.env,
        SIM_PLATFORM_DATA: data,
        SIM_PLATFORM_AUTH_TOKEN: token,
        PYTHONPATH: root,
        PYTHONDONTWRITEBYTECODE: '1',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  )
  let log = ''
  const ready = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('server did not start:\n' + log)), timeoutMs)
    const read = (chunk) => {
      log += chunk
      const match = /Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/.exec(log)
      if (match && log.includes('Application startup complete')) {
        clearTimeout(timer)
        resolve(match[1])
      }
    }
    server.stdout.on('data', read)
    server.stderr.on('data', read)
    server.once('error', (error) => {
      clearTimeout(timer)
      reject(error)
    })
    server.on('exit', (code) => {
      clearTimeout(timer)
      reject(new Error(`server exited (${code}):\n${log}`))
    })
  })
  return { server, ready, log: () => log }
}

function stopServer(server) {
  if (server.exitCode !== null || server.signalCode !== null || server.pid === undefined) return Promise.resolve()
  return new Promise((resolve) => {
    const kill = setTimeout(() => server.kill('SIGKILL'), 10000)
    server.once('exit', () => {
      clearTimeout(kill)
      resolve()
    })
    server.kill('SIGTERM')
  })
}

function diagnosticUrl(raw) {
  const url = new URL(raw)
  url.username = ''
  url.password = ''
  for (const key of url.searchParams.keys()) {
    if (/token|cookie|authorization|secret|password/i.test(key)) url.searchParams.set(key, '[redacted]')
  }
  return url.href
}

function trackRequests(page) {
  const pending = new Map(),
    observers = new Set(),
    recent = []
  const changed = () => observers.forEach((notify) => notify())
  page.on('request', (request) => {
    pending.set(request, { method: request.method(), url: diagnosticUrl(request.url()), started: Date.now() })
    changed()
  })
  const finished = (request) => {
    const value = pending.get(request)
    if (value) {
      recent.push({ ...value, duration_ms: Date.now() - value.started })
      if (recent.length > 100) recent.shift()
    }
    pending.delete(request)
    changed()
  }
  page.on('requestfinished', finished)
  page.on('requestfailed', finished)
  const diagnostics = () => ({
    pending: [...pending.values()].map((value) => ({ ...value, duration_ms: Date.now() - value.started })),
    recent,
  })
  const wait = (location) =>
    new Promise((resolve, reject) => {
      let quiet
      const finish = (error) => {
        clearTimeout(quiet)
        clearTimeout(deadline)
        observers.delete(check)
        if (error) reject(error)
        else resolve()
      }
      const check = () => {
        clearTimeout(quiet)
        if (!pending.size) quiet = setTimeout(() => finish(), 500)
      }
      const deadline = setTimeout(
        () => finish(new Error(`workspace requests did not settle at ${location}: ${JSON.stringify(diagnostics())}`)),
        timeoutMs,
      )
      observers.add(check)
      check()
    })
  wait.diagnostics = diagnostics
  return wait
}

async function waitForWorkspace(page, href, waitForIdle) {
  // A hash assignment is not a document navigation. Wait for React to commit
  // the matching active view before sampling its navigation or heading.
  await page.waitForFunction(
    (expected) => {
      if (window.location.hash !== expected) return false
      const navigation = document.querySelector('nav.workspace-subnav') || document
      return [...navigation.querySelectorAll('a[aria-current="page"]')].some(
        (link) => link.getAttribute('href')?.split('?')[0] === expected,
      )
    },
    href,
    { timeout: timeoutMs },
  )
  // The shell and its heading can render before the requested lazy section.
  await page.locator('main .loading-surface:visible').waitFor({ state: 'hidden', timeout: timeoutMs })
  // Track each SPA visit rather than reuse the document's earlier networkidle event.
  await waitForIdle(href)
}

async function checkExecutionResources(page, base) {
  await page.evaluate(() => (window.location.hash = '#/system/capacity'))
  const maintenance = page.getByRole('link', { name: '本机维护', exact: true })
  await maintenance.waitFor()
  assert.equal(await page.getByLabel('Python 解释器路径').count(), 0)
  await maintenance.click()
  await page.getByLabel('运行时', { exact: true }).selectOption('libero')
  await page.getByLabel('Python 解释器路径').waitFor()
  assert.equal(await page.getByLabel('源码目录', { exact: true }).count(), 1)
  await page.getByRole('link', { name: '调度预算', exact: true }).click()
  await page.getByRole('button', { name: '保存容量', exact: true }).waitFor()

  const response = await page.request.get(base + '/api/benchmark-resources/libero?page_size=1')
  assert.ok(response.ok())
  const [task] = (await response.json()).items
  await page.evaluate((nativeID) => {
    window.location.hash = '#/system/checks?' + new URLSearchParams({ benchmark: 'libero', task: nativeID })
  }, task.native_id)
  await page.getByRole('button', { name: '启动诊断试跑' }).waitFor()
  assert.equal(new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('id'), task.id)
  await page.getByRole('button', { name: '运行 1 步原生预览' }).waitFor()
  assert.equal(await page.getByRole('button', { name: /运行\s*全部任务/ }).count(), 0)
  await page.getByRole('link', { name: '返回任务目录' }).click()
  await page.getByRole('link', { name: '整套检查', exact: true }).click()
  await page.getByRole('heading', { name: '新建整套检查' }).waitFor()
  assert.equal(new URLSearchParams(new URL(page.url()).hash.split('?')[1]).get('benchmark'), 'libero')
  await page.getByRole('button', { name: /运行\s*全部任务/ }).waitFor()
  assert.equal(await page.getByRole('button', { name: '启动诊断试跑' }).count(), 0)
  await page.evaluate(() => (window.location.hash = '#/runs/batches'))
  await page.getByRole('heading', { name: '运行记录', exact: true }).waitFor()
  assert.equal(new URL(page.url()).hash, '#/runs/history')
  const history = await page.request.get(base + '/api/runs?group_batches=true')
  assert.ok(history.ok())
  assert.ok(Array.isArray((await history.json()).items))
}

async function checkAssetSceneFlow(page) {
  await page.evaluate(() => (window.location.hash = '#/resources/assets'))
  const addAsset = page.getByRole('button', { name: '添加资产', exact: true })
  await addAsset.waitFor()
  assert.deepEqual(await page.locator('.workspace-subnav a').allTextContents(), [
    '资产库',
    '场景库',
    '任务与实例',
    'Benchmark 目录',
  ])
  await addAsset.click()
  const name = '光栅 · 工位C'
  await page.getByLabel('名称', { exact: true }).fill(name)
  await page.getByRole('button', { name: '保存登记' }).click()
  await page.getByRole('region', { name: '资源详情' }).getByRole('heading', { name, exact: true }).waitFor()
  await page.getByRole('button', { name: /返回资产库/ }).click()
  const card = page.getByRole('article', { name: name + '能力卡片', exact: true })
  const displayed = await card.locator('.asset-capability-title strong').innerText()
  assert.equal(displayed, name)
  await page.getByLabel('搜索名称与说明').fill(displayed)
  const [response] = await Promise.all([
    page.waitForResponse((r) => new URL(r.url()).searchParams.get('query') === displayed),
    page.getByRole('button', { name: '查询', exact: true }).click(),
  ])
  const { items } = await response.json()
  assert.deepEqual(
    items.map((item) => item.name),
    [name],
  )
  const { kind, resource_id, version_id, content_sha256 } = items[0]
  const reference = { kind, resource_id, version_id, content_sha256 }
  const drawer = page.getByRole('complementary', { name: '所选资产' })
  const selectDestination = async () => {
    await card.getByRole('button').first().click()
    await drawer.getByRole('button', { name: '加入场景', exact: true }).click()
  }
  const saveScene = async (pathname) => {
    const [saved] = await Promise.all([
      page.waitForResponse((r) => new URL(r.url()).pathname === pathname && r.request().method() === 'POST'),
      page.getByLabel('保存场景新版本', { exact: true }).click(),
    ])
    assert.ok(saved.ok(), await saved.text())
    const result = await saved.json()
    await page.waitForURL((url) => url.hash.includes(result.version_id))
    return result
  }
  await selectDestination()
  await drawer.getByRole('button', { name: '新建场景草稿', exact: true }).click()
  await page.getByLabel('场景名称').fill('光栅工位')
  const first = await saveScene('/api/resources')
  assert.deepEqual(
    first.data.objects.map((node) => node.asset),
    [reference],
  )

  await page.getByRole('button', { name: '场景库', exact: true }).click()
  await page.getByRole('link', { name: '资产库', exact: true }).click()
  await selectDestination()
  await drawer.getByLabel('已有场景').selectOption(first.version_id)
  await drawer.getByRole('button', { name: '加入所选场景草稿' }).click()
  const second = await saveScene('/api/resources/' + first.resource_id + '/versions')
  assert.equal(second.revision, 2)
  assert.deepEqual(
    second.data.objects.map((node) => node.asset),
    [reference, reference],
  )
  assert.equal(new Set(second.data.objects.map((node) => node.node_id)).size, 2)
  await page.getByRole('button', { name: '添加资产', exact: true }).click()
  const picker = page.getByRole('region', { name: '选择要加入场景的资产' })
  await picker.getByLabel('搜索场景资产').fill(name)
  const add = picker.getByRole('button', { name: '加入场景 ' + name + ' v1', exact: true })
  await add.click()
  await add.click()
  assert.equal(await picker.isVisible(), true)
  const inspector = page.getByRole('complementary', { name: '属性面板' })
  await inspector.getByText('节点属性，object_4', { exact: true }).waitFor()
  await inspector.getByText(/缺少模型|需要适配/).waitFor()
  assert.equal(await inspector.getByRole('link', { name: '打开固定版本预览' }).getAttribute('target'), '_blank')
  const x = inspector.getByLabel('节点位置 (m) X', { exact: true }),
    yaw = inspector.getByLabel('节点旋转 XYZ (度) Z', { exact: true })
  await x.fill('0.42')
  await yaw.fill('45')
  await page.getByLabel('撤销位姿', { exact: true }).click()
  await page.waitForFunction(() => Number(document.querySelector('[aria-label="节点旋转 XYZ (度) Z"]').value) === 0)
  assert.equal(Number(await x.inputValue()), 0.42)
  await page.getByLabel('撤销位姿', { exact: true }).click()
  await page.waitForFunction(() => Number(document.querySelector('[aria-label="节点位置 (m) X"]').value) === 0)
  await picker.getByRole('button', { name: '收起资产选择' }).click()
  await page.getByRole('button', { name: '选择节点 object_4', exact: true }).click()
  assert.equal(await page.getByLabel('聚焦选中对象').isEnabled(), true)
  await saveScene('/api/resources/' + first.resource_id + '/versions')
}

async function checkTeleopCapture(page) {
  await page.evaluate(() => (window.location.hash = '#/data/create'))
  await page.getByRole('link', { name: '遥操采集', exact: true }).click()
  const capture = page.getByRole('heading', { name: '遥操采集', exact: true })
  await capture.waitFor()
  assert.equal(await page.getByRole('navigation', { name: '辅助导航' }).getByText(/采集/).count(), 0)
  const recipe = 'maniskill.PickCube-v1.capture.v1'
  await page.evaluate((id) => (window.location.hash = '#/capture/live?recipe=' + id), recipe)
  await page.waitForFunction((id) => {
    const target = new URLSearchParams(location.hash.split('?')[1])
    return (
      location.hash.startsWith('#/data/create?') && target.get('recipe') === id && target.get('method') === 'teleop'
    )
  }, recipe)
  await page.waitForFunction(
    (id) => Array.from(document.querySelectorAll('select')).some((el) => el.value === id),
    recipe,
  )
  await page.getByRole('link', { name: '返回新建生成' }).click()
  await page.getByRole('heading', { name: '配方生成' }).waitFor()
}

async function checkRecipeControls(page) {
  const path = '**/api/generation-recipes?**'
  let catalog
  await page.route(path, async (route) => {
    if (!catalog) {
      const response = await route.fetch()
      assert.ok(response.ok())
      catalog = await response.json()
    }
    const retry = new URL(route.request().url()).searchParams.has('refresh')
    await route.fulfill({
      json: {
        ...catalog,
        catalog_status: {
          ...catalog.catalog_status,
          state: retry ? 'ready' : 'error',
          refreshing: false,
          error: retry ? null : '/cache/' + 'a'.repeat(250),
        },
      },
    })
  })
  try {
    await page.evaluate(() => (window.location.hash = '#/data/create'))
    const form = page.locator('#generation-recipe-entry')
    const alert = form.getByRole('alert')
    const benchmark = form
      .locator('label')
      .filter({ hasText: /^任务目录/ })
      .locator('select')
    const task = form.getByLabel('目标任务')
    await alert.waitFor()
    await benchmark.selectOption('maniskill')
    await task.selectOption('PickCube-v1')
    const next = form.getByRole('button', { name: '下一步', exact: true })
    const retry = alert.getByRole('button', { name: '重试' })
    for (const width of [360, 390]) {
      await page.setViewportSize({ width, height: 840 })
      for (const select of [benchmark, task]) {
        assert.ok(
          await select.evaluate(
            (el) => getComputedStyle(el).backgroundImage !== 'none' || getComputedStyle(el).appearance !== 'none',
          ),
        )
      }
      for (const control of [benchmark, task, retry, next]) {
        await control.evaluate((el) => el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' }))
        const bounds = await control.evaluate((el) => {
          const rect = el.getBoundingClientRect()
          const panel = el.closest('#generation-recipe-entry').getBoundingClientRect()
          return {
            width: el.clientWidth,
            height: el.clientHeight,
            inside: rect.left >= panel.left && rect.right <= panel.right && rect.right <= window.innerWidth,
          }
        })
        assert.ok(bounds.inside, `${width}px: clipped ${await control.evaluate((el) => el.outerHTML.slice(0, 120))}`)
        for (const x of [2, bounds.width - 2]) {
          await control.click({ trial: true, position: { x, y: bounds.height / 2 } })
        }
      }
    }
    await retry.click()
    await alert.waitFor({ state: 'hidden' })
    await next.click()
    await form.getByLabel('执行用途').waitFor()
  } finally {
    await page.unroute(path)
  }
}

async function main() {
  if (!fs.existsSync(path.join(root, 'apps/web/dist/index.html'))) {
    console.error('smoke: build the frontend first (npm --prefix apps/web run build).')
    process.exit(2)
  }
  const { chromium } = require('playwright')
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'sim-platform-smoke-'))
  const token = crypto.randomBytes(32).toString('base64url')
  const { server, ready, log } = startServer(data, token)
  let browser, page, waitForIdle
  let location = 'startup'
  const failures = []
  try {
    const base = await ready
    browser = await chromium.launch(
      process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {},
    )
    page = await browser.newPage()
    waitForIdle = trackRequests(page)
    location = 'login'
    page.on('pageerror', (error) => failures.push(`${location}: page error: ${error.message}`))
    page.on('console', (message) => {
      if (message.type() === 'error') failures.push(`${location}: console error: ${message.text()}`)
    })
    page.on('response', (response) => {
      if (response.url().startsWith(base + '/api/') && response.status() >= 500)
        failures.push(`${location}: ${response.status()} ${response.url().slice(base.length)}`)
    })

    await page.goto(base + '/', { waitUntil: 'networkidle' })
    await page.getByLabel('访问令牌').fill(token)
    await page.getByRole('button', { name: /登录/ }).click()
    await page.getByRole('navigation', { name: '主导航', exact: true }).waitFor({ timeout: timeoutMs })

    const views = []
    const sections = await page.$$eval('a[href^="#/"]', (links) => [
      ...new Set(links.map((link) => link.getAttribute('href')).filter((href) => /^#\/[a-z]+\/[a-z]+$/.test(href))),
    ])
    for (const href of sections) {
      location = href
      await page.evaluate((value) => (window.location.hash = value), href)
      await waitForWorkspace(page, href, waitForIdle)
      const items = await page.$$eval('nav.workspace-subnav a', (links) =>
        links.map((link) => ({ href: link.getAttribute('href'), label: link.textContent.trim() })),
      )
      if (!items.length) views.push({ href, label: null })
      for (const item of items) {
        const clean = /^#\/[a-z]+\/[a-z]+/.exec(item.href || '')?.[0]
        if (clean && !views.some((view) => view.href === clean)) views.push({ href: clean, label: item.label })
      }
    }
    if (!views.length) failures.push('navigation exposed no workspace views')
    for (const view of views) {
      location = view.href
      await page.evaluate((value) => (window.location.hash = value), view.href)
      await waitForWorkspace(page, view.href, waitForIdle)
      const heading = (await page.locator('main h1').first().textContent({ timeout: timeoutMs })).trim()
      if (view.label && heading !== view.label) failures.push(`${view.href}: heading "${heading}" != "${view.label}"`)
      console.log(`ok ${view.href} ${heading}`)
    }
    location = 'execution resources, diagnostic task and batch entry points'
    await checkExecutionResources(page, base)
    location = 'asset library and scene drafts'
    await checkAssetSceneFlow(page)
    location = 'recipe controls'
    await checkRecipeControls(page)
    location = 'teleoperation capture and bookmarked task'
    await checkTeleopCapture(page)
    console.log(
      `smoke: ${views.length} views, execution resources, diagnostic entries, asset search, scene drafts, mobile recipe controls and teleoperation capture checked`,
    )
  } catch (error) {
    failures.push(`${location}: ${String(error && error.stack ? error.stack : error)}`)
  } finally {
    if (page && failures.length) {
      try {
        const artifacts = fs.mkdtempSync(path.join(os.tmpdir(), 'sim-platform-smoke-failure-'))
        fs.writeFileSync(
          path.join(artifacts, 'requests.json'),
          JSON.stringify({ location, ...waitForIdle?.diagnostics() }, null, 2) + '\n',
        )
        const html = await page.locator('html').evaluate(
          (element) => {
            const copy = element.cloneNode(true)
            copy.querySelectorAll('input[type="password"]').forEach((input) => input.removeAttribute('value'))
            return '<!doctype html>\n' + copy.outerHTML
          },
          undefined,
          { timeout: 5000 },
        )
        fs.writeFileSync(path.join(artifacts, 'page.html'), html)
        await page.screenshot({
          path: path.join(artifacts, 'page.png'),
          fullPage: true,
          mask: [page.locator('input[type="password"]')],
          timeout: 5000,
        })
        console.error(`smoke: failure artifacts ${artifacts}`)
      } catch (captureError) {
        console.error(`smoke: could not capture failed page: ${captureError}`)
      }
    }
    try {
      await browser?.close()
    } finally {
      await stopServer(server)
      fs.rmSync(data, { recursive: true, force: true })
    }
  }
  if (failures.length) {
    console.error('smoke failed:\n' + failures.join('\n'))
    if (process.env.SMOKE_SERVER_LOG) console.error(log())
    process.exit(1)
  }
}

module.exports = { diagnosticUrl, trackRequests, waitForWorkspace, startServer, stopServer }
if (require.main === module) void main()
