// Execute actual components with isolated API promises. No live data is deleted.
const assert=require('node:assert/strict'),{test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const source=fs.readFileSync(path.join(__dirname,'polling.test.cjs'),'utf8'),holder={exports:{}}
const prefix=source.slice(0,source.indexOf("test('"))
 .replace("if (dependency === './api')", "if (dependency === './ProtocolExecutionPanel') return load('ProtocolExecutionPanel.tsx'); if (['./protocol-plan-types','./protocol-plan-status','./external-models'].includes(dependency)) return load(dependency.slice(2)+'.ts'); if (dependency === './api')")
 .replace('const context = {', "const context = {Error, fetch: (url, init) => api(url.replace(/^\\/api/, ''), init).then(value => ({ok:true,status:200,json:async()=>value})),")
 .replace('scrollTo() {},','scrollTo() {}, confirm() {return false},')
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console,Error})
const {harness,nodes,text,find}=holder.exports
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&(n.props['aria-label']===label||text(n).trim()===label))
const child=(h,name)=>nodes(h.tree).find(n=>n?.type?.name===name)
const nav=values=>new URLSearchParams(values)
const target={id:'item',name:'固定记录',path:'/protocol-plans/item',kind:'方案',location:''}
const plan={id:'p',name:'方案名称',archived:false,created_at:'2026-11-04T00:00:00Z',binding:{catalog_status:'current',planner_status:'current'},plan:{protocol:{id:'libero-full130-platform-adapter.v2'},requested_base_tasks:1,requested_cases:2,selected_configurations:1,protocol_expected_cases:6500,reference_selected_cases:2,configurations:[],deviations:[],incomplete_aggregation_groups:[],blockers:[]}}
const stream={stream_id:'s',status:'STOPPED',task_id:'task',task_count:1,eval_seed:42,requested_cases:2,requested_slots:2,scored:1,success:0,failure:1,unexecuted:1,official_denominator:50,full_denominator:100,reasons:[],can_execute:true,can_resume:true,can_cancel:false,state:{cursor:1}}
const execution={id:'e',name:'任务名称',plan_id:'p',model_id:'m',model_name:'模型',protocol:{id:'libero-full130-platform-adapter.v2'},protocol_id:'robocasa-target50-pretrain.v2',created_at:'2026-11-04T00:00:00Z',status:'STOPPED',streams:[stream],requested_cases:2,official_denominator:50,scored:1,success:0,failure:1,rejected:0,unexecuted:1,reasons:[],classification:'official_subset',counts:{},progress:{completed_cases:1,finished_cases:1,successes:0,denominator:2,coverage:.5,success_rate:null},started:false,can_resume:true,execution_available:true}
const starts=[
 {file:'ProtocolPlansPanel.tsx',view:'protocols',kind:'方案',label:'方案名称',endpoint:'/protocol-plans',size:12,record:plan,listLabel:'删除方案 方案名称'},
 {file:'ProtocolPlansPanel.tsx',view:'protocols',kind:'任务集',label:'方案名称',endpoint:'/protocol-task-sets',size:12,record:plan,listLabel:'删除任务集 方案名称',params:{kind:'task_set'}},
 {file:'LiberoTasksWorkspace.tsx',view:'libero',kind:'任务',endpoint:'/protocol-executions',size:20,record:{...execution,status:'READY'},listLabel:'删除任务 e'},
 {file:'RobotwinEvaluationsPanel.tsx',view:'robotwin',kind:'任务',endpoint:'/robotwin-executions',size:20,record:execution,listLabel:'删除任务 任务名称'},
 {file:'RobocasaEvaluationsPanel.tsx',view:'robocasa',kind:'任务',endpoint:'/robocasa-executions',size:20,record:execution,listLabel:'删除任务 任务名称'},
]

test('confirmation cancellation performs no request; busy blocks duplicate submission and close',async()=>{
 let closed=0,deleted=0
 const h=harness('DeleteEvaluationDialog.tsx',{target,onClose:()=>closed++,onDeleted:()=>deleted++})
 button(h,'取消').props.onClick();assert.equal(closed,1);assert.equal(h.requests.length,0)
 button(h,'确认删除').props.onClick();await h.flush();assert.equal(h.requests[0].url,target.path);assert.equal(h.requests[0].init.method,'DELETE')
 button(h,'正在删除…').props.onClick();button(h,'取消').props.onClick();await h.flush();assert.equal(h.requests.length,1);assert.equal(closed,1)
 h.requests[0].resolve({id:'item',deleted:true,retained_runs:true});await h.flush();assert.equal(deleted,1);h.unmount()
})
test('reference conflicts stay in confirmation with precise reason and permit a deliberate retry',async()=>{
 let deleted=0
 const h=harness('DeleteEvaluationDialog.tsx',{target,onClose(){},onDeleted:()=>deleted++})
 button(h,'确认删除').props.onClick();h.requests[0].reject(new Error('仍被任务 execution-123 引用'));await h.flush()
 assert.match(text(h.tree),/execution-123/);assert.equal(deleted,0);assert.equal(button(h,'确认删除').props.disabled,false)
 button(h,'确认删除').props.onClick();h.requests[1].resolve({id:'wrong',deleted:true});await h.flush();assert.match(text(h.tree),/未确认删除结果/);assert.equal(deleted,0);h.unmount()
})
test('navigation unmount aborts deletion reads and ignores even a late successful response',async()=>{
 let deleted=0
 const h=harness('DeleteEvaluationDialog.tsx',{target,onClose(){},onDeleted:()=>deleted++})
 button(h,'确认删除').props.onClick();const request=h.requests[0];h.unmount();assert.equal(request.init.signal.aborted,true)
 request.resolve({id:'item',deleted:true});await h.flush();assert.equal(deleted,0)
})
for(const spec of starts){
 test(`${spec.view}/${spec.kind}: list cancel, stale navigation and last-page deletion use exact scope`,async()=>{
  const params={page:'list',offset:String(spec.size),...spec.params,...(spec.view==='protocols'?{filter:'archived'}:{})}
  const h=harness(spec.file,{active:true,navigation:nav(params),routeHash:`#/evaluation/${spec.view}?${nav(params)}`})
  h.requests[0].resolve({items:[spec.record],total:spec.size+1});await h.flush();button(h,spec.listLabel).props.onClick();await h.flush()
  let dialog=child(h,'DeleteEvaluationDialog');assert.equal(dialog.props.target.path,`${spec.endpoint}/${spec.record.id}`)
  dialog.props.onClose();await h.flush();assert.equal(child(h,'DeleteEvaluationDialog'),undefined);assert.equal(h.requests.some(r=>r.init.method==='DELETE'),false)
  button(h,spec.listLabel).props.onClick();await h.flush();h.update({navigation:nav({...params,offset:'0'})});assert.equal(child(h,'DeleteEvaluationDialog'),undefined)
  h.update({navigation:nav(params)});h.requests.at(-1).resolve({items:[spec.record],total:spec.size+1});await h.flush();assert.equal(child(h,'DeleteEvaluationDialog'),undefined)
  button(h,spec.listLabel).props.onClick();await h.flush();child(h,'DeleteEvaluationDialog').props.onDeleted();await h.flush()
  const route=nav(h.hash.split('?')[1]);assert.equal(route.get('offset'),'0');if(spec.params)assert.equal(route.get('kind'),'task_set');if(spec.view==='protocols')assert.equal(route.get('filter'),'archived')
  assert.match(text(h.tree),/已有运行记录和录像保留/);assert.equal(child(h,'DeleteEvaluationDialog'),undefined);h.unmount()
 })
}
test('same-page deletion refreshes the list without abandoning its current offset',async()=>{
 const h=harness('LiberoTasksWorkspace.tsx',{active:true,navigation:nav({page:'list',offset:'20'}),routeHash:'#/evaluation/libero?page=list&offset=20'})
 h.requests[0].resolve({items:[execution,{...execution,id:'other'}],total:22});await h.flush();button(h,'删除任务 e').props.onClick();await h.flush();child(h,'DeleteEvaluationDialog').props.onDeleted();await h.flush()
 assert.equal(find(h,'/protocol-executions?offset=20&limit=20').length,2);assert.match(h.hash,/offset=20/);h.unmount()
})
for(const spec of starts){
 test(`${spec.view}/${spec.kind}: detail deletion clears record and case route selections`,async()=>{
  const params=spec.view==='protocols'?{[spec.kind==='任务集'?'set':'plan']:'p',tab:'cases'}:{execution:'e',plan:'p',stream:'s',area:'evidence',case:'c',candidate:'1/1',attempt:'a'}
  const h=harness(spec.file,{active:true,navigation:nav(params),routeHash:`#/evaluation/${spec.view}?${nav(params)}`})
  find(h,`${spec.endpoint}/${spec.record.id}`)[0].resolve(spec.record);await h.flush()
  if(spec.view==='protocols')child(h,'ProtocolPlanDetails').props.onDelete()
  else if(spec.view==='libero')child(h,'ProtocolExecutionWorkspace').props.onDelete()
  else button(h,'删除任务').props.onClick()
  await h.flush();child(h,'DeleteEvaluationDialog').props.onDeleted();await h.flush()
  const route=nav(h.hash.split('?')[1]);for(const key of ['execution','plan','set','stream','case','candidate','attempt','area'])assert.equal(route.has(key),false,key)
  assert.equal(child(h,'DeleteEvaluationDialog'),undefined);h.unmount()
 })
}
test('deleted fixed snapshots keep evidence but remove execution, copy, archive and delete actions',()=>{
 const h=harness('ProtocolPlansPanel.tsx',{record:{...plan,deleted:true},kind:'plan',active:true,busy:false,onArchive(){},onCopy(){},onDelete(){}},undefined,'ProtocolPlanDetails')
 assert.ok(child(h,'DeletedEvaluationNotice'));assert.equal(button(h,'删除方案'),undefined);assert.equal(button(h,'复制并调整'),undefined)
 assert.equal(nodes(h.tree).some(n=>n?.type==='a'&&text(n).includes('选择模型')),false)
 button(h,'身份与管理').props.onClick();assert.equal(button(h,'归档记录'),undefined);assert.ok(nodes(h.tree).some(n=>n?.type==='a'&&text(n).includes('下载固定案例报告')));h.unmount()
})
test('deleted LIBERO task detail retains tabs but hides start, resume, cancel and delete',async()=>{
 const h=harness('ProtocolExecutionPanel.tsx',{plan:{id:'p',archived:false,protocolId:execution.protocol.id},active:true,navigation:nav({execution:'e'}),onDelete(){},onNavigate(){}})
 find(h,'/protocol-executions/e')[0].resolve({...execution,deleted:true,status:'succeeded'});await h.flush()
 assert.ok(child(h,'DeletedEvaluationNotice'));for(const label of ['启动任务','恢复取消／异常案例','取消任务','删除任务'])assert.equal(button(h,label),undefined)
 assert.ok(button(h,'案例与结果'));h.unmount()
})
for(const spec of starts.filter(s=>['robotwin','robocasa'].includes(s.view))){
 test(`${spec.view}: deleted details never expose executable controls, and active tasks cannot be deleted`,async()=>{
  const h=harness(spec.file,{active:true,navigation:nav({execution:'e',stream:'s'})})
  find(h,`${spec.endpoint}/e`)[0].resolve({...execution,deleted:true});await h.flush();assert.ok(child(h,'DeletedEvaluationNotice'));assert.equal(button(h,'删除任务'),undefined)
  assert.equal(nodes(h.tree).some(n=>n?.type==='button'&&/启动此|恢复此/.test(text(n))),false);assert.ok(button(h,'案例与结果'));h.unmount()
  const list=harness(spec.file,{active:true,navigation:nav({page:'list'})});list.requests[0].resolve({items:[{...execution,status:'RUNNING'}],total:1});await list.flush();assert.equal(button(list,spec.listLabel).props.disabled,true);list.unmount()
 })
}
