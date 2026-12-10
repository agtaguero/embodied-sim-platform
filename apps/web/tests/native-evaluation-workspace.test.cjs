// Real shared TSX/hooks; deterministic API fixtures do not qualify native runs.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './api')")
  .replace('module, exports: module.exports, AbortController', "crypto: require('node:crypto').webcrypto, Error, module, exports: module.exports, AbortController")
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, Error, AbortController, URLSearchParams, Event, console})
const {harness,nodes,text,find} = moduleHarness.exports
const button = (h,label) => nodes(h.tree).find(n=>n?.type==='button' && text(n).trim()===label)
function start(benchmark='maniskill', values={plan:'p'}) {
  const moves=[]
  const h=harness('NativeEvaluationsPanel.tsx',{benchmark,active:true,refreshToken:0,navigation:new URLSearchParams(values),onNavigate:patch=>moves.push(patch)})
  return Object.assign(h,{moves})
}
const options = {plans:{items:[{id:'p',name:'固定PPO方案',protocol_id:'maniskill-ppo-readme-example.v1',archived:false}],total:1}}
const preview = {requested_cases:2,classification:'custom'}

test('a pending or unavailable policy catalog leaves the plan usable', async () => {
  const h=start()
  const plans=find(h,'/maniskill-executions/options?offset=0&limit=25&defer_models=true')[0]
  const models=find(h,'/maniskill-executions/model-options')[0]
  plans.resolve({...options,models:{items:[],deferred:true}})
  await h.flush()
  assert.match(text(h.tree),/固定PPO方案/)
  assert.match(text(h.tree),/正在读取策略目录/)
  models.resolve({items:[],error:'目标镜像的策略目录不可用'})
  await h.flush()
  assert.match(text(h.tree),/目标镜像的策略目录不可用/)
  assert.equal(button(h,'核验安装与方案').props.disabled,false)
  h.unmount()
})

test('zero-case execution failure does not inherit ManiSkill metric semantics', () => {
  // Initialization failures use a common result envelope without benchmark_id.
  const result={status:'failed',completed_cases:0,execution_errors:1,metrics:{},
    video_decode_verified:false,stop_reason:'Policy execution failed (exit 1)',cases:[]}
  const h=harness('NativeEvaluationsPanel.tsx',{
    result,path:'/libero-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/完整回合\s+0.*执行异常\s+1/)
  assert.match(text(h.tree),/暂无成功率.*执行异常不计入任务失败/)
  assert.match(text(h.tree),/Policy execution failed \(exit 1\)/)
  assert.doesNotMatch(text(h.tree),/success_once|success_at_end|成功后不会提前终止|0\.0%/)
  assert.equal(nodes(h.tree).filter(n=>n?.type==='video').length,0)
})

test('execution progress separates configuration completion, task results, and cleanup', () => {
  const execution = {requested_cases:50,streams:[
    {configuration_id:'completed',eval_seed:0,status:'succeeded',phase:'finished',evaluated_cases:10,successes:0},
    {configuration_id:'cleanup',eval_seed:2,status:'succeeded',phase:'cleaning_up',evaluated_cases:10},
    {configuration_id:'queued',eval_seed:0,status:'queued',phase:'queued',evaluated_cases:0},
    {configuration_id:'remote',eval_seed:7,status:'running',phase:'queued',evaluated_cases:0},
    {configuration_id:'failed',eval_seed:0,status:'failed',phase:'finished',evaluated_cases:0},
    {configuration_id:'new',eval_seed:0,status:'pending',phase:'pending',evaluated_cases:0},
  ]}
  const h = harness('NativeEvaluationsPanel.tsx',{execution,seedLabel:'策略 RNG'},undefined,'NativeExecutionProgress')
  assert.match(text(h.tree),/配置完成\s+1\s+\/\s+6/)
  assert.match(text(h.tree),/已记录案例\s+20\s+\/\s+50/)
  assert.match(text(h.tree),/正在清理\s+1/)
  assert.match(text(h.tree),/排队中\s+1/)
  assert.match(text(h.tree),/执行失败\s+1/)
  assert.match(text(h.tree),/尚未开始\s+1/)
  assert.match(text(h.tree),/cleanup \/ 策略 RNG 2 \/ 正在清理/)
  assert.match(text(h.tree),/remote \/ 策略 RNG 7 \/ 执行中/)
  assert.doesNotMatch(text(h.tree),/remote \/ 策略 RNG 7 \/ 排队中/)
  assert.match(text(h.tree),/配置完成不等于任务成功/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='progress').props.value,1)
  h.unmount()
})

test('RoboTwin uses native v4 and freezes the selected current model', async () => {
  const h = start('robotwin', {plan:'p', model:'m'})
  h.requests[0].resolve({plans:{items:[{id:'p',name:'Native serial',protocol_id:'robotwin-serial-native.v4',archived:false}],total:1},
    models:{items:[{id:'m',name:'Official Pi05',status:'READY'}]}})
  await h.flush()
  assert.match(text(h.tree), /任务与档位间可并行，每个配置内串行/)
  assert.match(text(h.tree), /10,000例/)
  assert.match(text(h.tree), /不能视为100次评测的简单前缀/)
  button(h,'核验安装与方案').props.onClick(); await h.flush()
  const request = find(h,'/robotwin-serial-executions/preview')[0]
  assert.deepEqual(JSON.parse(request.init.body), {plan_id:'p',name:'RoboTwin 原生评测',model_id:'m'})
  request.resolve(preview); await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,false)
  h.unmount()
})

test('a failed read can retry the same native check without dispatching another task', async () => {
  const h=start('libero',{plan:'p',model:'m',check:'job'})
  const path='/libero-executions/checks/job'
  find(h,path)[0].reject(new Error('冻结请求与当前可信配置不一致'));await h.flush()
  assert.match(text(h.tree),/校验\s+job\s*·\s*状态读取失败/)
  assert.doesNotMatch(text(h.tree),/校验\s+job\s*·\s*正在读取/)
  assert.equal(button(h,'冻结并创建任务').props.disabled,true)
  button(h,'重新读取校验状态').props.onClick();await h.flush()
  assert.equal(find(h,path).length,2)
  assert.equal(find(h,'/libero-executions/preview').length,0)
  find(h,path)[1].resolve({kind:'native_preflight_check',id:'job',status:'FAILED',revision:2,
    request:{plan_id:'p',model_id:'m',name:'任务'},error:'Worker input failed'});await h.flush()
  assert.match(text(h.tree),/校验\s+job\s*·\s*FAILED/)
  assert.match(text(h.tree),/Worker input failed/)
  assert.doesNotMatch(text(h.tree),/状态读取失败/)
  h.unmount()
})

test('LIBERO version status reflects current qualification and preserves an explicitly selected ready registration',async()=>{
  const catalog={plans:{items:[{id:'p',name:'Subset',protocol_id:'libero-vla-default.v1'}],total:1},
    models:{items:[{id:'current',name:'Pi05',status:'READY',weights_sha256:'a'.repeat(64),other_ready_ids:['previous']},
      {id:'blocked',name:'OFT',status:'BLOCKED'},{id:'validating',name:'GR00T',status:'VALIDATING'}]}}
  const h=start('libero',{plan:'p',model:'previous'}),path='/libero-executions/options?offset=0&limit=25'
  find(h,path)[0].resolve(catalog);await h.flush()
  const versions=nodes(h.tree).find(n=>n?.type==='select' && text(n).includes('选择已有前向记录'))
  assert.equal(versions.props.value,'previous')
  const entries=nodes(versions).filter(n=>n?.type==='option')
  assert.equal(entries.length,4)
  const ready=entries.find(n=>n.props.value==='previous')
  assert.match(text(ready),/Pi05.*权重 aaaaaaaa.*前向验证通过/);assert.equal(ready.props.disabled,false)
  assert.equal(entries.find(n=>n.props.value==='blocked').props.disabled,true)
  assert.match(text(entries.find(n=>n.props.value==='validating')),/验证中/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  assert.equal(JSON.parse(find(h,'/libero-executions/preview')[0].init.body).model_id,'previous')
  h.unmount()
  const stale=start('libero',{plan:'p',model:'superseded'})
  find(stale,path)[0].resolve(catalog);await stale.flush()
  assert.match(text(stale.tree),/当前登记不可用/)
  assert.equal(button(stale,'核验安装与方案').props.disabled,true)
  stale.unmount()
})

test('an admitted native check survives refresh and freeze quotes its verified ID', async () => {
  const catalog={plans:{items:[{id:'p',name:'Subset',protocol_id:'robotwin-serial-native.v4',archived:false}],total:1},
    models:{items:[{id:'m',name:'Qualified',status:'READY'}]}}
  const receipt={kind:'native_preflight_check',id:'job',status:'QUEUED',revision:1,error:null,
    request:{plan_id:'p',model_id:'m',name:'RoboTwin 原生评测'}}
  const h=start('robotwin',{plan:'p',model:'m'})
  h.requests[0].resolve(catalog);await h.flush()
  button(h,'核验安装与方案').props.onClick();await h.flush()
  const submit=find(h,'/robotwin-serial-executions/preview')[0]
  assert.equal(submit.init.headers.Prefer,'respond-async')
  assert.equal(submit.init.persistSubmission,true)
  submit.resolve(receipt);await h.flush()
  assert.equal(h.moves[0].check,'job');h.unmount()
  const loaded=start('robotwin',{plan:'p',model:'m',check:'job'})
  const check='/robotwin-serial-executions/checks/job'
  find(loaded,'/robotwin-serial-executions/options?offset=0&limit=25')[0].resolve(catalog)
  find(loaded,check)[0].resolve(receipt);await loaded.flush()
  assert.match(text(loaded.tree),/校验\s+job/)
  assert.ok(button(loaded,'取消项目共享校验'));assert.equal(button(loaded,'冻结并创建任务').props.disabled,true)
  assert.equal(find(loaded,'/robotwin-serial-executions/preview').length,0)
  await loaded.advance(2500)
  find(loaded,check).at(-1).resolve({...receipt,status:'SUCCEEDED',preview});await loaded.flush()
  button(loaded,'冻结并创建任务').props.onClick();await loaded.flush()
  assert.deepEqual(JSON.parse(find(loaded,'/robotwin-serial-executions?check_id=job')[0].init.body),receipt.request)
  loaded.unmount()
})

test('stopping this page leaves the project check running and can resume by its original number', async () => {
  const h=start('libero',{plan:'p',model:'m',check:'job'})
  const path='/libero-executions/checks/job'
  const row={kind:'native_preflight_check',id:'job',status:'QUEUED',revision:3,
    request:{plan_id:'p',model_id:'m',name:'shared check'}}
  find(h,path)[0].resolve(row);await h.flush()
  button(h,'停止本页等待').props.onClick();await h.flush()
  await h.advance(5000)
  assert.match(text(h.tree),/本页已停止等待/);assert.equal(find(h,path).length,1)
  assert.equal(find(h,'/v2/tasks/job/cancel').length,0);assert.equal(h.moves.length,0)
  button(h,'继续查看此校验').props.onClick();await h.flush()
  find(h,path)[1].resolve({...row,status:'RUNNING',revision:4});await h.flush()
  assert.match(text(h.tree),/取消项目校验会影响其他正在等待的页面/)
  button(h,'取消项目共享校验').props.onClick();await h.flush()
  assert.deepEqual(JSON.parse(find(h,'/v2/tasks/job/cancel')[0].init.body),{expected_revision:4})
  assert.equal(find(h,'/libero-executions/preview').length,0)
  h.unmount()
})

test('RoboTwin does not preflight a loading or validating model ID from navigation', async () => {
  const h = start('robotwin', {plan:'p', model:'m'})
  assert.match(text(h.tree), /正在读取方案和模型资格/)
  assert.equal(button(h,'核验安装与方案').props.disabled,true)
  h.requests[0].resolve({plans:{items:[],total:0},models:{items:[{id:'m',name:'Pi05',status:'VALIDATING'}]}})
  await h.flush()
  assert.equal(button(h,'核验安装与方案').props.disabled,true)
  assert.ok(button(h,'取消模型验证'))
  h.unmount()
})

test('RoboTwin evidence binds native seeds and counters to the head-camera video', () => {
  const result = {benchmark_id:'robotwin',status:'completed',completed_cases:1,execution_errors:0,
    excluded_rollouts:1,metrics:{success:1},video_decode_verified:false,cases:[{
      case_id:'case/a',episode_index:0,seed:100001,success:true,native_action_counter:282,
      native_step_limit:800,instruction:'stack the blocks',video:{size_bytes:99}}]}
  const h = harness('NativeEvaluationsPanel.tsx',{result,path:'/robotwin-serial-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree), /原生 seed\s+100001/)
  assert.match(text(h.tree), /原生动作计数\s+282\s+\/\s+800/)
  assert.doesNotMatch(text(h.tree), /最后一步的 done|回合内曾成功/)
  const video = nodes(h.tree).find(n => n?.type === 'video')
  assert.equal(video.props.src, '/api/robotwin-serial-executions/e/streams/s/attempts/r/cases/case%2Fa/videos/head_camera')
  h.unmount()
})

async function checked() {
  const h=start();h.requests[0].resolve(options);await h.flush()
  button(h,'核验安装与方案').props.onClick();await h.flush()
  find(h,'/maniskill-executions/preview')[0].resolve(preview);await h.flush();return h
}

test('ManiSkill seven-task plan binds the selected visual model', async () => {
  const h = start('maniskill', {plan: 'p', model: 'rgb-sac'})
  h.requests[0].resolve({plans:{items:[{id:'p',name:'七任务',protocol_id:'maniskill-visual-default.v1',archived:false}],total:1},
    models:{items:[{id:'rgb-sac',name:'RGB SAC',status:'INSTALLED',tasks:['PickCube-v1']}]}})
  await h.flush()
  assert.match(text(h.tree), /RGB SAC.*PickCube-v1/)
  button(h,'核验安装与方案').props.onClick(); await h.flush()
  assert.equal(JSON.parse(find(h,'/maniskill-executions/preview')[0].init.body).model_id,'rgb-sac')
  h.unmount()
})

test('ManiSkill uses exact plan bindings and offers no unrelated asset/model selector',async()=>{
  const h=await checked()
  const request=find(h,'/maniskill-executions/preview')[0]
  assert.deepEqual(JSON.parse(request.init.body),{plan_id:'p',name:'ManiSkill 原生评测'})
  assert.doesNotMatch(text(h.tree),/已安装资产范围|stack_bowls/)
  assert.match(text(h.tree),/PPO 示例与固定权重方案可单独选择/)
  button(h,'冻结并创建任务').props.onClick();await h.flush()
  const create=find(h,'/maniskill-executions')[0]
  assert.ok(create.init.headers['Idempotency-Key'])
  create.resolve({id:'new-ms'});await h.flush();assert.equal(h.moves[0].execution,'new-ms')
  h.unmount()
})

test('global refresh invalidates the input preview before another create',async()=>{
  const h=await checked();assert.equal(button(h,'冻结并创建任务').props.disabled,false)
  const previous=find(h,'/maniskill-executions/options?offset=0&limit=25&defer_models=true').length
  h.update({refreshToken:1});await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,true)
  assert.equal(find(h,'/maniskill-executions/options?offset=0&limit=25&defer_models=true').length,previous+1)
  h.unmount()
})

test('leaving cancels create and ignores a late response without navigation',async()=>{
  const h=await checked();button(h,'冻结并创建任务').props.onClick();await h.flush()
  const request=find(h,'/maniskill-executions')[0]
  h.update({active:false});assert.equal(request.init.signal.aborted,true)
  request.resolve({id:'late'});await h.flush();assert.equal(h.moves.length,0);h.unmount()
})

test('RoboDojo still submits its selected asset component through the shared panel',async()=>{
  const h=start('robodojo',{plan:'p',model:'robodojo-pi05-seed2'});h.requests[0].resolve({plans:{items:[{id:'p',name:'42 tasks',protocol_id:'robodojo-simulation42.v2'}],total:1},models:{items:[{id:'robodojo-pi05-seed2',name:'Pi05'}]}});await h.flush()
  assert.match(text(h.tree),/已安装资产范围/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  const request=JSON.parse(find(h,'/robodojo-executions/preview')[0].init.body);assert.equal(request.asset_component,'assets');assert.equal(request.model_id,'robodojo-pi05-seed2')
  h.unmount()
})

test('ManiSkill evidence keeps distinct success meanings and a case-bound video',()=>{
  const result={status:'completed',completed_cases:1,execution_errors:0,metrics:{success_once:1,success_at_end:0},
    video_decode_verified:false,cases:[{case_id:'case/a',episode_index:0,native_episode_seed:123,success_once:true,
      success_at_end:false,steps:50,return:12,video:{size_bytes:99}}]}
  const h=harness('NativeEvaluationsPanel.tsx',{result,path:'/maniskill-executions/e/streams/s/attempts/r',protocolId:'maniskill-ppo-checkpoints.v1'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/success_once.*100.0%.*success_at_end.*0.0%/)
  assert.match(text(h.tree),/episode seed\s+123/)
  assert.doesNotMatch(text(h.tree),/任务失败 1|cam_head/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='video').props.src,'/api/maniskill-executions/e/streams/s/attempts/r/cases/case%2Fa/videos/native_render')
  assert.match(text(h.tree),/策略仅使用 state/)
  const visual=harness('NativeEvaluationsPanel.tsx',{result,path:'/maniskill-executions/e',protocolId:'maniskill-visual-default.v1'},undefined,'NativeEvidence')
  assert.match(text(visual.tree),/视觉策略输入的 RGB/)
  assert.doesNotMatch(text(visual.tree),/仅使用 state/)
  visual.unmount()
  h.unmount()
})

const listPath='/maniskill-executions?offset=0&limit=25', optionsPath='/maniskill-executions/options?offset=0&limit=25&defer_models=true'
test('overview loads configuration options and the task list side by side',async()=>{
  const h=start('maniskill',{})
  assert.deepEqual([...h.requests].map(r=>r.url),[optionsPath,'/maniskill-executions/model-options',listPath])
  find(h,optionsPath)[0].resolve(options);find(h,listPath)[0].resolve({items:[],total:0});await h.flush()
  assert.ok(nodes(h.tree).find(n=>n?.props?.['aria-label']==='新建评测任务'))
  assert.ok(nodes(h.tree).find(n=>n?.props?.['aria-label']==='任务与进度'))
  assert.ok(button(h,'核验安装与方案'));assert.match(text(h.tree),/暂无评测任务/)
  assert.equal(button(h,'返回任务总览'),undefined)
  h.unmount()
})
test('failed resource loading remains explicit and global refresh retries',async()=>{
  const h=start('maniskill',{});find(h,optionsPath)[0].resolve(options)
  find(h,listPath)[0].reject(new Error('fixture offline'));await h.flush()
  assert.match(text(h.tree),/fixture offline/);assert.doesNotMatch(text(h.tree),/暂无评测任务/)
  h.update({refreshToken:1});await h.flush();assert.equal(find(h,listPath).length,2)
  find(h,listPath)[1].resolve({items:[],total:0});await h.flush();assert.match(text(h.tree),/暂无评测任务/)
  h.unmount()
})

test('Simpler keeps policy RNG and episode IDs distinct from environment seeds',async()=>{
  const h=start('simpler');h.requests[0].resolve({plans:{items:[{id:'p',name:'Octo Bridge',protocol_id:'simpler-octo-bridge.v1',archived:false}],total:1}});await h.flush()
  assert.match(text(h.tree),/2,880 回合/);assert.match(text(h.tree),/旧版 Octo Bridge/)
  assert.doesNotMatch(text(h.tree),/已安装资产范围|state 观测/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  assert.deepEqual(JSON.parse(find(h,'/simpler-executions/preview')[0].init.body),{plan_id:'p',name:'Simpler 原生评测'})
  h.unmount()
})

test('Simpler Visual Matching binds the selected policy and limits coverage to its robots', async () => {
  const h = start('simpler', {plan:'p',model:'my-policy'})
  h.requests[0].resolve({plans:{items:[{id:'p',name:'Visual Matching',protocol_id:'simpler-visual-matching.v1',archived:false}],total:1},
    models:{items:[{id:'my-policy',name:'My policy',status:'INSTALLED',robots:['WidowX']}]}})
  await h.flush()
  button(h,'核验安装与方案').props.onClick(); await h.flush()
  const request=find(h,'/simpler-executions/preview')[0]
  assert.equal(JSON.parse(request.init.body).model_id,'my-policy')
  request.resolve({requested_cases:2880,classification:'complete',streams:[
    {robot:'Google Robot',requested_cases:2592},{robot:'WidowX',requested_cases:288}]})
  await h.flush();assert.match(text(h.tree),/覆盖 288 例/)
  h.unmount()
})

test('Simpler evidence reports native final done and the exact third-view video',()=>{
  const result={benchmark_id:'simpler',status:'completed',completed_cases:1,execution_errors:0,
    metrics:{success:0},video_decode_verified:false,cases:[{case_id:'case/a',episode_index:0,native_episode_id:0,success:false,video:{size_bytes:99}}]}
  const h=harness('NativeEvaluationsPanel.tsx',{result,path:'/simpler-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/原生成功率.*0.0%/);assert.match(text(h.tree),/最后一步的 done/)
  assert.match(text(h.tree),/episode ID.*0/);assert.doesNotMatch(text(h.tree),/success_once|回报|原生得分/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='video').props.src,'/api/simpler-executions/e/streams/s/attempts/r/cases/case%2Fa/videos/3rd_view_camera')
  h.unmount()
})

const logPath='/simpler-executions/e/streams/s/attempts/r'
const logValue={run_id:'r',channel:'native',available:true,size_bytes:80000,tail_bytes:65536,truncated:true,text:'native case output'}
function logs(props={}) {
  return harness('NativeEvaluationsPanel.tsx',{path:logPath,active:true,polling:true,revision:'0',policy:true,...props},undefined,'NativeAttemptLogs')
}
test('native logs load only on demand, poll while active, and stop when collapsed',async()=>{
  const h=logs();assert.equal(h.requests.length,0)
  button(h,'查看原生日志').props.onClick();await h.flush()
  assert.equal(h.requests[0].url,logPath+'/logs?channel=native')
  h.requests[0].resolve({...logValue,text:'\u001b[33mnative case output\u001b[0m'});await h.flush()
  assert.match(text(h.tree),/仅显示尾部/);assert.match(text(h.tree),/日志不用于成功判定/)
  assert.equal(text(nodes(h.tree).find(node=>node?.type==='pre')),'native case output')
  await h.advance(2500);assert.equal(h.requests.length,2)
  button(h,'收起原生日志').props.onClick();await h.flush();assert.equal(h.requests[1].init.signal.aborted,true)
  h.requests[1].resolve({...logValue,text:'late log'});await h.flush();await h.advance(10000)
  assert.equal(h.requests.length,2);assert.doesNotMatch(text(h.tree),/late log/);h.unmount()
})
test('switching log channel rejects late native text and completed attempts do not poll',async()=>{
  const h=logs({polling:false});button(h,'查看原生日志').props.onClick();await h.flush();const native=h.requests[0]
  button(h,'策略日志').props.onClick();await h.flush();assert.equal(native.init.signal.aborted,true)
  h.requests[1].resolve({...logValue,channel:'policy',text:'policy current'});await h.flush()
  native.resolve({...logValue,text:'old native'});await h.flush();assert.match(text(h.tree),/policy current/);assert.doesNotMatch(text(h.tree),/old native/)
  await h.advance(10000);assert.equal(h.requests.length,2);h.unmount()
})
test('log errors are distinct from missing output and global refresh retries',async()=>{
  const h=logs({policy:false,polling:false});button(h,'查看原生日志').props.onClick();await h.flush()
  assert.equal(button(h,'策略日志'),undefined)
  h.requests[0].reject(new Error('read failed'));await h.flush();assert.match(text(h.tree),/read failed/)
  h.update({revision:'1'});h.requests[1].resolve({...logValue,available:false,text:''});await h.flush()
  assert.match(text(h.tree),/此通道尚未生成日志/);assert.doesNotMatch(text(h.tree),/read failed/);h.unmount()
})
test('deleted native attempt does not expose logs or pretend results are still pending',async()=>{
  const h=start('simpler',{execution:'e'})
  h.requests[0].resolve({id:'e',name:'fixture',plan_id:'p',classification:'custom',requested_cases:1,
    streams:[{stream_id:'s',configuration_id:'task',eval_seed:0,requested_cases:1,max_steps:60,status:'failed',phase:'finished',run_id:'r',evaluated_cases:0}]})
  await h.flush();find(h,logPath)[0].resolve({run_id:'r',status:'failed',phase:'finished',run_deleted:true,result:null});await h.flush()
  assert.match(text(h.tree),/运行产物已删除/);assert.doesNotMatch(text(h.tree),/本次尚无已发布结果/)
  assert.equal(nodes(h.tree).some(node=>node?.type?.name==='NativeAttemptLogs'),false);h.unmount()
})

const pendingDetail={id:'e',name:'Full native plan',plan_id:'p',classification:'custom',requested_cases:4,streams:[
  {stream_id:'new',configuration_id:'new-task',eval_seed:1,requested_cases:2,max_steps:50,status:'pending',phase:'pending',can_execute:true,can_cancel:false,evaluated_cases:0},
  {stream_id:'old',configuration_id:'failed-task',eval_seed:2,requested_cases:2,max_steps:50,status:'failed',phase:'finished',can_execute:false,can_resume:true,can_cancel:false,evaluated_cases:0},
]}
test('local preview, creation and dispatch reuse their responses and keep polling active runs',async()=>{
  const base='/robodojo-executions',h=start('robodojo',{plan:'p',model:'robodojo-pi05-seed0'})
  const catalog=base+'/options?offset=0&limit=25',list=base+'?offset=0&limit=25',detail=base+'/e'
  find(h,catalog)[0].resolve({plans:{items:[{id:'p',name:'Subset',protocol_id:'robodojo-simulation42.v2'}],total:1},
    models:{items:[{id:'robodojo-pi05-seed0',name:'Pi05'}]}})
  await h.flush()
  button(h,'核验安装与方案').props.onClick();await h.flush()
  find(h,base+'/preview')[0].resolve(preview);await h.flush()
  button(h,'冻结并创建任务').props.onClick();await h.flush()
  find(h,base)[0].resolve(pendingDetail);await h.flush()
  h.update({navigation:new URLSearchParams({execution:h.moves.at(-1).execution})});await h.flush()
  assert.equal(find(h,catalog).length,1);assert.equal(find(h,list).length,1)
  assert.equal(find(h,detail).length,0)
  button(h,'执行全部未开始配置').props.onClick();await h.flush()
  const queued={...pendingDetail,streams:[{...pendingDetail.streams[0],can_execute:false,can_cancel:true,status:'queued',run_id:'r'}]}
  find(h,detail+'/execute-pending')[0].resolve(queued);await h.flush()
  assert.equal(button(h,'停止全部').props.disabled,false)
  assert.equal(find(h,detail).length,0)
  await h.advance(2500);assert.equal(find(h,detail).length,1)
  h.update({refreshToken:1});await h.flush();assert.equal(find(h,detail).length,2)
  h.unmount()
})
test('batch queue uses one bounded request and stop aborts a slow dispatch response',async()=>{
  const h=start('maniskill',{execution:'e'})
  assert.equal(find(h,optionsPath).length+find(h,listPath).length,0)
  find(h,'/maniskill-executions/e')[0].resolve(pendingDetail);await h.flush()
  button(h,'返回任务总览').props.onClick();assert.deepEqual(Object.entries(h.moves.pop()),[['execution',undefined],['stream',undefined],['attempt',undefined]])
  assert.equal(button(h,'执行全部未开始配置').props.disabled,false)
  assert.equal(button(h,'停止全部').props.disabled,true)
  assert.match(text(h.tree),/已有成功、失败或取消记录的配置不会自动重跑/)
  button(h,'执行全部未开始配置').props.onClick();await h.flush()
  const queued=find(h,'/maniskill-executions/e/execute-pending')[0]
  assert.ok(Number.isInteger(JSON.parse(queued.init.body).wall_seconds))
  assert.equal(button(h,'执行全部未开始配置').props.disabled,true)
  assert.equal(button(h,'停止全部').props.disabled,false)
  button(h,'停止全部').props.onClick();await h.flush()
  assert.equal(queued.init.signal.aborted,true)
  const stopped=find(h,'/maniskill-executions/e/cancel')[0]
  assert.deepEqual(JSON.parse(stopped.init.body),{})
  stopped.resolve(pendingDetail);queued.resolve(pendingDetail);await h.flush()
  assert.equal(h.moves.length,0)
  h.unmount()
})
test('batch start is unavailable when every configuration already has an attempt',async()=>{
  const h=start('simpler',{execution:'e'})
  find(h,'/simpler-executions/e')[0].resolve({...pendingDetail,streams:pendingDetail.streams.slice(1)});await h.flush()
  assert.equal(button(h,'执行全部未开始配置').props.disabled,true)
  assert.equal(button(h,'从首例重试').props.disabled,false)
  h.unmount()
})

test('explicit batch retry shares one request and excludes other configuration states',async()=>{
  const h=start('maniskill',{execution:'e'})
  find(h,'/maniskill-executions/e')[0].resolve(pendingDetail);await h.flush()
  button(h,'重试失败或取消配置').props.onClick();await h.flush()
  const retry=find(h,'/maniskill-executions/e/retry-failed')[0]
  assert.ok(Number.isInteger(JSON.parse(retry.init.body).wall_seconds))
  assert.equal(button(h,'重试失败或取消配置').props.disabled,true)
  button(h,'停止全部').props.onClick();await h.flush()
  assert.equal(retry.init.signal.aborted,true)
  h.unmount()
  const clean=start('maniskill',{execution:'e'})
  find(clean,'/maniskill-executions/e')[0].resolve({...pendingDetail,streams:[
    pendingDetail.streams[0],{...pendingDetail.streams[1],status:'succeeded',can_resume:true},
  ]});await clean.flush()
  assert.equal(button(clean,'重试失败或取消配置').props.disabled,true)
  clean.unmount()
})

test('list summaries poll active work without requiring omitted stream details',async()=>{
  const h=start('maniskill',{})
  const {streams,...summary}=pendingDetail
  find(h,optionsPath)[0].resolve(options)
  find(h,listPath)[0].resolve({items:[{...summary,active_streams:1}],total:1});await h.flush()
  assert.match(text(h.tree),/Full native plan.*执行中/)
  assert.doesNotMatch(text(h.tree),/Cannot read properties/)
  await h.advance(2500)
  assert.equal(find(h,listPath).length,2)
  find(h,listPath)[1].resolve({items:[{...summary,active_streams:0,results_complete:true}],total:1});await h.flush()
  assert.match(text(h.tree),/Full native plan.*执行完成/)
  await h.advance(2500);assert.equal(find(h,listPath).length,2)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('Full native plan')).props.onClick()
  assert.equal(h.moves.at(-1).execution,'e')
  h.unmount()
})

test('RoboCasa uses the serial pretrain default and current model qualification', async () => {
  const h=start('robocasa',{plan:'p',model:'m'})
  h.requests[0].resolve({plans:{items:[{id:'p',name:'Native RoboCasa',protocol_id:'robocasa-pretrain-default.v4',archived:false}],total:1},
    models:{items:[{id:'m',name:'Pi05 pretrain',status:'READY'}]}})
  await h.flush()
  assert.match(text(h.tree),/2,500 回合/)
  assert.match(text(h.tree),/任务和回合按原生顺序串行.*独立调用可并行/)
  assert.doesNotMatch(text(h.tree), /target/i)
  button(h,'核验安装与方案').props.onClick(); await h.flush()
  const request=find(h,'/robocasa-serial-executions/preview')[0]
  assert.deepEqual(JSON.parse(request.init.body),{plan_id:'p',name:'RoboCasa 原生评测',model_id:'m'})
  request.resolve(preview); await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,false)
  h.unmount()
})

test('RoboCasa task detail opens evidence in history for its selected attempt', async () => {
  const h = start('robocasa', {execution:'e'})
  h.requests[0].resolve({id:'e', name:'test2', plan_id:'p', classification:'complete', requested_cases:50,
    streams:[{stream_id:'s', configuration_id:'task', status:'running', requested_cases:50, run_id:'r', evaluated_cases:2}]})
  await h.flush()
  find(h, '/robocasa-serial-executions/e/streams/s/attempts/r')[0].resolve({
    run_id:'r', status:'running', phase:'running', result:null,
  }); await h.flush()
  for (const [tab, label] of [['preview','实时预览'], ['logs','运行日志'], ['results','回合明细'], ['trajectory','观测轨迹']]) {
    const link = nodes(h.tree).find(node => node?.type === 'a' && text(node) === label)
    assert.equal(link.props.href, '#/runs/history?run=r&tab=' + tab)
  }
  h.unmount()
})

test('RoboCasa evidence pages tasks and binds the exact native video', async () => {
  const cases=Array.from({length:26},(_,i)=>({case_id:`case/${i}`,task_id:`Task${i}`,split:'pretrain',episode_index:0,success:i%2===0,video:{size_bytes:99}}))
  const result={benchmark_id:'robocasa',status:'completed',completed_cases:26,execution_errors:0,metrics:{success:.5},video_decode_verified:false,cases}
  const h=harness('NativeEvaluationsPanel.tsx',{result,path:'/robocasa-serial-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/原始 evaluator 的 stats.json/)
  assert.doesNotMatch(text(h.tree),/原生 episode ID|回合内曾成功/)
  assert.equal(nodes(h.tree).filter(n=>n?.type==='video').length,25)
  const pager=nodes(h.tree).find(n=>n?.props?.total===26 && typeof n.props.onChange==='function')
  pager.props.onChange(25); await h.flush()
  const videos=nodes(h.tree).filter(n=>n?.type==='video')
  assert.equal(videos.length,1)
  assert.equal(videos[0].props.src,'/api/robocasa-serial-executions/e/streams/s/attempts/r/cases/case%2F25/videos/agentview_left')
  h.unmount()
})

test('LIBERO binds current checkpoint and shows suite compatibility without using serial model APIs', async () => {
  const h=start('libero',{plan:'p',model:'oft'})
  assert.equal(h.requests[0].url,'/libero-executions/options?offset=0&limit=25')
  assert.equal(button(h,'核验安装与方案').props.disabled,true)
  h.requests[0].resolve({plans:{items:[{id:'p',name:'LIBERO native',protocol_id:'libero-vla-default.v1',archived:false}],total:1},
    models:{items:[{id:'oft',name:'OFT',status:'READY',algorithm:'openvla-oft',supported_suites:['libero_10']}]}})
  await h.flush()
  assert.match(text(h.tree),/每任务50回合.*2,000例/)
  assert.match(text(h.tree),/libero_10/)
  assert.equal(button(h,'验证当前模型'),undefined)
  const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n).includes('查看权重与验证记录'))
  assert.match(link.props.href,/algorithm=openvla-oft/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  const request=find(h,'/libero-executions/preview')[0]
  assert.deepEqual(JSON.parse(request.init.body),{plan_id:'p',name:'LIBERO 原生评测',model_id:'oft'})
  request.resolve(preview);await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,false)
  h.update({navigation:new URLSearchParams({plan:'p',model:'unqualified'})});await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,true)
  assert.equal(button(h,'核验安装与方案').props.disabled,true)
  h.unmount()
})

test('LIBERO evidence keeps saved states, native steps, selected-suite scores and recording failures explicit', async () => {
  const cases=Array.from({length:26},(_,i)=>({case_id:`case/${i}`,task_id:'libero_10/task',suite:'libero_10',episode_index:i,
    success:i===0,steps:i===0?2:3,first_success_step:i===0?2:null,initial_state_sha256:'a'.repeat(64),
    video:i===25?null:{size_bytes:99},media:i===25?{status:'error',error:'encoder unavailable'}:{status:'complete'}}))
  const result={benchmark_id:'libero',status:'completed',completed_cases:26,execution_errors:0,metrics:{success:1/26},
    video_decode_verified:false,metric_scope:'selected_suite_tasks',suites:[{suite:'libero_10',task_ids:['libero_10/task'],success_rates:[1/26]}],cases}
  const h=harness('NativeEvaluationsPanel.tsx',{result,path:'/libero-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/不代表完整套件或可比官方成绩/)
  assert.match(text(h.tree),/首次成功步\s+2/)
  assert.match(text(h.tree),/成功立即停止.*预热不计评分步/)
  assert.doesNotMatch(text(h.tree),/成功后的并行环境可能继续运行/)
  assert.doesNotMatch(text(h.tree),/最后一步的 done|success_once/)
  assert.equal(nodes(h.tree).filter(n=>n?.type==='video').length,25)
  assert.equal(nodes(h.tree).find(n=>n?.type==='video').props.src,'/api/libero-executions/e/streams/s/attempts/r/cases/case%2F0/videos/agentview')
  nodes(h.tree).find(n=>n?.props?.total===26 && typeof n.props.onChange==='function').props.onChange(25);await h.flush()
  assert.match(text(h.tree),/初态\s+25/)
  assert.match(text(h.tree),/encoder unavailable/)
  assert.equal(nodes(h.tree).filter(n=>n?.type==='video').length,0)
  h.unmount()
})

test('LIBERO model deep links mount only the native workspace and preserve selected model', () => {
  const h=harness('ModelCenter.tsx',{routeHash:'#/evaluation/libero?model=oft',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
  const workspace=nodes(h.tree).find(n=>n?.type?.name==='NativeEvaluationsPanel')
  assert.equal(workspace.props.benchmark,'libero')
  assert.equal(workspace.props.navigation.get('model'),'oft')
  assert.equal(nodes(h.tree).some(n=>n?.type?.name==='LiberoTasksWorkspace'),false)
  assert.equal(h.requests.length,0)
  h.unmount()
})

test('LIBERO default aggregate is visible only for a complete four-suite result', async () => {
  for (const complete of [false, true]) {
    const h = start('libero', {execution:'e'})
    find(h, '/libero-executions/e')[0].resolve({...pendingDetail,protocol_id:'libero-vla-default.v1',classification:complete?'complete':'official_subset',
      default_score_complete:complete,metrics:complete?{success:.875}:{},results_complete:complete})
    await h.flush()
    if (complete) assert.match(text(h.tree), /四套件默认成功率：87\.5%/)
    else {
      assert.match(text(h.tree), /尚无完整四套件默认总分/)
      assert.doesNotMatch(text(h.tree), /四套件默认成功率：/)
    }
    assert.match(text(h.tree), /所选套件任务序列/)
    h.unmount()
  }
})

test('historical LIBERO execution retains its full-sequence semantics', async () => {
  const h = start('libero', {execution:'e'})
  find(h, '/libero-executions/e')[0].resolve({...pendingDetail,protocol_id:'libero-benchmark-default.v2',classification:'complete'})
  await h.flush()
  assert.match(text(h.tree), /重试将从\s+整个选定任务序列/)
  assert.doesNotMatch(text(h.tree), /尚无完整四套件默认总分|已确认 VLA 方案|重试将从\s+所选套件任务序列/)
  h.unmount()
})

test('serial task details identify both the registry entry and its upstream checkpoint', async () => {
  const h = start('robotwin', {execution:'e'})
  find(h,'/robotwin-serial-executions/e')[0].resolve({...pendingDetail, protocol_id:'robotwin-serial-native.v4',
    model_id:'model-42', checkpoint_id:'official-robotwin-pi05-step29999'})
  await h.flush()
  assert.match(text(h.tree),/注册模型\s+model-42.*上游检查点\s+official-robotwin-pi05-step29999/)
  h.unmount()
})

test('ManiSkill task overview links directly to the matching PickCube capture recipe', () => {
  const page = start('maniskill', {})
  const link = nodes(page.tree).find(n => n?.type === 'a' && text(n).includes('打开 PickCube 键鼠采集'))
  assert.equal(link.props.href, '#/data/create?method=teleop&recipe=maniskill.PickCube-v1.capture.v1')
  page.unmount()
  const other = start('simpler', {})
  assert.doesNotMatch(text(other.tree), /打开 PickCube 键鼠采集/)
  other.unmount()
})

const selectedAt = 1_800_000_000_000
const warmSelection = {benchmark:'libero', body:JSON.stringify({plan_id:'p',model_id:'m',name:'test'}),
  label:'OFT · plan',selectedAt,idle:90}
const memoryStorage = () => {
  const entries = new Map()
  return {getItem: key => entries.get(key) || null, setItem: (key, value) => entries.set(key, value),
    removeItem: key => entries.delete(key)}
}
const warmPage = (storage, project='approved') => {
  const page = harness('EvaluationWarmup.tsx', {testStorage:storage},undefined,'WarmupNotice')
  const store = new (page.module('warmup-session.ts').WarmupSession)(project)
  const detach = store.attach()
  return {page,store,leave:()=>{detach();page.unmount()}}
}

test('reload at preview, freeze and prepare replays the same commands and only an explicit click submits', async () => {
  const storage=memoryStorage(), base='/libero-executions', path=base+'/e/streams/s'
  let h=warmPage(storage)
  const key=h.store.begin(warmSelection)
  await h.page.flush()
  const preview=find(h.page,base+'/preview')[0]
  assert.equal(preview.init.headers['Idempotency-Key'],key)
  h.leave()
  preview.resolve({id:'c',status:'RUNNING'})
  await h.page.flush()
  assert.equal(h.page.requests.some(r=>r.url.includes('release_check')),false)
  h=warmPage(storage)
  await h.page.flush()
  const same=find(h.page,base+'/preview')[0]
  assert.equal(same.init.headers['Idempotency-Key'],key)
  same.resolve({id:'c',status:'SUCCEEDED'})
  await h.page.flush()
  assert.equal(find(h.page,base+'?check_id=c')[0].init.headers['Idempotency-Key'],key+'-freeze')
  h.leave()
  h=warmPage(storage)
  await h.page.flush()
  const freeze=find(h.page,base+'?check_id=c')[0]
  assert.equal(freeze.init.headers['Idempotency-Key'],key+'-freeze')
  freeze.resolve({id:'e',streams:[{stream_id:'s',configuration_id:'s',can_execute:true}]})
  await h.page.flush()
  assert.equal(find(h.page,path+'/execute?warmup=prepare').length,1)
  h.leave()
  h=warmPage(storage)
  await h.page.flush()
  find(h.page,path+'/execute?warmup=prepare')[0].resolve({id:'e',streams:[{stream_id:'s',run_id:'run'}]})
  await h.page.flush()
  const ready={stage:'ready',server_now:new Date(selectedAt).toISOString(),expires_at:new Date(selectedAt+90_000).toISOString()}
  find(h.page,path+'/attempts/run?warmup=true')[0].resolve(ready)
  await h.page.flush()
  h.leave()
  const other=warmPage(storage,'other-project')
  assert.equal(other.store.snapshot().length,0)
  other.leave()
  h=warmPage(storage)
  await h.page.flush()
  assert.equal(h.page.requests.length,1)
  find(h.page,path+'/attempts/run?warmup=true')[0].resolve(ready)
  await h.page.flush()
  assert.equal(h.store.snapshot()[0].key,key)
  assert.equal(h.store.begin(warmSelection),key)
  assert.equal(h.store.snapshot().length,1)
  h.store.submit(key); h.store.submit(key)
  const clicks=h.page.requests.filter(r=>r.url.includes('warmup=submit'))
  assert.equal(clicks.length,1)
  const query=new URLSearchParams(clicks[0].url.split('?')[1])
  assert.equal(query.get('run_id'),'run')
  assert.equal(query.get('click_ms'),String(selectedAt))
  assert.equal(query.get('selection_to_click_ms'),'0')
  clicks[0].resolve({stage:'submitted'})
  await h.page.flush()
  h.leave()
  assert.equal(h.page.requests.some(r=>r.url.endsWith('/cancel')),false)
})

test('a completed preparation returns the existing result without polling or cancelling the run', async () => {
  const base='/libero-executions', path=base+'/e/streams/s', storage=memoryStorage()
  const h=warmPage(storage)
  const key=h.store.begin(warmSelection)
  await h.page.flush()
  find(h.page,base+'/preview')[0].resolve({id:'check',status:'SUCCEEDED'})
  await h.page.flush()
  find(h.page,base+'?check_id=check')[0].resolve({id:'e',streams:[
    {stream_id:'previous',run_id:'already-done',results_complete:true}, {stream_id:'s',can_execute:true}]})
  await h.page.flush()
  const prepare=find(h.page,path+'/execute?warmup=prepare')[0]
  h.store.cancel(key)
  prepare.resolve({id:'e',streams:[{stream_id:'s',run_id:'completed-run',results_complete:true}]})
  await h.page.flush()
  assert.equal(h.store.snapshot()[0].stage,'succeeded')
  assert.equal(h.store.snapshot()[0].phase,'done')
  assert.equal(h.store.snapshot()[0].cancelling,false)
  assert.equal(h.page.requests.some(r=>r.url.includes('warmup=true') || r.url.includes('/cancel')),false)
  h.leave()
  const restored=warmPage(storage)
  await restored.page.flush()
  assert.equal(restored.page.requests.length,0)
  restored.leave()
})

test('explicit cancel while preview response is in flight releases just that owner',async()=>{
  const h=warmPage(memoryStorage()), base='/libero-executions'
  const key=h.store.begin(warmSelection)
  await h.page.flush()
  h.store.cancel(key)
  find(h.page,base+'/preview')[0].resolve({id:'check',status:'RUNNING'})
  await h.page.flush()
  const release=find(h.page,base+'/preview?release_check=check')[0]
  assert.equal(release.init.headers['Idempotency-Key'],key)
  release.resolve({})
  await h.page.flush()
  assert.equal(h.store.snapshot()[0].stage,'cancelled')
  assert.equal(h.page.requests.some(r=>r.url.includes('warmup=prepare')),false)
  h.leave()
})

test('refresh with cancel pending during prepare reattaches before releasing the correct stream',async()=>{
  const storage=memoryStorage(), base='/libero-executions', path=base+'/e/streams/s'
  let h=warmPage(storage)
  const key=h.store.begin(warmSelection)
  await h.page.flush()
  find(h.page,base+'/preview')[0].resolve({id:'check',status:'SUCCEEDED'})
  await h.page.flush()
  find(h.page,base+'?check_id=check')[0].resolve({id:'e',streams:[{stream_id:'s',can_execute:true}]})
  await h.page.flush()
  h.store.cancel(key);h.leave()
  h=warmPage(storage)
  await h.page.flush()
  assert.equal(h.store.begin(warmSelection),key)
  assert.equal(h.store.snapshot().length,1)
  find(h.page,path+'/execute?warmup=prepare')[0].resolve({id:'e',streams:[{stream_id:'s',run_id:'same-run'}]})
  await h.page.flush()
  find(h.page,path+'/attempts/same-run?warmup=true')[0].resolve({stage:'running'})
  await h.page.flush()
  find(h.page,path+'/cancel?run_id=same-run')[0].resolve({})
  await h.page.flush()
  assert.equal(h.store.snapshot()[0].stage,'cancelled')
  assert.equal(h.store.begin(warmSelection),key)
  assert.equal(find(h.page,base+'/preview').length,0)
  h.leave()
})

test('a serial plan defaults to its one prepared policy and respects clearing the selection', async () => {
  const page = start('robotwin', {plan:'p'})
  const catalog = {plans:{items:[{id:'p',name:'Small',protocol_id:'robotwin-serial-native.v4'}],total:1},
    models:{items:[{id:'old',name:'Previous',status:'READY'},
      {id:'candidate',name:'Current',status:'READY',warmup_idle_seconds:90}]}}
  find(page,'/robotwin-serial-executions/options?offset=0&limit=25')[0].resolve(catalog)
  await page.flush()
  const selector=() => nodes(page.tree).find(n=>n?.type==='select' && text(n).includes('π0.5'))
  assert.equal(selector().props.value,'candidate')
  assert.doesNotMatch(text(selector()),/Previous|candidate|前向资格/)
  assert.equal(nodes(page.tree).find(n=>n?.type==='details' && text(n).includes('模型版本详情')).props.open,false)
  selector().props.onChange({target:{value:''}})
  await page.flush()
  assert.equal(selector().props.value,'')
  page.unmount()
})
