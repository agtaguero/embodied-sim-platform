// Run: node --test apps/web/tests/source-files.test.cjs
// Harnesses locate sources by basename (tests/source-files.cjs); keep that contract checked.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const {sourceRoot, sources, resolveImport, sourceSpecifier} = require('./source-files.cjs')

const IMPORT = /(?:\bfrom\s+|\bimport\s*\(\s*|^\s*import\s+)['"]([^'"]+)['"]/gm

test('workbench sources have unique basenames and every relative import resolves', () => {
  const files = sources()
  assert.ok(files.size > 0)
  const unresolved = []
  for (const [name, file] of files) {
    if (!/\.(ts|tsx)$/.test(name)) continue
    for (const match of fs.readFileSync(file, 'utf8').matchAll(IMPORT)) {
      const specifier = match[1]
      if (!specifier.startsWith('.')) continue
      try { resolveImport(name, specifier) } catch (error) { unresolved.push(error.message) }
    }
  }
  assert.deepEqual(unresolved, [])
  assert.ok([...files.values()].every(file => file.startsWith(sourceRoot + path.sep)))
})

test('relative specifiers normalize to the flat key used by harness mocks', () => {
  assert.equal(sourceSpecifier('App.tsx', 'react'), 'react')
  assert.equal(sourceSpecifier('App.tsx', path.relative(path.dirname(sources().get('App.tsx')), sources().get('api.ts')).replace(/\.ts$/, '').replace(/^(?!\.)/, './')), './api')
  assert.throws(() => sourceSpecifier('App.tsx', './missing-module'), /Unresolved import/)
  assert.throws(() => sourceSpecifier('missing.tsx', './api'), /Unknown workbench source/)
})
