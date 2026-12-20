const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { catalogResponse, freezePlan } = require('../scripts/synthesis-integration.cjs')

function get(path, body) {
  return {
    request: () => ({ method: () => 'GET' }),
    url: () => 'http://127.0.0.1/api/' + path,
    ok: () => true,
    json: async () => body,
  }
}

test('catalog reader waits for a usable snapshot and ignores revision-only replies', async () => {
  const snapshot = (body) => catalogResponse(get('generation-recipes?background=true', body))
  assert.equal(await snapshot({ catalog_status: { state: 'loading' }, items: [] }), false)
  assert.equal(await snapshot({ unchanged: true }), false)
  assert.equal(await snapshot({ items: [{ id: 'first' }] }), true)
  assert.equal(await snapshot({ catalog_status: { state: 'error' }, items: [] }), true)
})

test('synchronous plans require no follow-up browser read', async () => {
  const page = new EventEmitter()
  const plan = { id: 'plan', status: 'READY' }
  assert.equal(await freezePlan(page, null, async () => plan), plan)
  assert.equal(page.listenerCount('response'), 0)
})

test('bind early and polled browser replies to the submitted check and plan', async () => {
  const page = new EventEmitter()
  const initial = { id: 'mine', kind: 'generation_plan_check', status: 'queued' }
  const complete = { ...initial, status: 'succeeded', plan_id: 'frozen' }
  const plan = { id: 'frozen', status: 'READY' }
  const locator = {
    or: () => locator,
    first: () => locator,
    filter: () => locator,
    waitFor: async () => {},
  }
  const form = { locator: () => locator, getByRole: () => locator }
  const check = (value) =>
    freezePlan(page, form, async () => {
      page.emit('response', get('generation-plan-checks/mine', initial))
      page.emit('response', get('generation-plan-checks/mine', value))
      page.emit('response', get('generation-plans/frozen', plan))
      page.emit('response', get('generation-plan-checks/other', { id: 'other', status: 'failed' }))
      return initial
    })
  assert.equal(await check(complete), plan)
  await assert.rejects(check({ ...complete, id: 'other' }), assert.AssertionError)
  await assert.rejects(check({ ...complete, plan_id: 'unrelated' }), /successful browser read/)
  await assert.rejects(check({ ...initial, status: 'failed', error: 'insufficient space' }), /insufficient space/)
  assert.equal(page.listenerCount('response'), 0)
})
