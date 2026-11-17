// Run: node --test apps/web/tests/resource-pages.test.cjs
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const vm = require('node:vm')
const ts = require('../node_modules/typescript')
const mod = {exports: {}}
const code = ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('resource-pages.ts'), 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
}).outputText
vm.runInNewContext(code, {module: mod, exports: mod.exports, Error, Number, Set}, {filename: 'resource-pages.ts'})
const {loadAllResourcePages} = mod.exports
const rows = (from, count) => Array.from({length: count}, (_, i) => ({resource_id: `r${from + i}`}))
const pages = (...results) => {
  const requested = []
  return {requested, fetch: async page => { requested.push(page); return results[page - 1] }}
}

test('reads every page of a stable listing in order', async () => {
  const source = pages({items: rows(0, 100), total: 150, page: 1, total_pages: 2}, {items: rows(100, 50), total: 150, page: 2, total_pages: 2})
  const items = await loadAllResourcePages(source.fetch)
  assert.deepEqual(source.requested, [1, 2])
  assert.equal(items.length, 150)
  assert.equal(items[149].resource_id, 'r149')
})

test('an empty listing needs no further page', async () => {
  const source = pages({items: [], total: 0, page: 1, total_pages: 0})
  assert.equal((await loadAllResourcePages(source.fetch)).length, 0)
  assert.deepEqual(source.requested, [1])
})

for (const [name, second] of [
  ['a record created between pages shifts a duplicate in', {items: [{resource_id: 'r99'}, ...rows(100, 50)], total: 151, page: 2, total_pages: 2}],
  ['a duplicate with an unchanged total', {items: [{resource_id: 'r99'}, ...rows(101, 49)], total: 150, page: 2, total_pages: 2}],
  ['a record deleted between pages drops one', {items: rows(101, 49), total: 150, page: 2, total_pages: 2}],
  ['a page other than the one requested', {items: rows(100, 50), total: 150, page: 1, total_pages: 2}],
]) test(`${name} fails instead of returning a wrong list`, async () => {
  const source = pages({items: rows(0, 100), total: 150, page: 1, total_pages: 2}, second)
  await assert.rejects(loadAllResourcePages(source.fetch), /资源列表在读取期间发生变化/)
})
