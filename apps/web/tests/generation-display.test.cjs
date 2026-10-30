// Uses the existing deterministic component harness without registering its tests.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports = {harness,nodes,text,form,find};', {
  require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, console,
})
const {harness,nodes,text,form,find} = moduleHarness.exports
const recipe = {id:'recipe',name:'recipe',benchmark_id:'maniskill',task_id:'PickCube-v1',backend_id:'sapien',method:'SCRIPT_PLANNER',robot_id:'panda',control_mode:'joint',sampling_preset:'native',description:'description',available:true}
const props = {recipes:[recipe],datasets:[],checking:true,catalogError:'',historical:true,checkedAt:'2026-10-26T00:00:00Z',refreshing:true,onRefresh(){},onCreated(){},showNotice(){}}

test('persisted public recipes render immediately while jobs and refresh remain independent', async () => {
  const h = harness('GenerationCenter.tsx', {view:'generations',refreshToken:0,showNotice(){}})
  find(h, '/generation-recipes?background=true')[0].resolve({items:[recipe],coverage:[],catalog_status:{state:'ready',cached:true,stale:true,refreshing:true,error:null,checked_at:props.checkedAt}})
  await h.flush()
  assert.equal(form(h).props.recipes.length,1)
  assert.equal(form(h).props.historical,true)
  assert.equal(form(h).props.checking,true)
  assert.match(text(h.tree),/正在读取生成作业/)
  find(h,'/generations')[0].resolve({items:[]}); find(h,'/datasets')[0].resolve({items:[]}); await h.flush()
  assert.match(text(h.tree),/还没有生成作业/)
  await h.advance(2000)
  assert.equal(find(h,'/generation-recipes?background=true').length,2)
  h.unmount()
})

test('historical recipe status explains background checks without claiming current admission', () => {
  const h = harness('GenerationCenter.tsx',props,undefined,'GenerationForm')
  assert.match(text(h.tree),/正在后台更新配方，当前展示上次检查结果/)
  assert.match(text(h.tree),/上次检查此组合已通过生成验收/)
  assert.match(text(h.tree),/冻结计划和执行前会再次核验/)
  assert.equal(h.requests.length,0)
  h.update({checking:false,refreshing:false,catalogError:'source unavailable'})
  assert.match(text(h.tree),/历史展示快照，上次检查/)
  const error = nodes(h.tree).find(node => node?.type?.name === 'ResourceError')
  assert.equal(error.props.text,'配方检查失败：source unavailable')
  h.update({historical:false,catalogError:''})
  assert.match(text(h.tree),/配方检查时间/)
  assert.doesNotMatch(text(h.tree),/历史展示快照|上次检查此组合/)
  h.unmount()
})

test('historical blocked recipes still cannot freeze or submit', () => {
  const h = harness('GenerationCenter.tsx',{...props,recipes:[{...recipe,available:false,reason:'not verified'}]},undefined,'GenerationForm')
  const button=nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划'))
  assert.equal(button.props.disabled,true)
  assert.doesNotMatch(text(h.tree),/开始生成/)
  assert.equal(h.requests.length,0)
  h.unmount()
})

const officialMimicgen = {...recipe,id:'robocasa.PickPlaceCounterToSink.mimicgen.v1',benchmark_id:'robocasa',task_id:'PickPlaceCounterToSink',method:'DEMO_AUGMENT',source_kind:'official',source_episode_count:10}
function choose(h, label, value) {
  const field=nodes(h.tree).find(n=>n?.type==='label'&&text(n).startsWith(label))
  nodes(field).find(n=>n?.type==='select').props.onChange({target:{value}})
}
function mimicgenForm(selected=officialMimicgen) {
  const h=harness('GenerationCenter.tsx',{...props,recipes:[selected],checking:false,historical:false,refreshing:false},undefined,'GenerationForm')
  choose(h,'任务目录','robocasa');choose(h,'生成方法','DEMO_AUGMENT')
  return h
}
for (const task of ['PickPlaceCounterToSink', 'OpenDrawer', 'CloseDrawer', 'CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine', 'CloseCabinet', 'CloseFridge', 'OpenCabinet', 'OpenFridge']) test(`public official MimicGen ${task} freezes using its fixed source pool`, async () => {
  const selected = {...officialMimicgen, id:`robocasa.${task}.mimicgen.v1`, task_id:task}
  const h=mimicgenForm(selected)
  assert.equal(officialMimicgen.provider,undefined)
  assert.match(text(h.tree),/固定的\s+10\s+条官方源示范/)
  assert.doesNotMatch(text(h.tree),/源示范数据集/)
  const button=nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划'))
  assert.equal(button.props.disabled,false)
  const pending=button.props.onClick()
  const request=find(h,'/generation-plans')[0]
  const body=JSON.parse(request.init.body)
  assert.equal(body.recipe_id,selected.id)
  assert.equal(body.split,'TRAIN')
  assert.equal('source_dataset_id' in body,false)
  request.resolve({id:'plan',status:'BLOCKED',blocked_reasons:['test only']})
  await pending;h.unmount()
})
test('other augmentation recipes still require a published source dataset', () => {
  for (const selected of [{...officialMimicgen,id:'other.official.augmentation'}, {...officialMimicgen,source_kind:'dataset'}]) {
    const h=mimicgenForm(selected)
    assert.match(text(h.tree),/源示范数据集/)
    const button=nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划'))
    assert.equal(button.props.disabled,true)
    assert.equal(h.requests.length,0)
    h.unmount()
  }
})

for (const task of ['OpenDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'PreheatOven']) for (const historical of [false, true]) test(`${task} partial-success admission shows shortfall and remains usable (historical=${historical})`, async () => {
  const selected={...officialMimicgen,id:`robocasa.${task}.mimicgen.v1`,task_id:task,validation_status:'validated_partial',validation_quantity_shortfall:true,validation_accepted_episodes:6,validation_target_episodes:10}
  const h=mimicgenForm(selected)
  h.update({historical})
  assert.match(text(h.tree),/按部分成功准入（数量未达标）/)
  assert.match(text(h.tree),/6 \/ 10 条成功轨迹/)
  assert.doesNotMatch(text(h.tree),/此组合已通过生成验收|源示范数据集/)
  if (historical) assert.match(text(h.tree),/上次检查此组合/)
  const button=nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划'))
  assert.equal(button.props.disabled,false)
  const pending=button.props.onClick();const request=find(h,'/generation-plans')[0]
  assert.equal(JSON.parse(request.init.body).recipe_id,selected.id)
  assert.equal('source_dataset_id' in JSON.parse(request.init.body),false)
  request.resolve({id:'plan',status:'BLOCKED',blocked_reasons:['test only']})
  await pending;h.unmount()
})
test('partial admission applies to other benchmarks and cannot override unavailable runtime', () => {
  const selected={...recipe,validation_status:'validated_partial',validation_quantity_shortfall:true,validation_accepted_episodes:1,validation_target_episodes:10,validation_note:'已验证1条成功轨迹，未达到10条目标。'}
  const h=harness('GenerationCenter.tsx',{...props,recipes:[selected],checking:false,historical:false,refreshing:false},undefined,'GenerationForm')
  assert.match(text(h.tree),/已验证1条成功轨迹，未达到10条目标/)
  assert.doesNotMatch(text(h.tree),/此组合已通过生成验收/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')).props.disabled,false)
  h.update({recipes:[{...selected,available:false,reason:'runtime unavailable'}]})
  assert.match(text(h.tree),/此组合暂不可提交/)
  assert.doesNotMatch(text(h.tree),/按部分成功准入/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')).props.disabled,true)
  h.unmount()
})
