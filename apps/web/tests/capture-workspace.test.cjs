// Actual CaptureCenter hooks and isolated requests; no native capture is started.
const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports:{}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace('const context = {', 'const context = {Error, fetch: api,')
  .replace('const listeners = new Map()', 'const listeners = new Map(), intervals = new Map()')
  .replace("setInterval() { throw new Error('Unexpected interval in tested lifecycle') }", 'setInterval(fn) { const id = ++timerId; intervals.set(id, fn); return id }')
  .replace('clearInterval() {}', 'clearInterval(id) { intervals.delete(id) }')
  .replace('document: {getElementById() {return null}}', 'document: {getElementById() {return null}, addEventListener() {}, removeEventListener() {}, hasFocus() {return true}, hidden: false}')
  .replace('requests, timers, events, get tree()', 'requests, timers, events, async interval() { for (const fn of intervals.values()) fn(); return flush() }, get tree()')
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find}', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text,find} = holder.exports
const button = (h, label) => nodes(h.tree).find(node => node?.type === 'button' && text(node).trim() === label)
const numbers = h => nodes(h.tree).filter(node => node?.type === 'input' && node.props.type === 'number')
const choice = (patch = {}) => ({id:'capture-task',task_id:'pick',capture_backend:'maniskill',available:false,preflight_required:true,
  reason:'当前依赖与采集验收尚未检查；开始时将重新核验。',validation_status:'unverified',
  controls:{protocol:'local-capture-input.v2',arms:['single'],angular_velocity_supported:false,gripper_supported:true,control_window:'one step'},...patch})
const start = async item => {
  const h = harness('CaptureCenter.tsx')
  find(h,'/capture-options')[0].resolve({items:[item],lease_seconds:3}); await h.flush()
  return h
}

test('declared capture tasks require explicit preflight and preserve backend refusals', async () => {
  const h = await start(choice())
  assert.match(text(h.tree), /待预检/)
  assert.match(text(h.tree), /尚未检查/)
  assert.doesNotMatch(text(h.tree), /已验收的原生任务|部分成功准入/)
  assert.equal(button(h,'预检并开始采集').props.disabled,false)
  button(h,'预检并开始采集').props.onClick(); await h.flush()
  const request=find(h,'/capture-sessions')[0]
  assert.deepEqual(JSON.parse(request.init.body),{recipe_id:'capture-task',device:'keyboard_mouse',seed:42,split:'TRAIN',max_wall_seconds:300,max_steps:1200})
  assert.equal(button(h,'正在预检并开始…').props.disabled,true)
  request.reject(new Error('采集运行时未安装')); await h.flush()
  assert.match(text(h.tree),/采集运行时未安装/)
  assert.equal(button(h,'预检并开始采集').props.disabled,false)
  assert.equal(find(h,'/capture-sessions').length,1)
  h.unmount()
})

test('preflight permission does not bypass seed, wall-time or unavailable-task guards', async () => {
  const h=await start(choice())
  for(const [index,value] of [[0,'-1'],[0,'1.5'],[0,'2147483648'],[1,'9'],[1,'601'],[1,'10.5']]) {
    numbers(h)[0].props.onChange({target:{value:'42'}})
    numbers(h)[1].props.onChange({target:{value:'300'}})
    numbers(h)[index].props.onChange({target:{value}}); await h.flush()
    assert.equal(button(h,'预检并开始采集').props.disabled,true)
    button(h,'预检并开始采集').props.onClick(); await h.flush()
    assert.equal(find(h,'/capture-sessions').length,0)
  }
  h.unmount()
  const blocked=await start(choice({preflight_required:undefined,reason:'缺少验收'}))
  assert.equal(button(blocked,'开始采集').props.disabled,true)
  button(blocked,'开始采集').props.onClick(); await blocked.flush()
  assert.equal(find(blocked,'/capture-sessions').length,0)
  blocked.unmount()
})

test('qualified cloud options keep their existing admission display and start action', async () => {
  const h=await start(choice({available:true,preflight_required:undefined,validation_status:'validated_partial',validation_quantity_shortfall:true,validation_note:'已验证 2 / 5 条成功轨迹。'}))
  assert.equal(button(h,'开始采集').props.disabled,false)
  assert.match(text(h.tree),/部分成功准入.*2 \/ 5/)
  assert.doesNotMatch(text(h.tree),/待预检|预检并开始采集|尚未检查/)
  h.unmount()
})

for(const protocol of ['local-capture-input.v1','local-capture-input.v2'])test(`preflight start retains the selected ${protocol} input contract`, async () => {
  const item=choice({controls:{protocol,arms:['single'],angular_velocity_supported:false,gripper_supported:protocol.endsWith('v2'),control_window:'one step'}})
  const h=await start(item)
  button(h,'预检并开始采集').props.onClick(); await h.flush()
  find(h,'/capture-sessions')[0].resolve({id:'session',token:'owner-token',status:'running',steps:0,sequence:0}); await h.flush()
  find(h,'/capture-sessions/session/heartbeat')[0].resolve({id:'session',status:'running',steps:0,sequence:0}); await h.flush()
  button(h,'X +').props.onPointerDown({pointerId:1,currentTarget:{setPointerCapture(){}}})
  await h.interval()
  const request=find(h,'/capture-sessions/session/input')[0]
  const input=JSON.parse(request.init.body)
  assert.equal(input.protocol,protocol)
  assert.equal(request.init.headers['X-Capture-Token'],'owner-token')
  assert.equal(input.deadman,true)
  assert.deepEqual(input.velocity_m_s,[0.06,0,0])
  assert.equal(input.arm,protocol.endsWith('v2')?'single':undefined)
  h.unmount()
})
