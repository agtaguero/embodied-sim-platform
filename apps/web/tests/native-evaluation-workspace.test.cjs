// Real shared TSX/hooks; deterministic API fixtures do not qualify native runs.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replace('module, exports: module.exports, AbortController', "crypto: require('node:crypto').webcrypto, Error, module, exports: module.exports, AbortController")
vm.runInNewContext(prefix + '\nmodule.exports={harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, Error, AbortController, URLSearchParams, Event, console})
const {harness,nodes,text,find} = moduleHarness.exports
const button = (h,label) => nodes(h.tree).find(n=>n?.type==='button' && text(n).trim()===label)
function start(benchmark='maniskill', values={page:'new',plan:'p'}) {
  const moves=[]
  const h=harness('NativeEvaluationsPanel.tsx',{benchmark,active:true,refreshToken:0,navigation:new URLSearchParams(values),onNavigate:patch=>moves.push(patch)})
  return Object.assign(h,{moves})
}
const options = {plans:{items:[{id:'p',name:'固定PPO方案',protocol_id:'maniskill-ppo-readme-example.v1',archived:false}],total:1}}
const preview = {requested_cases:2,classification:'custom'}

async function checked() {
  const h=start();h.requests[0].resolve(options);await h.flush()
  button(h,'核验安装与方案').props.onClick();await h.flush()
  find(h,'/maniskill-executions/preview')[0].resolve(preview);await h.flush();return h
}

test('ManiSkill uses exact plan bindings and offers no unrelated asset/model selector',async()=>{
  const h=await checked()
  const request=find(h,'/maniskill-executions/preview')[0]
  assert.deepEqual(JSON.parse(request.init.body),{plan_id:'p',name:'ManiSkill 原生评测'})
  assert.doesNotMatch(text(h.tree),/已安装资产范围|stack_bowls/)
  assert.match(text(h.tree),/26组共520回合属于平台自定义范围/)
  button(h,'冻结并创建任务').props.onClick();await h.flush()
  const create=find(h,'/maniskill-executions')[0]
  assert.ok(create.init.headers['Idempotency-Key'])
  create.resolve({id:'new-ms'});await h.flush();assert.equal(h.moves[0].execution,'new-ms')
  h.unmount()
})

test('global refresh invalidates the input preview before another create',async()=>{
  const h=await checked();assert.equal(button(h,'冻结并创建任务').props.disabled,false)
  const previous=find(h,'/maniskill-executions/options?offset=0&limit=25').length
  h.update({refreshToken:1});await h.flush()
  assert.equal(button(h,'冻结并创建任务').props.disabled,true)
  assert.equal(find(h,'/maniskill-executions/options?offset=0&limit=25').length,previous+1)
  h.unmount()
})

test('leaving cancels create and ignores a late response without navigation',async()=>{
  const h=await checked();button(h,'冻结并创建任务').props.onClick();await h.flush()
  const request=find(h,'/maniskill-executions')[0]
  h.update({active:false});assert.equal(request.init.signal.aborted,true)
  request.resolve({id:'late'});await h.flush();assert.equal(h.moves.length,0);h.unmount()
})

test('RoboDojo still submits its selected asset component through the shared panel',async()=>{
  const h=start('robodojo');h.requests[0].resolve({plans:{items:[],total:0}});await h.flush()
  assert.match(text(h.tree),/已安装资产范围/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  assert.equal(JSON.parse(find(h,'/robodojo-executions/preview')[0].init.body).asset_component,'assets')
  h.unmount()
})

test('ManiSkill evidence keeps distinct success meanings and a case-bound video',()=>{
  const result={status:'completed',completed_cases:1,execution_errors:0,metrics:{success_once:1,success_at_end:0},
    video_decode_verified:false,cases:[{case_id:'case/a',episode_index:0,native_episode_seed:123,success_once:true,
      success_at_end:false,steps:50,return:12,video:{size_bytes:99}}]}
  const h=harness('NativeEvaluationsPanel.tsx',{result,path:'/maniskill-executions/e/streams/s/attempts/r'},undefined,'NativeEvidence')
  assert.match(text(h.tree),/success_once.*100.0%.*success_at_end.*0.0%/)
  assert.match(text(h.tree),/episode seed\s+123/)
  assert.doesNotMatch(text(h.tree),/任务失败 1|cam_head/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='video').props.src,'/api/maniskill-executions/e/streams/s/attempts/r/cases/case%2Fa/videos/native_render')
  h.unmount()
})

test('failed resource loading remains explicit and global refresh retries',async()=>{
  const h=start('maniskill',{});h.requests[0].reject(new Error('fixture offline'));await h.flush()
  assert.match(text(h.tree),/fixture offline/);assert.doesNotMatch(text(h.tree),/尚无新任务/)
  h.update({refreshToken:1});await h.flush();assert.equal(h.requests.length,2)
  h.requests[1].resolve({items:[],total:0});await h.flush();assert.match(text(h.tree),/尚无新任务/)
  h.unmount()
})

test('Simpler keeps policy RNG and episode IDs distinct from environment seeds',async()=>{
  const h=start('simpler');h.requests[0].resolve({plans:{items:[{id:'p',name:'Octo Bridge',protocol_id:'simpler-octo-bridge.v1',archived:false}],total:1}});await h.flush()
  assert.match(text(h.tree),/576例/);assert.match(text(h.tree),/不是环境reset seed/)
  assert.doesNotMatch(text(h.tree),/已安装资产范围|state 观测/)
  button(h,'核验安装与方案').props.onClick();await h.flush()
  assert.deepEqual(JSON.parse(find(h,'/simpler-executions/preview')[0].init.body),{plan_id:'p',name:'Simpler 原生评测'})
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
