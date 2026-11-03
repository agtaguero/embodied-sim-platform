const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')").replace('scrollTo() {},', 'scrollTo() {}, confirm() {return false},').replace('const context = {', "const context = {crypto:{randomUUID:()=> 'request-key'}, fetch: (url, init) => api(url.replace(/^\\/api/, ''), init).then(value => ({ok: true, status: 200, json: async () => value})),")
vm.runInNewContext(prefix+'\nmodule.exports={harness,nodes,text,find};',{require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console})
const {harness,nodes,text,find}=holder.exports
const nav=values=>new URLSearchParams(values), control=(h,label)=>nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const button=(h,label)=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).trim()===label)
const start=values=>harness('RobotwinEvaluationsPanel.tsx',{active:true,navigation:nav(values),routeHash:'#/evaluation/robotwin?'+nav(values)})
const applyRoute=h=>h.update({navigation:new URLSearchParams(h.hash.split('?')[1]||'')})
const stream=(id,budget)=>({stream_id:id,task_id:'Task '+id,difficulty:'easy',eval_seed:0,status:'STOPPED',can_execute:false,can_resume:true,can_cancel:false,reasons:[],requested_slots:10,full_denominator:100,scored:2,success:1,failure:1,rejected:0,unexecuted:8,budget})
const frozen={candidate_budget:2500,wall_seconds:10000,candidate_wall_seconds:90,used_candidates:20,charged_wall_seconds:60}
const execution=(streams=[stream('s1',frozen)])=>({id:'e1',name:'Frozen task',plan_id:'p1',model_id:'m1',model_name:'Pinned model',classification:'official_subset',status:'STOPPED',streams,reasons:[],requested_cases:10,official_denominator:100,scored:2,success:1,failure:1,rejected:0,unexecuted:8,created_at:'2026-11-03T00:00:00Z'})
const model={id:'m1',algorithm:'pi05-libero',name:'Pinned model',status:'READY',execution_profile:'robotwin-aloha-agilex-joint.v1',reasons:[]}
const savedPlan={id:'p1',name:'Frozen plan',archived:false,binding:{catalog_status:'current',planner_status:'current'},plan:{sha256:'hash',protocol:{id:'robotwin-easy-hard.v2'},requested_cases:10,requested_base_tasks:1,selected_configurations:1}}
const options={plans:{items:[{id:'p1',name:'Frozen plan',protocol_id:'robotwin-easy-hard.v2',plan_sha256:'hash',archived:false,executable:true}],total:1},models:{items:[model],configured:true,reasons:[]},capacity:{accepting:true,active_count:0,waiting_count:0}}
const readyNew=async h=>{find(h,'/robotwin-executions/options?offset=0&limit=20')[0].resolve(options);find(h,'/protocol-plans/p1')[0].resolve(savedPlan);await h.flush()}
const readyDetail=async(h,value=execution())=>{find(h,'/robotwin-executions/e1')[0].resolve(value);await h.flush()}

test('Robotwin defaults to a paged task list and loads no model or qualification data',async()=>{
 const h=start({});assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/robotwin-executions?offset=0&limit=20');h.requests[0].resolve({items:[execution()],total:21});await h.flush();assert.match(text(h.tree),/Frozen task/);assert.equal(control(h,'双臂模型版本'),undefined)
 const pager=nodes(h.tree).find(n=>n?.type?.name==='Pager');pager.props.onChange(20);applyRoute(h);assert.match(h.hash,/page=list.*offset=20/);assert.equal(h.requests.at(-1).url,'/robotwin-executions?offset=20&limit=20');h.unmount()
})

test('Robotwin catalog errors never claim an empty model catalog or stopped capacity',async()=>{
 const h=start({page:'new'});h.requests[0].reject(new Error('offline'));await h.flush();assert.match(text(h.tree),/目录读取失败/);assert.doesNotMatch(text(h.tree),/没有已登记|暂无可选|暂停接单|当前页没有可用/);h.unmount()
})

test('new task navigation clears old execution context and exact fixed versions remain selected',async()=>{
 const h=start({execution:'e1',plan:'p1'});await readyDetail(h);button(h,'新建任务').props.onClick();applyRoute(h);assert.equal(h.hash,'#/evaluation/robotwin?page=new');assert.equal(control(h,'RoboTwin 配置'),undefined)
 h.update({navigation:nav({page:'new',plan:'p1',model:'m1'})});await readyNew(h);assert.equal(control(h,'RoboTwin 固定计划').props.value,'p1');assert.equal(control(h,'双臂模型版本').props.value,'m1');h.unmount()
})

test('default configuration is included in tabs and evidence URL without disappearing',async()=>{
 const h=start({execution:'e1'});await readyDetail(h);assert.equal(control(h,'RoboTwin 配置').props.value,'s1');button(h,'案例与结果').props.onClick();applyRoute(h);await h.flush();assert.match(h.hash,/stream=s1/)
 find(h,'/robotwin-executions/e1/streams/s1/candidates?offset=0&limit=20')[0].resolve({items:[{candidate_seed:123,attempt:1,slot_index:0,status:'counted',success:true,stage:'rollout',returned_actions:3}],total:1});await h.flush();control(h,'查看种子 123 尝试 1 证据').props.onClick();applyRoute(h);await h.flush();assert.match(h.hash,/stream=s1.*area=evidence.*candidate=123%2F1/);assert.equal(control(h,'RoboTwin 配置').props.value,'s1');assert.ok(find(h,'/robotwin-executions/e1/streams/s1/candidates/123/1').length);h.unmount()
})

test('saved budget is loaded per configuration and polling cannot overwrite an edited ceiling',async()=>{
 const h=start({execution:'e1'});await readyDetail(h,execution([stream('s1',frozen),stream('s2',{candidate_budget:40,wall_seconds:120,candidate_wall_seconds:30})]));assert.equal(control(h,'候选总预算').props.value,'2500');assert.equal(control(h,'候选总预算').props.min,2500);assert.equal(control(h,'单候选时间上限').props.disabled,true);assert.match(text(h.tree),/20.*2,500.*60.*10,000/)
 control(h,'候选总预算').props.onChange({target:{value:'3000'}});await h.flush();button(h,'运行与进度').props.onClick();applyRoute(h);await h.flush();assert.equal(control(h,'候选总预算').props.value,'3000')
 control(h,'RoboTwin 配置').props.onChange({target:{value:'s2'}});applyRoute(h);await h.flush();assert.equal(control(h,'候选总预算').props.value,'40');assert.equal(control(h,'配置累计时间上限').props.value,'120');assert.equal(control(h,'单候选时间上限').props.value,'30');h.unmount()
})

test('resume submits the saved cumulative budget and blocks lowered ceilings before POST',async()=>{
 const h=start({execution:'e1'});await readyDetail(h);control(h,'候选总预算').props.onChange({target:{value:'2499'}});await h.flush();button(h,'恢复此配置').props.onClick();await h.flush();assert.equal(h.requests.filter(r=>r.init.method==='POST').length,0);assert.match(text(h.tree),/恢复只能提高累计上限/)
 control(h,'候选总预算').props.onChange({target:{value:'2600'}});await h.flush();button(h,'恢复此配置').props.onClick();await h.flush();const request=find(h,'/robotwin-executions/e1/streams/s1/resume')[0];assert.deepEqual(JSON.parse(request.init.body),{candidate_budget:2600,wall_seconds:10000,candidate_wall_seconds:90});request.resolve({});await h.flush();h.unmount()
})

test('hidden views stop reads and changing task aborts late commands',async()=>{
 const h=start({execution:'e1'});await readyDetail(h);button(h,'恢复此配置').props.onClick();await h.flush();const post=find(h,'/robotwin-executions/e1/streams/s1/resume')[0];h.update({active:false});assert.equal(post.init.signal.aborted,true);post.resolve({});await h.flush();await h.advance(20000);assert.doesNotMatch(text(h.tree),/已提交当前配置/);assert.equal(h.requests.length,2);h.unmount()
})

test('confirmation name edits retain qualification and creating opens exact new record',async()=>{
 const h=start({page:'new',plan:'p1',model:'m1'});await readyNew(h);button(h,'下一步：检查资格').props.onClick();await h.flush();button(h,'检查执行资格').props.onClick();await h.flush();find(h,'/robotwin-executions/preview')[0].resolve({plan_id:'p1',model_id:'m1',plan_name:'Frozen plan',model_name:'Pinned model',classification:'official_subset',ready:true,requested_cases:10,official_denominator:100,reasons:[],streams:[]});await h.flush();button(h,'下一步：确认创建').props.onClick();await h.flush();control(h,'RoboTwin 执行名称').props.onChange({target:{value:'New task'}});await h.flush();assert.equal(button(h,'创建任务记录').props.disabled,false);button(h,'创建任务记录').props.onClick();await h.flush();const post=find(h,'/robotwin-executions')[0];assert.equal(JSON.parse(post.init.body).name,'New task');post.resolve(execution());await h.flush();assert.match(h.hash,/execution=e1.*plan=p1/);h.unmount()
})

test('an unsubmitted selection guards leaving the editor and a stopped execution never polls',async()=>{
 const h=start({page:'new',plan:'p1',model:'m1'});await readyNew(h);control(h,'双臂模型版本').props.onChange({target:{value:'m1'}});await h.flush();button(h,'返回任务列表').props.onClick();assert.match(h.hash,/page=new/);h.unmount()
 const detail=start({execution:'e1'});await readyDetail(detail);await detail.advance(30000);assert.equal(detail.requests.length,1);detail.unmount()
})

test('Robotwin comparison entry carries the exact historical execution and plan',async()=>{
 const h=start({execution:'e1',plan:'p1'});await readyDetail(h)
 const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n)==='加入对比');assert.ok(link)
 const params=new URLSearchParams(link.props.href.split('?')[1]);assert.equal(params.get('executions'),'e1');assert.equal(params.get('plan'),'p1');assert.equal(params.get('source'),'robotwin_native')
 assert.equal(h.requests.some(r=>r.init.method==='POST'),false);h.unmount()
})
