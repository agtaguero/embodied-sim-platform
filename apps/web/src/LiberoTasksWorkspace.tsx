import {useEffect, useRef, useState} from 'react'
import {ArrowLeft, Plus, RefreshCw} from 'lucide-react'
import {api} from './api'
import DeleteEvaluationDialog, {evaluationActive, type EvaluationDeleteTarget} from './DeleteEvaluationDialog'
import type {CaptureMode, Run} from './api'
import {currentReadyModels, isSingleArmModel, modelOptionLabel} from './external-models'
import {ProtocolExecutionWorkspace, Qualification} from './ProtocolExecutionPanel'
import type {Binding, Execution, Options} from './ProtocolExecutionPanel'
import type {Page, SavedPlan} from './protocol-plan-types'
import {coverageLabel} from './protocol-plan-types'
import {planAvailability, protocolInfo} from './protocol-plan-status'
import {liberoTaskPage, taskOffset} from './libero-task-state'
import {navigateWorkspace, registerWorkspaceGuard, workspaceHref} from './workspace-navigation'
import './task-workspace.css'

const size = 20
const message = (reason: unknown) => reason instanceof Error ? reason.message : '请求失败，请重试'
const states: Record<string,string> = {READY:'待执行',BLOCKED:'条件待满足',queued:'排队中',running:'执行中',succeeded:'执行完成',failed:'执行异常',cancelled:'已取消'}
const time = (value: string) => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN',{hour12:false}) : '—'
const short = (value: string) => value.slice(0,15)
const captureNames: Record<CaptureMode,string> = {video:'视频录制与预览',preview:'仅预览与首尾图像',none:'不保存画面'}
function initialStateIndices(indices?: number[]) {
  if (!indices?.length) return '方案未声明初态索引'
  return indices.length > 2 && indices.every((value,index) => value === indices[0] + index)
    ? `${indices[0]}–${indices[indices.length-1]}（${indices.length} 个）` : indices.join('、')
}
function useTaskRead<T>(path: string, enabled: boolean, revision: string | number = 0) {
  const [state,setState] = useState<{path:string;data:T|null;loading:boolean;error:string}>({path,data:null,loading:true,error:''})
  useEffect(() => {
    if (!enabled || !path) return
    const controller = new AbortController()
    setState(old=>({path,data:old.path===path?old.data:null,loading:true,error:''}))
    void api<T>(path,{signal:controller.signal}).then(data=>{if(!controller.signal.aborted)setState({path,data,loading:false,error:''})})
      .catch(reason=>{if(!controller.signal.aborted)setState(old=>({path,data:old.path===path?old.data:null,loading:false,error:message(reason)}))})
    return ()=>controller.abort()
  },[path,enabled,revision])
  return state.path===path?state:{path,data:null,loading:true,error:''}
}

export default function LiberoTasksWorkspace({refreshToken = 0, active=true,navigation=new URLSearchParams(),onSelectRun}: {refreshToken?: number; active?:boolean;navigation?:URLSearchParams;onSelectRun?:(run:Run)=>void}) {
  const page=liberoTaskPage(navigation), executionId=navigation.get('execution')||'', requestedPlan=navigation.get('plan')||''
  const offset=taskOffset(navigation.get('offset'))
  const [revision,setRevision]=useState(0), [notice,setNotice]=useState(''), [deleteTarget,setDeleteTarget]=useState<EvaluationDeleteTarget|null>(null)
  const locationKey=navigation.toString()
  useEffect(() => setDeleteTarget(null), [active, locationKey])
  const records=useTaskRead<Page<Execution>>(`/protocol-executions?offset=${offset}&limit=${size}`,active&&page==='list',`${refreshToken}:${revision}`)
  const selected=useTaskRead<Execution>(executionId?`/protocol-executions/${encodeURIComponent(executionId)}`:'',active&&page==='detail',`${refreshToken}:${revision}`)
  const mismatch=!!selected.data&&!!requestedPlan&&selected.data.plan_id!==requestedPlan
  const go=(values:Record<string,string|undefined>={})=>navigateWorkspace('evaluation','libero',values)
  const askDelete=(record:Execution)=>setDeleteTarget({id:record.id,name:record.model_name,kind:'任务',path:`/protocol-executions/${encodeURIComponent(record.id)}`,location:locationKey})
  const deleted=()=>{setDeleteTarget(null);setRevision(value=>value+1);setNotice('已删除任务；已有运行记录和录像保留。');if(page==='detail')go({page:'list'});else if(offset&&records.data?.items.length===1)go({page:'list',offset:String(Math.max(0,offset-size))})}
  const detailPlan=requestedPlan||selected.data?.plan_id||''
  const patchDetail=(patch:Record<string,string|undefined>)=>{const next=Object.fromEntries(navigation);for(const [key,value]of Object.entries(patch)){if(value)next[key]=value;else delete next[key]}go(next)}
  return <section className="task-workspace" aria-label="Libero任务工作区">
    <div className="tw-toolbar"><div>{page==='list'?<><h2>任务记录</h2><p>使用固定方案与模型创建任务，再检查进度和案例结果。</p></>:<button className="text-button" onClick={()=>go()}><ArrowLeft size={16}/>返回任务列表</button>}</div><div className="tw-actions">{page==='list'&&<><button className="button secondary" aria-label="刷新 Libero 任务" onClick={()=>setRevision(value=>value+1)}><RefreshCw size={15}/></button></>}{page!=='new'&&<button className="button primary" onClick={()=>go({page:'new'})}><Plus size={16}/>新建任务</button>}</div></div>
    {notice&&<p className="tw-note" role="status">{notice}</p>}
    {active&&deleteTarget?.location===locationKey&&<DeleteEvaluationDialog key={deleteTarget.path} target={deleteTarget} onClose={()=>setDeleteTarget(null)} onDeleted={deleted}/>}
    {page==='list'&&<>
      {records.error?<p className="tw-error" role="alert">任务目录读取失败：{records.error}</p>:records.loading?<p role="status">正在读取任务记录…</p>:!records.data?.items.length?<div className="tw-card tw-empty"><h3>{offset?'此页没有任务':'尚无任务记录'}</h3><p>先选择评测方案和固定模型版本，检查资格后创建任务。</p><a className="text-button" href={workspaceHref('evaluation','protocols')}>查看评测方案</a></div>:<div className="tw-table-scroll"><table className="tw-record-table"><thead><tr><th>任务 / 固定模型</th><th>方案与范围</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>{records.data.items.map(item=><tr key={item.id}><td><button className="text-button" onClick={()=>go({execution:item.id,plan:item.plan_id})}>{item.model_name}</button><small>{short(item.id)} · 模型 {short(item.model_id)}</small></td><td>{protocolInfo(item.protocol.id).title}<small>{item.requested_cases.toLocaleString()} 个案例 · {short(item.plan_id)}</small></td><td><span className={`badge status-${item.status === 'READY' ? 'queued' : item.status === 'BLOCKED' ? 'failed' : item.status}`}>{states[item.status]||item.status}</span></td><td>{time(item.created_at)}</td><td><button className="text-button" onClick={()=>go({execution:item.id,plan:item.plan_id})}>查看详情</button>{!item.deleted&&<button className="text-button delete-run-button" aria-label={`删除任务 ${item.id}`} disabled={evaluationActive(item)} title={evaluationActive(item)?'任务正在执行或清理，结束后可删除':undefined} onClick={()=>askDelete(item)}>删除</button>}</td></tr>)}</tbody></table></div>}
      <div className="tw-pagination"><button className="button secondary" disabled={!offset||records.loading} onClick={()=>go({page:'list',offset:String(Math.max(0,offset-size))})}>上一页任务</button><span>共 {records.data?.total??0} 条 · 第 {offset/size+1} 页</span><button className="button secondary" disabled={records.loading||offset+size>=(records.data?.total||0)} onClick={()=>go({page:'list',offset:String(offset+size)})}>下一页任务</button></div>
    </>}
    {page==='new'&&<LiberoTaskCreator refreshToken={refreshToken} active={active} navigation={navigation} onSaved={value=>go({execution:value.id,plan:value.plan_id,area:'run'})}/>}
    {page==='detail'&&(selected.error?<p className="tw-error" role="alert">任务读取失败：{selected.error}<button className="text-button" onClick={()=>setRevision(value=>value+1)}>重新读取任务</button></p>:mismatch?<p className="tw-error" role="alert">指定执行不属于链接中的固定方案，请核对方案与任务 ID。</p>:!selected.data?<p role="status">正在读取任务…</p>:<ProtocolExecutionWorkspace refreshToken={refreshToken} onDelete={()=>selected.data&&askDelete(selected.data)} planId={detailPlan} active={active} navigation={navigation} onNavigate={patchDetail} onSelectRun={onSelectRun}/>)}
  </section>
}

export function LiberoTaskCreator({refreshToken = 0, active,navigation,onSaved}: {refreshToken?: number; active:boolean;navigation:URLSearchParams;onSaved:(value:Execution)=>void}) {
  const planId=navigation.get('plan')||'',modelParam=navigation.get('model')||''
  const [modelId,setModelId]=useState(modelParam),[captureMode,setCaptureMode]=useState<CaptureMode>('video'),[seed,setSeed]=useState<string|null>(null),[step,setStep]=useState(1),[offset,setOffset]=useState(0),[revision,setRevision]=useState(0),[initialConfigurationId,setInitialConfigurationId]=useState('')
  const [preview,setPreview]=useState<{body:string;value:Binding}|null>(null),[busy,setBusy]=useState(''),[error,setError]=useState(''),[dirty,setDirty]=useState(false)
  const action=useRef<AbortController|null>(null),requestKey=useRef({body:'',key:''}),dirtyRef=useRef(dirty);dirtyRef.current=dirty
  const plans=useTaskRead<Page<SavedPlan>>(`/protocol-plans?offset=${offset}&limit=${size}&archived=false`,active,`${refreshToken}:${revision}`)
  const selected=useTaskRead<SavedPlan>(planId?`/protocol-plans/${encodeURIComponent(planId)}`:'',active&&!!planId,`${refreshToken}:${revision}`)
  const options=useTaskRead<Options>('/protocol-executions/options',active,`${refreshToken}:${revision}`)
  const plan=selected.data,models=currentReadyModels(options.data?.models||[]).filter(isSingleArmModel)
  const available=plan?planAvailability(plan):null
  const supported=!!plan&&protocolInfo(plan.plan.protocol.id).view==='libero'&&!!options.data?.supported_protocol_ids.includes(plan.plan.protocol.id)
  const selectedModel=models.find(item=>item.id===modelId)
  const benchmarkDefault=plan?.plan.protocol.id==='libero-benchmark-default.v1'
  const reference=benchmarkDefault||plan?.plan.protocol.id==='libero-full130-reference.v1'
  const seedValue=seed??(benchmarkDefault?'':'42')
  const numericSeed=seedValue.trim()===''?null:Number(seedValue)
  const validSeed=!reference||numericSeed===null||Number.isInteger(numericSeed)&&numericSeed>=0&&numericSeed<2**31
  const body=JSON.stringify({plan_id:planId,model_id:modelId,capture_mode:captureMode,...(reference?{reference_seed:numericSeed}:{})})
  const validPreview=preview?.body===body?preview.value:null
  const canCheck=!!selectedModel&&!!available?.canExecute&&supported&&!options.error&&!selected.error&&validSeed&&!busy
  const go=(patch:Record<string,string|undefined>)=>{const next:Record<string,string|undefined>={page:'new',...(planId?{plan:planId}:{}),...(modelId?{model:modelId}:{})};navigateWorkspace('evaluation','libero',{...next,...patch})}
  useEffect(()=>{setModelId(modelParam)},[modelParam])
  useEffect(()=>{if(!modelParam&&models.length)setModelId(old=>old||models[0].id)},[options.data,modelParam])
  useEffect(()=>{setPreview(null);setError('');setStep(1);action.current?.abort();action.current=null;setBusy('')},[body,plan?.archived,plan?.binding?.catalog_status,plan?.binding?.planner_status])
  useEffect(()=>()=>{action.current?.abort();action.current=null;setBusy('')},[active])
  useEffect(()=>registerWorkspaceGuard(hash=>{
    if(!dirtyRef.current||!hash.startsWith('#/evaluation/libero'))return true
    const next=new URLSearchParams(hash.split('?')[1]||'')
    if(liberoTaskPage(next)==='new')return true
    return window.confirm('任务草稿尚未创建。离开此编辑器会放弃草稿，是否继续？')
  }),[])
  useEffect(()=>{if(!dirty)return;const unload=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''};window.addEventListener('beforeunload',unload);return()=>window.removeEventListener('beforeunload',unload)},[dirty])
  const act=async(label:string,work:(signal:AbortSignal)=>Promise<void>)=>{
    if(!active||action.current)return
    const controller=new AbortController();action.current=controller;setBusy(label);setError('')
    try{await work(controller.signal)}catch(reason){if(!controller.signal.aborted)setError(message(reason))}
    finally{if(action.current===controller){action.current=null;setBusy('')}}
  }
  const check=()=>act('检查执行资格',async signal=>{if(!canCheck)return;const value=await api<Binding>('/protocol-executions/preview',{method:'POST',body,signal});if(!signal.aborted){setPreview({body,value});setStep(2);setDirty(true)}})
  const save=()=>act('创建任务记录',async signal=>{
    if(!canCheck||!validPreview)return
    if(requestKey.current.body!==body)requestKey.current={body,key:crypto.randomUUID()}
    const value=await api<Execution>('/protocol-executions',{method:'POST',body,signal,headers:{'Idempotency-Key':requestKey.current.key}})
    if(signal.aborted)return
    dirtyRef.current=false;setDirty(false);onSaved(value)
  })
  const selectable=(plans.data?.items||[]).filter(item=>protocolInfo(item.plan.protocol.id).view==='libero')
  const configurations=plan?.plan.configurations||[]
  const initialConfiguration=configurations.find(item=>item.id===initialConfigurationId)||configurations[0]
  return <section className="tw-card" aria-label="新建 Libero 任务">
    <div className="tw-toolbar"><div><h2>新建任务</h2><p>固定方案和模型，检查资格后创建。创建记录后再启动执行。</p></div><span className="badge">未保存草稿</span></div>
    <ol className="tw-steps" aria-label="任务创建步骤">{['方案与模型','检查资格','确认创建'].map((label,index)=><li key={label}><button aria-current={step===index+1?'step':undefined} disabled={!!busy||(index===1&&!canCheck)||(index===2&&!validPreview)} onClick={()=>setStep(index+1)}>{index+1}. {label}</button></li>)}</ol>
    {error&&<p className="tw-error" role="alert">{error}</p>}
    {(options.error||selected.error||plans.error)&&<p className="tw-error" role="alert">读取失败：{options.error||selected.error||plans.error}<button className="text-button" onClick={()=>setRevision(value=>value+1)}>重新读取</button></p>}
    {step===1&&<>
      <div className="tw-form"><label>Libero 固定方案<select aria-label="Libero 固定方案" value={planId} disabled={!!busy} onChange={event=>{setDirty(true);go({plan:event.target.value})}}><option value="">选择已保存方案</option>{planId&&!selectable.some(item=>item.id===planId)&&<option value={planId}>{plan?.name||'正在读取指定方案'}</option>}{selectable.map(item=><option key={item.id} value={item.id} disabled={!planAvailability(item).canExecute}>{item.name} · {coverageLabel(item.plan)}{planAvailability(item).canExecute?'':' · 不可执行'}</option>)}</select></label><label>固定模型版本<select aria-label="Libero 模型版本" value={modelId} disabled={!!busy||options.loading} onChange={event=>{setDirty(true);setModelId(event.target.value);go({model:event.target.value})}}><option value="">选择模型版本</option>{modelId&&!selectedModel&&<option value={modelId} disabled>指定版本不可用 · {short(modelId)}</option>}{models.map(item=><option key={item.id} value={item.id}>{modelOptionLabel(item)} · {short(item.id)}</option>)}</select></label></div>
      <div className="tw-pagination"><button className="text-button" disabled={!offset||plans.loading} onClick={()=>setOffset(value=>Math.max(0,value-size))}>上一页方案</button><span>方案目录第 {offset/size+1} 页</span><button className="text-button" disabled={plans.loading||offset+size>=(plans.data?.total||0)} onClick={()=>setOffset(value=>value+size)}>下一页方案</button></div>
      {!plans.loading&&!plans.error&&!selectable.length&&<p className="tw-note">本页没有可选 Libero 方案，可翻页查找，或先<a href={workspaceHref('evaluation','protocols',{page:'new'})}>新建评测方案</a>。</p>}
      {plan&&!selected.error&&<dl className="tw-facts"><div><dt>所选方案</dt><dd><a href={workspaceHref('evaluation','protocols',{plan:plan.id})}>{plan.name}</a></dd></div><div><dt>评测范围</dt><dd>{coverageLabel(plan.plan)} · {plan.plan.requested_base_tasks} 个任务 / {plan.plan.requested_cases} 个案例</dd></div><div><dt>协议性质</dt><dd>{protocolInfo(plan.plan.protocol.id).label}</dd></div><div><dt>所选模型</dt><dd>{selectedModel?`${selectedModel.name} · ${short(selectedModel.id)}`:'请选择可用固定版本'}</dd></div></dl>}
      {plan&&(!supported||!available?.canExecute)&&<p className="tw-warning">{!supported?'此方案不属于当前 Libero 执行范围。':available?.reason}</p>}
      {!options.loading&&!options.error&&!models.length&&<p className="tw-note">暂无已通过接入检查的模型，可到<a href={workspaceHref('evaluation','models')}>待评测算法</a>完成模型验证。</p>}
      {!options.loading&&!options.error&&modelId&&!selectedModel&&<p className="tw-warning">指定版本不在当前可选版本中，请重新选择模型版本。已有任务仍保留原固定版本。</p>}
      {plan&&<section className="pe-initial-state" aria-label="方案固定初态"><h3>初始状态：由固定方案加载</h3><p>每个案例恢复对应的预存储初态。初态文件缺失或摘要不符时阻止执行。</p>
        {initialConfiguration?<><label>查看任务初态<select aria-label="查看任务初态" value={initialConfiguration.id} onChange={event=>setInitialConfigurationId(event.target.value)}>{configurations.map(item=><option key={item.id} value={item.id}>{item.task_id}</option>)}</select></label><dl className="tw-facts"><div><dt>已固定索引（从 0 开始）</dt><dd>{initialStateIndices(initialConfiguration.initial_state_indices)}</dd></div><div><dt>来源文件初态数</dt><dd>{initialConfiguration.initial_states?.count??'未提供'}</dd></div></dl><details><summary>查看初态文件与摘要</summary><p>来源：<code>{initialConfiguration.initial_states?.path||'未提供'}</code></p><p>SHA-256：<code>{initialConfiguration.initial_states?.sha256||'未提供'}</code></p></details></>:<p className="tw-warning">未读取到方案初态配置，请检查固定方案及执行资格。</p>}
        <a className="text-button" href={workspaceHref('evaluation','protocols',{plan:plan.id,tab:'cases'})}>查看方案固定案例</a>
      </section>}
      {benchmarkDefault&&<p className="tw-note">每个任务按固定初态顺序运行，共用环境与策略随机数流；每回合清空模型上下文。协议默认每任务 20 回合，调整回合数等条件后按自定义实验记录。</p>}
      {reference&&<details><summary>高级：策略与环境随机性</summary><label>策略与环境种子<input aria-label="策略与环境种子" placeholder={benchmarkDefault?'沿用方案（协议默认 10000）':'沿用方案显式种子'} value={seedValue} onChange={event=>{setDirty(true);setSeed(event.target.value)}}/><small>控制策略采样及环境随机性，不选择或替代预存储初态。{benchmarkDefault?'每任务开始时设种一次，任务内回合不重新设种；留空沿用方案，协议默认 10000。':'所有案例共用；留空沿用方案显式种子。'}</small></label></details>}
      <label>画面保存<select aria-label="Libero 画面保存" value={captureMode} onChange={event=>{setDirty(true);setCaptureMode(event.target.value as CaptureMode)}}>{(Object.entries(captureNames) as [CaptureMode,string][]).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select><small>{captureMode==='video'?'录制真实原生画面，执行后可在案例证据中回放和下载。':captureMode==='preview'?'保存最新预览与首尾图像，不生成录像。':'不保存预览、首尾图像或录像。'}</small></label>
      {!validSeed&&<p className="tw-error" role="alert">种子须为 0 至 2147483647 的整数，或留空。</p>}
      <div className="tw-actions"><button className="button primary" disabled={!canCheck} onClick={()=>setStep(2)}>下一步：检查资格</button></div>
    </>}
    {step===2&&<><dl className="tw-facts"><div><dt>固定方案</dt><dd>{plan?.name}</dd></div><div><dt>固定模型</dt><dd>{selectedModel?.name} · {short(modelId)}</dd></div><div><dt>请求案例</dt><dd>{plan?.plan.requested_cases}</dd></div><div><dt>画面保存</dt><dd>{captureNames[captureMode]}</dd></div></dl><div className="tw-actions"><button className="button secondary" disabled={!!busy} onClick={()=>setStep(1)}>返回修改</button><button className="button primary" disabled={!canCheck} onClick={()=>void check()}>检查执行资格</button><button className="button secondary" disabled={!!busy||!validPreview} onClick={()=>setStep(3)}>下一步：确认创建</button></div>{validPreview&&<Qualification value={validPreview}/>}<p className="tw-note">检查当前模型、方案与运行条件；创建记录不会启动任务。</p></>}
    {step===3&&validPreview&&<><dl className="tw-facts"><div><dt>固定方案</dt><dd>{plan?.name}</dd></div><div><dt>模型版本</dt><dd>{selectedModel?.name} · {short(modelId)}</dd></div><div><dt>请求案例</dt><dd>{validPreview.requested_cases.toLocaleString()}</dd></div><div><dt>执行资格</dt><dd>{validPreview.execution_available?'包含可执行案例':'条件待满足'}</dd></div></dl>{!validPreview.execution_available&&<p className="tw-warning">可以保存待满足条件的记录用于审查；当前不会启动案例。</p>}<div className="tw-actions"><button className="button secondary" onClick={()=>setStep(2)}>返回检查</button><button className="button primary" disabled={!canCheck} onClick={()=>void save()}>创建任务记录</button></div></>}
    {busy&&<p role="status">{busy}…</p>}
  </section>
}
