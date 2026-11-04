// Uses the existing deterministic component harness without registering its tests.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './data-asset-browser') return load('data-asset-browser.ts'); if (dependency === './api')") + '\nmodule.exports = {harness,nodes,text,form,find};', {
  require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, console,
})
const {harness,nodes,text,form,find} = moduleHarness.exports
const recipe = {id:'recipe',name:'recipe',benchmark_id:'maniskill',task_id:'PickCube-v1',backend_id:'sapien',method:'SCRIPT_PLANNER',robot_id:'panda',control_mode:'joint',sampling_preset:'native',description:'description',available:true}
const props = {recipes:[recipe],datasets:[],checking:true,catalogError:'',historical:true,checkedAt:'2026-10-26T00:00:00Z',refreshing:true,onRefresh(){},onCreated(){},showNotice(){}}

test('persisted recipes render immediately while their source list loads independently', async () => {
  const h = harness('GenerationCenter.tsx', {view:'generations',refreshToken:0,showNotice(){}})
  find(h, '/generation-recipes?background=true')[0].resolve({items:[recipe],coverage:[],catalog_status:{state:'ready',cached:true,stale:true,refreshing:true,error:null,checked_at:props.checkedAt}})
  await h.flush()
  assert.equal(form(h).props.recipes.length,1)
  assert.equal(form(h).props.historical,true)
  assert.equal(form(h).props.checking,true)
  assert.equal(find(h,'/generations').length,0)
  find(h,'/datasets')[0].resolve({items:[]}); await h.flush()
  await h.advance(2000)
  assert.equal(find(h,'/generation-recipes?background=true').length,2)
  h.unmount()
})

test('historical recipe status explains background checks without claiming current admission', () => {
  const h = harness('GenerationCenter.tsx',props,undefined,'GenerationForm')
  choose(h,'任务与后端配方',recipe.id)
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
  choose(h,'任务目录','robocasa');choose(h,'生成方法','DEMO_AUGMENT');choose(h,'任务与后端配方',selected.id)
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
  choose(h,'任务与后端配方',selected.id)
  assert.match(text(h.tree),/已验证1条成功轨迹，未达到10条目标/)
  assert.doesNotMatch(text(h.tree),/此组合已通过生成验收/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')).props.disabled,false)
  h.update({recipes:[{...selected,available:false,reason:'runtime unavailable'}]})
  assert.match(text(h.tree),/此组合暂不可提交/)
  assert.doesNotMatch(text(h.tree),/按部分成功准入/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')).props.disabled,true)
  h.unmount()
})

test('route index expands only an explicitly selected task and preserves every destination', async () => {
  const opened=[]
  const h=harness('GenerationCapabilitiesPanel.tsx',{refreshToken:0,onOpen:target=>opened.push(target),routeHash:'#/data/routes'})
  const operations=['recipe','model_collection','resource_expert','dataset_import','official_source'].map(kind=>({id:kind,kind,label:kind,status:'available',reason:'test',scope:'benchmark',official_support:'unknown',evidence:[],local_execution:'metadata_only',creates_new_demonstration:false,entrypoint:{kind,recipe_id:'fixed-recipe',source_id:'fixed-source',instance_ref:{kind:'instance',resource_id:'resource',version_id:'fixed-instance',content_sha256:'full-sha'}}}))
  const task=id=>({id,task_id:id,task_name:id,benchmark_id:'benchmark',scope:'benchmark',routes:[{id:'expert',operations}]})
  h.requests[0].resolve({schema_version:'generation-route-index.v1',catalog_status:{state:'ready',refreshing:false},total:2,page:1,page_size:10,benchmarks:[],items:[task('one'),task('two')],notes:[]});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='article').length,0)
  const select=nodes(h.tree).find(n=>n?.type==='select'&&n.props['aria-label']==='选择路线任务')
  select.props.onChange({target:{value:'two'}});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='article').length,1)
  for(const button of nodes(h.tree).filter(n=>n?.type==='button'&&/定位配置表单|定位官方来源|定位 ZIP 导入/.test(text(n))))button.props.onClick()
  assert.equal(opened.length,5)
  assert.deepEqual(Array.from(opened.map(x=>x.entrypoint.kind)),operations.map(x=>x.entrypoint.kind))
  assert.equal(opened[2].entrypoint.instance_ref.content_sha256,'full-sha')
  assert.ok(opened.every(x=>x.task_id==='two'))
  assert.match(h.hash,/task_key=two/)
  h.unmount()
})

test('data sources mount only the source list until an explicit operation', () => {
  const h=harness('DataAssetCenter.tsx',{showNotice(){},routeHash:'#/data/sources'})
  assert.equal(h.requests.length,2)
  assert.match(h.requests[0].url,/^\/data-assets\?/)
  assert.equal(nodes(h.tree).some(n=>n?.type?.name==='DatasetComposition'),false)
  assert.equal(nodes(h.tree).some(n=>n?.type?.name==='RegistrationForm'),false)
  h.route('#/data/sources?action=register')
  assert.equal(find(h,'/data-asset-sources').length,1)
  h.unmount()
})

test('exact data versions resolve by id and reject an asset mismatch without latest fallback', async () => {
  const h=harness('DataAssetCenter.tsx',{showNotice(){},routeHash:'#/data/versions?asset_id=wrong&version_id=old'})
  assert.deepEqual(Array.from(h.requests,r=>r.url),['/data-asset-versions/old'])
  h.requests[0].resolve({id:'old',asset_id:'correct'});await h.flush()
  assert.match(text(h.tree),/指定版本不属于此资产/)
  assert.equal(h.requests.length,1)
  assert.equal(nodes(h.tree).some(n=>n?.type==='select'&&n.props.value==='latest'),false)
  h.unmount()
})

test('unified generation history paginates and exact detail only reads its selected job', async () => {
  const h=harness('GenerationTasksPanel.tsx',{refreshToken:0,routeHash:'#/data/tasks?kind=generation'})
  const jobs=Array.from({length:23},(_,index)=>({id:'job-'+index,recipe_id:'recipe-'+index,status:'succeeded',requested_episodes:1,accepted_episodes:1,created_at:'2026-11-03T00:00:00Z'}))
  h.requests[0].resolve({items:jobs});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='tr').length,21)
  nodes(h.tree).find(n=>n?.type?.name==='Pagination').props.onPageChange(2);await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='tr').length,4);assert.match(h.hash,/list_page=2/)
  const link=nodes(h.tree).find(n=>n?.type==='a'&&n.props.className==='generation-task')
  assert.match(link.props.href,/job_id=/);assert.match(link.props.href,/list_page=2/)
  const jobId=new URLSearchParams(link.props.href.split('?')[1]).get('job_id'), routeHash=link.props.href
  h.unmount()
  const detail=harness('GenerationCenter.tsx',{view:'generations',refreshToken:0,showNotice(){},routeHash})
  assert.equal(find(detail,'/generations').length,0)
  find(detail,'/generations/'+jobId)[0].resolve(jobs.find(job=>job.id===jobId));await detail.flush()
  assert.match(text(detail.tree),/生成任务/);await detail.advance(10000);assert.equal(find(detail,'/generations/'+jobId).length,1)
  nodes(detail.tree).find(n=>n?.type==='button'&&text(n)==='返回生成任务').props.onClick();await detail.flush()
  assert.match(detail.hash,/list_page=2/);assert.doesNotMatch(detail.hash,/job_id=/);detail.unmount()
})

test('dataset directory paginates twenty entries and returns to its filtered page', async () => {
  const h=harness('DataAssetCenter.tsx',{mode:'datasets',refreshToken:0,showNotice(){},routeHash:'#/data/datasets?q=task'})
  const datasets=Array.from({length:23},(_,index)=>({id:'dataset-'+index,task_id:'task-'+index,status:'READY',accepted_episodes:1,created_at:'2026-11-04',size_bytes:100,split:'TRAIN',episodes:[]}))
  find(h,'/data-assets?page=1&page_size=100')[0].resolve({items:[],pages:1})
  find(h,'/datasets')[0].resolve({items:datasets});await h.flush()
  const cards=()=>nodes(h.tree).find(n=>n?.type?.name==='DatasetCards')
  assert.equal(cards().props.rows.length,20)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n)==='下一页').props.onClick();await h.flush()
  assert.equal(cards().props.rows.length,3);assert.match(h.hash,/list_page=2/)
  const selected=cards().props.rows[0];cards().props.onOpen(selected);await h.flush()
  assert.match(h.hash,/dataset_id=/)
  assert.match(new URLSearchParams(h.hash.split('?')[1]).get('return_to'),/list_page=2/)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).replace(/\s/g,'')==='←返回数据集列表').props.onClick();await h.flush()
  assert.match(h.hash,/list_page=2/);assert.match(h.hash,/q=task/);assert.doesNotMatch(h.hash,/dataset_id=/)
  h.unmount()
})
