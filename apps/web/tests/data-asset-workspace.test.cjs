const assert = require('node:assert/strict'), {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
let source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
source = source.slice(0, source.indexOf("test('"))
source = source.replace("if (dependency === './api')", `if (dependency === './data-asset-browser') return load('data-asset-browser.ts')
        if (dependency === './DatasetOperations') return {DatasetRetention: function DatasetRetention(){}}
        if (dependency === './GenerationCenter') return {DatasetDetail: function DatasetDetail(){}}
        if (dependency === './ModelGenerationPanel') return {RolloutStatus: function RolloutStatus(){}}
        if (dependency === './PublishedDatasetLinker') return {default: function PublishedDatasetLinker(){}, ManagedDatasetStatus: function ManagedDatasetStatus(){}}
        if (dependency === './api')`)
const mod = {exports: {}}
vm.runInNewContext(source + '\nmodule.exports={harness,nodes,text,find}', {require,module:mod,__dirname,setImmediate,AbortController,URLSearchParams,console})
const {harness,nodes,text,find} = mod.exports
const v = (id, extra={}) => ({id,asset_id:'asset',version:1,created_at:'2026-11-04',availability:'AVAILABLE',integrity:'PASSED',readability:'PASSED',task_result:'NOT_CHECKED',descriptor_sha256:'sha',archived:false,
  descriptor:{scope:{kind:'CUSTOM',benchmark_id:'mujoco',task_ids:['push_cube'],robot_ids:['panda'],control_modes:['joint']},publication:{kind:'CUSTOM_SOURCE',publisher:'user'},process:{kind:'REGISTRATION',method_id:'',parent_version_ids:[]},usage:{declared_purposes:[],platform_purposes:[],declared_split:null,platform_split:null},lineage:{family_ids:[],assurance:'DECLARED'},files:[]},...extra})
const asset = (version, extra={}) => ({id:'asset',name:'dataset-gen-native',description:'',latest_version:version,...extra})
const props = {mode:'datasets',routeHash:'#/data/datasets',showNotice(){}}
const cards = h => nodes(h.tree).find(n=>n?.type?.name === 'DatasetCards')
const child = (h,name) => nodes(h.tree).find(n=>n?.type?.name === name)
const open = (h,id='v1') => {
  const version=v(id,{rollout_binding:{report:{outcome:'TASK_FAILURE',steps:4,frames:5}}})
  find(h,`/data-asset-versions/${id}`)[0].resolve(version)
  return version
}

test('dataset browser waits for every registry page and preserves old real versions', async () => {
  const h=harness('DataAssetCenter.tsx',props)
  const older=v('old',{rollout_binding:{report:{outcome:'TASK_FAILURE'}}}), newer=v('new',{version:2})
  find(h,'/data-assets?page=1&page_size=100')[0].resolve({items:[asset(newer)],pages:2})
  find(h,'/datasets')[0].resolve({items:[{id:'unlinked',task_id:'push',status:'READY',accepted_episodes:2,created_at:'2026-11-04'}]})
  await h.flush()
  find(h,'/data-assets?page=2&page_size=100')[0].resolve({items:[asset(v('registration'),{id:'registered'})],pages:2})
  await h.flush()
  find(h,'/data-assets/asset')[0].resolve(asset(newer,{versions:[newer,older]}))
  await h.flush()
  assert.deepEqual(Array.from(cards(h).props.rows,row=>row.key).sort(),['old','unlinked'])
  assert.ok(h.requests.every(request => !request.init.method))
  h.unmount()
})

test('registry failure preserves published browse with explicit rollout discovery warning', async () => {
  const h=harness('DataAssetCenter.tsx',props)
  find(h,'/data-assets?page=1&page_size=100')[0].reject(new Error('offline'))
  find(h,'/datasets')[0].resolve({items:[{id:'published',task_id:'push',status:'READY',accepted_episodes:2,created_at:'2026-11-04'}]})
  await h.flush()
  assert.equal(cards(h).props.rows[0].datasetId,'published')
  assert.match(text(h.tree),/模型采集与来源暂不可见/)
  h.unmount()
})

test('mismatched explicit version does not fall back to latest or read another asset', async () => {
  const h=harness('DataAssetCenter.tsx',{...props,routeHash:'#/data/datasets?asset_id=other&version_id=v1'})
  open(h); await h.flush()
  assert.match(text(h.tree),/指定版本不属于此资产/)
  assert.equal(h.requests.length,1)
  assert.equal(cards(h),undefined)
  h.unmount()
})

test('version tabs mount only their content and preserve task return context', async () => {
  const returnTo='#/data/tasks?kind=model&plan_id=plan-one'
  const h=harness('DataAssetCenter.tsx',{...props,routeHash:'#/data/datasets?asset_id=asset&version_id=v1&return_to='+encodeURIComponent(returnTo)})
  const version=open(h); await h.flush()
  find(h,'/data-assets/asset')[0].resolve(asset(version,{versions:[version]})); await h.flush()
  assert.match(text(h.tree),/目前不能加入托管数据组合/)
  assert.equal(child(h,'RolloutStatus'),undefined)
  nodes(h.tree).find(n=>n?.type==='button'&&text(n)==='轨迹与导出').props.onClick(); await h.flush()
  assert.ok(child(h,'RolloutStatus'))
  assert.match(h.hash,/tab=trajectories/)
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('return_to'),returnTo)
  assert.equal(h.requests.length,2)
  h.unmount()
})

test('source registration and import are isolated from asset and dataset listing', () => {
  const h=harness('DataAssetCenter.tsx',{...props,mode:'sources',routeHash:'#/data/sources?action=register'})
  assert.deepEqual(Array.from(h.requests,request=>request.url),['/data-asset-sources'])
  h.route('#/data/sources?action=import')
  assert.ok(nodes(h.tree).some(n=>n?.type?.name === 'DataImportPanel'))
  assert.equal(cards(h),undefined)
  assert.equal(h.requests.length,1)
  h.unmount()
})

test('task dataset links retain access to bound provenance without fetching all manifests', async () => {
  const h=harness('DataAssetCenter.tsx',{...props,routeHash:'#/data/datasets?dataset_id=published&return_to='+encodeURIComponent('#/data/tasks?kind=ordinary&job_id=job')})
  find(h,'/data-assets?page=1&page_size=100')[0].resolve({items:[asset(v('bound',{managed_binding:{dataset_id:'published'}}))],pages:1})
  await h.flush()
  assert.equal(find(h,'/datasets').length,0)
  assert.equal(child(h,'DatasetDetail').props.id,'published')
  const link=nodes(h.tree).find(n=>n?.type==='a'&&text(n).includes('查看来源与版本'))
  assert.match(link.props.href,/version_id=bound/)
  assert.match(link.props.href,/tab=versions/)
  assert.equal(cards(h),undefined)
  h.unmount()
})


test('retention is a separate action and selecting a dataset retains its full return chain', async () => {
  const h=harness('DataAssetCenter.tsx',{...props,routeHash:'#/data/datasets?q=push&list_page=2'})
  nodes(h.tree).find(n=>n?.type==='button'&&text(n)==='数据保留策略').props.onClick();await h.flush()
  assert.match(h.hash,/action=retention/)
  assert.equal(cards(h),undefined)
  const retained=child(h,'DatasetRetention');assert.ok(retained)
  retained.props.onSelect('dataset-one');await h.flush()
  assert.equal(child(h,'DatasetDetail').props.id,'dataset-one')
  const back=new URLSearchParams(h.hash.split('?')[1]).get('return_to')
  assert.match(back,/action=retention/)
  assert.match(new URLSearchParams(back.split('?')[1]).get('return_to'),/list_page=2/)
  assert.ok(h.requests.every(request=>!request.init.method))
  h.unmount()
})

test('derivation keeps the existing task return chain without submitting', async () => {
  const target='#/data/tasks?kind=model&plan_id=parent-plan'
  const h=harness('DataAssetCenter.tsx',{...props,routeHash:'#/data/datasets?asset_id=asset&version_id=v1&tab=versions&return_to='+encodeURIComponent(target)})
  const version=open(h);await h.flush()
  find(h,'/data-assets/asset')[0].resolve(asset(version,{versions:[version]}));await h.flush()
  nodes(h.tree).find(n=>n?.type==='button'&&text(n).includes('登记派生说明')).props.onClick();await h.flush()
  assert.match(h.hash,/action=derive/)
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('return_to'),target)
  assert.ok(child(h,'DerivationForm'))
  assert.equal(cards(h),undefined)
  assert.ok(h.requests.every(request=>!request.init.method))
  h.unmount()
})
