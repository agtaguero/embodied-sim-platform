const assert = require('node:assert/strict')
const {test} = require('node:test')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const source = fs.readFileSync(path.join(__dirname, 'polling.test.cjs'), 'utf8'), holder = {exports:{}}
vm.runInNewContext(source.slice(0, source.indexOf("test('")).replace('const context = {', 'const context = {Error,') + '\nmodule.exports={harness,nodes,text,find};', {require,module:holder,__dirname,setImmediate,AbortController,URLSearchParams,Event,console,Error})
const {harness,nodes,text,find} = holder.exports
const button = (h, name) => nodes(h.tree).find(n=>n?.type==='button' && (n.props['aria-label']===name || text(n).trim()===name))
const control = (h, label) => nodes(h.tree).find(n=>n?.props?.['aria-label']===label)
const child = (h, name) => nodes(h.tree).find(n=>n?.type?.name===name)
const run = (id='r', source_kind='robotwin_native', status='succeeded') => ({id,source_kind,status,capture_mode:'preview',benchmark_id:source_kind==='robotwin_native'?'robotwin':'robocasa',episodes:2,created_at:'2026-11-04',task_id:'task'})
const item = id => ({id,label:`案例 ${id}`,task_id:'task',attempt:1,slot_index:0,status:'completed',success:true,steps:20,scope:'run',detail_url:'/#/evaluation/robotwin?execution=e&stream=s&area=evidence'})
const listing = (items=[item('a'),item('b')], extra={}) => ({run_id:'r',benchmark_id:'robotwin',scope:'run',availability:'available',reason:null,detail_url:'/#/evaluation/robotwin?execution=e',items,total:items.length,offset:0,limit:12,...extra})
const detail = (id='a', extra={}) => ({...item(id),images:[],videos:[],metadata:{},availability:'not_recorded',reason:'历史记录仅保存首尾图像，未录制视频',...extra})
const video = {name:'main.mp4',url:'/api/runs/r/evaluation-media/cases/a/videos/main.mp4',frames:20,fps:20,duration_seconds:1,width:256,height:256,status:'complete'}
const images = ['before_cam_high','before_left_wrist','before_right_wrist','after_cam_high','after_left_wrist','after_right_wrist','video_preview'].map(name=>({name,url:`/api/images/${name}.png`}))
const start = (value=run()) => harness('NativeRunMedia.tsx',{run:value})
const listPath = '/runs/r/evaluation-media?offset=0&limit=12'

test('task evidence loads the exact retained case and fences late responses and hidden polling',async()=>{
 const props={benchmark:'robotwin',execution:'e1',stream:'s1',caseId:'rw-100000-1',running:true,active:true}
 const h=harness('NativeRunMedia.tsx',props,undefined,'NativeAttemptMedia')
 const original=h.requests[0]
 assert.equal(original.url,'/native-evaluation-media/robotwin/e1/streams/s1/cases/rw-100000-1')
 h.update({caseId:'rw-100000-2'});assert.equal(original.init.signal.aborted,true)
 original.resolve(detail('wrong'));await h.flush();assert.equal(child(h,'NativeCaseMedia'),undefined)
 h.requests.at(-1).resolve(detail('rw-100000-2',{availability:'available',videos:[video]}));await h.flush()
 assert.equal(child(h,'NativeCaseMedia').props.record.id,'rw-100000-2')
 await h.advance(2000);const pending=h.requests.at(-1)
 h.update({active:false});assert.equal(pending.init.signal.aborted,true)
 const count=h.requests.length;await h.advance(10000);assert.equal(h.requests.length,count)
 h.update({active:true,running:false,benchmark:'robocasa',caseId:'rc-attempt-7'});assert.match(h.requests.at(-1).url,/robocasa\/e1\/streams\/s1\/cases\/rc-attempt-7$/)
 h.requests.at(-1).reject(new Error('digest mismatch'));await h.flush();assert.match(text(h.tree),/digest mismatch/)
 button(h,'重新读取案例媒体').props.onClick();await h.flush();h.requests.at(-1).resolve(detail('rc-attempt-7'));await h.flush()
 assert.equal(child(h,'NativeCaseMedia').props.record.id,'rc-attempt-7')
 const terminal=h.requests.length;await h.advance(10000);assert.equal(h.requests.length,terminal);h.unmount()
})

test('run detail opens the correct media view for all three evaluation sources and resets on run switch',async()=>{
 for(const source of ['protocol_cases','robotwin_native','robocasa_native_stream']){
  const value={...run('r',source),capture_mode:'video',benchmark_id:source==='protocol_cases'?'libero':'robotwin'}
  const h=harness('App.tsx',{run:value,logs:[],logError:'',benchmarks:[],onCancel(){},onDelete(){},onClose(){}},undefined,'RunDetail')
  assert.ok(child(h,source==='protocol_cases'?'RunMedia':'NativeRunMedia'))
  button(h,'运行日志').props.onClick();await h.flush();assert.equal(child(h,'NativeRunMedia'),undefined)
  h.update({run:{...value,id:'other'}});assert.ok(child(h,source==='protocol_cases'?'RunMedia':'NativeRunMedia'));h.unmount()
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

test('native media reads actual availability even with legacy capture none and only loads the selected case',async()=>{
 const h=start({...run(),capture_mode:'none'});assert.equal(h.requests[0].url,listPath)
 h.requests[0].resolve(listing());await h.flush();assert.equal(h.requests.length,2)
 assert.equal(h.requests[1].url,'/runs/r/evaluation-media/cases/a')
 control(h,'运行媒体案例').props.onChange({target:{value:'b'}});await h.flush();assert.equal(h.requests[1].init.signal.aborted,true)
 h.requests[1].resolve(detail('a'));await h.flush();assert.equal(child(h,'NativeCaseMedia'),undefined)
 h.requests.at(-1).resolve(detail('b'));await h.flush();assert.equal(child(h,'NativeCaseMedia').props.record.id,'b');h.unmount()
})

test('case pagination does not retain prior case media or fetch off-page cases',async()=>{
 const h=start();h.requests[0].resolve(listing(Array.from({length:12},(_,i)=>item(String(i))),{total:13}));await h.flush()
 h.requests[1].resolve(detail('0'));await h.flush();button(h,'下一页案例').props.onClick();await h.flush()
 assert.equal(h.requests.at(-1).url,'/runs/r/evaluation-media?offset=12&limit=12');assert.equal(child(h,'NativeCaseMedia'),undefined)
 h.requests.at(-1).resolve(listing([item('12')],{total:13,offset:12}));await h.flush()
 assert.equal(h.requests.at(-1).url,'/runs/r/evaluation-media/cases/12');assert.equal(button(h,'下一页案例').props.disabled,true)
 h.update({run:run('new')});assert.equal(h.requests.at(-1).url,'/runs/new/evaluation-media?offset=0&limit=12');assert.equal(child(h,'NativeCaseMedia'),undefined);h.unmount()
})

test('active media refreshes, terminal run stops polling, and retry recovers a failed catalog',async()=>{
 const h=start(run('r','robotwin_native','running'));h.requests[0].resolve(listing([],{availability:'pending'}));await h.flush()
 await h.advance(2000);assert.equal(h.requests.length,2);h.requests[1].reject(new Error('temporary failure'));await h.flush()
 assert.match(text(h.tree),/temporary failure/);h.update({run:run()});h.requests.at(-1).reject(new Error('offline'));await h.flush()
 const count=h.requests.length;await h.advance(5000);assert.equal(h.requests.length,count)
 button(h,'重新读取案例目录').props.onClick();await h.flush();h.requests.at(-1).resolve(listing([item('a')]));await h.flush()
 assert.equal(h.requests.at(-1).url,'/runs/r/evaluation-media/cases/a');h.unmount();assert.equal(h.requests.at(-1).init.signal.aborted,true)
})

test('stream-scoped legacy media is explicitly distinguished from current-run evidence',async()=>{
 const h=start();h.requests[0].resolve(listing([item('a')],{scope:'stream',reason:'旧记录无法绑定运行'}));await h.flush()
 assert.match(text(h.tree),/可能包含其他批次/);assert.match(text(h.tree),/旧记录无法绑定运行/)
 assert.equal(nodes(h.tree).find(n=>n?.type==='a'&&text(n).includes('查看案例证据')).props.href,item('a').detail_url);h.unmount()
})

test('missing or corrupt case data remains an error and can be retried without changing case',async()=>{
 const h=start();h.requests[0].resolve(listing());await h.flush();h.requests[1].reject(new Error('checksum failed'));await h.flush()
 assert.match(text(h.tree),/checksum failed/);button(h,'重新读取案例媒体').props.onClick();await h.flush()
 assert.equal(find(h,'/runs/r/evaluation-media/cases/a').length,2);find(h,'/runs/r/evaluation-media/cases/a').at(-1).resolve(detail('a',{availability:'error',reason:'媒体文件缺失或校验失败'}));await h.flush()
 assert.equal(child(h,'NativeCaseMedia').props.record.availability,'error');h.unmount()
})

test('historical pictures show no-video explanation while damaged evidence is not relabelled as unrecorded',()=>{
 const h=harness('NativeRunMedia.tsx',{record:detail('a',{images})},undefined,'NativeCaseMedia')
 assert.match(text(h.tree),/未录制视频/);assert.equal(nodes(h.tree).filter(n=>n?.type==='img').length,7);assert.equal(nodes(h.tree).some(n=>n?.type==='video'),false)
 assert.equal(nodes(h.tree).find(n=>n?.type==='img'&&n.props.src.endsWith('/video_preview.png')).props.alt,'录像预览');assert.doesNotMatch(text(h.tree),/video_preview/);h.unmount()
 const bad=harness('NativeRunMedia.tsx',{record:detail('a',{availability:'error',reason:'完整性校验失败'})},undefined,'NativeCaseMedia')
 assert.match(text(bad.tree),/完整性校验失败/);assert.doesNotMatch(text(bad.tree),/没有已保存的录像/);bad.unmount()
})

test('native video supports playback speed, download, partial status and visible decode/image errors',async()=>{
 const h=harness('NativeRunMedia.tsx',{record:detail('a',{availability:'available',reason:null,videos:[{...video,status:'interrupted'}],images})},undefined,'NativeCaseMedia')
 const element=nodes(h.tree).find(n=>n?.type==='video');assert.equal(element.props.src,video.url);assert.equal(element.props.poster,'/api/images/video_preview.png');assert.equal(nodes(h.tree).filter(n=>n?.type==='img').length,6);assert.equal(nodes(h.tree).some(n=>n?.type==='img'&&n.props.src.endsWith('/video_preview.png')),false);element.props.ref.current={playbackRate:1}
 control(h,'视频播放倍速').props.onChange({target:{value:'2'}});await h.flush();assert.equal(element.props.ref.current.playbackRate,2)
 assert.equal(nodes(h.tree).find(n=>n?.type==='a'&&n.props.download).props.href,video.url);assert.match(text(h.tree),/仅包含已保存的画面/)
 element.props.onError();await h.flush();assert.match(text(h.tree),/浏览器无法播放/)
 control(h,'视频播放倍速').props.onChange({target:{value:'1'}});await h.flush();assert.match(text(h.tree),/浏览器无法播放/)
 nodes(h.tree).find(n=>n?.type==='img').props.onError();await h.flush();assert.match(text(h.tree),/图像缺失或无法读取/);h.unmount()
})
