const assert=require('node:assert/strict'),{test}=require('node:test')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),ts=require('../node_modules/typescript')
test('HTTP failures retain status for distinguishing rejected mutations from lost responses',async()=>{
 const module={exports:{}}
 const code=ts.transpileModule(fs.readFileSync(require('./source-files.cjs').sourceFile('api.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
 vm.runInNewContext(code,{module,exports:module.exports,Error,Object,fetch:async()=>({ok:false,status:409,json:async()=>({detail:'claimed'})})})
 await assert.rejects(module.exports.api('/generation-batches'),error=>error instanceof Error&&error.status===409&&error.message==='claimed')
})
