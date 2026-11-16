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
    env: { ...process.env, SIM_PLATFORM_DATA: data, SIM_PLATFORM_AUTH_TOKEN: token, PYTHONDONTWRITEBYTECODE: '1' },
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
    await page.locator('main h1').waitFor({ timeout: timeoutMs })

    const views = []
    const sections = await page.$$eval('a[href^="#/"]', (links) => [
      ...new Set(links.map((link) => link.getAttribute('href')).filter((href) => /^#\/[a-z]+\/[a-z]+$/.test(href))),
    ])
    for (const href of sections) {
      await page.evaluate((value) => (window.location.hash = value), href)
      await page.locator('main h1').waitFor({ timeout: timeoutMs })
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
      await page.waitForLoadState('networkidle')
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

void main()
