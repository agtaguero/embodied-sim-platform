// Uses the existing deterministic component harness without registering its tests.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports = {harness,nodes,text,form,find};', {
  require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, console,
})
const {harness,nodes,text,form,find} = moduleHarness.exports
const recipe = {id:'recipe',name:'recipe',benchmark_id:'maniskill',task_id:'PickCube-v1',backend_id:'sapien',method:'SCRIPT_PLANNER',robot_id:'panda',control_mode:'joint',sampling_preset:'native',description:'description',available:true}
const props = {recipes:[recipe],datasets:[],checking:true,catalogError:'',historical:true,checkedAt:'2026-10-26T00:00:00Z',refreshing:true,onRefresh(){},onCreated(){},showNotice(){}}

test('persisted public recipes render immediately while jobs and refresh remain independent', async () => {
  const h = harness('GenerationCenter.tsx', {view:'generations',refreshToken:0,showNotice(){}})
  find(h, '/generation-recipes?background=true')[0].resolve({items:[recipe],coverage:[],catalog_status:{state:'ready',cached:true,stale:true,refreshing:true,error:null,checked_at:props.checkedAt}})
  await h.flush()
  assert.equal(form(h).props.recipes.length,1)
  assert.equal(form(h).props.historical,true)
  assert.equal(form(h).props.checking,true)
  assert.match(text(h.tree),/正在读取生成作业/)
  find(h,'/generations')[0].resolve({items:[]}); find(h,'/datasets')[0].resolve({items:[]}); await h.flush()
  assert.match(text(h.tree),/还没有生成作业/)
  await h.advance(2000)
  assert.equal(find(h,'/generation-recipes?background=true').length,2)
  h.unmount()
})

test('historical recipe status explains background checks without claiming current admission', () => {
  const h = harness('GenerationCenter.tsx',props,undefined,'GenerationForm')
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
