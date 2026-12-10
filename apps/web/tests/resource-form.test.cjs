// Execute the actual form and page-loader with deferred requests and React hooks.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('"))
  .replaceAll('(type, props) => ({type, props})', '(type, props, key) => ({type, props, key})')
  .replace('const context = {', 'const context = {setTimeout:window.setTimeout,clearTimeout:window.clearTimeout,crypto:{randomUUID:()=>"draft-key"},')
  .replace("if (dependency === './api')", `
    if (['./resource-pages', './asset-capabilities', './generation-navigation', './external-models'].includes(dependency)) return load(dependency.slice(2) + '.ts')
    if (['./ResourceRelations', './NativeResourceWorkbench', './ComposedTaskPanel', './ResourceEvaluationPanel', './ResourceFiles', './ResourcePackages', './ResourceByteGC', './AssetCapabilityCard', './AssetDrawer', './SceneLibrary', './AssetPreview', './SceneEditor'].includes(dependency)) return shallow(dependency.slice(2))
    if (dependency === './api')`)
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,console,Error})
const {harness,nodes,text,find} = holder.exports
const control = (h, label) => {
  const node = nodes(h.tree).find(n => n?.type === 'label' && text(n).replace(/\s+/g,'').startsWith(label))
  return nodes(node).find(n => ['input', 'select', 'textarea'].includes(n?.type))
}
const button = (h, label) => nodes(h.tree).find(n => n?.type === 'button' && text(n).trim() === label)
const change = (h, label, value) => control(h, label).props.onChange({target:{value}})
const asset = (i, extra = {}) => ({kind:'asset',resource_id:`r${i}`,version_id:`v${i}`,content_sha256:`hash${i}`,revision:1,name:`Asset ${i}`,description:'',tags:[],source:{origin:'custom'},data:{asset_type:'object',format:'primitive'},...extra})
const reference = item => ({kind:item.kind,resource_id:item.resource_id,version_id:item.version_id,content_sha256:item.content_sha256})
const rows = (start, count) => Array.from({length:count}, (_, i) => asset(start + i))
const page = (items, total = items.length, number = 1) => ({items,total,page:number,total_pages:Math.ceil(total/100)})
const url = page => `/resources?kind=asset&page_size=100&page=${page}`
const start = (props = {}) => harness('ResourceCenter.tsx', {kind:'adaptation',base:null,busy:false,refreshToken:0,onClose(){},onSave:async()=>{},...props}, undefined, 'ResourceForm')
const submit = h => nodes(h.tree).find(n => n?.type === 'form').props.onSubmit({preventDefault(){}})
const settle = async (h, pageNumber, value) => { find(h,url(pageNumber)).at(-1).resolve(value); await h.flush() }

test('paging drift and repeated network failure retry without discarding the draft', async () => {
  const h = start({kind:'scene'})
  change(h,'名称','Keep my scene');change(h,'说明','Unsaved description');await h.flush()
  await settle(h,1,page(rows(0,100),150))
  await settle(h,2,page(rows(99,51),151,2))
  assert.match(text(h.tree),/引用选项加载失败： 资源列表在读取期间发生变化/)
  assert.equal(control(h,'固定引用的资产版本').props.value,'')
  button(h,'重试加载引用选项').props.onClick();await h.flush()
  assert.doesNotMatch(text(h.tree),/资源列表在读取期间发生变化/)
  assert.equal(control(h,'名称').props.value,'Keep my scene')
  find(h,url(1)).at(-1).reject(new Error('temporary unavailable'));await h.flush()
  assert.match(text(h.tree),/temporary unavailable/)
  assert.ok(button(h,'重试加载引用选项'))
  button(h,'重试加载引用选项').props.onClick();await h.flush()
  await settle(h,1,page(rows(0,100),150));await settle(h,2,page(rows(100,50),150,2))
  assert.doesNotMatch(text(h.tree),/加载失败|temporary unavailable|正在读取引用选项/)
  assert.equal(control(h,'名称').props.value,'Keep my scene')
  assert.equal(control(h,'说明').props.value,'Unsaved description')
  assert.equal(control(h,'固定引用的资产版本').props.value,'v0')
  assert.equal(nodes(control(h,'固定引用的资产版本')).filter(n=>n?.type==='option').length,151)
  h.unmount()
})

test('global refresh aborts obsolete traversal and preserves the current selected version', async () => {
  const h = start()
  await settle(h,1,page(rows(0,3)))
  change(h,'名称','Draft');change(h,'固定引用的资产版本','v2');await h.flush()
  h.update({refreshToken:1})
  const obsolete = find(h,url(1)).at(-1)
  h.update({refreshToken:2})
  assert.equal(obsolete.init.signal.aborted,true)
  obsolete.resolve(page(rows(50,100),150));await h.flush()
  assert.equal(find(h,url(2)).length,0,'an aborted response must not start another page')
  assert.match(text(h.tree),/正在读取引用选项/,'obsolete finally cannot clear current loading')
  await settle(h,1,page([asset(2),asset(1),asset(0)]))
  assert.equal(control(h,'固定引用的资产版本').props.value,'v2')
  assert.equal(control(h,'名称').props.value,'Draft')
  assert.doesNotMatch(text(h.tree),/Asset 50|加载失败/)
  h.update({refreshToken:3})
  const leaving = find(h,url(1)).at(-1)
  h.unmount();assert.equal(leaving.init.signal.aborted,true)
  leaving.reject(new Error('late network error'));await h.flush()
})

test('a selected immutable version remains usable when the listing advances to a newer version', async () => {
  const saved = [], h = start({onSave:async value=>saved.push(value)})
  await settle(h,1,page([asset(0),asset(1)]))
  change(h,'固定引用的资产版本','v1');change(h,'名称','Adapter');await h.flush()
  h.update({refreshToken:1})
  await settle(h,1,page([asset(0),asset(1,{version_id:'v1-new',content_sha256:'new-hash',revision:2})]))
  assert.equal(control(h,'固定引用的资产版本').props.value,'v1')
  submit(h);await h.flush()
  assert.equal(saved.length,1)
  assert.deepEqual(JSON.parse(JSON.stringify(saved[0].data.asset)),reference(asset(1)))
  h.unmount()
})

test('retry errors are independent of save errors and do not erase a pinned base reference', async () => {
  const original = asset(4), saved = []
  const base = {...asset('adapter'),kind:'adaptation',data:{asset:reference(original)}}
  const h = start({base,onSave:async()=>{throw new Error('save rejected')}})
  await settle(h,1,page([asset(5)]))
  submit(h);await h.flush();assert.match(text(h.tree),/save rejected/)
  h.update({refreshToken:1})
  find(h,url(1)).at(-1).reject(new Error('options offline'));await h.flush()
  assert.match(text(h.tree),/save rejected/);assert.match(text(h.tree),/options offline/)
  button(h,'重试加载引用选项').props.onClick();await h.flush()
  await settle(h,1,page([asset(6)]))
  assert.doesNotMatch(text(h.tree),/options offline|加载失败/)
  assert.match(text(h.tree),/save rejected/,'loading success cannot dismiss an unrelated failed save')
  assert.equal(control(h,'固定引用的资产版本').props.value,'v4')
  h.update({onSave:async value=>saved.push(value)})
  submit(h);await h.flush()
  assert.doesNotMatch(text(h.tree),/save rejected/)
  assert.deepEqual(JSON.parse(JSON.stringify(saved[0].data.asset)),reference(original))
  h.unmount()
})

test('ResourceCenter forwards shell refresh without replacing the form key', async () => {
  const h = harness('ResourceCenter.tsx',{routeHash:'#/resources/assets',refreshToken:0,showNotice(){}})
  button(h,'添加资产').props.onClick();await h.flush()
  const form = () => nodes(h.tree).find(n=>n?.type?.name==='ResourceForm')
  const before = form()
  assert.equal(before.props.refreshToken,0)
  h.update({refreshToken:7})
  assert.equal(form().props.refreshToken,7)
  assert.equal(form().props.base,before.props.base)
  assert.equal(form().type,before.type)
  assert.equal(form().key,before.key)
  h.unmount()
})

test('an invited project that disallows new resource registration shows the reason on the list', () => {
  const h = harness('ResourceCenter.tsx',{routeHash:'#/resources/assets',canRegisterResources:false,showNotice(){}})
  assert.equal(button(h,'添加资产').props.disabled,true)
  assert.match(text(h.tree),/当前受邀项目未开放新资源登记/)
  assert.equal(button(h,'查询').props.disabled,false)
  h.unmount()
})

test('a fixed instance tracks its accepted check when session storage is denied', async () => {
  const instance = {resource_id:'scene', version_id:'instance-version', kind:'instance', content_sha256:'fixed'}
  const testStorage = Object.fromEntries(['getItem','setItem','removeItem'].map(op => [op, () => {
    throw new DOMException('Storage is disabled', 'SecurityError')
  }]))
  const notices = []
  const startPanel = () => harness('ResourceEvaluationPanel.tsx', {
    resource:instance,busy:false,onBusy(){},showNotice:message=>notices.push(message),testStorage,
  })
  const h = startPanel(), list = '/resource-evaluation/plan-checks?version_id=instance-version'
  find(h,'/resource-evaluation/options')[0].resolve({models:[{id:'registered',algorithm:'pi05-libero'}],
    instances:[{instance,task:{version_id:'task-version'},name:'sample',task_name:'sample',max_steps:8}],
    defaults:{instruction_text:'Push',policy_seed:7,max_steps:8}, limits:{max_instances:1,max_steps:8}})
  find(h,list)[0].resolve({items:[]});await h.flush()
  submit(h);const post = h.requests.find(r=>r.url==='/resource-evaluation/plans' && r.init.method==='POST')
  const receipt={kind:'resource_plan_check',id:'check-fixed-instance',status:'queued',created_at:'2026-11-24'}
  post.resolve(receipt);await h.flush()
  assert.match(text(h.tree), /check-fixed-instance/)
  assert.equal(find(h,'/resource-evaluation/plan-checks/'+receipt.id).length,1)
  assert.equal(h.requests.filter(r=>r.init.method==='POST').length,1)
  assert.deepEqual(notices,[])
  h.unmount()
  const reopened=startPanel();find(reopened,list)[0].resolve({items:[receipt]});await reopened.flush()
  assert.match(text(reopened.tree),/check-fixed-instance/)
  assert.equal(reopened.requests.filter(r=>r.init.method==='POST').length,0)
  reopened.unmount()
})
