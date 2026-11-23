const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")) + '\nmodule.exports={harness,nodes,text};',
  {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console})
const {harness,nodes,text} = holder.exports
const options = (changes={}) => ({hdf5_available:false,
  robomimic_hdf5:{supported:false,reasons:['密集控制'],action_keys:[],fields:{},profiles:[],limitation:''},
  lerobot_v3:{supported:true,available:true,version:'0.4.4',reasons:[],preserves:'官方 v3 写入和逐帧读回',...changes}})
const dataset = (id='native-data') => harness('DatasetOperations.tsx',{id,onDeleted(){}},null,'DatasetOperations')
const training = h => nodes(h.tree).find(n => n?.type === 'details' && text(n.props.children[0]) === '训练格式导出')
const toggle = async (h, open) => {
  const element = {open}
  training(h).props.onToggle({target:element, currentTarget:element})
  await h.flush()
}
const create = async value => {
  const h=dataset()
  await toggle(h,true)
  h.requests[0].resolve(value);await h.flush()
  nodes(h.tree).find(n=>n?.type==='select').props.onChange({target:{value:'lerobot_v3'}})
  await h.flush();return h
}
const exportButton=h=>nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('生成导出文件'))

test('browsing a dataset does not probe training exports until the disclosure opens', async () => {
  const h = dataset()
  await h.advance(2400)
  assert.equal(h.requests.length, 0)
  await toggle(h, true)
  await toggle(h, true)
  assert.deepEqual(Array.from(h.requests, r => r.url), ['/datasets/native-data/export-options'])
  training(h).props.onToggle({target:{open:false},currentTarget:{open:true}})
  await h.flush()
  assert.equal(h.requests[0].init.signal.aborted, false)
  h.requests[0].resolve(options({check:{task_id:'read',phase:'QUEUED',refreshing:true}}))
  await h.flush()
  await toggle(h, false)
  assert.equal(h.requests[0].init.signal.aborted, true)
  await h.advance(2400)
  assert.equal(h.requests.length, 1)
  h.unmount()
})

test('late capability reads cannot restart polling after close or dataset replacement', async () => {
  const first = dataset()
  await toggle(first, true)
  const stale = first.requests[0]
  await toggle(first, false)
  await toggle(first, true)
  const current = first.requests[1]
  current.resolve(options())
  await first.flush()
  stale.resolve(options({check:{task_id:'stale',phase:'RUNNING',refreshing:true}}))
  await first.advance(2400)
  assert.equal(first.requests.length, 2)
  first.unmount()
  assert.equal(current.init.signal.aborted, true)
  const second = dataset('other-data')
  assert.equal(second.requests.length, 0)
  await toggle(second, true)
  assert.equal(second.requests[0].url, '/datasets/other-data/export-options')
  second.unmount()
})

test('official CPU export is independent of HDF5 and exposes a ZIP only after success',async()=>{
  const h=await create(options())
  assert.equal(exportButton(h).props.disabled,false)
  assert.match(text(h.tree),/原始时间以纳秒字段为准/)
  exportButton(h).props.onClick();await h.flush()
  assert.equal(exportButton(h).props.disabled,true)
  assert.equal(h.requests[1].url,'/datasets/native-data/exports')
  assert.deepEqual(JSON.parse(h.requests[1].init.body),{format:'lerobot_v3'})
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  h.requests[1].resolve({download_url:'/api/dataset-exports/verified'});await h.flush()
  assert.match(text(h.tree),/下载 LeRobot v3 ZIP/)
  assert.equal(nodes(h.tree).find(n=>n?.type==='a').props.href,'/api/dataset-exports/verified')
  h.unmount()
})

test('missing environment or incompatible source cannot start export',async()=>{
  for(const changes of [{available:false},{supported:false,reasons:['同源轨迹不能跨划分']}]){
    const h=await create(options(changes))
    assert.equal(exportButton(h).props.disabled,true)
    assert.match(text(h.tree),changes.available===false?/环境尚未安装/:/同源轨迹不能跨划分/)
    h.unmount()
  }
})

test('a pending image reader disables export until the same check completes', async () => {
  const h = await create(options({available:false, check:{task_id:'reader-task', phase:'QUEUED', refreshing:true}}))
  assert.equal(exportButton(h).props.disabled, true)
  assert.match(text(h.tree), /reader-task/)
  await h.advance(1200)
  assert.equal(h.requests[1].url, '/datasets/native-data/export-options')
  h.requests[1].resolve(options({check:{task_id:'reader-task', phase:'SUCCEEDED', refreshing:false}}))
  await h.flush()
  assert.equal(exportButton(h).props.disabled, false)
  await h.advance(1200)
  assert.equal(h.requests.length, 2)
  h.unmount()
})

test('failed official verification leaves no download and offers retry',async()=>{
  const h=await create(options())
  exportButton(h).props.onClick();await h.flush()
  h.requests[1].reject('官方读回失败');await h.flush()
  assert.equal(nodes(h.tree).filter(n=>n?.type==='a').length,0)
  assert.equal(exportButton(h).props.disabled,false)
  exportButton(h).props.onClick();await h.flush()
  assert.equal(h.requests.length,3);h.unmount()
})
