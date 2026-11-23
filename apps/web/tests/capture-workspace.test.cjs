// Actual CaptureCenter hooks and isolated requests; no native capture is started.
const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports:{}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace('const context = {', "const context = {Error, crypto: require('node:crypto').webcrypto, fetch: api, HTMLInputElement: class {}, HTMLSelectElement: class {}, HTMLTextAreaElement: class {},")
  .replace('const listeners = new Map()', 'const listeners = new Map(), intervals = new Map()')
  .replace("setInterval() { throw new Error('Unexpected interval in tested lifecycle') }", 'setInterval(fn) { const id = ++timerId; intervals.set(id, fn); return id }')
  .replace('forEach(fn => fn())', 'forEach(fn => fn(event))')
  .replace('clearInterval() {}', 'clearInterval(id) { intervals.delete(id) }')
  .replace('document: {getElementById() {return null}}', 'document: {getElementById() {return null}, addEventListener: window.addEventListener, removeEventListener: window.removeEventListener, hasFocus() {return true}, hidden: false}')
  .replace('requests, timers, events, get tree()', 'requests, timers, events, key(type, code, repeat=false) {window.dispatchEvent({type, code, repeat, preventDefault() {}})}, async interval() { for (const fn of intervals.values()) fn(); return flush() }, get tree()')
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

test('queued capture polls its assigned ID and sends only cancellation before startup', async () => {
  const h = harness('CaptureCenter.tsx')
  find(h,'/capture-options')[0].resolve({items:[choice({available:true})],async_creation:true,lease_seconds:3})
  await h.flush()
  button(h,'开始采集').props.onClick(); await h.flush()
  const session = 'cap-' + '1'.repeat(32)
  const uri = '/capture-sessions/' + session
  const receipt = {id:session,status:'queued',revision:0}
  find(h,'/capture-requests')[0].resolve({...receipt,token:'test-only',request_key:'test-key'}); await h.flush()
  assert.match(text(h.tree), new RegExp(session))
  assert.equal(find(h,uri+'/heartbeat').length,0)
  const view=find(h,uri)[0]
  assert.equal(view.init.headers['X-Capture-Token'],'test-only')
  view.resolve(receipt); await h.flush()
  button(h,'取消并清理').props.onClick(); await h.interval()
  const stop=find(h,uri+'/cancel')[0]
  assert.equal(stop.init.headers['X-Capture-Revision'],'0')
  stop.resolve({...receipt,status:'cancelled',revision:1}); await h.flush()
  assert.match(text(h.tree), /已取消/)
  assert.equal(find(h,'/capture-requests').length,1)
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

test('ManiSkill direct entry selects the requested PickCube and retains its step-zero state', async () => {
  const id = 'maniskill.PickCube-v1.capture.v1'
  const h = harness('CaptureCenter.tsx', {initialRecipe:id})
  find(h,'/capture-options')[0].resolve({items:[choice(), choice({id,task_id:'PickCube-v1'})],lease_seconds:8})
  await h.flush()
  button(h,'预检并开始采集').props.onClick(); await h.flush()
  const create = find(h,'/capture-sessions')[0]
  assert.equal(JSON.parse(create.init.body).recipe_id,id)
  const state = {state__object_pose_world_wxyz:[0.1,0.2,0.3,1,0,0,0]}
  create.resolve({id:'pick',token:'token',status:'running',steps:0,state,frame_jpeg:'first'})
  await h.flush()
  assert.equal(nodes(h.tree).find(n=>n?.type==='img').props.src,'data:image/jpeg;base64,first')
  assert.deepEqual(nodes(h.tree).find(n=>n?.type?.name==='InitialPositions').props.state,state)
  find(h,'/capture-sessions/pick/heartbeat')[0].resolve({id:'pick',status:'running',steps:0,state,frame_jpeg:'first'})
  await h.flush()
  button(h,'X +').props.onPointerDown({pointerId:1,currentTarget:{setPointerCapture(){}}})
  await h.interval()
  find(h,'/capture-sessions/pick/input')[0].resolve({id:'pick',status:'running',steps:1,state:{},frame_jpeg:'later'})
  await h.flush()
  assert.deepEqual(nodes(h.tree).find(n=>n?.type?.name==='InitialPositions').props.state,state)
  h.unmount()
})

test('PickCube records the chosen seed and controls the latched gripper without queuing held actions', async () => {
  const recipe = 'maniskill.PickCube-v1.capture.v1'
  const h = await start(choice({id:recipe,task_id:'PickCube-v1',available:true}))
  numbers(h)[0].props.onChange({target:{value:'73'}}); await h.flush()
  button(h,'开始采集').props.onClick(); await h.flush()
  const create = find(h,'/capture-sessions')[0]
  assert.equal(JSON.parse(create.init.body).seed,73)
  const path = '/capture-sessions/pick-demo'
  const state = {state__is_grasped:false,state__is_obj_placed:false,state__is_robot_static:true,state__success:false}
  const view = {id:'pick-demo',status:'running',steps:0,sequence:0,native_success:false,state,request:{seed:73,recipe_id:recipe}}
  create.resolve({...view,token:'capture-token'}); await h.flush()
  find(h,path+'/heartbeat')[0].resolve(view); await h.flush()
  assert.match(text(h.tree),/场景种子\s+73\s+抓住物块\s+否\s+物块到达目标\s+否\s+机械臂静止\s+是\s+原生任务成功\s+否/)
  const input = () => find(h,path+'/input')
  const check = (n,xyz,grip) => {
    assert.equal(input().length,n)
    assert.deepEqual(JSON.parse(input()[n-1].init.body),{protocol:'local-capture-input.v2',sequence:n,
      deadman:true,velocity_m_s:xyz,arm:'single',frame:'world',gripper:grip,angular_velocity_rad_s:[0,0,0]})
  }
  const acknowledge = async (n, patch={}) => {
    input()[n-1].resolve({...view,steps:n,sequence:n,...patch}); await h.flush()
  }
  const pointer = {pointerId:1,currentTarget:{setPointerCapture(){}}}
  button(h,'闭合夹爪').props.onPointerDown(pointer)
  await h.interval(); check(1,[0,0,0],-1)
  button(h,'闭合夹爪').props.onPointerUp()
  await h.interval(); await acknowledge(1); await h.interval()
  assert.equal(input().length,1)
  h.key('keydown','Space'); h.key('keydown','KeyQ')
  await h.interval(); check(2,[0,0,0.06],-1)
  h.emit('blur'); await acknowledge(2)
  h.key('keydown','Space',true); h.key('keydown','KeyQ',true); await h.interval()
  assert.equal(input().length,2)
  h.key('keyup','KeyQ'); h.key('keyup','Space')
  h.key('keydown','KeyF'); await h.interval(); assert.equal(input().length,2)
  button(h,'保持 / 等待稳定').props.onPointerDown(pointer)
  await h.interval(); check(3,[0,0,0],1)
  await acknowledge(3); button(h,'保持 / 等待稳定').props.onPointerUp()
  h.key('keydown','KeyG'); h.key('keydown','Space')
  await h.interval(); check(4,[0,0,0],-1)
  const finalState = {state__is_grasped:true,state__is_obj_placed:true,state__is_robot_static:true,state__success:true}
  await acknowledge(4,{episode_complete:true,native_success:true,state:finalState})
  await h.interval(); await h.interval()
  assert.equal(input().length,4)
  assert.equal(button(h,'闭合夹爪').props.disabled,true)
  assert.match(text(h.tree),/抓住物块\s+是.*物块到达目标\s+是.*原生任务成功\s+是/)
  button(h,'结束并校验保存').props.onClick(); await h.interval()
  find(h,path+'/finish')[0].resolve({...view,status:'saved',steps:4,sequence:4,state:undefined,
    quality:{native_success:true,rgb_valid:true,goal_distance_m:0.0123,grasped_frames:2,peak_grasped_lift_m:0.053,
      predicate:{is_grasped:false,is_obj_placed:true,is_robot_static:true,success:true}},dataset_id:'pick A'}); await h.flush()
  assert.match(text(h.tree),/抓住物块\s+否.*物块到达目标\s+是.*原生任务成功\s+是.*0.0123\s+m.*抓住物块的帧数\s+2.*0.0530\s+m/)
  const link = nodes(h.tree).find(n => n?.type==='a' && text(n).includes('查看已保存的数据集'))
  assert.equal(link.props.href,'#/data/datasets?dataset_id=pick+A')
  button(h,'开始采集').props.onClick(); await h.flush()
  find(h,'/capture-sessions')[1].resolve({...view,id:'again',token:'new-token'}); await h.flush()
  find(h,'/capture-sessions/again/heartbeat')[0].resolve({...view,id:'again'}); await h.flush()
  button(h,'X +').props.onPointerDown(pointer); await h.interval()
  assert.equal(JSON.parse(find(h,'/capture-sessions/again/input')[0].init.body).gripper,1)
  h.unmount()
})

test('PickCube finish refusal and explicit cancellation create no dataset link', async () => {
  for (const [action, reason] of [['finish','empty_trajectory'],['finish','native_task_failure'],['cancel',undefined]]) {
    const h=await start(choice({id:'maniskill.PickCube-v1.capture.v1',available:true}))
    button(h,'开始采集').props.onClick(); await h.flush()
    const view={id:'pick-end',status:'running',steps:0,sequence:0,state:{}}
    find(h,'/capture-sessions')[0].resolve({...view,token:'owned'}); await h.flush()
    find(h,'/capture-sessions/pick-end/heartbeat')[0].resolve(view); await h.flush()
    if (reason==='native_task_failure') {
      h.key('keydown','Space'); await h.interval(); h.key('keyup','Space')
      find(h,'/capture-sessions/pick-end/input')[0].resolve({...view,steps:1,sequence:1}); await h.flush()
    }
    const end = button(h,action==='finish'?'结束并校验保存':'取消并清理')
    assert.equal(end.props.disabled,false)
    end.props.onClick(); await h.interval()
    const req=find(h,'/capture-sessions/pick-end/'+action)[0]
    assert.equal(req.init.headers['X-Capture-Token'],'owned')
    req.resolve({...view,status:action==='finish'?'rejected':'cancelled',
      quality:action==='finish'?{native_success:false,rgb_valid:true,reason}:undefined}); await h.flush()
    assert.match(text(h.tree),reason==='empty_trajectory'?/尚无有效键鼠控制步/:action==='finish'?/物块进入目标范围且机械臂静止/:/已取消/)
    assert.doesNotMatch(text(h.tree),/查看已保存的数据集/)
    h.unmount()
  }
})

const instance = {kind:'instance',resource_id:'my-push',version_id:'saved-version',content_sha256:'c'.repeat(64)}
const openComposed = '/capture-sessions/composed-initial-state'
const composedView = (id, rgb) => ({
  id, token:'owner-token', mode:'initial_state', status:'running', steps:0,
  frame_jpeg:rgb, state:{object_position_m:[0.25,-0.3,0.05]},
  source:{instance, scene:{version_id:'scene-v2'}, snapshot_sha256:'snapshot',state_sha256:'state',rgb_sha256:rgb}
})

test('reopening a composed instance sends its exact saved ref and compares actual response evidence', async () => {
  const h = harness('CaptureCenter.tsx', {instance})
  assert.equal(h.requests.length,0)
  for (const [index, rgb] of ['frame-A','frame-A','frame-B'].entries()) {
    button(h,'打开保存的初态').props.onClick(); await h.flush()
    const request = find(h,openComposed)[index]
    assert.deepEqual(JSON.parse(request.init.body), {instance,max_wall_seconds:300})
    const id = 'composed-' + index, view = composedView(id,rgb)
    request.resolve(view); await h.flush()
    assert.equal(nodes(h.tree).find(n=>n?.type==='img').props.src,'data:image/jpeg;base64,'+rgb)
    assert.match(text(h.tree),/saved-version/)
    assert.doesNotMatch(text(h.tree),/键鼠控制|结束并校验保存|夹爪目标/)
    if(index === 1) assert.match(text(h.tree),/原生 RGB 一致/)
    if(index === 2) assert.match(text(h.tree),/摘要不同/)
    const beat = find(h,`/capture-sessions/${id}/heartbeat`)[0]
    assert.equal(beat.init.headers['X-Capture-Token'],'owner-token')
    beat.resolve(view); await h.flush()
    button(h,'关闭初态预览').props.onClick(); await h.interval()
    find(h,`/capture-sessions/${id}/cancel`)[0].resolve({...view,status:'cancelled'})
    await h.flush()
  }
  assert.equal(h.requests.filter(r=>r.url.endsWith('/input') || r.url.endsWith('/finish')).length,0)
  h.unmount()
})

test('leaving an instance during startup cancels the owned session when its receipt arrives', async () => {
  const h = harness('CaptureCenter.tsx', {instance})
  button(h,'打开保存的初态').props.onClick(); await h.flush()
  h.unmount()
  find(h,openComposed)[0].resolve(composedView('late','frame'))
  await new Promise(r=>setImmediate(r))
  const cancel = find(h,'/api/capture-sessions/late/cancel')[0]
  assert.equal(cancel.init.headers['X-Capture-Token'],'owner-token')
  assert.equal(cancel.init.keepalive,true)
})

async function openControl() {
  const h = harness('CaptureCenter.tsx', {instance})
  button(h,'开始键鼠操控').props.onClick(); await h.flush()
  const create = find(h,openComposed)[0]
  assert.deepEqual(JSON.parse(create.init.body), {instance, max_wall_seconds:300, mode:'keyboard_control'})
  const view = {...composedView('control','first'), mode:'keyboard_control', sequence:0, physics_steps:0}
  create.resolve(view); await h.flush()
  find(h,'/capture-sessions/control/heartbeat')[0].resolve(view); await h.flush()
  assert.equal(button(h,'保持 / 等待稳定'), undefined)
  assert.equal(button(h,'结束并校验保存').props.disabled,false)
  return {h,view}
}

test('composed keyboard steps require enable and net direction and do not queue past release', async () => {
  const {h, view} = await openControl()
  const inputs = () => find(h,'/capture-sessions/control/input')
  h.key('keydown','KeyW'); await h.interval()
  assert.equal(inputs().length,0)
  h.key('keyup','KeyW'); h.key('keydown','Space'); await h.interval()
  assert.equal(inputs().length,0)
  h.key('keydown','KeyW'); h.key('keydown','KeyS'); await h.interval()
  assert.equal(inputs().length,0)
  h.key('keyup','KeyS'); await h.interval()
  assert.deepEqual(JSON.parse(inputs()[0].init.body),{
    protocol:'local-capture-input.v1',sequence:1,deadman:true,velocity_m_s:[0.06,0,0],
  })
  assert.equal(inputs()[0].init.headers['X-Capture-Token'],'owner-token')
  await h.interval(); await h.interval()
  h.key('keyup','KeyW'); await h.interval()
  assert.equal(inputs().length,1)
  const advanced = {...view,sequence:1,steps:1,physics_steps:12,frame_jpeg:'moved',state:{tcp_position_m:[0.43,0,0.18]}}
  inputs()[0].resolve(advanced); await h.flush(); await h.interval()
  assert.equal(inputs().length,1)
  assert.deepEqual(nodes(h.tree).find(n=>n?.type?.name==='InitialPositions').props.state, advanced.state)
  assert.match(text(h.tree),/控制步\s+1\s+物理步\s+12/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='img').props.src, 'data:image/jpeg;base64,moved')
  h.key('keydown','KeyA'); await h.interval()
  assert.equal(JSON.parse(inputs()[1].init.body).sequence,2)
  h.key('keyup','Space'); inputs()[1].resolve({...advanced,steps:2,sequence:2}); await h.flush(); await h.interval()
  assert.equal(inputs().length,2)
  h.unmount()
  assert.equal(find(h,'/api/capture-sessions/control/cancel').length,1)
})

test('composed focus loss discards held input and auto-repeat cannot resume it', async () => {
  const {h,view} = await openControl()
  const inputs = () => find(h,'/capture-sessions/control/input')
  for (const [i,event] of ['blur','visibilitychange'].entries()) {
    h.key('keydown','Space'); h.key('keydown','KeyE'); await h.interval()
    assert.equal(inputs().length, i+1)
    h.emit(event)
    inputs()[i].resolve({...view, sequence:i+1, steps:i+1}); await h.flush()
    h.key('keydown','Space',true); h.key('keydown','KeyE',true); await h.interval()
    assert.equal(inputs().length, i+1)
  }
  h.unmount()
})

test('mouse release, capture loss and cancellation stop composed control without extra actions', async () => {
  const {h,view} = await openControl()
  const inputs = () => find(h,'/capture-sessions/control/input')
  for(const [i,release] of ['onPointerUp','onPointerCancel','onLostPointerCapture'].entries()){
    const direction = button(h,'Y +')
    direction.props.onPointerDown({pointerId:5,currentTarget:{setPointerCapture(){}}})
    await h.interval()
    assert.deepEqual(JSON.parse(inputs()[i].init.body).velocity_m_s,[0,0.06,0])
    await h.interval(); direction.props[release]()
    inputs()[i].resolve({...view,steps:i+1,sequence:i+1}); await h.flush(); await h.interval()
    assert.equal(inputs().length,i+1)
  }
  button(h,'X −').props.onPointerDown({pointerId:7,currentTarget:{setPointerCapture(){}}})
  await h.interval()
  button(h,'停止键鼠操控').props.onClick(); await h.interval()
  assert.equal(find(h,'/capture-sessions/control/cancel').length,0)
  inputs()[3].resolve({...view, steps:4, sequence:4}); await h.flush(); await h.interval()
  const cancel = find(h,'/capture-sessions/control/cancel')[0]
  cancel.resolve({...view,status:'cancelled'}); await h.flush(); await h.interval()
  assert.equal(inputs().length,4)
  assert.equal(button(h,'打开保存的初态').props.disabled,false)
  h.unmount()
})

test('a pending stop releases the form even when the in-flight control window exhausts its budget', async () => {
  const {h,view} = await openControl()
  button(h,'Y −').props.onPointerDown({pointerId:4,currentTarget:{setPointerCapture(){}}}); await h.interval()
  button(h,'停止键鼠操控').props.onClick(); await h.flush()
  find(h,'/capture-sessions/control/input')[0].resolve({...view,status:'expired'})
  await h.flush()
  assert.equal(button(h,'开始键鼠操控').props.disabled, false)
  h.unmount()
})

test('composed finish waits for the final movement and links only the dataset returned by the service', async () => {
  const {h,view} = await openControl()
  const path = '/capture-sessions/control'
  button(h,'X +').props.onPointerDown({pointerId:2,currentTarget:{setPointerCapture(){}}}); await h.interval()
  const step = find(h,path+'/input')[0]
  button(h,'结束并校验保存').props.onClick(); await h.flush(); await h.interval()
  assert.equal(find(h,path+'/finish').length,0)
  assert.equal(button(h,'停止键鼠操控').props.disabled,true)
  step.resolve({...view,sequence:1,steps:1}); await h.flush(); await h.interval()
  const finish = find(h,path+'/finish')[0]
  assert.equal(finish.init.headers['X-Capture-Token'],'owner-token')
  await h.interval()
  assert.equal(find(h,path+'/input').length,1)
  assert.equal(find(h,path+'/finish').length,1)
  finish.resolve({...view,status:'saved',dataset_id:'saved A',reason:'operator_finished',
    quality:{accepted:true,native_success:true,keyboard_steps:1,settle_steps:5,
      predicate:{checks:{near_goal:true},final_distance_m:0.004,consecutive_success_steps:5,required_consecutive_success_steps:5}}})
  await h.flush()
  assert.match(text(h.tree),/原生任务成功\s+是.*键鼠控制步\s+1.*稳定性校验步\s+5/)
  assert.match(text(h.tree),/0.0040\s+m/)
  const link = nodes(h.tree).find(n => n?.type==='a' && text(n).includes('查看已保存的数据集'))
  assert.equal(link.props.href,'#/data/datasets?dataset_id=saved+A')
  assert.equal(find(h,path+'/cancel').length,0)
  h.unmount()
})

test('composed rejected finish shows the measured failed conditions and empty captures can be retried', async () => {
  for (const [reason, message] of [['empty_trajectory','尚无有效键鼠控制步'],['native_task_failure','任务原生成功条件未满足']]) {
    const {h,view} = await openControl()
    button(h,'结束并校验保存').props.onClick(); await h.interval()
    find(h,'/capture-sessions/control/finish')[0].resolve({...view,status:'rejected',reason:'operator_finished',
      quality:{accepted:false,native_success:false,reason,predicate:{checks:{near_goal:false,physically_supported:true},
        final_distance_m:0.22,consecutive_success_steps:0,required_consecutive_success_steps:5}}})
    await h.flush()
    assert.ok(text(h.tree).includes(message))
    assert.match(text(h.tree),/原生任务成功\s+否.*未满足条件\s+物块到达目标/)
    assert.doesNotMatch(text(h.tree),/查看已保存的数据集|物块保持物理支撑/)
    assert.equal(button(h,'开始键鼠操控').props.disabled,false)
    h.unmount()
  }
})

test('publication failures retain native quality and identify the recovery location', async () => {
  const {h,view} = await openControl()
  button(h,'结束并校验保存').props.onClick(); await h.interval()
  find(h,'/capture-sessions/control/finish')[0].resolve({...view,status:'failed',reason:'publication_failed',
    quality:{accepted:true,native_success:true,reason:'success'},recovery_directory:'candidate-42'})
  await h.flush()
  assert.match(text(h.tree),/示范数据集发布失败.*原生任务成功\s+是.*candidate-42/)
  assert.doesNotMatch(text(h.tree),/查看已保存的数据集/)
  h.unmount()
})
