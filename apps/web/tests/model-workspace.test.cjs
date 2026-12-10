// Real components with deterministic hooks, promises, navigation and timers.
const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8')
const moduleHarness = {exports: {}}
const prefix = source.slice(0, source.indexOf("test('")).replace("if (dependency === './api')", "if (dependency === './external-models') return load('external-models.ts'); if (dependency === './model-version-scope') return load('model-version-scope.ts'); if (dependency === './api')")
vm.runInNewContext(prefix + '\nmodule.exports = {harness,nodes,text,find};', {require, module: moduleHarness, __dirname, setImmediate, AbortController, URLSearchParams, Event, console})
const {harness, nodes, text, find} = moduleHarness.exports
const button = (h, name) => nodes(h.tree).find(node => node?.type === 'button' && text(node).trim() === name)
const child = (h, name) => nodes(h.tree).find(node => node?.type?.name === name)
const ready = (id, algorithm, profile) => ({id, name: id, algorithm, status:'READY', model_kind:'vision_language_action', execution_profile:profile, created_at:'2026-11-03T01:00:00Z'})
const models = [ready('single','pi05-libero'), ready('dual','pi05-libero','robotwin-aloha-agilex-joint.v1'), ready('mobile','pi05-libero','robocasa-pandaomron-pi05.v1'), ready('groot','groot17-libero10')]
async function center(routeHash = '#/evaluation/models') {
  const h = harness('ModelCenter.tsx', {routeHash, refreshToken:0, benchmarks:[], showNotice(){}, onCreated(){}})
  find(h, '/models')[0].resolve({items:models}); find(h, '/models/pretrained')[0].resolve({items:[]}); await h.flush()
  return h
}

test('version catalog includes every native profile and routes preserve the exact selection', async () => {
  const h = await center()
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'single,dual,mobile')
  child(h, 'ModelVersionCatalog').props.onSelect('dual'); await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('model'), 'dual')
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'dual')
  h.route('#/evaluation/models?algorithm=groot17-libero10&model=groot'); await h.flush()
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'groot')
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'groot')
  h.route('#/evaluation/models?algorithm=pi05-libero&model=dual'); await h.flush()
  assert.equal(child(h, 'ModelVersionCatalog').props.selectedId, 'dual')
  h.unmount()
})

test('URL restores management page and distinct algorithm instances survive round trips', async () => {
  const h = await center('#/evaluation/models?algorithm=pi05-libero&tab=external')
  assert.equal(button(h, '外部模型接入').props['aria-pressed'], true)
  const algorithm = id => nodes(h.tree).find(node => node?.type === 'button' && nodes(node).some(item => item?.type === 'strong' && text(item) === id))
  algorithm('GR00T N1.7').props.onClick(); await h.flush()
  let registries = nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry')
  assert.equal(registries.length, 2)
  assert.equal(registries.find(node => node.props.algorithm.id === 'pi05-libero').props.active, false)
  assert.equal(registries.find(node => node.props.algorithm.id === 'groot17-libero10').props.active, true)
  algorithm('π0.5').props.onClick(); await h.flush()
  registries = nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry')
  assert.equal(registries.length, 2)
  assert.equal(registries.find(node => node.props.algorithm.id === 'pi05-libero').props.active, true)
  button(h, '安装与验证').props.onClick(); await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('tab'), 'install')
  assert.equal(nodes(h.tree).filter(node => node?.type?.name === 'ExternalModelRegistry').every(node => !node.props.active), true)
  h.unmount()
})

test('leaving model workspace stops catalog polling and aborts pending reads', async () => {
  const h = await center(); const count = h.requests.length
  h.route('#/evaluation/protocols'); await h.advance(10000)
  assert.equal(h.requests.length, count)
  assert.equal(h.requests[0].init.signal.aborted, true)
  h.unmount()
})

test('missing explicit version never falls back to an executable model', () => {
  const h = harness('ModelVersionCatalog.tsx', {models, selectedId:'missing', loading:false, benchmarks:[], benchmarkId:'libero', onSelect(){}, onInstall(){}, onBenchmark(){}})
  assert.match(text(h.tree), /指定版本当前不可用/)
  assert.equal(nodes(h.tree).some(node => node?.type === 'a'), false)
  h.unmount()
})

test('LIBERO checkpoint ignores an incompatible old target and links to a new fixed task', () => {
  const h = harness('ModelVersionCatalog.tsx', {models:[models[0]], selectedId:'single', loading:false, benchmarks:[], benchmarkId:'robotwin', onSelect(){}, onInstall(){}, onBenchmark(){}})
  const link = nodes(h.tree).find(node => node?.type === 'a' && node.props.className === 'button primary')
  const params = new URLSearchParams(link.props.href.split('?')[1])
  assert.equal(params.get('model'), 'single'); assert.equal(params.get('benchmark'), null)
  assert.equal(params.has('page'), false); assert.match(link.props.href, /evaluation\/libero/)
  assert.doesNotMatch(text(h.tree), /单臂策略控制一侧/)
  const evidence = nodes(h.tree).find(node => node?.type === 'details' && node.props.className === 'model-version-evidence')
  assert.equal(evidence.props.open, undefined)
  h.unmount()
})

test('fixed native model route skips unrelated catalog polling and keeps its benchmark on refresh', async () => {
  const h = harness('ModelCenter.tsx', {routeHash:'#/evaluation/models?tab=native&benchmark=simpler',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
  assert.equal(h.requests.length, 0)
  assert.equal(child(h, 'NativeModelBindings').props.benchmarkId, 'simpler')
  assert.equal(button(h, '基准固定模型').props['aria-pressed'], true)
  h.update({refreshToken:5}); assert.equal(child(h, 'NativeModelBindings').props.refreshToken, 5)
  child(h, 'NativeModelBindings').props.onBenchmark('robodojo'); await h.flush()
  assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('benchmark'), 'robodojo')
  assert.equal(child(h, 'NativeModelBindings').props.benchmarkId, 'robodojo')
  button(h, '选择版本').props.onClick(); await h.flush()
  assert.equal(find(h, '/models').length, 1)
  h.unmount()
})


test('native versions expose their inline forward evidence without unavailable single-arm artifacts', () => {
  for (const model of models.slice(1, 3)) {
    const h = harness('ModelVersionCatalog.tsx', {models:[{...model, validation:{valid:true}}], selectedId:model.id, loading:false, benchmarks:[], benchmarkId:'', onSelect(){}, onInstall(){}, onBenchmark(){}})
    assert.match(text(h.tree), /模型前向检查记录/)
    assert.equal(nodes(h.tree).filter(node => node?.type === 'a' && node.props.download).length, 0)
    h.unmount()
  }
})

test('leaving during external selection aborts its response and cannot return to the former algorithm', async () => {
  const h = await center('#/evaluation/models?algorithm=pi05-libero&tab=external')
  child(h, 'ExternalModelRegistry').props.onSelect('external-version')
  const request = find(h, '/model-registry/versions/external-version')[0]
  h.route('#/evaluation/models?algorithm=groot17-libero10&tab=external'); await h.flush()
  assert.equal(request.init.signal.aborted, true)
  request.resolve({...ready('external-version','pi05-libero'), model_kind:'external_policy_v2'}); await h.flush()
  assert.match(h.hash, /algorithm=groot17-libero10/)
  assert.equal(child(h, 'ModelVersionCatalog').props.models.map(item => item.id).join(','), 'groot')
  h.unmount()
})

const installed = {key:'pi05-libero',name:'Pi05',repository:'https://github.com/Physical-Intelligence/openpi',access_note:'Official checkpoint',status:'READY',installation_status:'INSTALLED',installed_bytes:1024,model_id:'single',validated_installation_matches:true,validation_stage:'complete'}
async function installationCenter() {
 const h = harness('ModelCenter.tsx', {routeHash:'#/evaluation/models?algorithm=pi05-libero&tab=install',refreshToken:0,benchmarks:[],showNotice(){},onCreated(){}})
 find(h,'/models')[0].resolve({items:models});find(h,'/models/pretrained')[0].resolve({items:[installed]});await h.flush();return h
}
test('validation submission is single-flight and does not silently select a returned READY registration', async () => {
 const h=await installationCenter(), panel=child(h,'PretrainedInstallPanel');
 const a=panel.props.onValidate(installed), b=panel.props.onValidate(installed);await h.flush();
 const requests=find(h,'/models/pretrained/pi05-libero/validate');assert.equal(requests.length,1);
 requests[0].resolve({...models[0],id:'new-ready'});await Promise.all([a,b]);await h.flush();
 assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('model'),null);
 assert.equal(child(h,'PretrainedInstallPanel').props.item.model_id,'new-ready');h.unmount();
})
test('leaving installation or changing algorithm aborts validation responses without contaminating selection', async () => {
 for(const destination of ['#/evaluation/models?algorithm=groot17-libero10&tab=install','#/evaluation/models?algorithm=pi05-libero&tab=versions','#/evaluation/protocols']) {
  const h=await installationCenter();const action=child(h,'PretrainedInstallPanel').props.onValidate(installed);const request=find(h,'/models/pretrained/pi05-libero/validate')[0];
  h.route(destination);await h.flush();assert.equal(request.init.signal.aborted,true);
  request.resolve({...models[0],id:'late-pi05'});await action;await h.flush();assert.equal(h.hash,destination);assert.equal(child(h,'ModelVersionCatalog').props.selectedId,'');h.unmount();
 }
})
test('a staged cluster revision can start validation without displaying a completed forward', async () => {
 const h=await installationCenter()
 const staged={...installed,status:'STAGED',installation_status:'STAGED',input_source:'cluster_artifact',validated_installation_matches:null}
 const action=child(h,'PretrainedInstallPanel').props.onValidate(staged)
 const request=find(h,'/models/pretrained/pi05-libero/validate')[0]
 assert.equal(request.init.method,'POST')
 request.resolve({...models[0],id:'single',status:'VALIDATING'});await action;await h.flush();h.unmount()
})
test('incomplete installation, stale catalog and non-current cancellation cannot submit mutations', async () => {
 const h=await installationCenter();let panel=child(h,'PretrainedInstallPanel');
 await panel.props.onValidate({...installed,installation_status:'INVALID'});await panel.props.onCancel('other-model');assert.equal(h.requests.some(r=>r.init.method==='POST'),false);
 panel.props.onRefresh();await h.flush();find(h,'/models').at(-1).reject(new Error('offline'));find(h,'/models/pretrained').at(-1).resolve({items:[installed]});await h.flush();panel=child(h,'PretrainedInstallPanel');assert.equal(panel.props.unavailable,true);
 await panel.props.onValidate(installed);assert.equal(h.requests.some(r=>r.init.method==='POST'),false);h.unmount();
})
test('a blocked qualification with installed weights submits one fresh forward from the enabled button', async () => {
  const h = await installationCenter()
  const stale = {...installed, status:'BLOCKED', qualified_status:'READY'}
  const panel = child(h,'PretrainedInstallPanel')
  const ui = harness('PretrainedInstallPanel.tsx', {...panel.props, item:stale})
  const validate = button(ui, '验证当前权重')
  assert.equal(validate.props.disabled, false)
  validate.props.onClick()
  const [request] = find(h, '/models/pretrained/pi05-libero/validate')
  assert.equal(request.init.method, 'POST')
  request.resolve({...models[0],id:'replacement',status:'VALIDATING'})
  await h.flush()
  assert.equal(child(h,'PretrainedInstallPanel').props.item.model_id, 'replacement')
  ui.unmount(); h.unmount()
})

test('cancellation uses the displayed active validation identity and resets its busy state', async () => {
 const h=await installationCenter();child(h,'PretrainedInstallPanel').props.onRefresh();await h.flush();find(h,'/models').at(-1).resolve({items:models});find(h,'/models/pretrained').at(-1).resolve({items:[{...installed,status:'VALIDATING',model_id:'pending',validation_stage:'queued'}]});await h.flush();
 const action=child(h,'PretrainedInstallPanel').props.onCancel('pending');const request=find(h,'/models/pending/cancel-validation')[0];assert.equal(request.init.method,'POST');request.resolve({...models[0],id:'pending',status:'REJECTED',validation_stage:'cancelled'});await action;await h.flush();assert.equal(child(h,'PretrainedInstallPanel').props.busy,'');assert.equal(child(h,'PretrainedInstallPanel').props.item.validation_stage,'cancelled');h.unmount();
})

test('installation guide is explicit per algorithm and never invents a download percentage', () => {
 for(const [algorithm,script] of [['pi05-libero','setup_pi05.sh'],['groot17-libero10','setup_groot17.sh --all'],['oft-libero10','setup_oft.sh']]) {
  const h=harness('PretrainedInstallPanel.tsx',{algorithm,item:{...installed,key:algorithm,status:'NOT_INSTALLED',installation_status:'NOT_INSTALLED',model_id:null},models:[],loading:false,unavailable:false,busy:'',onValidate(){},onCancel(){},onSelect(){},onRefresh(){}});
  assert.ok(text(h.tree).includes(script));assert.match(text(h.tree),/scripts\/dev\/create_vla_fixture.py/);if(algorithm==='groot17-libero10')assert.match(text(h.tree),/setup_groot17.sh --cosmos/);assert.equal(button(h,'验证当前权重').props.disabled,true);assert.equal(nodes(h.tree).some(n=>n?.props?.role==='progressbar'),false);h.unmount();
 }
})
test('only the verified current single-arm version is selectable and native profiles remain separate', () => {
 let selected='';const h=harness('PretrainedInstallPanel.tsx',{algorithm:'pi05-libero',item:installed,models,loading:false,unavailable:false,busy:'',onValidate(){},onCancel(){},onSelect(id){selected=id},onRefresh(){}});
 assert.equal(h.tree.type.name,'CheckpointPanel');assert.equal(h.tree.props.benchmark,'LIBERO');assert.ok(child(h,'CheckpointCard'));
 assert.match(nodes(h.tree).find(n=>n?.type==='a' && text(n).trim()==='使用此权重评测').props.href,/libero\?model=single/);
 assert.match(text(h.tree),/其他任务适配版本/);button(h,'选择已验证版本').props.onClick();assert.equal(selected,'single');
 h.update({item:{...installed,status:'VALIDATING',model_id:'pending',ready_model_id:'single'}});assert.ok(button(h,'取消前向验证'));assert.match(nodes(h.tree).find(n=>n?.type==='a' && text(n).trim()==='使用此权重评测').props.href,/libero\?model=single/);
 h.update({item:{...installed,validated_installation_matches:false}});assert.equal(button(h,'选择已验证版本').props.disabled,true);assert.equal(nodes(h.tree).some(n=>n?.type==='a' && text(n).trim()==='使用此权重评测'),false);assert.match(text(h.tree),/安装已变化，需重新验证/);
 h.update({item:{...installed,status:'BLOCKED',qualified_status:'READY'}});assert.equal(button(h,'选择已验证版本').props.disabled,true);assert.match(text(h.tree),/历史前向检查已通过，本机资格待复验/);
 h.update({item:installed,models:models.slice(1)});assert.equal(button(h,'选择已验证版本').props.disabled,true);assert.match(text(h.tree),/目录尚未同步/);h.unmount();
})
test('queue, forward check and cancellation have distinct visible stages', () => {
 const h=harness('PretrainedInstallPanel.tsx',{algorithm:'pi05-libero',item:{...installed,status:'VALIDATING',validation_stage:'queued'},models,loading:false,unavailable:false,busy:'',onValidate(){},onCancel(){},onSelect(){},onRefresh(){}});
 assert.match(text(h.tree),/排队等待计算资源/);assert.ok(button(h,'取消前向验证'));
 h.update({item:{...installed,status:'VALIDATING',validation_stage:'checkpoint_forward'}});assert.match(text(h.tree),/正在进行真实前向检查/);
 h.update({item:{...installed,status:'REJECTED',validation_stage:'cancelled'}});assert.match(text(h.tree),/验证已取消/);assert.equal(!!button(h,'取消前向验证'),false);h.unmount();
})

test('Pi0.5 exposes all four benchmark targets from the model landing page', async () => {
  const h = await center()
  for (const [name,id] of [['RoboTwin','robotwin'],['RoboCasa','robocasa'],['RoboDojo','robodojo']]) {
    button(h,name).props.onClick(); await h.flush()
    assert.equal(new URLSearchParams(h.hash.split('?')[1]).get('benchmark'), id)
    assert.equal(child(h,'NativeCheckpointPanel').props.benchmark, id)
    assert.equal(child(h,'PretrainedInstallPanel'), undefined)
  }
  button(h,'LIBERO').props.onClick(); await h.flush()
  assert.ok(child(h,'PretrainedInstallPanel'));h.unmount()
})

test('native checkpoint validation uses the selected serial registry and refreshes its status', async () => {
  const h = harness('NativeCheckpointPanel.tsx', {benchmark:'robotwin', refreshToken:0})
  const path = '/robotwin-serial-executions/model-options'
  const row = {...models[1],status:'BLOCKED'}
  find(h,path)[0].resolve({items:[row]});await h.flush()
  button(h,'验证当前权重').props.onClick()
  const request=find(h,'/native-models/robotwin/validate')[0]
  assert.equal(request.init.method,'POST');assert.equal(request.init.body,'{}')
  request.resolve({...row,id:'fresh',status:'VALIDATING'});await h.flush()
  find(h,path).at(-1).resolve({items:[{...row,id:'fresh',status:'VALIDATING'}]});await h.flush()
  assert.ok(button(h,'取消前向验证'))
  await h.advance(2500);find(h,path).at(-1).resolve({items:[{...row,id:'fresh',status:'READY'}]});await h.flush()
  assert.ok(text(h.tree).includes('前向验证通过'))
  assert.equal(button(h,'验证当前权重'),undefined)
  assert.ok(button(h,'重新运行前向验证'))
  assert.match(nodes(h.tree).find(x=>x?.type==='a').props.href,/robotwin\?model=fresh/)
  assert.equal(h.requests.filter(r=>r.init.method==='POST').length,1)
  h.unmount()
})

test('RoboDojo prepares one native case with the chosen training checkpoint and evaluation seed zero', async () => {
  const h = harness('NativeCheckpointPanel.tsx', {benchmark:'robodojo', refreshToken:0})
  const rows = [0,1,2].map(seed=>({id:'robodojo-pi05-seed'+seed,name:'seed '+seed,status:'NATIVE_VALIDATION_PENDING'}))
  find(h,'/robodojo-executions/model-options')[0].resolve({items:rows});await h.flush()
  const buttons=nodes(h.tree).filter(n=>n?.type==='button' && text(n)==='准备单回合验证')
  assert.equal(buttons.length,3);buttons[2].props.onClick()
  const proto='robodojo-simulation42.v2'
  find(h,'/evaluation-protocols/'+proto)[0].resolve({id:proto,sha256:'a'.repeat(64)});await h.flush()
  const request=find(h,'/protocol-plans')[0], body=JSON.parse(request.init.body)
  assert.deepEqual(body.selection,{protocol_id:proto,expected_sha256:'a'.repeat(64),configuration_ids:['stack_bowls'],overrides:{episodes:1,eval_seeds:[0]}})
  request.resolve({id:'saved-plan'});await h.flush()
  const route = new URLSearchParams(h.hash.split('?')[1])
  assert.equal(route.get('model'),rows[2].id);assert.equal(route.get('plan'),'saved-plan');assert.equal(route.get('asset'),'assets-stack-bowls-seed0')
  h.unmount()
})

test('a qualified installation opens evaluation directly and an idle card does not poll or start a forward', async () => {
  const h = await installationCenter()
  const panel = harness('PretrainedInstallPanel.tsx', child(h, 'PretrainedInstallPanel').props)
  assert.equal(button(panel, '验证当前权重'), undefined)
  assert.ok(button(panel, '重新运行前向验证'))
  const link = nodes(panel.tree).find(n => n?.type === 'a' && text(n).includes('使用此权重评测'))
  assert.match(link.props.href, /evaluation\/libero\?model=single/)
  const count = h.requests.length
  await h.advance(7500)
  assert.equal(h.requests.length, count)
  assert.equal(h.requests.some(request => request.init.method === 'POST'), false)
  panel.unmount(); h.unmount()
})
