// Real TSX and isolated API promises; these fixtures are not native acceptance.
const assert=require('node:assert/strict'),{test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const base=fs.readFileSync(path.join(__dirname,'polling.test.cjs'),'utf8'),holder={exports:{}}
const prefix=base.slice(0,base.indexOf("test('"))
 .replace('const context = {','const context = {Error, crypto: {randomUUID:()=>require("node:crypto").randomUUID()},')
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text:rawText,find}=holder.exports
const text=value=>rawText(value).replace(/\s+/g,' ').trim()
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n)===label)
const control=(h,label)=>nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const catalogUrl='/generation-recipes?background=true'
const recipe=(id='r',extra={})=>({id,name:id,benchmark_id:'maniskill',task_id:'pick',backend_id:'sapien',method:'SCRIPT_PLANNER',robot_id:'panda',dependencies_ready:true,...extra})
const catalog=items=>({items,catalog_status:{state:'ready',refreshing:false}})
const start=async(items=[recipe()],datasets=[])=>{
 const h=harness('NativeValidationWorkbench.tsx',{refreshToken:0})
 find(h,catalogUrl)[0].resolve(catalog(items));await h.flush()
 button(h,'选择全部筛选结果').props.onClick();await h.flush()
 const options=find(h,'/generation-source-datasets?task_id=pick&page=1')
 assert.equal(find(h,'/datasets').length,0)
 if(options.length){options[0].resolve({items:datasets,pages:1});await h.flush()}
 return h
}
const planFor=(request,index)=>({id:'plan-'+index,sha256:'a'.repeat(64),status:'READY',reasons:[],request:JSON.parse(request.init.body)})
const preflight=async(h,count)=>{
 button(h,'预检并冻结所选计划').props.onClick();await h.flush()
 for(let i=0;i<count;i++){
  const request=find(h,'/generation-plans')[i];assert.ok(request,`sequential plan ${i}`)
  request.resolve(planFor(request,i));await h.flush()
 }
}
const preview=()=>({status:'READY',reasons:[],members:[]})

for(const state of ['loading','error'])test(`unchecked recipe definitions allow fresh preflight during catalog ${state}`,async()=>{
 const h=harness('NativeValidationWorkbench.tsx',{refreshToken:0})
 find(h,catalogUrl)[0].resolve({items:[recipe('official',{dependencies_ready:undefined,method:'SOURCE_REPLAY',source_kind:'official'})],
  catalog_status:{state,refreshing:state==='loading',declared_only:true,stale:true,error:state==='error'?'scan failed':undefined}})
 await h.flush()
 assert.match(text(h.tree),/当前仅显示配方定义/);assert.doesNotMatch(text(h.tree),/当前显示历史快照/)
 assert.equal(button(h,'选择全部筛选结果').props.disabled,false)
 button(h,'选择全部筛选结果').props.onClick();await h.flush()
 assert.equal(button(h,'预检并冻结所选计划').props.disabled,false)
 button(h,'预检并冻结所选计划').props.onClick();await h.flush()
 const request=find(h,'/generation-plans')[0];assert.equal(JSON.parse(request.init.body).recipe_id,'official')
 request.resolve({...planFor(request,0),status:'BLOCKED',reasons:['源资产未安装']});await h.flush()
 assert.match(text(h.tree),/源资产未安装/)
 assert.equal(button(h,'核对并保存全部批次').props.disabled,true);h.unmount()
})

test('empty loading catalog cannot preflight or select recipes',async()=>{
 const h=harness('NativeValidationWorkbench.tsx',{refreshToken:0})
 find(h,catalogUrl)[0].resolve({items:[],catalog_status:{state:'loading',refreshing:true}})
 await h.flush()
 assert.equal(button(h,'选择全部筛选结果').props.disabled,true)
 assert.equal(button(h,'预检并冻结所选计划').props.disabled,true)
 assert.equal(find(h,'/generation-plans').length,0);h.unmount()
})

test('partially readable dependency refresh stays selectable and shows when the scan ended', async () => {
 const h = harness('NativeValidationWorkbench.tsx', {refreshToken:0})
 find(h,catalogUrl)[0].resolve({items:[recipe('readable')], catalog_status:{
  state:'error', refreshing:false, checked_at:null, stale:true, error:'部分证据暂不可读',
  evidence_unavailable:true, explicit_refresh:{id:'refresh', outcome:'partial', completed_at:'2026-10-26T00:00:10Z'},
 }})
 await h.flush()
 assert.match(text(h.tree),/最近一次刷新于 .*结束/)
 assert.match(text(h.tree),/部分证据暂不可读/)
 assert.doesNotMatch(text(h.tree),/目录读取失败|当前显示历史快照/)
 assert.equal(button(h,'选择全部筛选结果').props.disabled,false)
 h.unmount()
})

test('a later storage failure keeps its context after a partial refresh', async () => {
 const h=harness('NativeValidationWorkbench.tsx',{refreshToken:0})
 find(h,catalogUrl)[0].resolve({items:[recipe('historical')],catalog_status:{
  state:'error',refreshing:false,checked_at:null,stale:true,cached:true,error:'S3 timeout',
  explicit_refresh:{id:'refresh',outcome:'partial',completed_at:'2026-10-26T00:00:10Z'}
 }})
 await h.flush()
 assert.match(text(h.tree),/目录读取失败：S3 timeout/)
 assert.match(text(h.tree),/当前显示历史快照/)
 h.unmount()
})

test('all 423 selected recipes freeze sequentially and partition into bounded native batches',async()=>{
 const h=await start(Array.from({length:423},(_,i)=>recipe('r'+i)))
 assert.match(text(h.tree),/已选 423 项/)
 await preflight(h,423)
 assert.match(text(h.tree),/分为 14 批/)
 for(const request of find(h,'/generation-plans'))assert.equal(JSON.parse(request.init.body).purpose,'NATIVE_VALIDATION')
 button(h,'核对并保存全部批次').props.onClick();await h.flush()
 for(let i=0;i<14;i++){
  const check=find(h,'/generation-batches/preview')[i];assert.ok(check)
  const body=JSON.parse(check.init.body);assert.equal(body.members.length,i===13?7:32)
  assert.equal(body.max_inflight,null);assert.equal(body.max_dispatches,body.members.length)
  assert.equal(body.max_reserved_output_bytes,body.members.length*1024**3)
  assert.ok(body.max_elapsed_seconds<=604800)
  check.resolve(preview());await h.flush()
  const create=find(h,'/generation-batches')[i];assert.equal(create.init.body,check.init.body)
  create.resolve({id:'batch-'+i});await h.flush()
 }
 assert.equal(new Set(find(h,'/generation-batches').map(r=>r.init.headers['Idempotency-Key'])).size,14)
 assert.equal(h.requests.some(r=>r.url.endsWith('/start')||r.url==='/generations'),false)
 assert.match(text(h.tree),/查看与启动批次 batch-13/)
 assert.equal(button(h,'继续核对并保存剩余批次').props.disabled,true);h.unmount()
})

test('week-long parent budget splits even below 32 members without truncating child budgets',async()=>{
 const h=await start(Array.from({length:8},(_,i)=>recipe('r'+i)))
 control(h,'每项时间上限（秒）').props.onChange({target:{value:'86400'}});await h.flush()
 await preflight(h,8);assert.match(text(h.tree),/分为 2 批/)
 button(h,'核对并保存全部批次').props.onClick();await h.flush()
 const body=JSON.parse(find(h,'/generation-batches/preview')[0].init.body)
 assert.equal(body.members.length,6);assert.equal(body.max_elapsed_seconds,60+6*86430);h.unmount()
})

test('fresh backend dependency refusal and missing dataset source block batch creation',async()=>{
 const h=await start([recipe('ready'),recipe('absent',{dependencies_ready:false,dependency_reason:'机器人资产缺失'}),recipe('replay',{method:'SOURCE_REPLAY',source_kind:'dataset'})])
 await preflight(h,1)
 assert.equal(find(h,'/generation-plans').length,2)
 const absent=find(h,'/generation-plans')[1]
 absent.resolve({...planFor(absent,1),status:'BLOCKED',reasons:['机器人资产缺失']});await h.flush()
 assert.match(text(h.tree),/已检查 3 \/ 3 项，就绪 1\s*，未就绪 2/)
 assert.match(text(h.tree),/机器人资产缺失/);assert.match(text(h.tree),/请选择同任务的有效源数据集/)
 assert.equal(button(h,'核对并保存全部批次').props.disabled,true);h.unmount()
})

test('replay uses selected same-task source split and bounded candidates; official replay needs no dataset',async()=>{
 const h=await start([recipe('r',{method:'SOURCE_REPLAY',source_kind:'dataset'}),recipe('official',{method:'SOURCE_REPLAY',source_kind:'official',source_episode_count:3})],[{id:'source',task_id:'pick',status:'READY',split:'DEV',accepted_episodes:2},{id:'wrong',task_id:'other',status:'READY',split:'TRAIN',accepted_episodes:5}])
 const select=control(h,'源数据集 r');assert.doesNotMatch(text(select),/wrong/)
 select.props.onChange({target:{value:'source'}});await h.flush();await preflight(h,2)
 const requests=find(h,'/generation-plans').map(r=>JSON.parse(r.init.body))
 assert.equal(requests[0].source_dataset_id,'source');assert.equal(requests[0].split,'DEV');assert.equal(requests[0].max_candidates,2)
 assert.equal(requests[1].source_dataset_id,undefined);assert.equal(requests[1].max_candidates,3);h.unmount()
})

test('lost second batch response retries original key without repeating saved batch or rejecting its claimed plans',async()=>{
 const h=await start(Array.from({length:33},(_,i)=>recipe('r'+i)))
 await preflight(h,33);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve(preview());await h.flush()
 find(h,'/generation-batches')[0].resolve({id:'saved-first'});await h.flush()
 find(h,'/generation-batches/preview')[1].resolve(preview());await h.flush()
 const lost=find(h,'/generation-batches')[1];lost.reject(new Error('connection lost'));await h.flush()
 assert.match(text(h.tree),/saved-first/);assert.match(text(h.tree),/connection lost/)
 assert.equal(button(h,'结束本轮，配置下一轮').props.disabled,true)
 button(h,'继续核对并保存剩余批次').props.onClick();await h.flush()
 const retry=find(h,'/generation-batches')[2]
 assert.equal(retry.init.body,lost.init.body);assert.equal(retry.init.headers['Idempotency-Key'],lost.init.headers['Idempotency-Key'])
 assert.equal(find(h,'/generation-batches/preview').length,2)
 retry.resolve({id:'saved-second'});await h.flush()
 assert.equal(button(h,'结束本轮，配置下一轮').props.disabled,false);h.unmount()
})

test('preview refusal never sends create and allows a new configuration round',async()=>{
 const h=await start();await preflight(h,1);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve({status:'BLOCKED',reasons:['源版本已归档'],members:[]});await h.flush()
 assert.equal(find(h,'/generation-batches').length,0);assert.match(text(h.tree),/源版本已归档/)
 button(h,'结束本轮，配置下一轮').props.onClick();await h.flush()
 assert.equal(button(h,'预检并冻结所选计划').props.disabled,false);h.unmount()
})

test('changing configuration invalidates existing plans and late responses; leaving aborts the sequence',async()=>{
 const h=await start([recipe('a'),recipe('b')]);await preflight(h,2)
 control(h,'每项成功目标').props.onChange({target:{value:'2'}});await h.flush()
 assert.match(text(h.tree),/旧预检结果失效/);assert.equal(button(h,'核对并保存全部批次').props.disabled,true)
 button(h,'预检并冻结所选计划').props.onClick();await h.flush()
 const old=find(h,'/generation-plans')[2]
 control(h,'每项成功目标').props.onChange({target:{value:'3'}});await h.flush()
 assert.equal(old.init.signal.aborted,true);old.resolve(planFor(old,2));await h.flush()
 assert.equal(find(h,'/generation-plans').length,3)
 button(h,'预检并冻结所选计划').props.onClick();await h.flush()
 const final=find(h,'/generation-plans')[3];h.unmount();assert.equal(final.init.signal.aborted,true)
 final.resolve(planFor(final,3));await h.flush();assert.equal(find(h,'/generation-plans').length,4)
})

test('stopping after create submission preserves uncertain identity and ignores its late response',async()=>{
 const h=await start();await preflight(h,1);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve(preview());await h.flush()
 const old=find(h,'/generation-batches')[0];button(h,'停止后续请求').props.onClick();await h.flush()
 assert.equal(old.init.signal.aborted,true);old.resolve({id:'late'});await h.flush();assert.doesNotMatch(text(h.tree),/查看与启动批次 late/)
 button(h,'继续核对并保存剩余批次').props.onClick();await h.flush()
 assert.equal(find(h,'/generation-batches')[1].init.headers['Idempotency-Key'],old.init.headers['Idempotency-Key']);h.unmount()
})

test('invalid numeric inputs stay local and official source overflow is freshly checked by backend',async()=>{
 const h=await start([recipe('r',{method:'SOURCE_REPLAY',source_kind:'official',source_episode_count:1})])
 control(h,'每条步数上限').props.onChange({target:{value:'1.5'}});await h.flush();assert.equal(button(h,'预检并冻结所选计划').props.disabled,true)
 control(h,'每条步数上限').props.onChange({target:{value:'2000'}});control(h,'每项成功目标').props.onChange({target:{value:'2'}});await h.flush()
 button(h,'预检并冻结所选计划').props.onClick();await h.flush()
 const request=find(h,'/generation-plans')[0];assert.equal(JSON.parse(request.init.body).max_candidates,10)
 request.resolve({...planFor(request,0),status:'BLOCKED',reasons:['官方源只有 1 条示范，候选预算不可超过源数量']});await h.flush()
 assert.match(text(h.tree),/官方源只有 1 条示范/);assert.equal(button(h,'核对并保存全部批次').props.disabled,true);h.unmount()
})

test('creation route offers bulk native acceptance without mounting unrelated generation polls',()=>{
 const h=harness('GenerationCenter.tsx',{view:'generations',refreshToken:0,routeHash:'#/data/create?method=validation',showNotice(){}})
 assert.ok(nodes(h.tree).some(n=>n?.type?.name==='NativeValidationWorkbench'));assert.equal(h.requests.length,0);h.unmount()
 const entry=harness('GenerationCenter.tsx',{view:'generations',refreshToken:0,routeHash:'#/data/create',showNotice(){}})
 assert.ok(nodes(entry.tree).some(n=>n?.type==='a'&&n.props.href==='#/data/create?method=validation'));entry.unmount()
})


test('newly installed official source reaches fresh preflight despite stale missing-dependency snapshot',async()=>{
 const h=await start([recipe('installed',{method:'SOURCE_REPLAY',source_kind:'official',source_episode_count:0,dependencies_ready:false,dependency_reason:'官方示范尚未准备'})])
 await preflight(h,1)
 assert.equal(JSON.parse(find(h,'/generation-plans')[0].init.body).max_candidates,10)
 assert.match(text(h.tree),/已检查 1 \/ 1 项，就绪 1\s*，未就绪 0/)
 assert.equal(button(h,'核对并保存全部批次').props.disabled,false);h.unmount()
})

for(const status of [409,422])test(`definite HTTP ${status} create rejection unlocks reset and new preflight`,async()=>{
 const h=await start();await preflight(h,1);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve(preview());await h.flush()
 find(h,'/generation-batches')[0].reject(Object.assign(new Error('计划已被认领'),{status}));await h.flush()
 assert.equal(button(h,'结束本轮，配置下一轮').props.disabled,false)
 assert.match(text(h.tree),/创建已被拒绝/)
 button(h,'结束本轮，配置下一轮').props.onClick();await h.flush()
 assert.equal(button(h,'预检并冻结所选计划').props.disabled,false)
 assert.equal(find(h,'/generation-batches').length,1);h.unmount()
})

for(const status of [408,500])test(`HTTP ${status} remains uncertain`,async()=>{
 const h=await start();await preflight(h,1);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve(preview());await h.flush()
 find(h,'/generation-batches')[0].reject(Object.assign(new Error('unknown'),{status}));await h.flush()
 assert.equal(button(h,'结束本轮，配置下一轮').props.disabled,true);h.unmount()
})

test('rejection on retry cannot erase an earlier ambiguous create',async()=>{
 const h=await start();await preflight(h,1);button(h,'核对并保存全部批次').props.onClick();await h.flush()
 find(h,'/generation-batches/preview')[0].resolve(preview());await h.flush()
 find(h,'/generation-batches')[0].reject(new Error('lost'));await h.flush()
 button(h,'继续核对并保存剩余批次').props.onClick();await h.flush()
 find(h,'/generation-batches')[1].reject(Object.assign(new Error('conflict'),{status:409}));await h.flush()
 assert.equal(button(h,'结束本轮，配置下一轮').props.disabled,true);h.unmount()
})
