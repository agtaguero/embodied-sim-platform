import { useEffect, useRef, useState } from 'react'
import { api } from '../../shared/api'
import { protocolInfo } from './protocol-plan-status'
import {
  buildSelection,
  configurationGroups,
  coverageLabel,
  displayValue,
  filterConfigurations,
  parameterFields,
  recordEndpoint,
} from './protocol-plan-types'
import type { PlanSummary, Protocol, ProtocolSummary, RecordKind, SavedPlan } from './protocol-plan-types'
import { shown } from '../../shared/display'

type Props = {
  catalog: ProtocolSummary[]
  preferredProtocol?: string
  source?: SavedPlan
  sourceKind?: RecordKind
  active?: boolean
  onSaved: (record: SavedPlan, kind: RecordKind) => void
  onCancel: () => void
  onDirtyChange: (dirty: boolean) => void
}
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试。')
const groupNames: Record<string, string> = {
  suite: '套件',
  difficulty: '难度',
  split: '数据划分',
  task_group: '任务分组',
  dimension: '维度',
  variant: '变体',
}
const pageSize = 20

/** A draft session owns its state. Changing the inspected fixed record never
 * hydrates this instance again; the parent creates a new key for a new draft. */
export default function ProtocolPlanEditor({
  catalog,
  source,
  preferredProtocol = 'libero-vla-default.v1',
  sourceKind = 'plan',
  active = true,
  onSaved,
  onCancel,
  onDirtyChange,
}: Props) {
  const initialSource = useRef(source),
    initialSourceKind = useRef(sourceKind),
    sourceHydrated = useRef(false)
  const [sourceAttached, setSourceAttached] = useState(Boolean(source))
  const [protocolId, setProtocolId] = useState(source?.selection.protocol_id || '')
  const [pendingProtocolId, setPendingProtocolId] = useState('')
  const [protocol, setProtocol] = useState<Protocol | null>(null)
  const [step, setStep] = useState(1),
    [coverage, setCoverage] = useState<'complete' | 'subset'>('complete')
  const [scopeTab, setScopeTab] = useState<'range' | 'parameters'>('range')
  const [selected, setSelected] = useState<string[]>([]),
    [query, setQuery] = useState('')
  const [groups, setGroups] = useState<Record<string, string>>({}),
    [page, setPage] = useState(0)
  const [adjust, setAdjust] = useState(false),
    [values, setValues] = useState<Record<string, string>>({})
  const [name, setName] = useState(source ? `${source.name.slice(0, 94)}（新方案）` : '我的评测方案')
  const [preview, setPreview] = useState<{ plan: PlanSummary; selectionKey: string } | null>(null)
  const [dirty, setDirty] = useState(Boolean(source)),
    [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(''),
    [error, setError] = useState(''),
    [retry, setRetry] = useState(0)
  const actionRequest = useRef<AbortController | null>(null)
  const requestKey = useRef({ body: '', key: '' })

  useEffect(() => {
    onDirtyChange(dirty)
  }, [dirty, onDirtyChange])
  useEffect(() => {
    if (protocolId || !active) return
    const preferred = catalog.find((item) => item.id === preferredProtocol && protocolInfo(item.id).canCreatePlan)
    const first = preferred || catalog.find((item) => protocolInfo(item.id).canCreatePlan)
    if (first) setProtocolId(first.id)
  }, [active, catalog, preferredProtocol, protocolId])

  useEffect(() => {
    if (!active || !protocolId || protocol?.id === protocolId) return
    if (!protocolInfo(protocolId).canCreatePlan) {
      setError('该协议仅供历史查阅，不能用于新建方案。请选择当前支持的协议。')
      return
    }
    const controller = new AbortController()
    setLoading(true)
    setError('')
    void (async () => {
      try {
        const value = await api<Protocol>(`/evaluation-protocols/${encodeURIComponent(protocolId)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        const origin = initialSource.current
        if (origin && !sourceHydrated.current && origin.selection.protocol_id === protocolId) {
          if (origin.selection.expected_sha256 !== value.sha256)
            throw new Error('来源的固定协议身份已与当前目录不同。原记录保持只读，请选择当前协议另建方案。')
          const ids = origin.selection.configuration_ids
          const subset = Boolean(ids && ids.length !== value.configurations.length)
          setCoverage(subset ? 'subset' : 'complete')
          setSelected(subset ? [...ids!] : [])
          const overrides = origin.selection.overrides || {}
          setAdjust(Object.keys(overrides).length > 0)
          setValues(
            Object.fromEntries(
              Object.entries(overrides).map(([key, item]) => [
                key,
                Array.isArray(item) ? item.join(',') : String(item),
              ]),
            ),
          )
          sourceHydrated.current = true
        }
        setProtocol(value)
      } catch (reason) {
        if (!controller.signal.aborted) setError(failure(reason))
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    })()
    return () => {
      controller.abort()
      setLoading(false)
    }
  }, [active, protocolId, protocol?.id, retry])

  useEffect(() => {
    if (!active) {
      actionRequest.current?.abort()
      actionRequest.current = null
      setBusy('')
    }
    return () => {
      actionRequest.current?.abort()
      actionRequest.current = null
    }
  }, [active])

  const changed = () => {
    setDirty(true)
    setPreview(null)
    setError('')
  }
  const applyProtocol = (id: string) => {
    actionRequest.current?.abort()
    actionRequest.current = null
    setBusy('')
    setPendingProtocolId('')
    setProtocolId(id)
    setProtocol(null)
    setCoverage('complete')
    setSelected([])
    setScopeTab('range')
    setAdjust(false)
    setValues({})
    setQuery('')
    setGroups({})
    setPage(0)
    changed()
    // Explicitly choosing a different protocol starts a fresh selection; it does
    // not silently rehydrate the old source if that protocol is selected later.
    sourceHydrated.current = true
    setSourceAttached(false)
  }
  const chooseProtocol = (id: string) => {
    if (id === protocolId) {
      setPendingProtocolId('')
      return
    }
    if (dirty) {
      setPendingProtocolId(id)
      return
    }
    applyProtocol(id)
  }
  const canCreate = !!protocol && protocolInfo(protocol.id).canCreatePlan
  const canPreview = canCreate && (coverage === 'complete' || selected.length > 0)
  const previewDraft = async () => {
    if (!active || !protocol || !canPreview || actionRequest.current) return
    const controller = new AbortController()
    actionRequest.current = controller
    setBusy('生成预览')
    setError('')
    try {
      const selection = buildSelection(protocol, coverage, selected, adjust, values)
      const selectionKey = JSON.stringify(selection)
      const plan = await api<PlanSummary>('/protocol-plans/preview', {
        method: 'POST',
        signal: controller.signal,
        body: selectionKey,
      })
      if (controller.signal.aborted || actionRequest.current !== controller) return
      setPreview({ plan, selectionKey })
      setStep(3)
      setDirty(true)
    } catch (reason) {
      if (!controller.signal.aborted) setError(failure(reason))
    } finally {
      if (actionRequest.current === controller) {
        actionRequest.current = null
        setBusy('')
      }
    }
  }
  const saveDraft = async (kind: RecordKind) => {
    if (!active || !protocol || !canCreate || !preview || !name.trim() || actionRequest.current) return
    const controller = new AbortController()
    actionRequest.current = controller
    setBusy(kind === 'plan' ? '保存新方案' : '保存任务集')
    setError('')
    try {
      const selection = buildSelection(protocol, coverage, selected, adjust, values)
      if (JSON.stringify(selection) !== preview.selectionKey) throw new Error('草稿已修改，请重新预览后保存。')
      const origin = sourceAttached ? initialSource.current : undefined
      if (origin && !/^[0-9a-f]{64}$/.test(origin.plan.sha256 || ''))
        throw new Error('来源记录缺少可核对的方案摘要，请重新读取来源后再保存。')
      const body = JSON.stringify({
        name: name.trim(),
        selection,
        ...(origin
          ? { source: { kind: initialSourceKind.current, id: origin.id, plan_sha256: origin.plan.sha256 } }
          : {}),
      })
      if (requestKey.current.body !== kind + body) requestKey.current = { body: kind + body, key: crypto.randomUUID() }
      const record = await api<SavedPlan>(recordEndpoint(kind), {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Idempotency-Key': requestKey.current.key },
        body,
      })
      if (controller.signal.aborted || actionRequest.current !== controller) return
      setDirty(false)
      onSaved(record, kind)
    } catch (reason) {
      if (!controller.signal.aborted) setError(failure(reason))
    } finally {
      if (actionRequest.current === controller) {
        actionRequest.current = null
        setBusy('')
      }
    }
  }

  const configurations = protocol?.configurations || []
  const visible = filterConfigurations(configurations, query, groups)
  const pageCount = Math.max(1, Math.ceil(visible.length / pageSize)),
    currentPage = Math.min(page, pageCount - 1)
  const selectedConfigurations =
    coverage === 'complete' ? configurations : configurations.filter((item) => selected.includes(item.id))
  const defaultValue = (field: string) => {
    if (field === 'initial_state_indices') {
      // The descriptor's initialization rules contain the actual ordered indices;
      // configuration.initial_states.count alone cannot establish that ordering.
      const indices = protocol?.initialization?.state_indices
      if (!indices?.length) return '协议未声明初态索引'
      return indices.length > 1 && indices.every((value, index) => value === indices[0] + index)
        ? `${indices[0]}–${indices[indices.length - 1]}（共 ${indices.length} 个）`
        : displayValue(indices)
    }
    const distinct = [
      ...new Set(
        (selectedConfigurations.length ? selectedConfigurations : configurations).map((item) =>
          displayValue(item[field]),
        ),
      ),
    ]
    return distinct.length === 1
      ? distinct[0]
      : distinct.length
        ? `按配置分别取值（${distinct.length} 种）`
        : displayValue(protocol?.defaults?.[field])
  }
  const fields = parameterFields
    .filter(
      ([key]) =>
        (key !== 'initial_state_indices' || protocol?.benchmark_id === 'libero') &&
        (!['use_mp', 'num_procs'].includes(key) ||
          configurations.some((row) => key in row) ||
          key in (protocol?.defaults || {})),
    )
    .map(
      ([key, label]) => [key, key === 'eval_seeds' && protocolId.startsWith('simpler-') ? '策略 RNG' : label] as const,
    )
  const overrideFields = fields.filter(
    ([key]) => !protocol?.allowed_overrides || protocol.allowed_overrides.includes(key),
  )
  const info = protocolInfo(protocolId)
  const origin = sourceAttached ? initialSource.current : undefined

  return (
    <section className="protocol-editor" aria-label="新建评测方案草稿" hidden={!active}>
      <div className="section-heading">
        <div>
          <h2>新建评测方案</h2>
          <p>草稿尚未保存。先固定协议与案例，再到执行页选择模型。</p>
        </div>
        <span className="badge status-queued">未保存草稿</span>
      </div>
      {origin && (
        <div className="protocol-note" aria-label="草稿来源">
          <strong>
            来源{initialSourceKind.current === 'task_set' ? '任务集' : '固定方案'}：{shown(origin.name)}
          </strong>
          <p>来源记录保持只读，本次保存会生成独立的新记录。</p>
          <code>{origin.id}</code>
        </div>
      )}
      <ol className="protocol-steps" aria-label="方案创建步骤">
        {['协议', '范围与参数', '确认预览'].map((title, index) => (
          <li key={title}>
            <button
              type="button"
              className={step === index + 1 ? 'active' : ''}
              aria-current={step === index + 1 ? 'step' : undefined}
              disabled={!!busy || !!pendingProtocolId || (index === 1 && !protocol) || (index === 2 && !preview)}
              onClick={() => setStep(index + 1)}
            >
              {index + 1}. {title}
            </button>
          </li>
        ))}
      </ol>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {loading && <p role="status">读取协议与默认参数…</p>}
      <fieldset disabled={!!busy} className="protocol-editor-fields">
        <legend className="sr-only">评测方案草稿</legend>
        {step === 1 && (
          <div className="protocol-step-panel">
            <label>
              版本化协议
              <select
                aria-label="版本化协议"
                value={protocolId}
                onChange={(event) => chooseProtocol(event.target.value)}
              >
                <option value="" disabled>
                  请选择协议版本
                </option>
                {catalog.map((item) => (
                  <option key={item.id} value={item.id} disabled={!protocolInfo(item.id).canCreatePlan}>
                    {protocolInfo(item.id).title || item.name}
                    {!protocolInfo(item.id).canCreatePlan ? '，仅历史查阅' : ''}
                  </option>
                ))}
              </select>
            </label>
            {pendingProtocolId && (
              <div className="protocol-note" role="alert" aria-label="确认放弃当前协议草稿">
                <strong>切换到 {protocolInfo(pendingProtocolId).title}？</strong>
                <p>切换将放弃当前协议的任务范围、参数调整和预览；草稿名称会保留。</p>
                <div className="protocol-actions">
                  <button type="button" className="button secondary" onClick={() => setPendingProtocolId('')}>
                    保留当前草稿
                  </button>
                  <button type="button" className="button danger" onClick={() => applyProtocol(pendingProtocolId)}>
                    放弃范围与参数并切换协议
                  </button>
                </div>
              </div>
            )}
            {protocolId && (
              <div className="protocol-note">
                <strong>协议性质：{info.label}</strong>
                <p>{info.reason}</p>
                <p>模型范围：{info.modelScope}</p>
                <p>下一步可选择完整目录或任务子集，覆盖范围将单独记录。</p>
              </div>
            )}
            {protocol && (
              <div className="protocol-metrics">
                <div>
                  <span>协议配置</span>
                  <strong>{protocol.expected_configurations ?? configurations.length}</strong>
                </div>
                <div>
                  <span>基础任务</span>
                  <strong>
                    {protocol.expected_base_tasks ?? new Set(configurations.map((item) => item.task_id)).size}
                  </strong>
                </div>
                <div>
                  <span>协议参考案例</span>
                  <strong>{protocol.expected_cases.toLocaleString()}</strong>
                </div>
              </div>
            )}
            {!protocol && !loading && protocolId && info.canCreatePlan && (
              <button type="button" className="button secondary" onClick={() => setRetry((value) => value + 1)}>
                重试读取协议
              </button>
            )}
            <div className="protocol-actions">
              <button
                type="button"
                className="button primary"
                disabled={!canCreate || loading || !!pendingProtocolId}
                onClick={() => setStep(2)}
              >
                下一步：范围与参数
              </button>
            </div>
          </div>
        )}
        {step === 2 && protocol && (
          <div className="protocol-step-panel">
            <div className="protocol-actions">
              <button type="button" className="button secondary" onClick={() => setStep(1)}>
                上一步：协议
              </button>
              <button
                type="button"
                className="button primary"
                disabled={!canPreview}
                onClick={() => void previewDraft()}
              >
                生成确认预览
              </button>
            </div>
            <div className="protocol-actions" role="group" aria-label="范围与参数设置区域">
              <button
                type="button"
                className={`button ${scopeTab === 'range' ? 'primary' : 'secondary'}`}
                aria-pressed={scopeTab === 'range'}
                onClick={() => setScopeTab('range')}
              >
                任务范围
              </button>
              <button
                type="button"
                className={`button ${scopeTab === 'parameters' ? 'primary' : 'secondary'}`}
                aria-pressed={scopeTab === 'parameters'}
                onClick={() => setScopeTab('parameters')}
              >
                参数设置
              </button>
              <span>
                {coverage === 'complete'
                  ? `完整目录，${configurations.length} 个配置`
                  : `协议子集，已选 ${selected.length} 个配置`}{' '}
                / {adjust ? '已开启参数调整' : '沿用协议参数'}
              </span>
            </div>
            {scopeTab === 'range' && (
              <div aria-label="任务范围设置">
                <h4>覆盖范围</h4>
                <div className="protocol-scope-options">
                  <label>
                    <input
                      type="radio"
                      name="protocol-coverage"
                      checked={coverage === 'complete'}
                      onChange={() => {
                        setCoverage('complete')
                        changed()
                      }}
                    />
                    完整协议目录 <small>{configurations.length} 个配置</small>
                  </label>
                  <label>
                    <input
                      type="radio"
                      name="protocol-coverage"
                      checked={coverage === 'subset'}
                      onChange={() => {
                        setCoverage('subset')
                        changed()
                      }}
                    />
                    选择协议子集 <small>从空选择开始，按需要加入配置</small>
                  </label>
                </div>
                {coverage === 'subset' && (
                  <div className="protocol-selection">
                    <div className="protocol-form">
                      <label>
                        筛选任务或配置
                        <input
                          aria-label="筛选任务或配置"
                          value={query}
                          placeholder="输入任务或配置名称"
                          onChange={(event) => {
                            setQuery(event.target.value)
                            setPage(0)
                          }}
                        />
                      </label>
                      {configurationGroups(configurations).map(([key, options]) => (
                        <label key={key}>
                          {groupNames[key] || key}
                          <select
                            aria-label={groupNames[key] || key}
                            value={groups[key] || ''}
                            onChange={(event) => {
                              setGroups((old) => ({ ...old, [key]: event.target.value }))
                              setPage(0)
                            }}
                          >
                            <option value="">全部{groupNames[key] || key}</option>
                            {options.map((value) => (
                              <option key={value} value={value}>
                                {value}
                              </option>
                            ))}
                          </select>
                        </label>
                      ))}
                    </div>
                    <div className="protocol-actions">
                      <strong>
                        已选 {selected.length} / {configurations.length} 个配置
                      </strong>
                      <span>筛选结果 {visible.length} 个</span>
                      <button
                        type="button"
                        className="text-button"
                        disabled={!visible.length}
                        onClick={() => {
                          setSelected((old) => [...new Set([...old, ...visible.map((item) => item.id)])])
                          changed()
                        }}
                      >
                        选中全部筛选结果
                      </button>
                      <button
                        type="button"
                        className="text-button"
                        disabled={!selected.length}
                        onClick={() => {
                          setSelected([])
                          changed()
                        }}
                      >
                        清空选择
                      </button>
                    </div>
                    <div className="protocol-choices">
                      {visible.slice(currentPage * pageSize, (currentPage + 1) * pageSize).map((item) => (
                        <label key={item.id}>
                          <input
                            type="checkbox"
                            aria-label={`选择配置 ${item.id}`}
                            checked={selected.includes(item.id)}
                            onChange={(event) => {
                              setSelected((old) =>
                                event.target.checked
                                  ? [...new Set([...old, item.id])]
                                  : old.filter((id) => id !== item.id),
                              )
                              changed()
                            }}
                          />
                          <span>
                            {item.task_id}
                            <small>
                              {Object.entries(item.groups)
                                .map(([key, value]) => `${groupNames[key] || key}：${value}`)
                                .join(' / ')}{' '}
                              / {item.robot_id} / {displayValue(item.max_steps)} 步
                            </small>
                          </span>
                        </label>
                      ))}
                    </div>
                    {!visible.length && <p>没有符合筛选条件的配置。已选配置仍然保留。</p>}
                    <div className="protocol-actions">
                      <button
                        type="button"
                        className="button secondary"
                        disabled={currentPage === 0}
                        onClick={() => setPage(currentPage - 1)}
                      >
                        上一页配置
                      </button>
                      <span>
                        {currentPage + 1} / {pageCount} 页
                      </span>
                      <button
                        type="button"
                        className="button secondary"
                        disabled={currentPage + 1 >= pageCount}
                        onClick={() => setPage(currentPage + 1)}
                      >
                        下一页配置
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
            {scopeTab === 'parameters' && (
              <div aria-label="协议参数设置">
                <h4>协议默认参数</h4>
                <p>默认沿用所选协议。按配置不同的参数保留各自取值。</p>
                <dl className="protocol-defaults">
                  {fields
                    .filter(([field]) => ['episodes', 'max_steps', 'eval_seeds', 'warmup_steps'].includes(field))
                    .map(([field, label]) => (
                      <div key={field}>
                        <dt>{label}</dt>
                        <dd>{defaultValue(field)}</dd>
                      </div>
                    ))}
                </dl>
                <details>
                  <summary>其他默认参数与初态规则</summary>
                  <dl className="protocol-defaults">
                    {fields
                      .filter(([field]) => !['episodes', 'max_steps', 'eval_seeds', 'warmup_steps'].includes(field))
                      .map(([field, label]) => (
                        <div key={field}>
                          <dt>{label}</dt>
                          <dd>{defaultValue(field)}</dd>
                        </div>
                      ))}
                  </dl>
                </details>
                <label className="protocol-adjust-toggle">
                  <input
                    type="checkbox"
                    checked={adjust}
                    onChange={(event) => {
                      setAdjust(event.target.checked)
                      changed()
                    }}
                  />
                  调整协议参数
                </label>
                {adjust && (
                  <div className="protocol-overrides">
                    <p>只填写需要覆盖的参数；留空沿用协议。参数改变会记录为自定义条件。</p>
                    <div className="protocol-form">
                      {overrideFields.map(([field, label]) => (
                        <label key={field}>
                          {label}
                          <input
                            aria-label={`调整${label}`}
                            value={values[field] || ''}
                            placeholder="留空沿用协议"
                            onChange={(event) => {
                              setValues((old) => ({ ...old, [field]: event.target.value }))
                              changed()
                            }}
                          />
                          <small>
                            协议默认：{defaultValue(field)}
                            {field === 'eval_seeds' || field === 'initial_state_indices' ? '；多个值用逗号分隔' : ''}
                          </small>
                        </label>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
        {step === 3 && preview && (
          <div className="protocol-step-panel protocol-preview" aria-label="草稿确认预览">
            <h4>确认本次草稿</h4>
            <p>
              <strong>协议性质：{info.label}</strong>，覆盖范围：{coverageLabel(preview.plan)}，参数：
              {preview.plan.deviations.length ? '包含自定义条件' : '沿用协议'}
            </p>
            <div className="protocol-metrics">
              {[
                ['协议完整分母', preview.plan.protocol_expected_cases],
                ['所选配置参考分母', preview.plan.reference_selected_cases],
                ['本次请求案例', preview.plan.requested_cases],
              ].map(([label, value]) => (
                <div key={label}>
                  <span>{label}</span>
                  <strong>{Number(value).toLocaleString()}</strong>
                </div>
              ))}
            </div>
            <p>
              {preview.plan.requested_base_tasks} 个基础任务，{preview.plan.selected_configurations}{' '}
              个配置。此处仅规划案例；保存后到执行页绑定模型、检查实时资格。
            </p>
            {!!preview.plan.incomplete_aggregation_groups.length && (
              <p role="status">
                {preview.plan.incomplete_aggregation_groups.length} 个基础任务未选全配对配置，不能计算其完整参考指标。
              </p>
            )}
            {!!preview.plan.deviations.length && (
              <details>
                <summary>查看自定义参数差异（{preview.plan.deviations.length}）</summary>
                <div className="protocol-scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>配置</th>
                        <th>参数</th>
                        <th>协议默认</th>
                        <th>本次请求</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.plan.deviations.map((item, index) => (
                        <tr key={index}>
                          <td>{item.configuration_id}</td>
                          <td>{parameterFields.find(([key]) => key === item.field)?.[1] || item.field}</td>
                          <td>{displayValue(item.reference)}</td>
                          <td>{displayValue(item.requested)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
            <details>
              <summary>固定协议身份与规划说明</summary>
              <code>
                {preview.plan.protocol.id}
                <br />
                {preview.plan.protocol.sha256}
              </code>
              <p>
                案例集合摘要：<code>{preview.plan.case_set_sha256}</code>
              </p>
              <p>以下是协议规划时的元数据说明，不是当前执行阻塞状态。</p>
              <ul>
                {preview.plan.blockers.map((item, index) => (
                  <li key={`${item.code}-${index}`}>{item.detail}</li>
                ))}
              </ul>
            </details>
            <label>
              方案／任务集名称
              <input
                aria-label="方案／任务集名称"
                value={name}
                maxLength={100}
                onChange={(event) => {
                  setName(event.target.value)
                  setDirty(true)
                }}
              />
            </label>
            <div className="protocol-actions">
              <button type="button" className="button secondary" onClick={() => setStep(2)}>
                返回修改范围与参数
              </button>
              <button
                type="button"
                className="button primary"
                disabled={!name.trim()}
                onClick={() => void saveDraft('plan')}
              >
                保存为新方案
              </button>
              <button
                type="button"
                className="button secondary"
                disabled={!name.trim()}
                onClick={() => void saveDraft('task_set')}
              >
                保存为任务集
              </button>
            </div>
          </div>
        )}
      </fieldset>
      <div className="protocol-actions">
        <button type="button" className="text-button" onClick={onCancel}>
          返回方案列表
        </button>
        {busy && <span role="status">{busy}…</span>}
      </div>
    </section>
  )
}
