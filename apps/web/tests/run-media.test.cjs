const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports:{}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {Error,') + '\nmodule.exports={harness,nodes,text,find};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console,Error})
const {harness,nodes,text,find} = holder.exports
const button = (h, name) => nodes(h.tree).find(n=>n?.type==='button' && (n.props['aria-label']===name || text(n).trim()===name))
const control = (h, label) => nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const child = (h, name) => nodes(h.tree).find(n=>n?.type?.name===name)
const run = (id='r', source_kind='protocol_cases', status='succeeded') => ({id,source_kind,status,capture_mode:'preview',benchmark_id:source_kind==='robotwin_native'?'robotwin':'robocasa',episodes:2,created_at:'2026-11-04',task_id:'task'})

test('run detail opens recorded media for every evaluation source and resets on run switch',async()=>{
 for(const source of ['protocol_cases','robotwin_serial_native','robocasa_serial_native']){
  const value={...run('r',source),capture_mode:'video',benchmark_id:source==='protocol_cases'?'libero':'robotwin'}
  const h=harness('App.tsx',{run:value,logs:[],logError:'',benchmarks:[],onCancel(){},onDelete(){},onClose(){}},undefined,'RunDetail')
  assert.ok(child(h,'RunMedia'))
  button(h,'运行日志').props.onClick();await h.flush();assert.equal(child(h,'RunMedia'),undefined)
  h.update({run:{...value,id:'other'}});assert.ok(child(h,'RunMedia'));h.unmount()
 }
})

test('LIBERO media switching hides old clips, cancels late reads and restores default replay for the next run',async()=>{
 const h=harness('RunMedia.tsx',{run:{...run('old','protocol_cases'),capture_mode:'video'}})
 const clip={episode:1,file:'episode-0001.mp4',frames:41,fps:20,duration_seconds:2.05,width:256,height:256}
 h.requests[0].resolve({mode:'video',status:'complete',clips:[clip],frame_count:41,latest_frame:{file:'preview.jpg',episode:1,step:40,sequence:41}});await h.flush()
 assert.ok(nodes(h.tree).find(n=>n?.type==='video').props.src.includes('/old/'))
 button(h,'最后预览帧').props.onClick();await h.flush();assert.ok(nodes(h.tree).find(n=>n?.type==='img'))
 button(h,'刷新画面采集状态').props.onClick();await h.flush();const stale=h.requests.at(-1)
 h.update({run:{...run('new','protocol_cases'),capture_mode:'video'}});assert.equal(stale.init.signal.aborted,true)
 assert.equal(nodes(h.tree).some(n=>n?.type==='video'||n?.type==='img'),false)
 stale.resolve({mode:'video',status:'complete',clips:[clip],frame_count:99});await h.flush();assert.doesNotMatch(text(h.tree),/99 帧/)
 h.requests.at(-1).resolve({mode:'video',status:'complete',clips:[clip],frame_count:41});await h.flush()
 assert.ok(nodes(h.tree).find(n=>n?.type==='video').props.src.includes('/new/'));h.unmount()
})
