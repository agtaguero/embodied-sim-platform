const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './batch-evaluation-workspace') return load('batch-evaluation-workspace.ts'); if (dependency === './api')").replace('scrollTo() {},', 'scrollTo() {}, confirm() {return props.confirm === true},').replace('const context = {', "const context = {crypto:{randomUUID:()=> Math.random().toString()},")
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find}=holder.exports
const nav=values=>new URLSearchParams(values), control=(h,label)=>nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).trim()===label)
const start=values=>harness('ComposedEvaluationsPanel.tsx',{active:true,navigation:nav(values),routeHash:'#/evaluation/composed'+(Object.keys(values).length?'?'+nav(values):'')})
const applyRoute=h=>h.update({navigation:new URLSearchParams(h.hash.split('?')[1]||'')})
const sourcePlan=(id='p1',protocol='libero-full130-reference.v1')=>({id,name:'Plan '+id,archived:false,plan:{protocol:{id:protocol},classification:'reference',sha256:'plan-hash',case_set_sha256:'case-hash',requested_cases:10,effective_case_denominator:20,protocol_expected_cases:130}})
const model=(id,extra={})=>({id,name:'Model '+id,model_kind:'vision_language_action',algorithm:'pi05-libero',status:'READY',manifest_sha256:id+'-manifest',...extra})
const models=[model('pi-current'),model('pi-old'),model('not-ready',{algorithm:'oft-libero10',status:'BLOCKED'}),model('groot',{algorithm:'groot17-libero10'}),model('rt',{execution_profile:'robotwin-aloha-agilex-joint.v1'}),model('rc',{execution_profile:'robocasa-pandaomron-pi05.v1'}),model('external-1',{model_kind:'external_policy_v2',family_name:'External',version:1}),model('external-2',{model_kind:'external_policy_v2',family_name:'External',version:2})]
const options={models,source_plans:{items:[sourcePlan(),sourcePlan('rtp','robotwin-easy-hard.v2'),sourcePlan('rcp','robocasa-target50-target.v2')],total:3},defaults:{capture:true}}
const member=(id='a',extra={})=>({member_id:id,selection:{plan_id:'p1',model_id:'pi-current',capture:true},source:{plan_id:'p1',name:'Plan p1',protocol:{id:'libero-full130-reference.v1'},classification:'reference',denominators:{requested_cases:10,effective_case_denominator:20}},model:models[0],status:'READY',reasons:[],runnable_cases:10,blocked_cases:0,...extra})
const definition=(id='b1',members=[member(),member('b')])=>({id,name:'Frozen batch',status:'READY',archived:false,members,aggregate_score:null,official_score_available:false})
const run=(id='r1',extra={})=>({...definition(),id,plan_id:'b1',status:'pending',started:false,can_resume:false,...extra})
const readyOptions=async(h,value=options)=>{find(h,'/composed-evaluations/options?offset=0&limit=10').at(-1).resolve(value);await h.flush()}
const readyDetail=async(h,value=run())=>{find(h,'/composed-evaluations/runs/'+value.id).at(-1).resolve(value);await h.flush();find(h,'/composed-evaluations/plans/b1').at(-1).resolve(definition());await h.flush()}
const chooseSource=async(h,id)=>{control(h,'批量来源方案').props.onChange({target:{value:id}});await h.flush()}
const selectModels=async h=>{for (const n of nodes(control(h,'批量模型版本')).filter(n=>n?.type==='input').slice(0,2))n.props.onChange({target:{checked:true}});await h.flush();button(h,'加入所选成员').props.onClick();await h.flush()}

test('batch landing is a URL-paged definition list without catalog or execution reads',async()=>{
 const h=start({});assert.deepEqual(Array.from(h.requests,r=>r.url),['/composed-evaluations/plans?offset=0&limit=10']);h.requests[0].resolve({items:[definition()],total:21});await h.flush();assert.match(text(h.tree),/Frozen batch/);assert.equal(control(h,'批量来源方案'),undefined)
 nodes(h.tree).find(n=>n?.type?.name==='Pager').props.onChange(10);applyRoute(h);assert.match(h.hash,/page=list&offset=10/);assert.equal(h.requests.at(-1).url,'/composed-evaluations/plans?offset=10&limit=10');h.unmount()
})

test('each plan offers its current matching profile and keeps external releases separate',async()=>{
 const h=start({page:'new'});await readyOptions(h);await chooseSource(h,'p1');let labels=text(control(h,'批量模型版本'));assert.match(labels,/pi-current/);assert.match(labels,/groot/);assert.match(labels,/external-1/);assert.match(labels,/external-2/);assert.doesNotMatch(labels,/pi-old|not-ready|Model rt|Model rc/)
 await chooseSource(h,'rtp');labels=text(control(h,'批量模型版本'));assert.match(labels,/暂无匹配/);assert.doesNotMatch(labels,/Model rt|pi-current|Model rc|external-/)
 await chooseSource(h,'rcp');labels=text(control(h,'批量模型版本'));assert.match(labels,/Model rc/);assert.doesNotMatch(labels,/pi-current|Model rt/);h.unmount()
})

test('three-step creation posts explicit plan-model members and preserves seed and budget options',async()=>{
 const h=start({page:'new',step:'1'});await readyOptions(h);await chooseSource(h,'p1');await selectModels(h);assert.equal(button(h,'下一步：检查资格').props.disabled,false)
 control(h,'成员 1 参考种子').props.onChange({target:{value:'41'}});await h.flush();button(h,'下一步：检查资格').props.onClick();applyRoute(h);button(h,'检查批量资格').props.onClick();await h.flush();const preview=find(h,'/composed-evaluations/preview')[0];const payload=JSON.parse(preview.init.body);assert.deepEqual(payload.members.map(m=>[m.plan_id,m.model_id]),[['p1','pi-current'],['p1','groot']]);assert.equal(payload.members[0].reference_seed,41)
 preview.resolve(definition());await h.flush();button(h,'下一步：确认保存').props.onClick();applyRoute(h);control(h,'批量名称').props.onChange({target:{value:'Renamed batch'}});await h.flush();assert.equal(button(h,'保存批量定义').props.disabled,false);button(h,'保存批量定义').props.onClick();await h.flush();const saved=find(h,'/composed-evaluations/plans')[0];assert.equal(JSON.parse(saved.init.body).name,'Renamed batch');assert.ok(saved.init.headers['Idempotency-Key']);saved.resolve(definition('new-batch'));await h.flush();assert.match(h.hash,/plan=new-batch&area=run/);h.unmount()
})

test('history reuse retains old identity and demands explicit model replacement',async()=>{
 const old=member('old',{selection:{plan_id:'p1',model_id:'pi-old',capture:true},model:models[1]});const h=start({plan:'b1'});find(h,'/composed-evaluations/plans/b1')[0].resolve(definition('b1',[old,member('second',{selection:{plan_id:'p1',model_id:'groot',capture:true},model:models[3]})]));await h.flush();button(h,'调整成员后另存').props.onClick();applyRoute(h);await readyOptions(h);assert.equal(control(h,'成员 1 模型版本').props.value,'pi-old');assert.match(text(h.tree),/须显式重选/);assert.equal(button(h,'下一步：检查资格').props.disabled,true)
 control(h,'成员 1 模型版本').props.onChange({target:{value:'pi-current'}});await h.flush();assert.equal(control(h,'成员 1 模型版本').props.value,'pi-current');assert.equal(button(h,'下一步：检查资格').props.disabled,false);h.unmount()
})

test('legacy run-only and execution links resolve independent detail and link all task sources',async()=>{
 const members=[member('lib',{execution_id:'le',execution:{plan_id:'libero-copy',counts:{}},copied_plan_id:'older-copy'}),member('rt',{selection:{plan_id:'rtp',model_id:'rt',capture:true,source_kind:'robotwin_native'},execution_id:'re',copied_plan_id:'robotwin-copy'}),member('rc',{selection:{plan_id:'rcp',model_id:'rc',capture:true,source_kind:'robocasa_native_stream'},execution_id:'ce'})]
 const h=start({run:'r1',execution:'re'});await readyDetail(h,run('r1',{members}));assert.equal(h.requests.length,2);assert.equal(control(h,'批量来源方案'),undefined);assert.equal(button(h,'成员与结果').props['aria-pressed'],true)
 const cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');const rendered=cards.type(cards.props);const links=nodes(rendered).filter(n=>n?.type==='a').map(n=>n.props.href);assert.deepEqual(Array.from(links,v=>v.split('?')[0]),['#/evaluation/libero','#/evaluation/protocols','#/evaluation/robocasa']);assert.match(links[0],/execution=le&plan=libero-copy/);assert.doesNotMatch(links[0],/older-copy/);assert.match(links[1],/plan=robotwin-copy/);assert.doesNotMatch(links[1],/execution=/);assert.match(links[2],/execution=ce&area=run/);assert.doesNotMatch(links[2],/plan=/);assert.equal(h.requests.some(r=>/cases|candidates|protocol-executions/.test(r.url)),false);h.unmount()
})

test('wrong plan-run pairs show a mismatch and do not expose run commands',async()=>{
 const h=start({plan:'wrong',run:'r1'});find(h,'/composed-evaluations/runs/r1')[0].resolve(run());await h.flush();assert.match(text(h.tree),/指定运行不属于/);assert.equal(button(h,'启动全部成员'),undefined);h.unmount()
})

test('blocked members require explicit partial dispatch and preserve the original run payload',async()=>{
 const h=start({plan:'b1',run:'r1'});await readyDetail(h,run('r1',{members:[member(),member('blocked',{status:'BLOCKED',runnable_cases:0,blocked_cases:20})]}));assert.equal(button(h,'启动全部成员').props.disabled,true);assert.equal(button(h,'仅执行可用子项').props.disabled,false);button(h,'仅执行可用子项').props.onClick();await h.flush();const post=find(h,'/composed-evaluations/runs/r1/execute')[0];assert.deepEqual(JSON.parse(post.init.body),{allow_partial:true});post.resolve(run());await h.flush();assert.match(text(h.tree),/未执行项仍保留在原分母/);h.unmount()
})

test('hidden workspaces abort reads and writes, retain drafts, and ignore late navigation',async()=>{
 const h=start({page:'new'});await readyOptions(h);await chooseSource(h,'p1');await selectModels(h);h.update({active:false});h.update({active:true});await readyOptions(h);assert.equal(control(h,'成员 1 模型版本').props.value,'pi-current');button(h,'下一步：检查资格').props.onClick();applyRoute(h);button(h,'检查批量资格').props.onClick();await h.flush();const preview=find(h,'/composed-evaluations/preview')[0];h.update({active:false});assert.equal(preview.init.signal.aborted,true);preview.resolve(definition());await h.flush();assert.equal(button(h,'下一步：确认保存').props.disabled,true);h.unmount()
 const d=start({plan:'b1'});find(d,'/composed-evaluations/plans/b1')[0].resolve(definition());await d.flush();button(d,'原样复制定义').props.onClick();await d.flush();const copy=find(d,'/composed-evaluations/plans/b1/copy')[0];d.update({active:false});assert.equal(copy.init.signal.aborted,true);copy.resolve(definition('late'));await d.flush();assert.doesNotMatch(d.hash,/late/);d.unmount()
})

test('draft leave and overwrite both require confirmation while module switching keeps it',async()=>{
 const h=start({page:'new'});await readyOptions(h);await chooseSource(h,'p1');await selectModels(h);button(h,'返回批量列表').props.onClick();assert.match(h.hash,/page=new/)
 h.update({active:false});h.route('#/evaluation/models');assert.equal(h.hash,'#/evaluation/models');h.update({active:true});h.route('#/evaluation/composed?page=new');applyRoute(h);await readyOptions(h);assert.equal(control(h,'成员 1 模型版本').props.value,'pi-current')
 h.update({confirm:true});button(h,'返回批量列表').props.onClick();applyRoute(h);assert.match(h.hash,/page=list/);h.update({confirm:false});button(h,'新建批量评测').props.onClick();assert.match(h.hash,/page=list/);button(h,'继续草稿').props.onClick();applyRoute(h);assert.equal(control(h,'成员 1 模型版本').props.value,'pi-current');h.unmount()
})

test('active run polling stops on hide and commands cannot bind to a newly selected run',async()=>{
 const h=start({plan:'b1',run:'r1'});await readyDetail(h,run('r1',{status:'running',started:true}));assert.equal(h.timers.size,1);button(h,'取消批量运行').props.onClick();await h.flush();const post=find(h,'/composed-evaluations/runs/r1/cancel')[0];h.update({navigation:nav({plan:'b1',run:'r2'})});assert.equal(post.init.signal.aborted,true);post.resolve(run('r1',{status:'cancelled'}));await h.flush();assert.doesNotMatch(text(h.tree),/已请求取消/);h.update({active:false});const requestCount=h.requests.length;await h.advance(20000);assert.equal(h.requests.length,requestCount);h.unmount()
})

test('archived definitions block create and resume while keeping explicit unarchive available',async()=>{
 const h=start({plan:'b1',run:'r1',area:'identity'});find(h,'/composed-evaluations/runs/r1')[0].resolve(run('r1',{status:'cancelled',started:true,can_resume:true}));find(h,'/composed-evaluations/plans/b1')[0].resolve({...definition(),archived:true});await h.flush();assert.match(text(h.tree),/定义已归档/);button(h,'解除归档').props.onClick();await h.flush();const unarchive=find(h,'/composed-evaluations/plans/b1/archive')[0];assert.deepEqual(JSON.parse(unarchive.init.body),{archived:false});h.unmount()
 const r=start({plan:'b1',run:'r1'});find(r,'/composed-evaluations/runs/r1')[0].resolve(run('r1',{status:'cancelled',started:true,can_resume:true}));find(r,'/composed-evaluations/plans/b1')[0].resolve({...definition(),archived:true});await r.flush();assert.equal(button(r,'恢复取消／异常案例').props.disabled,true);r.unmount()
})

test('partial resume remains an explicit action and keeps allow_partial in its request',async()=>{
 const h=start({plan:'b1',run:'r1'});await readyDetail(h,run('r1',{status:'cancelled',started:true,can_resume:true,allow_partial:true,creation_complete:false,members:[member(),member('blocked',{status:'BLOCKED',runnable_cases:0,blocked_cases:20})]}));assert.equal(button(h,'恢复取消／异常案例').props.disabled,true);button(h,'仅恢复可用子项').props.onClick();await h.flush();assert.deepEqual(JSON.parse(find(h,'/composed-evaluations/runs/r1/resume')[0].init.body),{allow_partial:true});h.unmount()
})

test('URL normalization and run pagination survive browser route changes',async()=>{
 const h=start({page:'list',offset:'not-a-page'});assert.equal(h.requests[0].url,'/composed-evaluations/plans?offset=0&limit=10');h.update({navigation:nav({plan:'b1',runOffset:'25'})});assert.equal(find(h,'/composed-evaluations/runs?plan_id=b1&offset=20&limit=10').length,1);h.update({navigation:nav({plan:'b1',area:'identity',runOffset:'20'})});assert.equal(find(h,'/composed-evaluations/runs?plan_id=b1&offset=20&limit=10')[0].init.signal.aborted,true);h.update({navigation:nav({page:'list',offset:'10'})});assert.equal(h.requests.at(-1).url,'/composed-evaluations/plans?offset=10&limit=10');h.unmount()
})

test('unknown legacy child IDs are explicit errors in every detail area',async()=>{
 const h=start({plan:'b1',run:'r1',execution:'unrelated'});await readyDetail(h,run('r1',{members:[member('a',{execution_id:'actual'})]}));assert.match(text(h.tree),/指定子执行不属于此批量运行/);assert.equal(nodes(h.tree).find(n=>n?.type?.name==='MemberCards').props.executionId,'unrelated');button(h,'身份与管理').props.onClick();applyRoute(h);h.update({navigation:nav({plan:'b1',run:'r1',execution:'unrelated',area:'identity'})});await h.flush();assert.match(text(h.tree),/指定子执行不属于此批量运行/);h.unmount()
})

test('back during save aborts its response without clearing the draft or reclaiming navigation',async()=>{
 const h=start({page:'new',step:'1'});await readyOptions(h);await chooseSource(h,'p1');await selectModels(h);button(h,'下一步：检查资格').props.onClick();applyRoute(h);button(h,'检查批量资格').props.onClick();await h.flush();find(h,'/composed-evaluations/preview')[0].resolve(definition());await h.flush();button(h,'下一步：确认保存').props.onClick();applyRoute(h);control(h,'批量名称').props.onChange({target:{value:'Keep my draft'}});await h.flush();button(h,'保存批量定义').props.onClick();await h.flush();const saved=find(h,'/composed-evaluations/plans')[0]
 h.route('#/evaluation/composed?page=new&step=2');applyRoute(h);assert.equal(saved.init.signal.aborted,true);saved.resolve(definition('already-accepted'));await h.flush();assert.equal(h.hash,'#/evaluation/composed?page=new&step=2');assert.equal(button(h,'检查批量资格').props.disabled,false)
 button(h,'返回方案与模型').props.onClick();applyRoute(h);assert.equal(control(h,'成员 1 模型版本').props.value,'pi-current');assert.equal(control(h,'成员 2 模型版本').props.value,'groot');button(h,'下一步：检查资格').props.onClick();applyRoute(h);button(h,'下一步：确认保存').props.onClick();applyRoute(h);assert.equal(control(h,'批量名称').props.value,'Keep my draft');h.unmount()
})

test('saved members are bounded to three per URL page, including identity and legacy child location',async()=>{
 const members=Array.from({length:32},(_,index)=>member('m'+index,{execution_id:'child-'+index}));const h=start({plan:'b1',run:'r1',area:'members'});await readyDetail(h,run('r1',{members}));let cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.members.length,3);assert.equal(cards.props.startIndex,0)
 const pager=nodes(h.tree).find(n=>n?.type?.name==='Pager'&&n.props.label==='成员');assert.equal(pager.props.total,32);assert.equal(pager.props.size,3);pager.props.onChange(30);applyRoute(h);assert.match(h.hash,/memberOffset=30/);cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.members.length,2);assert.equal(cards.props.members[0].member_id,'m30');button(h,'身份与管理').props.onClick();applyRoute(h);assert.equal(nodes(h.tree).filter(n=>n?.type?.name==='MemberIdentity').length,2)
 h.update({navigation:nav({plan:'b1',run:'r1',execution:'child-22'})});cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.startIndex,21);assert.equal(cards.props.members.some(m=>m.execution_id==='child-22'),true);h.update({navigation:nav({plan:'b1',run:'r1',area:'members',memberOffset:'999999'})});cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.startIndex,30);assert.equal(cards.props.members.length,2);h.unmount()
})

test('large reused drafts and qualification previews stay paged with collapsed editor settings',async()=>{
 const members=Array.from({length:32},(_,index)=>member('m'+index,{selection:{plan_id:'p'+index,model_id:'pi-current',capture:true}}));const h=start({plan:'b1'});find(h,'/composed-evaluations/plans/b1')[0].resolve(definition('b1',members));await h.flush();button(h,'调整成员后另存').props.onClick();applyRoute(h);await readyOptions(h)
 let editors=nodes(h.tree).filter(n=>n?.type==='details'&&n.props.className==='ce-draft-member');assert.equal(editors.length,3);assert.equal(editors.every(n=>!n.props.open),true);assert.match(text(editors[0].props.children[0]),/固定分母.*20/);nodes(h.tree).find(n=>n?.type?.name==='Pager'&&n.props.label==='编辑成员').props.onChange(30);await h.flush();assert.equal(control(h,'成员 31 模型版本').props.value,'pi-current');assert.equal(control(h,'成员 1 模型版本'),undefined)
 button(h,'下一步：检查资格').props.onClick();applyRoute(h);button(h,'检查批量资格').props.onClick();await h.flush();const preview=find(h,'/composed-evaluations/preview')[0];assert.equal(JSON.parse(preview.init.body).members.length,32);preview.resolve(definition('b1',members));await h.flush();let cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.members.length,3);nodes(h.tree).find(n=>n?.type?.name==='Pager'&&n.props.label==='预览成员').props.onChange(30);await h.flush();cards=nodes(h.tree).find(n=>n?.type?.name==='MemberCards');assert.equal(cards.props.members.length,2);assert.equal(cards.props.startIndex,30);h.unmount()
})
