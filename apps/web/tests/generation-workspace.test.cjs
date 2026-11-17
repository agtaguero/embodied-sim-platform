// Actual TSX with isolated API promises. No production writes or workers.
const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const base = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = base.slice(0, base.indexOf("test('"))
  .replace('const context = {', 'const context = {Error, crypto:{randomUUID:()=>"fixture-key"}, setTimeout:window.setTimeout, clearTimeout:window.clearTimeout,')
  .replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './generation-navigation') return load('generation-navigation.ts'); if (dependency === './api')")
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text:rawText,find} = holder.exports
const text = value => rawText(value).replace(/\s+/g, ' ').trim()
const button = (h,label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).trim() === label)
const control = (h,label) => nodes(h.tree).find(n => n?.props?.['aria-label'] === label)
const page = (items,total=items.length,current=1) => ({items,total,page:current,pages:Math.max(1,Math.ceil(total/100)),page_size:100})
const job = (id) => ({id,recipe_id:'pick cube',status:'succeeded',created_at:'2026-11-04T00:00:00Z',accepted_episodes:1,requested_episodes:1,dataset_id:'dataset-'+id})
const model = (id='m') => ({id,algorithm:'pi05-libero',model_kind:'vision_language_action',status:'READY',execution_profile:'libero-raw-two-camera-v1',name:id})
const plan = (id='p') => ({id,status:'COMPLETE',archived:false,created_at:'2026-11-04T01:00:00Z',request:{name:'Model plan',target_episodes:1,max_candidates:1},attempts:[],outcomes:{SUCCESS:0,TASK_FAILURE:1,EXECUTION_ERROR:0},published_episodes:1,unique_source_families:1,elapsed_seconds:4,reserved_storage_bytes:20,candidate_policy_seeds:[42],conditions:[],storage_budget_scope:'rollout'})
const member = (id='child') => ({kind:'generation',plan_id:id,name:id,route:'expert',target_unit:'successful_demonstrations',target_episodes:1,available:true,expected_sha256:'sha',initial_output_bytes:1024,initial_wall_seconds:10,inputs:[],reasons:[],status:'COMPLETE',settled:true,accepted_episodes:1,outputs:[],child_jobs:[],attempts:[],shortfall:0,attempted_candidates:1})
const batch = (id='b') => ({id,name:'Batch',status:'COMPLETE',created_at:'2026-11-04T02:00:00Z',archived:false,epoch:0,plan_sha256:'sha',elapsed_seconds:4,budgets:{max_elapsed_seconds:10,max_dispatches:1,max_reserved_output_bytes:1024,max_inflight:1},usage:{dispatches:1,reserved_output_bytes:1024},totals:{by_unit:[{unit:'successful_demonstrations',target:1,produced:1},{unit:'complete_rollouts',target:2,produced:2}],attempted_candidates:3,outcomes:{},unique_source_families:1},members:[member()],available_actions:[]})
const tasks = (kind='all') => harness('GenerationTasksPanel.tsx',{refreshToken:0,routeHash:`#/data/tasks?kind=${kind}`})
const posts = h => h.requests.filter(r=>r.init.method==='POST')

test('unified tasks reads every page and preserves independent quantities and data destinations', async () => {
 const h=tasks()
 find(h,'/generations')[0].resolve({items:[job('j')]})
 find(h,'/generation-batches?page=1&page_size=100')[0].resolve(page(Array.from({length:100},(_,i)=>batch('p'+i)),101))
 await h.flush()
 assert.equal(find(h,'/generation-batches?page=2&page_size=100').length,1)
 find(h,'/generation-batches?page=2&page_size=100')[0].resolve(page([batch('p100')],101,2)); await h.flush()
 assert.match(text(h.tree),/共 102 条记录/); assert.match(text(h.tree),/1 \/ 1 成功示范；2 \/ 2 完整模型回合/)
 const pagination=nodes(h.tree).find(n=>n?.type?.name==='Pagination');assert.equal(pagination.props.total,102)
 assert.equal(posts(h).length,0);h.unmount()
})

test('failed/inconsistent page never advertises a partial source as the complete total',async()=>{
 const h=tasks('batch')
 find(h,'/generation-batches?page=1&page_size=100')[0].resolve(page(Array.from({length:100},(_,i)=>batch('p'+i)),101));await h.flush()
 find(h,'/generation-batches?page=2&page_size=100')[0].resolve(page([batch('p0')],101,2));await h.flush()
 assert.match(text(h.tree),/任务分页发生变化.*该类型未计入当前列表/);assert.doesNotMatch(text(h.tree),/共 100 条记录/)
 button(h,'重试').props.onClick();await h.flush();find(h,'/generation-batches?page=1&page_size=100')[1].resolve(page([batch()]));await h.flush()
 assert.match(text(h.tree),/共 1 条记录/);h.unmount()
})

test('switching task type aborts old traversal and global refresh updates terminal lists',async()=>{
 const h=tasks('batch'),old=find(h,'/generation-batches?page=1&page_size=100')[0]
 h.route('#/data/tasks?kind=generation');assert.equal(old.init.signal.aborted,true)
 old.resolve(page([batch('stale')]));find(h,'/generations')[0].resolve({items:[job('j')]});await h.flush()
 assert.doesNotMatch(text(h.tree),/stale/);h.update({refreshToken:1});assert.equal(find(h,'/generations').length,2)
 find(h,'/generations')[1].resolve({items:[]});await h.flush();assert.match(text(h.tree),/没有匹配/);h.unmount()
})

test('active task polling stops on leave and terminal sources do not idle poll',async()=>{
 const h=tasks('generation');find(h,'/generations')[0].resolve({items:[{...job('j'),status:'running'}]});await h.flush();await h.advance(10000)
 assert.equal(find(h,'/generations').length,2);find(h,'/generations')[1].resolve({items:[job('j')]});await h.flush();await h.advance(30000)
 assert.equal(find(h,'/generations').length,2);h.unmount()
})

test('batch creation separates plan selection from budget confirmation, preserving chosen identities',async()=>{
 const h=harness('GenerationBatchWorkbench.tsx',{routeHash:'#/data/create?method=batch',refreshToken:0,showNotice(){},onOpenDataset(){}})
 find(h,'/generation-batches/options?page=1&page_size=8')[0].resolve({...page([member()]),page_size:8});await h.flush()
 assert.equal(control(h,'批次名称'),undefined);assert.equal(h.requests.some(r=>r.url==='/generation-batches?page=1&page_size=10'),false)
 control(h,'选择子计划 child').props.onChange({target:{checked:true}});await h.flush();button(h,'下一步：核对 1 项计划与预算').props.onClick();await h.flush()
 assert.ok(control(h,'批次名称'));assert.equal(control(h,'选择子计划 child'),undefined)
 h.update({refreshToken:1});find(h,'/generation-batches/options?page=1&page_size=8')[1].resolve({...page([]),page_size:8});await h.flush();assert.match(text(h.tree),/已选 1 \/ 32 项/);assert.equal(posts(h).length,0);h.unmount()
})

test('terminal batch details refresh without loading history and display one selected member',async()=>{
 const h=harness('GenerationBatchWorkbench.tsx',{routeHash:'#/data/tasks?kind=batch&batch_id=b',refreshToken:0,showNotice(){},onOpenDataset(){}})
 find(h,'/generation-batches/b')[0].resolve({...batch(),members:[member('first'),member('second')]});await h.flush()
 assert.equal(h.requests.some(r=>r.url.includes('?page=')),false);button(h,'成员与产物（ 2 ）').props.onClick();await h.flush()
 control(h,'选择批次成员').props.onChange({target:{value:'1'}});await h.flush()
 const article=nodes(h.tree).find(n=>n?.type==='article'&&n.props.className==='gb-member');assert.match(text(article),/second/);assert.doesNotMatch(text(article),/first/)
 h.update({refreshToken:1});assert.equal(find(h,'/generation-batches/b').length,2);h.unmount()
})

test('ordinary job terminal refresh and on-demand logs preserve exact run and data context',async()=>{
 const h=harness('GenerationCenter.tsx',{view:'generations',routeHash:'#/data/tasks?kind=generation&job_id=j&return_to=%23%2Fdata%2Ftasks%3Fbatch_id%3Db',refreshToken:0,showNotice(){}})
 find(h,'/generations/j')[0].resolve(job('j'));await h.flush();assert.equal(h.requests.some(r=>r.url.includes('/logs')),false)
 button(h,'运行日志').props.onClick();await h.flush();assert.equal(find(h,'/generations/j/logs?cursor=0').length,1)
 h.update({refreshToken:1});assert.equal(find(h,'/generations/j').length,2);find(h,'/generations/j')[1].resolve(job('j'));await h.flush();button(h,'任务概况与产物').props.onClick();await h.flush();button(h,'查看发布数据').props.onClick();await h.flush()
 const target=new URLSearchParams(h.hash.split('?')[1]).get('return_to');assert.match(target,/job_id=j/);assert.match(target,/return_to=/);h.unmount()
})

test('dataset detail refresh clears stale content and never infers import from failed generation',async()=>{
 const h=harness('GenerationCenter.tsx',{id:'d',refreshToken:0,onClose(){},onDeleted(){}},undefined,'DatasetDetail')
 const data={id:'d',task_id:'task',status:'REJECTED',accepted_episodes:0,target_episodes:1,episodes:[],split:'TRAIN',native_success_verified:false}
 find(h,'/datasets/d')[0].resolve(data);await h.flush();assert.match(text(h.tree),/原生成功未验证/);assert.doesNotMatch(text(h.tree),/导入示范/)
 h.update({refreshToken:1});assert.equal(find(h,'/datasets/d').length,2);h.update({id:'next'});assert.equal(find(h,'/datasets/d')[1].init.signal.aborted,true)
 find(h,'/datasets/d')[1].resolve({...data,task_id:'stale'});await h.flush();assert.doesNotMatch(text(h.tree),/stale/);h.unmount()
})


test('task search is URL-backed, resets pagination and survives detail return with its selected page',async()=>{
 const h=tasks('generation')
 const jobs=Array.from({length:23},(_,i)=>({...job('j'+i),recipe_id:'Keep '+i})).concat({...job('exclude'),recipe_id:'Other'})
 find(h,'/generations')[0].resolve({items:jobs});await h.flush()
 nodes(h.tree).find(n=>n?.type?.name==='Pagination').props.onPageChange(2);await h.flush()
 control(h,'搜索生成任务').props.onChange({target:{value:'Keep'}});await h.flush()
 let params=new URLSearchParams(h.hash.split('?')[1]);assert.equal(params.get('q'),'Keep');assert.equal(params.get('list_page'),'1');assert.equal(params.get('kind'),'generation')
 assert.equal(nodes(h.tree).find(n=>n?.type?.name==='Pagination').props.total,23)
 nodes(h.tree).find(n=>n?.type?.name==='Pagination').props.onPageChange(2);await h.flush()
 const link=nodes(h.tree).find(n=>n?.type==='a'&&n.props.className==='generation-task'),detailHash=link.props.href
 params=new URLSearchParams(detailHash.split('?')[1]);assert.equal(params.get('q'),'Keep');assert.equal(params.get('list_page'),'2');assert.equal(params.get('return_to'),h.hash)
 h.unmount()
 const detail=harness('GenerationCenter.tsx',{view:'generations',routeHash:detailHash,refreshToken:0,showNotice(){}})
 const id=params.get('job_id');find(detail,'/generations/'+id)[0].resolve(jobs.find(item=>item.id===id));await detail.flush()
 button(detail,'返回生成任务').props.onClick();await detail.flush()
 const back=detail.hash;params=new URLSearchParams(back.split('?')[1]);assert.equal(params.get('q'),'Keep');assert.equal(params.get('list_page'),'2');assert.equal(params.has('job_id'),false);detail.unmount()
 const restored=harness('GenerationTasksPanel.tsx',{routeHash:back,refreshToken:0});find(restored,'/generations')[0].resolve({items:jobs});await restored.flush()
 assert.equal(control(restored,'搜索生成任务').props.value,'Keep');const paging=nodes(restored.tree).find(n=>n?.type?.name==='Pagination');assert.equal(paging.props.page,2);assert.equal(paging.props.total,23);restored.unmount()
})

test('legacy rollout preview and recheck discard responses after version changes and leaving',async()=>{
 const version=id=>({id,archived:false,availability:'AVAILABLE',integrity:'PASSED',readability:'PASSED',descriptor:{files:[]},rollout_binding:{report:{outcome:'TASK_FAILURE',steps:3,frames:4,model_id:'legacy',policy_seed:42}}})
 let changed=0
 const h=harness('RolloutStatus.tsx',{version:version('first'),onChanged:()=>changed++},undefined,'RolloutStatus')
 button(h,'首帧双相机').props.onClick();await h.flush()
 const old=find(h,'/data-asset-versions/first/rollout-preview?frame=0')[0]
 h.update({version:version('second')});assert.equal(old.init.signal.aborted,true)
 old.resolve({frame:99,agentview_png_base64:'stale',wrist_png_base64:'stale'});await h.flush()
 assert.equal(nodes(h.tree).filter(n=>n?.type==='img').length,0)
 button(h,'重新校验与格式读回').props.onClick();await h.flush()
 const check=find(h,'/data-asset-versions/second/rollout-check')[0]
 h.unmount();assert.equal(check.init.signal.aborted,true);check.resolve({readability:'PASSED'});await h.flush()
 assert.equal(changed,0)
})

test('new generation opens the task-first wizard and keeps batch, validation and retired entries distinct',()=>{
 const h=harness('GenerationCenter.tsx',{routeHash:'#/data/create',refreshToken:0,showNotice(){}})
 const form=()=>nodes(h.tree).find(n=>n?.type?.name==='GenerationForm')
 assert.ok(form());assert.equal(form().props.taskIndex.type.name,'GenerationCapabilitiesPanel')
 const links=nodes(h.tree).filter(n=>n?.type==='a').map(n=>n.props.href)
 assert.ok(links.includes('#/data/create?method=batch'));assert.ok(links.includes('#/data/create?method=validation'))
 assert.doesNotMatch(text(h.tree),/模型采集/)
 h.route('#/data/create?method=choose');assert.ok(form())
 h.route('#/data/create?method=recipe');assert.ok(form())
 h.route('#/data/create?method=model');assert.match(text(h.tree),/模型采集已退役/);assert.equal(form(),undefined)
 assert.equal(h.requests.some(r=>r.url.includes('/model-generation')),false);h.unmount()
})

test('native job registers official readback and refreshes the same completed job',async()=>{
 const notices=[]
 const h=harness('GenerationCenter.tsx',{view:'generations',routeHash:'#/data/tasks?job_id=j',refreshToken:0,showNotice:(...a)=>notices.push(a)})
 find(h,'/generations/j')[0].resolve({...job('j'),purpose:'NATIVE_VALIDATION'});await h.flush()
 assert.match(text(h.tree),/能力准入还需官方 LeRobot/)
 button(h,'官方导出、读回并登记验收').props.onClick();await h.flush()
 const request=find(h,'/generations/j/validation')[0];assert.equal(request.init.method,'POST')
 assert.equal(button(h,'官方导出、读回并登记验收').props.disabled,true)
 request.resolve({status:'passed'});await h.flush()
 assert.equal(find(h,'/generations/j').length,2)
 find(h,'/generations/j')[1].resolve({...job('j'),purpose:'NATIVE_VALIDATION',native_validation:{status:'passed',accepted_episodes:1,target_episodes:1,recorded_at:'2026-11-10T00:00:00Z',dataset_id:'dataset-j'}});await h.flush()
 assert.match(text(h.tree),/已登记 1 \/ 1 条成功轨迹证据/)
 assert.equal(button(h,'官方导出、读回并登记验收'),undefined)
 assert.equal(notices.length,1);h.unmount()
})

test('late native acceptance response cannot refresh or notify a different job',async()=>{
 const notices=[]
 const h=harness('GenerationCenter.tsx',{view:'generations',routeHash:'#/data/tasks?job_id=j',refreshToken:0,showNotice:(...a)=>notices.push(a)})
 find(h,'/generations/j')[0].resolve({...job('j'),purpose:'NATIVE_VALIDATION'});await h.flush()
 button(h,'官方导出、读回并登记验收').props.onClick();await h.flush()
 const request=find(h,'/generations/j/validation')[0]
 h.route('#/data/tasks?job_id=next');await h.flush()
 request.resolve({status:'passed'});await h.flush()
 assert.equal(notices.length,0);assert.equal(find(h,'/generations/next').length,1)
 assert.equal(h.hash,'#/data/tasks?job_id=next');h.unmount()
})
