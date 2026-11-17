// Import uses isolated fetch promises; no files reach a real server.
const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const base = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = base.slice(0, base.indexOf("test('"))
  .replace('const context = {', 'const context = {Error, fetch:api,')
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text} = holder.exports
const create = () => {
  const notices = []
  const h = harness('DataImportPanel.tsx', {routeHash:'#/data/sources?action=import&return_to=%23%2Fdata%2Ftasks%3Fkind%3Dbatch%26batch_id%3Db1',showNotice:value=>notices.push(value)})
  return {h,notices}
}
const select = (h, file) => nodes(h.tree).find(n=>n?.type==='input').props.onChange({target:{files:file?[file]:[]}})
const submit = h => nodes(h.tree).find(n=>n?.type==='button').props.onClick()
const zip = {name:'demo.zip',size:1024}

test('selecting a ZIP previews it; only explicit confirmation uploads once',async()=>{
  const {h,notices}=create()
  select(h,zip); await h.flush()
  assert.match(text(h.tree),/demo.zip/);assert.equal(h.requests.length,0)
  submit(h);submit(h);await h.flush()
  assert.equal(h.requests.length,1);assert.equal(h.requests[0].url,'/api/datasets/import')
  assert.equal(h.requests[0].init.method,'POST');assert.equal(h.requests[0].init.body,zip)
  h.requests[0].resolve({ok:true,json:async()=>({id:'dataset-fixed'})});await h.flush()
  const params=new URLSearchParams(h.hash.split('?')[1])
  assert.equal(h.hash.split('?')[0],'#/data/datasets');assert.equal(params.get('dataset_id'),'dataset-fixed')
  const parent=params.get('return_to')
  assert.match(parent,/^#\/data\/sources\?action=import/)
  assert.equal(new URLSearchParams(parent.split('?')[1]).get('return_to'),'#/data/tasks?kind=batch&batch_id=b1')
  assert.match(notices[0],/原生任务结果尚未验证/);h.unmount()
})

test('invalid or oversized selection cannot leave a previously valid file uploadable',async()=>{
  const {h}=create()
  for(const file of [{name:'demo.txt',size:12},{name:'large.zip',size:512*1024**2+1}]) {
    select(h,zip);await h.flush();select(h,file);await h.flush()
    assert.equal(nodes(h.tree).find(n=>n?.type==='button').props.disabled,true)
    submit(h);assert.equal(h.requests.length,0)
  }
  h.unmount()
})

test('server rejection stays visible and retry requires another confirmation',async()=>{
  const {h}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:false,json:async()=>({detail:'示范清单缺失'})});await h.flush()
  assert.match(text(h.tree),/示范清单缺失/);assert.equal(h.requests.length,1)
  assert.match(h.hash,/^#\/data\/sources/);submit(h);assert.equal(h.requests.length,2);h.unmount()
})

test('leaving an upload aborts and a late success cannot redirect or notify',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h);h.unmount()
  assert.equal(h.requests[0].init.signal.aborted,true)
  h.requests[0].resolve({ok:true,json:async()=>({id:'late'})});await h.flush()
  assert.equal(notices.length,0);assert.match(h.hash,/^#\/data\/sources/)
})

test('a success without dataset identity is not presented as a completed import',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:true,json:async()=>({})});await h.flush()
  assert.match(text(h.tree),/没有返回有效数据集/);assert.equal(notices.length,0);h.unmount()
})

test('a published import with failed asset association warns and opens the preserved dataset',async()=>{
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:true,json:async()=>({id:'preserved',data_asset_registration_error:'registry unavailable'})});await h.flush()
  assert.match(notices[0],/资产关联失败.*registry unavailable/)
  assert.match(notices[0],/无需重复导入/)
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('dataset_id'),'preserved')
  h.unmount()
})

test('an expired session on ZIP upload requests login instead of trapping the user in retries', async () => {
  const {h,notices}=create();select(h,zip);await h.flush();submit(h)
  h.requests[0].resolve({ok:false,status:401,json:async()=>({detail:'需要登录：请提供平台访问令牌'})});await h.flush()
  assert.deepEqual(Array.from(h.events), ['sim-platform:auth-required'])
  assert.equal(notices.length,0)
  h.unmount()
})
