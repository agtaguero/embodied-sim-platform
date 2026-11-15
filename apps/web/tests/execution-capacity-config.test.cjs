const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const ts = require('../node_modules/typescript')
const holder = {exports: {}}
const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/features/runs/executionCapacityConfig.ts'), 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022},
}).outputText
vm.runInNewContext(code, {module: holder, exports: holder.exports})
const parse = value => JSON.parse(JSON.stringify(holder.exports.parseCapacityDraft(value)))
const draft = {cpuSlots: '8', gpuDevices: '0, 1, 2, 3', gpuMinFreeMemoryMiB: '512'}

test('capacity form submits arbitrary positive CPU budget and N GPUs with explicit memory threshold', () => {
  assert.deepEqual(parse(draft), {cpu_slots: 8, gpu_devices: [0, 1, 2, 3], gpu_min_free_memory_mib: 512})
  assert.deepEqual(parse({...draft, gpuDevices: 'GPU-abcd，GPU-1234', gpuMinFreeMemoryMiB: '0'}), {
    cpu_slots: 8, gpu_devices: ['GPU-abcd', 'GPU-1234'], gpu_min_free_memory_mib: 0,
  })
  assert.deepEqual(parse({...draft, gpuDevices: ''}).gpu_devices, [])
})

test('capacity form never coerces invalid or lossy integer values into a submission', () => {
  for (const field of ['cpuSlots', 'gpuMinFreeMemoryMiB']) {
    for (const value of ['', '-1', '1.5', '2e3', ' 2', 'true', '9007199254740992']) {
      assert.equal(parse({...draft, [field]: value}), null, `${field}: ${value}`)
    }
  }
  assert.equal(parse({...draft, cpuSlots: '0'}), null)
  for (const value of ['0,0', 'GPU-abcd,GPU-abcd', '0,,1', '-1', 'true', '1.5', 'MIG-abc']) {
    assert.equal(parse({...draft, gpuDevices: value}), null, value)
  }
})
