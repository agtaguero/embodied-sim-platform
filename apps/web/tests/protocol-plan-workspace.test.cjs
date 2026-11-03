const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './protocol-plan-types') return load('protocol-plan-types.ts'); if (dependency === './protocol-plan-status') return load('protocol-plan-status.ts'); if (dependency === './api')").replace('scrollTo() {},', 'scrollTo() {}, confirm() { return false },')
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find};', {require,module:moduleHarness,__dirname,setImmediate,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find} = moduleHarness.exports
const navigation = values => new URLSearchParams(values)
const component = (h,name) => nodes(h.tree).find(n=>n?.type?.name===name)
const button = (h,label) => nodes(h.tree).find(n=>n?.type==='button' && text(n).replace(/\s/g,'')===label.replace(/\s/g,''))
const plan = (values={}) => ({id:'saved',name:'Frozen name',created_at:'2026-11-03T00:00:00Z',archived:false,binding:{catalog_status:'current',planner_status:'current'},selection:{protocol_id:'libero-full130-platform-adapter.v2',expected_sha256:'hash'},plan:{protocol:{id:'libero-full130-platform-adapter.v2',sha256:'hash'},protocol_expected_cases:6500,reference_selected_cases:50,requested_cases:50,requested_base_tasks:1,selected_configurations:1,deviations:[],incomplete_aggregation_groups:[],blockers:[],configurations:[]},...values})
const start = values => harness('ProtocolPlansPanel.tsx',{active:true,navigation:navigation(values),routeHash:'#/evaluation/protocols'+(Object.keys(values).length?'?'+navigation(values):'')})

test('default page loads paged saved records, not a protocol editor or full case list', async()=>{
 const h=start({});assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/protocol-plans?offset=0&limit=12&archived=false')
 h.requests[0].resolve({items:[plan()],total:13});await h.flush()
 assert.match(text(h.tree),/Frozen name/);assert.equal(component(h,'ProtocolPlanEditor'),undefined)
 button(h,'下一页').props.onClick();await h.flush();assert.match(h.hash,/offset=12/)
 h.unmount()
})

test('fixed detail has no editable name and mismatched identities remove execution navigation',()=>{
 const render=record=>harness('ProtocolPlansPanel.tsx',{record,kind:'plan',active:true,busy:false,onArchive(){},onCopy(){}},undefined,'ProtocolPlanDetails')
 const h=render(plan());assert.equal(h.requests.length,0);assert.equal(nodes(h.tree).some(n=>n?.type==='input'),false)
 const links=nodes(h.tree).filter(n=>n?.type==='a');assert.ok(links.some(n=>n.props.href==='#/evaluation/libero?plan=saved'))
 for(const record of [plan({archived:true}),plan({binding:{catalog_status:'current',planner_status:'changed'}}),plan({plan:{...plan().plan,protocol:{id:'robodojo-simulation42.v1'}}})]){
  h.update({record});assert.equal(nodes(h.tree).some(n=>n?.type==='a' && /选择模型/.test(text(n))),false)
 }
 h.unmount()
})

test('cases load on demand and abort when leaving the cases tab',async()=>{
 const h=harness('ProtocolPlansPanel.tsx',{record:plan(),kind:'plan',active:true,busy:false,onArchive(){},onCopy(){}},undefined,'ProtocolPlanDetails')
 button(h,'案例清单').props.onClick();await h.flush();assert.equal(h.requests[0].url,'/protocol-plans/saved/cases?offset=0&limit=25')
 h.requests[0].resolve({items:[],total:50});await h.flush();assert.doesNotMatch(text(h.tree),/等待适配|规划快照待适配/)
 button(h,'范围与参数').props.onClick();await h.flush();assert.equal(h.requests[0].init.signal.aborted,true)
 h.unmount()
})

test('failed catalog refresh preserves the mounted editor and existing draft source',async()=>{
 const h=start({page:'new',fromPlan:'saved'})
 find(h,'/evaluation-protocols')[0].resolve({items:[]});find(h,'/protocol-plans/saved')[0].resolve(plan());await h.flush()
 assert.equal(component(h,'ProtocolPlanEditor').props.source.id,'saved')
 component(h,'ProtocolPlanEditor').props.onDirtyChange(true);await h.flush();h.update({active:false});h.update({active:true})
 find(h,'/evaluation-protocols')[1].reject(new Error('offline'));find(h,'/protocol-plans/saved')[1].reject(new Error('offline'));await h.flush()
 assert.match(text(h.tree),/请求失败/);assert.equal(component(h,'ProtocolPlanEditor').props.source.id,'saved')
 h.unmount()
})

test('a hidden dirty draft rejects replacement by another protocols record',async()=>{
 const h=start({page:'new'});find(h,'/evaluation-protocols')[0].resolve({items:[]});await h.flush()
 component(h,'ProtocolPlanEditor').props.onDirtyChange(true);await h.flush();h.update({active:false})
 // The component's toolbar uses the real guarded navigator, including while hidden.
 button(h,'返回方案列表').props.onClick();await h.flush();assert.match(h.hash,/page=new/)
 h.unmount()
})

test('saving clears draft protection and navigates to the exact new fixed record',async()=>{
 const h=start({page:'new'});find(h,'/evaluation-protocols')[0].resolve({items:[]});await h.flush()
 component(h,'ProtocolPlanEditor').props.onDirtyChange(true);await h.flush()
 component(h,'ProtocolPlanEditor').props.onSaved(plan({id:'new/fixed?record'}),'plan');await h.flush()
 assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('plan'),'new/fixed?record');assert.equal(new URLSearchParams(h.hash.split('?')[1]).has('page'),false)
 h.unmount()
})

test('late detail responses cannot replace a newly selected record',async()=>{
 const h=start({plan:'first'});const request=h.requests[0]
 h.update({navigation:navigation({plan:'second'})});assert.equal(request.init.signal.aborted,true)
 find(h,'/protocol-plans/second')[0].resolve(plan({id:'second'}));await h.flush();request.resolve(plan({id:'first'}));await h.flush()
 assert.equal(component(h,'ProtocolPlanDetails').props.record.id,'second');h.unmount()
})

test('global refresh and explicit retry reload a failed fixed detail without navigation',async()=>{
 const h=start({plan:'saved'});h.requests[0].reject(new Error('temporary'));await h.flush()
 assert.ok(button(h,'重新读取固定方案'))
 h.update({refreshToken:1});await h.flush();assert.equal(find(h,'/protocol-plans/saved').length,2)
 find(h,'/protocol-plans/saved')[1].reject(new Error('temporary again'));await h.flush()
 button(h,'重新读取固定方案').props.onClick();await h.flush();assert.equal(find(h,'/protocol-plans/saved').length,3)
 find(h,'/protocol-plans/saved')[2].resolve(plan({archived:true}));await h.flush()
 assert.equal(component(h,'ProtocolPlanDetails').props.record.archived,true)
 assert.match(h.hash,/plan=saved/);h.unmount()
})

test('global refresh reloads lists, and keeps a dirty editor mounted while source and catalog refresh',async()=>{
 const list=start({});list.requests[0].resolve({items:[plan()],total:1});await list.flush()
 list.update({refreshToken:1});await list.flush();assert.equal(list.requests.length,2);list.unmount()
 const h=start({page:'new',fromPlan:'saved'});find(h,'/evaluation-protocols')[0].resolve({items:[]});find(h,'/protocol-plans/saved')[0].resolve(plan());await h.flush()
 component(h,'ProtocolPlanEditor').props.onDirtyChange(true);await h.flush();h.update({refreshToken:1});await h.flush()
 assert.equal(component(h,'ProtocolPlanEditor').props.source.id,'saved')
 find(h,'/evaluation-protocols')[1].reject(new Error('temporary'));find(h,'/protocol-plans/saved')[1].reject(new Error('temporary'));await h.flush()
 assert.equal(component(h,'ProtocolPlanEditor').props.source.id,'saved')
 button(h,'重新读取协议与来源').props.onClick();await h.flush()
 assert.equal(find(h,'/evaluation-protocols').length,3);assert.equal(find(h,'/protocol-plans/saved').length,3)
 assert.match(h.hash,/fromPlan=saved/);h.unmount()
})

test('case refresh retains pagination and a failed case read has an explicit retry',async()=>{
 const h=harness('ProtocolPlansPanel.tsx',{record:plan(),kind:'plan',active:true,busy:false,refreshToken:0,onArchive(){},onCopy(){}},undefined,'ProtocolPlanDetails')
 button(h,'案例清单').props.onClick();await h.flush();h.requests[0].resolve({items:[],total:60});await h.flush()
 button(h,'下一页案例').props.onClick();await h.flush();h.requests[1].resolve({items:[],total:60});await h.flush()
 h.update({refreshToken:1});await h.flush();assert.equal(h.requests[2].url,'/protocol-plans/saved/cases?offset=25&limit=25')
 h.requests[2].reject(new Error('temporary'));await h.flush();button(h,'重新读取案例清单').props.onClick();await h.flush()
 assert.equal(h.requests[3].url,h.requests[2].url)
 h.update({active:false,refreshToken:2});await h.flush();assert.equal(h.requests.length,4)
 assert.equal(h.requests[3].init.signal.aborted,true);h.unmount()
})

test('saved lineage links to the source kind and exposes its frozen digest, including legacy references',()=>{
 const render=record=>harness('ProtocolPlansPanel.tsx',{record,kind:'plan',active:true,busy:false,onArchive(){},onCopy(){}},undefined,'ProtocolPlanDetails')
 const h=render(plan({source:{kind:'task_set',id:'pts/source?1',name:'Source tasks',plan_sha256:'a'.repeat(64)}}))
 assert.ok(nodes(h.tree).some(n=>n?.type==='a'&&n.props.href==='#/evaluation/protocols?set=pts%2Fsource%3F1'&&text(n)==='Source tasks'))
 button(h,'身份与管理').props.onClick();assert.match(text(h.tree),/来源方案摘要/);assert.match(text(h.tree),/a{64}/)
 h.update({record:plan({source_plan_id:'old-source'})});assert.ok(nodes(h.tree).some(n=>n?.type==='a'&&n.props.href==='#/evaluation/protocols?plan=old-source'))
 h.unmount()
})
