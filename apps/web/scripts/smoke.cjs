#!/usr/bin/env node
// Browser smoke check: the built workbench, a throwaway data root and token login,
// then every workspace section/view from the live navigation must render.
//
//   npm --prefix apps/web run build && npm --prefix apps/web run smoke
//
// Playwright and its Chromium are supplied by the runner, never by `npm install`.
// Set PLAYWRIGHT_CHROMIUM to a browser binary when the runner keeps it elsewhere,
// and PYTHON to the control-plane interpreter (default: <root>/.venv/bin/python).
'use strict'
const { spawn } = require('node:child_process')
const crypto = require('node:crypto')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const root = path.resolve(__dirname, '../../..')
const timeoutMs = 30000

function playwright() {
  try {
    return require('playwright')
  } catch {
    console.error('smoke: Playwright is not available; install it with a Chromium on the runner (not via npm install).')
    process.exit(2)
  }
}

function startServer(data, token) {
  const python = process.env.PYTHON || path.join(root, '.venv/bin/python')
  const server = spawn(python, ['-m', 'uvicorn', 'local_platform.server:app', '--host', '127.0.0.1', '--port', '0'], {
    cwd: root,
    env: {
      ...process.env,
      SIM_PLATFORM_DATA: data,
      SIM_PLATFORM_AUTH_TOKEN: token,
      PYTHONPATH: root,
      PYTHONDONTWRITEBYTECODE: '1',
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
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
    server.on('exit', (code) => {
      clearTimeout(timer)
      reject(new Error(`server exited (${code}):\n${log}`))
    })
  })
  return { server, ready, log: () => log }
}

function stopServer(server) {
  if (server.exitCode !== null) return Promise.resolve()
  return new Promise((resolve) => {
    const kill = setTimeout(() => server.kill('SIGKILL'), 10000)
    server.once('exit', () => {
      clearTimeout(kill)
      resolve()
    })
    server.kill('SIGTERM')
  })
}

function trackRequests(page) {
  const pending = new Set(),
    observers = new Set()
  const changed = () => observers.forEach((notify) => notify())
  page.on('request', (request) => {
    pending.add(request)
    changed()
  })
  const finished = (request) => {
    pending.delete(request)
    changed()
  }
  page.on('requestfinished', finished)
  page.on('requestfailed', finished)
  return () =>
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
      const deadline = setTimeout(() => finish(new Error('workspace requests did not settle')), timeoutMs)
      observers.add(check)
      check()
    })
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
  await waitForIdle()
}

async function main() {
  if (!fs.existsSync(path.join(root, 'apps/web/dist/index.html'))) {
    console.error('smoke: build the frontend first (npm --prefix apps/web run build).')
    process.exit(2)
  }
  const { chromium } = playwright()
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'sim-platform-smoke-'))
  const token = crypto.randomBytes(32).toString('base64url')
  const { server, ready, log } = startServer(data, token)
  let browser
  const failures = []
  try {
    const base = await ready
    browser = await chromium.launch(
      process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {},
    )
    const page = await browser.newPage()
    const waitForIdle = trackRequests(page)
    let location = 'login'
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
    console.log(`smoke: ${views.length} views checked`)
  } catch (error) {
    failures.push(String(error && error.stack ? error.stack : error))
  } finally {
    await browser?.close()
    await stopServer(server)
    fs.rmSync(data, { recursive: true, force: true })
  }
  if (failures.length) {
    console.error('smoke failed:\n' + failures.join('\n'))
    if (process.env.SMOKE_SERVER_LOG) console.error(log())
    process.exit(1)
  }
}

module.exports = { trackRequests, waitForWorkspace }
if (require.main === module) void main()
