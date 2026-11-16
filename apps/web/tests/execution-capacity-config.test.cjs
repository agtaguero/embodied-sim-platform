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
const draft = {cpuSlots: '8', gpuDevices: '0, 1, 2, 3', gpuMinFreeMemoryMiB: '512', taskCpuSlots: '2', executionCpuSlots: '4'}

test('capacity form submits arbitrary positive CPU budget and N GPUs with explicit memory threshold', () => {
  assert.deepEqual(parse(draft), {cpu_slots: 8, gpu_devices: [0, 1, 2, 3], gpu_min_free_memory_mib: 512, task_cpu_slots: 2, execution_cpu_slots: 4})
  assert.deepEqual(parse({...draft, gpuDevices: 'GPU-abcd，GPU-1234', gpuMinFreeMemoryMiB: '0'}), {
    cpu_slots: 8, gpu_devices: ['GPU-abcd', 'GPU-1234'], gpu_min_free_memory_mib: 0, task_cpu_slots: 2, execution_cpu_slots: 4,
  })
  assert.deepEqual(parse({...draft, gpuDevices: ''}).gpu_devices, [])
})

test('capacity form never coerces invalid or lossy integer values into a submission', () => {
  for (const field of ['cpuSlots', 'gpuMinFreeMemoryMiB', 'taskCpuSlots', 'executionCpuSlots']) {
    for (const value of ['', '-1', '1.5', '2e3', ' 2', 'true', '9007199254740992']) {
      assert.equal(parse({...draft, [field]: value}), null, `${field}: ${value}`)
    }
  }
  assert.equal(parse({...draft, cpuSlots: '0'}), null)
  for (const value of ['0,0', 'GPU-abcd,GPU-abcd', '0,,1', '-1', 'true', '1.5', 'MIG-abc']) {
    assert.equal(parse({...draft, gpuDevices: value}), null, value)
  }
})

 test('automatic resource selection survives form submission and CPU demand fits manual pool', () => {
  assert.deepEqual(parse({...draft, cpuSlots: 'auto', gpuDevices: 'auto'}), {
    cpu_slots: 'auto', gpu_devices: 'auto', gpu_min_free_memory_mib: 512, task_cpu_slots: 2, execution_cpu_slots: 4,
  })
  assert.equal(parse({...draft, taskCpuSlots: '9'}), null)
  assert.equal(parse({...draft, taskCpuSlots: '0'}), null)
})

test('native execution budget is automatic by default and never exceeds a manual pool', () => {
  assert.equal(parse({...draft, executionCpuSlots: 'auto'}).execution_cpu_slots, 'auto')
  assert.equal(parse({...draft, executionCpuSlots: '9'}), null)
  assert.equal(parse({...draft, executionCpuSlots: '0'}), null)
  assert.equal(parse({...draft, cpuSlots: 'auto', executionCpuSlots: '64'}).execution_cpu_slots, 64)
})
