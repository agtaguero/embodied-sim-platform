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
const actionButton = (h, label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).includes(label))
const methodNames = {SCRIPT_PLANNER:'脚本／运动规划',POLICY_ROLLOUT:'专家策略',DEMO_AUGMENT:'示范扩增',SOURCE_REPLAY:'示范重放'}
const next = h => actionButton(h, '下一步').props.onClick()
// Wizard steps 1-2: task first, then method card and explicit backend recipe.
function toParameters(h, selected=recipe) {
  choose(h,'任务目录',selected.benchmark_id);choose(h,'目标任务',selected.task_id);next(h)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).startsWith(methodNames[selected.method])).props.onClick()
  choose(h,'后端配方',selected.id)
}

test('persisted recipes render immediately while their source list loads independently', async () => {
  const h = harness('GenerationCenter.tsx', {view:'generations',refreshToken:0,showNotice(){}})
  find(h, '/generation-recipes?background=true')[0].resolve({items:[recipe],coverage:[],catalog_revision:'old',catalog_status:{state:'ready',cached:true,stale:true,refreshing:true,error:null,checked_at:props.checkedAt}})
  await h.flush()
  assert.equal(form(h).props.recipes.length,1)
  assert.equal(form(h).props.historical,true)
  assert.equal(form(h).props.checking,true)
  assert.equal(find(h,'/generations').length,0)
  assert.equal(find(h,'/datasets').length,0)
  await h.advance(2000)
  const url = '/generation-recipes?background=true&known_revision=old'
  assert.equal(find(h,'/generation-recipes?background=true').length,1)
  const rows = form(h).props.recipes
  find(h,url)[0].resolve({unchanged:true,catalog_revision:'old',catalog_status:{state:'ready',refreshing:true,stale:true}})
  await h.flush()
  assert.equal(form(h).props.recipes,rows)
  assert.equal(form(h).props.checking,true)
  await h.advance(2000)
  find(h,url)[1].resolve({catalog_revision:'new',items:[{...recipe,id:'new'}],coverage:[],catalog_status:{state:'ready',refreshing:false}})
  await h.flush()
  assert.equal(form(h).props.recipes[0].id,'new')
  assert.equal(form(h).props.checking,false)
  await h.advance(2000)
  assert.equal(find(h,url).length,2)
  h.unmount()
})

test('historical recipe status explains background checks without claiming current admission', () => {
  const h = harness('GenerationCenter.tsx',props,undefined,'GenerationForm')
  toParameters(h)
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
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  toParameters(h,{...recipe,available:false})
  assert.match(text(h.tree),/not verified/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  assert.equal(actionButton(h,'检查并冻结计划'),undefined)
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
  toParameters(h,selected)
  return h
}
for (const task of ['PickPlaceCounterToSink', 'OpenDrawer', 'CloseDrawer', 'CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack', 'SlideOvenRack', 'SlideToasterOvenRack', 'OpenOven', 'CloseOven', 'OpenToasterOvenDoor', 'CloseToasterOvenDoor', 'OpenDishwasher', 'CloseDishwasher', 'OpenMicrowave', 'CloseMicrowave', 'OpenStandMixerHead', 'CloseStandMixerHead', 'OpenElectricKettleLid', 'CloseElectricKettleLid', 'TurnOnElectricKettle', 'TurnOnSinkFaucet', 'TurnOffSinkFaucet', 'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster', 'AdjustToasterOvenTemperature', 'TurnOnToasterOven', 'TurnOnMicrowave', 'TurnOffMicrowave', 'TurnOnStove', 'TurnOffStove', 'PreheatOven', 'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender', 'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine', 'CloseCabinet', 'CloseFridge', 'OpenCabinet', 'OpenFridge']) test(`public official MimicGen ${task} freezes using its fixed source pool`, async () => {
  const selected = {...officialMimicgen, id:`robocasa.${task}.mimicgen.v1`, task_id:task}
  const h=mimicgenForm(selected)
  assert.equal(officialMimicgen.provider,undefined)
  assert.match(text(h.tree),/固定的\s+10\s+条官方源示范/)
  assert.doesNotMatch(text(h.tree),/源示范数据集/)
  next(h)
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
test('both official pool modes use backend source metadata for newly registered tasks', () => {
  for (const [suffix, count] of [['mimicgen.v1',10], ['mimicgen.public.v1',100]]) {
    const task='PickPlaceCounterToOven'
    const selected={...officialMimicgen,id:`robocasa.${task}.${suffix}`,task_id:task,source_episode_count:count}
    const h=mimicgenForm(selected)
    assert.match(text(h.tree), new RegExp('固定的\\s+'+count+'\\s+条官方源示范'))
    assert.doesNotMatch(text(h.tree), /源示范数据集/)
    assert.equal(actionButton(h,'下一步').props.disabled,false)
    h.unmount()
  }
})
test('a declared replay can request authoritative preflight without claiming admission', async () => {
  const replay={...recipe,method:'SOURCE_REPLAY',source_kind:'official',available:false}
  const h=harness('GenerationCenter.tsx',{...props,declaredOnly:true,recipes:[replay]},undefined,'GenerationForm')
  toParameters(h,replay)
  assert.match(text(h.tree),/当前资格待实时预检/)
  assert.match(text(h.tree),/示范数量在预检时核对/)
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  next(h)
  const pending=actionButton(h,'检查并冻结计划').props.onClick()
  const request=find(h,'/generation-plans')[0]
  request.resolve({id:'denied',status:'BLOCKED',reasons:['当前验收证据缺失']})
  await pending; await h.flush()
  assert.match(text(h.tree),/当前验收证据缺失/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  h.unmount()
})
test('dataset replay waits for a selection before applying the source budget', async () => {
  const replay={...recipe,method:'SOURCE_REPLAY',source_kind:'dataset'}
  const h=harness('GenerationCenter.tsx',{...props,recipes:[replay]},undefined,'GenerationForm')
  toParameters(h,replay)
  const budget=()=>['target','candidates'].map(key=>nodes(h.tree).find(n=>n?.props?.['aria-labelledby']==='generation-budget-'+key+'-label'))
  const pending=()=>{
    assert.doesNotMatch(text(h.tree),/最多为 0|包含 0 条示范/)
    assert.match(text(h.tree),/请先选择源示范数据集/)
    assert.deepEqual(budget().map(field=>field.props.max),[1000,10000])
    assert.equal(actionButton(h,'下一步').props.disabled,true)
  }
  pending()
  h.requests[0].resolve({items:[{id:'short',accepted_episodes:3,split:'DEV'},{id:'large',accepted_episodes:12000,split:'TRAIN'}],pages:1})
  await h.flush()
  pending()
  choose(h,'源示范数据集','short')
  await h.flush()
  assert.deepEqual(budget().map(field=>[field.props.max,field.props.value]),[[3,3],[3,3]])
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  budget()[1].props.onChange({target:{value:'4'}})
  assert.match(text(h.tree),/最多尝试候选最多为 3/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  choose(h,'源示范数据集','')
  pending()
  choose(h,'源示范数据集','large')
  assert.deepEqual(budget().map(field=>field.props.max),[1000,10000])
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  h.unmount()
})

test('other augmentation recipes still require a published source dataset', async () => {
  for (const selected of [{...officialMimicgen,id:'other.augmentation',source_kind:undefined}, {...officialMimicgen,source_kind:'dataset'}]) {
    const h=mimicgenForm(selected)
    assert.match(text(h.tree),/源示范数据集/)
    assert.equal(actionButton(h,'下一步').props.disabled,true)
    assert.equal(h.requests.length,1)
    assert.equal(h.requests[0].url,'/generation-source-datasets?task_id=PickPlaceCounterToSink&page=1')
    h.requests[0].resolve({items:[],pages:2,invalid_dataset_ids:['broken-a']}); await h.flush()
    assert.equal(h.requests[1].url,'/generation-source-datasets?task_id=PickPlaceCounterToSink&page=2')
    h.requests[1].resolve({items:[],pages:2,invalid_dataset_ids:['broken-a','broken-b']}); await h.flush()
    const notice=nodes(h.tree).find(n=>n?.type?.name==='InvalidDatasetNotice')
    assert.deepEqual(Array.from(notice.props.ids),['broken-a','broken-b'])
    await h.advance(12000)
    assert.equal(h.requests.length,2)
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
  next(h)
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
  toParameters(h,selected)
  assert.match(text(h.tree),/已验证1条成功轨迹，未达到10条目标/)
  assert.doesNotMatch(text(h.tree),/此组合已通过生成验收/)
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  next(h);assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')).props.disabled,false)
  h.update({recipes:[{...selected,available:false,reason:'runtime unavailable'}]})
  assert.equal(nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划')),undefined)
  assert.match(text(h.tree),/此组合暂不可提交/)
  assert.doesNotMatch(text(h.tree),/按部分成功准入/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  h.unmount()
})

test('route index expands only an explicitly selected task and preserves every destination', async () => {
  const opened=[]
  const h=harness('GenerationCapabilitiesPanel.tsx',{refreshToken:0,onOpen:target=>opened.push(target),routeHash:'#/data/routes'})
  const operations=['recipe'].map(kind=>({id:kind,kind,label:kind,status:'available',reason:'test',scope:'benchmark',official_support:'unknown',evidence:[],local_execution:'metadata_only',creates_new_demonstration:false,entrypoint:{kind,recipe_id:'fixed-recipe',source_id:'fixed-source',instance_ref:{kind:'instance',resource_id:'resource',version_id:'fixed-instance',content_sha256:'full-sha'}}}))
  const task=id=>({id,task_id:id,task_name:id,benchmark_id:'benchmark',scope:'benchmark',routes:[{id:'expert',operations}]})
  h.requests[0].resolve({schema_version:'generation-route-index.v1',catalog_status:{state:'ready',refreshing:false},total:2,page:1,page_size:10,benchmarks:[],items:[task('one'),task('two')],notes:[]});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='article').length,0)
  const select=nodes(h.tree).find(n=>n?.type==='select'&&n.props['aria-label']==='选择路线任务')
  select.props.onChange({target:{value:'two'}});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='article').length,1)
  for(const button of nodes(h.tree).filter(n=>n?.type==='button'&&/定位配置表单|定位官方来源|定位 ZIP 导入/.test(text(n))))button.props.onClick()
  assert.equal(opened.length,1)
  assert.deepEqual(Array.from(opened.map(x=>x.entrypoint.kind)),operations.map(x=>x.entrypoint.kind))
  assert.ok(opened.every(x=>x.task_id==='two'))
  assert.match(h.hash,/task_key=two/)
  h.unmount()
})

// DataAssetCenter reads one server-paginated browse page per route state.
const browseUrl = (mode, {query = '', page = 1} = {}) =>
  '/data-assets/browse?' + new URLSearchParams({mode, query, benchmark_id: '', kind: '', dataset_id: '', page: String(page), page_size: '20'})

test('data sources mount only the source list until an explicit operation', () => {
  const h=harness('DataAssetCenter.tsx',{showNotice(){},routeHash:'#/data/sources'})
  assert.deepEqual(Array.from(h.requests,request=>request.url),[browseUrl('sources')])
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
  h.requests[0].resolve({items:jobs.slice(0,20).map(x=>({...x,kind:'generation'})),page:1,total:23});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='tr').length,21)
  nodes(h.tree).find(n=>n?.type?.name==='Pagination').props.onPageChange(2);await h.flush()
  h.requests[1].resolve({items:jobs.slice(20).map(x=>({...x,kind:'generation'})),page:2,total:23});await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='tr').length,4);assert.match(h.hash,/list_page=2/)
  const link=nodes(h.tree).find(n=>n?.type==='a'&&n.props.className==='generation-task')
  assert.match(link.props.href,/job_id=/);assert.match(link.props.href,/list_page=2/)
  const jobId=new URLSearchParams(link.props.href.split('?')[1]).get('job_id'), routeHash=link.props.href
  h.unmount()
  const detail=harness('GenerationCenter.tsx',{view:'generations',refreshToken:0,showNotice(){},routeHash})
  assert.equal(find(detail,'/generations').length,0)
  find(detail,'/generations/'+jobId)[0].resolve(jobs.find(job=>job.id===jobId));await detail.flush()
  assert.match(text(detail.tree),/生成任务/);await detail.advance(10000);assert.equal(find(detail,'/generations/'+jobId).length,1)
  const back=nodes(detail.tree).find(n=>n?.type==='a'&&text(n).replace(/\s/g,'')==='返回生成任务')
  detail.route(back.props.href);await detail.flush()
  assert.match(detail.hash,/list_page=2/);assert.doesNotMatch(detail.hash,/job_id=/);detail.unmount()
})

test('dataset directory paginates twenty entries and returns to its filtered page', async () => {
  const h=harness('DataAssetCenter.tsx',{mode:'datasets',refreshToken:0,showNotice(){},routeHash:'#/data/datasets?q=task'})
  const datasets=Array.from({length:23},(_,index)=>({id:'dataset-'+index,task_id:'task-'+index,status:'READY',accepted_episodes:1,created_at:'2026-11-04',size_bytes:100,split:'TRAIN',episodes:[]}))
  const page=(number,items)=>({items:[],datasets:items,total:datasets.length,page:number,pages:2,benchmarks:[]})
  assert.deepEqual(Array.from(h.requests,request=>request.url),[browseUrl('datasets',{query:'task'})])
  find(h,browseUrl('datasets',{query:'task'}))[0].resolve(page(1,datasets.slice(0,20)));await h.flush()
  const cards=()=>nodes(h.tree).find(n=>n?.type?.name==='DatasetCards')
  assert.equal(cards().props.rows.length,20)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n)==='下一页').props.onClick();await h.flush()
  assert.match(h.hash,/list_page=2/)
  assert.equal(find(h,browseUrl('datasets',{query:'task',page:2})).length,1)
  find(h,browseUrl('datasets',{query:'task',page:2}))[0].resolve(page(2,datasets.slice(20)));await h.flush()
  assert.equal(cards().props.rows.length,3)
  const selected=cards().props.rows[0];cards().props.onOpen(selected);await h.flush()
  assert.match(h.hash,/dataset_id=/)
  assert.match(new URLSearchParams(h.hash.split('?')[1]).get('return_to'),/list_page=2/)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).replace(/\s/g,'')==='←返回数据集列表').props.onClick();await h.flush()
  assert.match(h.hash,/list_page=2/);assert.match(h.hash,/q=task/);assert.doesNotMatch(h.hash,/dataset_id=/)
  h.unmount()
})

function activeRecipeForm(extra = {}) {
  const h = harness('GenerationCenter.tsx', {...props, checking:false, refreshing:false, ...extra}, undefined, 'GenerationForm')
  toParameters(h); next(h)
  return h
}

test('a cold generation check reloads by its receipt and preserves the prepared budget', async () => {
  const data = new Map()
  const testStorage = {getItem: k => data.get(k) || null, setItem: (k,v) => data.set(k,v), removeItem: k => data.delete(k)}
  const first = activeRecipeForm({testStorage})
  actionButton(first, '检查并冻结计划').props.onClick()
  const posted = find(first, '/generation-plans')[0], request = JSON.parse(posted.init.body)
  assert.equal(posted.init.headers.Prefer, 'respond-async')
  const id = 'gcheck-' + 'c'.repeat(64), url = '/generation-plan-checks/' + id
  const queued = {kind:'generation_plan_check', id, status:'queued', plan_id:null}
  posted.resolve(queued)
  await first.flush()
  assert.match(text(first.tree), new RegExp(id))
  assert.equal(actionButton(first, '检查并冻结计划').props.disabled, true)
  assert.equal(find(first, url).length, 1)
  first.unmount()
  const second = harness('GenerationCenter.tsx', {...props, checking:false, refreshing:false, testStorage}, undefined, 'GenerationForm')
  assert.match(text(second.tree), new RegExp(id))
  assert.equal(find(second, '/generation-plans').length, 0)
  find(second, url)[0].resolve({...queued,status:'succeeded',plan_id:'verified-plan'})
  await second.flush()
  find(second, '/generation-plans/verified-plan')[0].resolve({id:'verified-plan',status:'READY',request,reasons:[]})
  await second.flush()
  next(second)
  assert.match(text(second.tree), /verified-plan/)
  assert.equal(find(second, '/generations').length, 0)
})

test('a changed configuration aborts preflight and discards its late plan', async () => {
  const h = activeRecipeForm()
  actionButton(h, '检查并冻结计划').props.onClick()
  const pending = find(h, '/generation-plans')[0]
  actionButton(h, '上一步').props.onClick()
  const field = nodes(h.tree).find(n => n?.type === 'label' && text(n).startsWith('目标合格轨迹'))
  assert.ok(field)
  nodes(field).find(n => n?.type === 'input').props.onChange({target:{value:'2'}})
  await h.flush()
  assert.equal(pending.init.signal.aborted, true)
  pending.resolve({id:'stale', status:'READY'}); await h.flush()
  next(h); assert.equal(actionButton(h, '下一步').props.disabled, true)
  assert.equal(actionButton(h, '开始生成'), undefined)
  actionButton(h, '检查并冻结计划').props.onClick()
  const current = find(h, '/generation-plans')[1]
  assert.equal(JSON.parse(current.init.body).target_episodes, 2)
  current.resolve({id:'current', status:'READY'}); await h.flush()
  assert.match(text(h.tree), /计划就绪，执行版本已固定/)
  next(h); assert.match(text(h.tree), /计划\s*current\s*已冻结/)
  assert.match(text(h.tree), /目标\s+2\s+条/)
  assert.equal(actionButton(h, '开始生成').props.disabled, false)
  h.unmount()
})

test('leaving submission ignores a late success without navigation or notice', async () => {
  const created = [], notices = []
  const h = activeRecipeForm({onCreated:job=>created.push(job), showNotice:message=>notices.push(message)})
  actionButton(h, '检查并冻结计划').props.onClick()
  find(h, '/generation-plans')[0].resolve({id:'fixed-plan', status:'READY'}); await h.flush()
  next(h); actionButton(h, '开始生成').props.onClick()
  const pending = find(h, '/generations')[0]
  assert.equal(pending.init.headers['Idempotency-Key'], 'fixed-plan')
  h.unmount()
  assert.equal(pending.init.signal.aborted, true)
  pending.resolve({id:'late-job'}); await h.flush()
  assert.deepEqual(created, []); assert.deepEqual(notices, [])
})

test('uncertain submission keeps the frozen plan and reuses its idempotency key', async () => {
  const notices = []
  const h = activeRecipeForm({showNotice:message=>notices.push(message)})
  actionButton(h, '检查并冻结计划').props.onClick()
  find(h, '/generation-plans')[0].resolve({id:'fixed-plan', status:'READY'}); await h.flush()
  next(h); actionButton(h, '开始生成').props.onClick()
  find(h, '/generations')[0].reject(new Error('connection lost')); await h.flush()
  assert.match(notices[0], /提交结果待核对/)
  actionButton(h, '开始生成').props.onClick()
  assert.equal(find(h, '/generations')[1].init.headers['Idempotency-Key'], 'fixed-plan')
  h.unmount()
})

for (const state of ['unverified', 'stale', 'unknown']) test(`native method matrix separates official, integrated and ${state} verification`, async () => {
  const h=harness('GenerationCapabilitiesPanel.tsx',{refreshToken:0,onOpen(){},routeHash:'#/data/routes'})
  const method=(route,status,count)=>({route,official:{status,note:'固定版本范围说明',evidence:[{path:'README.md',sha256:'a'.repeat(64),url:'https://github.com/example/source/blob/fixed/README.md'}]},integrated_recipe_count:count,integrated_task_count:count,verified_recipe_count:state==='unverified'?1:99,verification_state:state,bindings:[]})
  h.requests[0].resolve({schema_version:'generation-route-index.v1',catalog_status:{state:'ready',refreshing:false},total:0,page:1,page_size:10,benchmarks:[],items:[],notes:[],native_methods_reviewed_on:'2026-11-10',native_methods:[{id:'maniskill',version:'3.0.1',methods:[method('expert','documented',3)]},{id:'simpler',version:'fixed-source',methods:[method('replay','debug_only',0)]},{id:'robodojo',version:'fixed-eval-only',methods:[method('augmentation','not_provided',0)]}]})
  await h.flush()
  assert.match(text(h.tree),/官方提供、平台接入与当前验证/)
  assert.match(text(h.tree),/3 个任务，3 项配方/)
  assert.match(text(h.tree),/仅调试用途/)
  assert.match(text(h.tree),/该版本未提供/)
  assert.match(text(h.tree),/尚未接入/)
  if(state==='unverified') assert.match(text(h.tree),/1 \/ 3 项通过/)
  else {assert.doesNotMatch(text(h.tree),/99 \/ 3 项通过/);assert.match(text(h.tree),state==='stale'?/快照过期，待复核/:/等待环境检查/)}
  assert.equal(nodes(h.tree).find(n=>n?.type==='a'&&n.props.href.includes('/blob/')).props.rel,'noreferrer')
  h.unmount()
})

test('failed index refresh retains official metadata but withdraws current verification labels', async () => {
  const h=harness('GenerationCapabilitiesPanel.tsx',{refreshToken:0,onOpen(){},routeHash:'#/data/routes'})
  const method={route:'expert',official:{status:'documented',note:'固定依据',evidence:[]},integrated_recipe_count:1,integrated_task_count:1,verified_recipe_count:1,verification_state:'verified',bindings:[{id:'fixed',task_id:'task',robot_id:'robot',control_mode:'mode',current_verification:'verified'}]}
  h.requests[0].resolve({schema_version:'generation-route-index.v1',catalog_status:{state:'ready',refreshing:false},total:0,page:1,page_size:10,benchmarks:[],items:[],notes:[],native_methods:[{id:'maniskill',version:'3.0.1',methods:[method]}]});await h.flush()
  assert.match(text(h.tree),/1 \/ 1 项通过/)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('刷新索引')).props.onClick()
  h.requests.at(-1).reject(new Error('index unavailable'));await h.flush()
  assert.match(text(h.tree),/能力索引读取失败/)
  assert.match(text(h.tree),/固定依据/)
  assert.match(text(h.tree),/快照过期，待复核/)
  assert.doesNotMatch(text(h.tree),/1 \/ 1 项通过|当前快照验收通过/)
  h.unmount()
})

test('native validation freezes explicit purpose without claiming production admission', async () => {
  const selected={...recipe,available:false,reason:'no evidence',dependencies_ready:true,dependency_reason:''}
  const h=harness('GenerationCenter.tsx',{...props,recipes:[selected],checking:false,historical:false,refreshing:false},undefined,'GenerationForm')
  toParameters(h,selected)
  const freeze=()=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('检查并冻结计划'))
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  choose(h,'执行用途','NATIVE_VALIDATION')
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  assert.match(text(h.tree),/不代表能力已验证/)
  assert.doesNotMatch(text(h.tree),/此组合已通过生成验收/)
  next(h);freeze().props.onClick()
  const request=find(h,'/generation-plans')[0]
  assert.equal(JSON.parse(request.init.body).purpose,'NATIVE_VALIDATION')
  request.resolve({id:'validation-plan',status:'READY',reasons:[]});await h.flush()
  next(h);assert.match(text(h.tree),/开始原生验收/);assert.match(text(h.tree),/执行用途\s*原生验收/)
  actionButton(h,'生成方式与参数').props.onClick()
  choose(h,'执行用途','DATASET')
  assert.doesNotMatch(text(h.tree),/开始原生验收|开始生成/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  assert.equal(actionButton(h,'预检与冻结').props.disabled,true)
  h.unmount()
})

test('validation form cannot infer readiness from an old status or available flag', () => {
  for (const dependencies_ready of [false,undefined]) {
    const selected={...recipe,dependencies_ready,validation_status:'dependencies_checked',dependency_reason:'源示范缺失'}
    const h=harness('GenerationCenter.tsx',{...props,recipes:[selected]},undefined,'GenerationForm')
    toParameters(h,selected);choose(h,'执行用途','NATIVE_VALIDATION')
    assert.equal(actionButton(h,'下一步').props.disabled,true)
    assert.match(text(h.tree),/源示范缺失/)
    h.unmount()
  }
})

test('task choices distinguish dataset and validation eligibility and explain invalid budgets', () => {
  const selected={...recipe,available:false,dependencies_ready:true}
  const h=harness('GenerationCenter.tsx',{...props,recipes:[selected]},undefined,'GenerationForm')
  choose(h,'目标任务',selected.task_id)
  assert.match(text(h.tree),/普通生成 0 项 · 原生验收 1 项/)
  actionButton(h,'配置原生验收').props.onClick()
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).startsWith('脚本／运动规划')).props.onClick()
  choose(h,'后端配方',selected.id)
  const option=nodes(h.tree).find(n=>n?.type==='option'&&n.props.value===selected.id)
  assert.match(text(option),/可原生验收/)
  const candidates=()=>nodes(nodes(h.tree).find(n=>n?.type==='label'&&text(n).startsWith('最多尝试候选'))).find(n=>n?.type==='input')
  candidates().props.onChange({target:{value:'1'}})
  assert.equal(candidates().props['aria-invalid'],true)
  assert.match(text(h.tree),/最多尝试候选至少为 20/)
  assert.equal(actionButton(h,'下一步').props.disabled,true)
  candidates().props.onChange({target:{value:'20'}})
  assert.equal(candidates().props['aria-invalid'],false)
  assert.equal(actionButton(h,'下一步').props.disabled,false)
  h.unmount()
})

test('a retained dataset draft does not erase the receipt for an official source during a catalog reload', async () => {
  const data=new Map(), testStorage={getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k)}
  const local={...officialMimicgen,id:'fixture.dataset',source_kind:'dataset'}
  const recipes=[local,officialMimicgen]
  const h=harness('GenerationCenter.tsx',{...props,recipes,testStorage,checking:false,refreshing:false},undefined,'GenerationForm')
  toParameters(h,local)
  choose(h,'源示范数据集','prior-dataset')
  choose(h,'后端配方',officialMimicgen.id)
  next(h)
  actionButton(h,'检查并冻结计划').props.onClick()
  const submit=find(h,'/generation-plans')[0],id='gcheck-'+'e'.repeat(64)
  assert.equal(JSON.parse(submit.init.body).source_dataset_id,undefined)
  submit.resolve({kind:'generation_plan_check',id,status:'queued',plan_id:null});await h.flush()
  h.update({recipes:[],checking:true});await h.flush()
  h.update({recipes,checking:false});await h.flush()
  assert.match(text(h.tree),new RegExp(id))
  assert.ok([...data.values()].some(v=>v.includes(id)))
  assert.equal(find(h,'/generation-plans').length,1)
  h.unmount()
})


test('a prior partial receipt does not mask the current transport error', async () => {
 const h=harness('GenerationCenter.tsx',{...props,checking:false,refreshing:false,checkedAt:null,catalogError:'Failed to fetch',
  partialEvidence:false,refreshReceipt:{id:'prior',outcome:'partial',completed_at:'2026-10-26T00:00:10Z'}},undefined,'GenerationForm')
 toParameters(h); await h.flush()
 const error=nodes(h.tree).find(node=>node?.type?.name==='ResourceError')
 assert.equal(error.props.text,'配方检查失败：Failed to fetch')
 assert.doesNotMatch(text(h.tree),/部分配方验收证据暂不可读/)
 h.unmount()
})
