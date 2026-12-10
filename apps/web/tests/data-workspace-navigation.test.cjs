const assert=require('node:assert/strict')
const {test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const ts=require('../node_modules/typescript')
const {sourceFile,sourceSpecifier}=require('./source-files.cjs')
const modules=new Map()
function load(name){
 if(modules.has(name))return modules.get(name)
 const module={exports:{}};modules.set(name,module.exports)
 const code=ts.transpileModule(fs.readFileSync(sourceFile(name),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText
 vm.runInNewContext(code,{module,exports:module.exports,URLSearchParams,require(dep){dep=sourceSpecifier(name,dep);if(dep==='./workspace-navigation')return load('workspace-navigation.ts');return {}}})
 modules.set(name,module.exports);return module.exports
}
const {workspaceHref,workspaceSections,normalizeWorkspaceHash}=load('workspace-navigation.ts')
const {dataReturnParams,dataReturnTarget}=load('data-workspace-state.tsx')
const route=hash=>{const [pathname,query]=hash.slice(2).split('?');return {section:'data',view:pathname.split('/')[1],params:new URLSearchParams(query)}}

test('data navigation contains only the four user workflows',()=>{
 assert.deepEqual(Object.keys(workspaceSections.data.views),['create','tasks','datasets','sources'])
 assert.equal(workspaceHref('data'),'#/data/create')
 assert.equal(Object.hasOwn(workspaceSections,'capture'),false)
 for (const old of ['#/capture', '#/capture/', '#/capture/live/'])
  assert.equal(normalizeWorkspaceHash(old),'#/data/create?method=teleop')
})
for(const [view,params,destination,key,value] of [
 ['routes',{task:'a/b'},'create','method','choose'],
 ['recipes',{context:'{"recipe_id":"a/b"}'},'create','method','recipe'],
 ['jobs',{job_id:'j/1'},'tasks','kind','generation'],
 ['model',{plan_id:'p/1'},'tasks','kind','model'],
 ['model',{action:'new'},'create','method','model'],
 ['model',{context:'{}'},'create','method','model'],
 ['batches',{batch_id:'b/1'},'tasks','kind','batch'],
 ['batches',{action:'new'},'create','method','batch'],
 ['versions',{asset_id:'a',version_id:'v/1'},'datasets','tab','versions'],
 ['import',{context:'{}'},'sources','action','import'],
])test(`${view} deep link retains record and context while choosing ${destination}`,()=>{
 const target=route(workspaceHref('data',view,params));assert.equal(target.view,destination);assert.equal(target.params.get(key),value)
 for(const [k,v] of Object.entries(params))if(k!=='action')assert.equal(target.params.get(k),v)
})
test('nested task, job and dataset returns retain the complete parent context',()=>{
 const batch=workspaceHref('data','tasks',{kind:'batch',batch_id:'batch/a',status:'PARTIAL',page:'3'})
 const job=workspaceHref('data','jobs',{...dataReturnParams(route(batch)),job_id:'job/a',tab:'logs'})
 const dataset=workspaceHref('data','datasets',{...dataReturnParams(route(job)),dataset_id:'dataset/a'})
 const backJob=dataReturnTarget(route(dataset).params);assert.equal(backJob.href,job)
 assert.equal(dataReturnTarget(route(backJob.href).params).href,batch)
})
test('return targets reject external or unrelated destinations and retain legacy links',()=>{
 for(const target of ['https://example.com','#/system/environment','javascript:alert(1)','#/data/unknown','#/data/tasks?x='+'x'.repeat(20000)])assert.equal(dataReturnTarget(new URLSearchParams({return_to:target})),null)
 const legacy=dataReturnTarget(new URLSearchParams({return_view:'batches',return_id:'batch/a'}))
 assert.equal(route(legacy.href).params.get('batch_id'),'batch/a');assert.equal(route(legacy.href).params.get('kind'),'batch')
})
test('bounded return chains retain the immediate page without an oversized parent',()=>{
 const input={section:'data',view:'tasks',params:new URLSearchParams({kind:'batch',batch_id:'b',return_to:'x'.repeat(18000)})}
 const target=dataReturnTarget(new URLSearchParams(dataReturnParams(input)))
 assert.equal(route(target.href).params.get('batch_id'),'b');assert.equal(route(target.href).params.has('return_to'),false)
})
