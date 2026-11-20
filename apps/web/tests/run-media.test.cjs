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

test('run detail keeps recorded media beside episode results for every source and resets tabs on run switch',async()=>{
 for(const source of ['protocol_cases','robotwin_serial_native','robocasa_serial_native']){
  const value={...run('r',source),capture_mode:'video',benchmark_id:source==='protocol_cases'?'libero':'robotwin'}
  const h=harness('App.tsx',{run:value,logs:[],logError:'',benchmarks:[],onCancel(){},onDelete(){},onClose(){}},undefined,'RunDetail')
  assert.ok(child(h,'RunMedia'));assert.ok(child(h,'EpisodeOverview'));assert.equal(child(h,'Results'),undefined)
  button(h,'回合明细').props.onClick();await h.flush()
  assert.ok(child(h,'RunMedia'));assert.ok(child(h,'Results'))
  h.update({run:{...value,id:'other'}});assert.ok(child(h,'RunMedia'));assert.equal(child(h,'Results'),undefined);h.unmount()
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

test('episode overview summarises outcomes beside media and links to full details',()=>{
 const episodes=[{episode:0,reward:1.5,steps:40,success:true},{episode:1,reward:0,steps:50,success:false},{episode:2,reward:0,steps:3,success:false,outcome:'POLICY_ERROR',policy_error:'bad action'}]
 const value={...run('r','protocol_cases'),episodes:3,completed_episodes:3,result:{episodes}}
 const detail=harness('App.tsx',{run:value,logs:[],logError:'',benchmarks:[],onCancel(){},onDelete(){},onClose(){}},undefined,'RunDetail')
 child(detail,'EpisodeOverview').props.onDetails();assert.ok(child(detail,'Results'));detail.unmount()
 let opened=0
 const h=harness('Results.tsx',{run:value,onDetails:()=>opened++},undefined,'EpisodeOverview')
 assert.match(text(h.tree),/3\s+\/\s+3\s+回合/)
 assert.match(text(h.tree),/成功\s+1\s+未成功\s+2/)
 assert.match(text(h.tree),/#\s*2.*策略错误/)
 button(h,'查看完整判定与执行来源').props.onClick();assert.equal(opened,1);h.unmount()
 const pending=harness('Results.tsx',{run:{...value,status:'running',result:null},onDetails(){}},undefined,'EpisodeOverview')
 assert.match(text(pending.tree),/回合完成后在此逐条显示/);assert.equal(button(pending,'查看完整判定与执行来源'),undefined);pending.unmount()
 const plain=harness('App.tsx',{run:{...value,capture_mode:'none'},logs:[],logError:'',benchmarks:[],onCancel(){},onDelete(){},onClose(){}},undefined,'RunDetail')
 assert.equal(child(plain,'RunMedia'),undefined);assert.ok(child(plain,'EpisodeOverview'));plain.unmount()
})

test('native run history shows retained RoboCasa episodes and separates simulator logs from platform events', async () => {
  const path = '/robocasa-serial-executions/e/streams/s/attempts/r'
  const episodes = [0, 1].map(episode_index => ({
    episode_index, task_id: 'CloseBlenderLid', success: episode_index === 1,
    video_url: '/api/runs/r/robocasa-videos/CloseBlenderLid/' + episode_index,
  }))
  const value = {...run('r','robocasa_serial_native','cancelled'), episodes:50, completed_episodes:2,
    native_attempt_path:path, native_episodes:episodes}
  const detail = harness('RunDetail.tsx', {run:value, logs:[], logError:'', benchmarks:[], onCancel(){}, onDelete(){}, onClose(){}}, undefined, 'RunDetail')
  assert.equal(child(detail, 'NativeRunCases').props.path, path)
  assert.equal(child(detail, 'RunMedia'), undefined)
  assert.equal(nodes(detail.tree).find(node => node?.props?.role === 'progressbar').props['aria-valuenow'], 2)
  button(detail, '运行日志').props.onClick(); await detail.flush()
  assert.equal(child(detail, 'NativeAttemptLogs').props.path, path)
  assert.equal(child(detail, 'NativeAttemptLogs').props.initiallyOpen, true)
  assert.equal(child(detail, 'NativeAttemptLogs').props.polling, false)
  detail.update({run:{...value, status:'running'}}); await detail.flush()
  assert.equal(child(detail, 'NativeAttemptLogs').props.polling, true)
  button(detail, '平台事件').props.onClick(); await detail.flush()
  assert.equal(child(detail, 'NativeAttemptLogs'), undefined)
  detail.unmount()

  const cases = harness('RunDetail.tsx', {run:value,path}, undefined,'NativeRunCases')
  assert.equal(child(cases,'RetainedEpisodes').props.episodes, episodes)
  const published = {cases:[{case_id:'official'}], completed_cases:1, status:'completed', benchmark_id:'robocasa'}
  cases.update({run:{...value,result:published}}); await cases.flush()
  assert.equal(child(cases, 'NativeEvidence').props.result, published)
  assert.equal(child(cases, 'NativeEvidence').props.path, path)
  cases.unmount()

  const media = harness('RunDetail.tsx', {episodes}, undefined, 'RetainedEpisodes')
  assert.equal(nodes(media.tree).find(node => node?.type === 'video').props.src, episodes[0].video_url)
  nodes(media.tree).find(node=>node?.type==='select').props.onChange({target:{value:'1'}}); await media.flush()
  assert.equal(nodes(media.tree).find(node => node?.type === 'video').props.src, episodes[1].video_url)
  media.unmount()
})
