#!/usr/bin/env node
// Exercise the actual Vite CSS/module loader and React boundary on an isolated
// loopback fixture. No production login, browser profile or project data is used.
// Run after npm run build, with the same browser environment as scripts/smoke.cjs.
'use strict'
const assert = require('node:assert/strict')
const fs = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const root = path.resolve(__dirname, '../../..')
process.env.PLAYWRIGHT_BROWSERS_PATH ||= path.join(root, '.cache/ms-playwright')
const { chromium } = require('playwright')
const dist = path.join(root, 'apps/web/dist')
const routeHash = '#/data/datasets?return_to=%23%2Fdata%2Fcreate%3Fmethod%3Dvalidation&dataset_id=dataset-gen-test'
const session = { authenticated: true, mode: 'oidc', project: 'fixture' }

async function main() {
  assert.ok(fs.existsSync(path.join(dist, 'index.html')), 'Build the workbench first')
  let scenario
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url, 'http://localhost').pathname
    const send = (status, type, body) => {
      res.writeHead(status, { 'Content-Type': type + '; charset=utf-8', 'Cache-Control': 'no-store' })
      res.end(body)
    }
    if (pathname === '/api/auth/session') {
      scenario.sessionChecks++
      if (scenario.failedAssets && !scenario.restored) {
        scenario.failuresAtRecovery ??= scenario.failedAssets
        if (scenario.mode === 'expired' || (scenario.mode === 'token' && !scenario.loggedIn)) {
          return send(401, 'application/json', '{"detail":"登录已失效"}')
        }
        if (scenario.mode === 'unreachable') return send(503, 'application/json', '{"detail":"fixture unavailable"}')
      }
      return send(
        200,
        'application/json',
        JSON.stringify(scenario.mode === 'token' ? { authenticated: true } : session),
      )
    }
    if (pathname === '/api/auth/login' && scenario.mode === 'token') {
      req.resume()
      scenario.loggedIn = true
      return send(200, 'application/json', '{"authenticated":true}')
    }
    if (pathname.startsWith('/api/')) {
      const body =
        pathname === '/api/overview'
          ? { system: {}, benchmarks: [], runs: [] }
          : { items: [], datasets: [], benchmarks: [], total: 0, page: 1, pages: 1 }
      return send(200, 'application/json', JSON.stringify(body))
    }
    const css = /^\/assets\/downloads-[\w-]+\.css$/.test(pathname)
    const js = /^\/assets\/DataAssetCenter-[\w-]+\.js$/.test(pathname)
    if ((scenario.mode === 'module' ? js : css) && !scenario.restored) {
      scenario.failedAssets++
      scenario.failedPath = pathname
      return send(scenario.mode === 'expired' ? 401 : 404, 'text/plain', 'fixture asset rejected')
    }
    if (pathname === '/' && scenario.mode === 'expired' && scenario.failedAssets && !scenario.restored) {
      return send(200, 'text/html', '<!doctype html><h1>站点登录入口</h1>')
    }
    if (pathname !== '/' && !/^\/assets\/[\w.-]+$/.test(pathname)) return send(404, 'text/plain', 'not found')
    const file = path.join(dist, pathname === '/' ? 'index.html' : pathname)
    if (!fs.existsSync(file)) return send(404, 'text/plain', 'not found')
    const type = pathname.endsWith('.css') ? 'text/css' : pathname.endsWith('.js') ? 'text/javascript' : 'text/html'
    send(200, type, fs.readFileSync(file))
  })
  let browser
  const results = []
  try {
    await new Promise((resolve, reject) => {
      server.once('error', reject)
      server.listen(0, '127.0.0.1', resolve)
    })
    const origin = `http://127.0.0.1:${server.address().port}`
    browser = await chromium.launch(
      process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {},
    )
    for (const mode of ['expired', 'valid', 'unreachable', 'module', 'token']) {
      scenario = { mode, sessionChecks: 0, failedAssets: 0, restored: false }
      const context = await browser.newContext()
      const page = await context.newPage()
      page.setDefaultTimeout(15000)
      const errors = []
      page.on('console', (message) => {
        if (message.type() === 'error') errors.push(message.text())
      })
      page.on('pageerror', (error) => errors.push(error.message))
      await page.goto(origin + '/#/overview/home')
      await page.getByRole('navigation', { name: '主导航', exact: true }).waitFor()
      await page.evaluate((hash) => {
        window.location.hash = hash
      }, routeHash)
      if (mode === 'expired') {
        await page.getByText('请重新登录工作台。', { exact: true }).waitFor()
        assert.equal(await page.getByLabel('访问令牌').count(), 0)
        assert.equal(new URL(page.url()).hash, routeHash)
        await page.getByRole('button', { name: '使用本人账号登录', exact: true }).click()
        await page.getByRole('heading', { name: '站点登录入口' }).waitFor()
        assert.equal(new URL(page.url()).hash, '')
        const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem('sim-platform.auth.return-route')))
        assert.deepEqual(saved, { project: 'fixture', hash: routeHash })
        scenario.restored = true
        // Simulate the existing server login callback returning to the root document.
        await page.goto(origin + '/')
      } else if (mode === 'token') {
        await page.getByLabel('访问令牌', { exact: true }).fill('fixture-token')
        assert.equal(new URL(page.url()).hash, routeHash)
        await page.getByRole('button', { name: '登录', exact: true }).click()
        // React.lazy retains the rejected import after token login remounts the
        // boundary. The intended recovery is an explicit document reload.
        await page.getByRole('heading', { name: '当前页面未能加载', exact: true }).waitFor()
        await page.getByText(/登录仍然有效/).waitFor()
        assert.equal(await page.getByLabel('访问令牌', { exact: true }).count(), 0)
        assert.equal(scenario.failedAssets, 1, 'token login must not silently retry the lazy import')
        assert.equal(new URL(page.url()).hash, routeHash)
        scenario.restored = true
        await page.getByRole('button', { name: '重新加载当前页面', exact: true }).click()
      } else {
        await page.getByRole('heading', { name: '当前页面未能加载', exact: true }).waitFor()
        await page
          .getByText(mode === 'unreachable' ? /无法确认登录状态：fixture unavailable/ : /登录仍然有效/)
          .waitFor()
        assert.equal(new URL(page.url()).hash, routeHash)
        assert.equal(await page.getByRole('button', { name: '使用本人账号登录' }).count(), 0)
        assert.equal(scenario.sessionChecks, 2, 'one initial check and one recovery check, with no retries')
        // A failed modulepreload can be followed by the actual dynamic import
        // before React observes the rejection. Verify that preload on this page.
        if (mode === 'module' && scenario.failuresAtRecovery === 2) {
          const preload = page.locator(`link[rel="modulepreload"][href$="${scenario.failedPath}"]`)
          assert.equal(await preload.count(), 1, 'the same module must have been preloaded')
        } else if (mode === 'module') {
          assert.equal(scenario.failuresAtRecovery, 1, 'one initial load failed')
        }
        scenario.restored = true
        await page.getByRole('button', { name: '重新加载当前页面', exact: true }).click()
      }
      await page.getByRole('heading', { name: '数据集', exact: true }).waitFor()
      assert.equal(new URL(page.url()).hash, routeHash, 'the full query/hash survives recovery')
      assert.equal(await page.getByRole('heading', { name: '当前页面未能加载' }).count(), 0)
      if (mode !== 'module') assert.equal(scenario.failuresAtRecovery, 1, 'one stylesheet load failed')
      assert.equal(scenario.failedAssets, scenario.failuresAtRecovery, 'no retries during recovery')
      assert.ok(
        errors.some((error) =>
          mode === 'module' ? /dynamically imported module/.test(error) : /Unable to preload CSS/.test(error),
        ),
        'the actual Vite loader rejected the asset',
      )
      results.push({
        mode,
        failed_path: scenario.failedPath,
        failed_requests: scenario.failedAssets,
        session_checks: scenario.sessionChecks,
        restored_hash: new URL(page.url()).hash,
      })
      await context.close()
    }
    console.log(JSON.stringify({ result: 'passed', cases: results }, null, 2))
  } finally {
    await browser?.close()
    server.closeAllConnections()
    await new Promise((resolve) => server.close(resolve))
  }
}

main().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
