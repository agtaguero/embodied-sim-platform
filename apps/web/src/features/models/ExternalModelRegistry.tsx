import { useEffect, useRef, useState } from 'react'
import {
  Archive,
  ArrowRight,
  Boxes,
  ChevronRight,
  FileCheck2,
  LoaderCircle,
  Plus,
  RefreshCw,
  ShieldCheck,
  Square,
} from 'lucide-react'
import Pagination from '../../shared/Pagination'
import { checkActive, registryRequest, useRegistryAction, useRegistryResource } from './external-models'
import type {
  ModelAlgorithm,
  ModelCheck,
  ModelDeployment,
  ModelDescriptor,
  ModelDiscovery,
  ModelFamily,
  ModelVersion,
  RegistryPage,
} from './external-models'
import './external-models.css'
import { shown } from '../../shared/display'

type ServiceConnection = { endpoint: string; auth: string }
const size = 10
const time = (value?: string | null) => (value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—')
const json = (value: unknown) => JSON.stringify(value)
const checkNames: Record<ModelCheck['status'], string> = {
  QUEUED: '等待检查',
  RUNNING: '检查中',
  PASSED: 'I/O 检查通过',
  FAILED: '检查失败',
  CANCELLED: '已取消',
  INTERRUPTED: '已中断',
}
const checkClasses: Record<ModelCheck['status'], string> = {
  QUEUED: 'queued',
  RUNNING: 'running',
  PASSED: 'succeeded',
  FAILED: 'failed',
  CANCELLED: 'cancelled',
  INTERRUPTED: 'failed',
}
function ErrorMessage({ text }: { text: string }) {
  return text ? (
    <p className="external-error" role="alert">
      {text}
    </p>
  ) : null
}
function Loading() {
  return (
    <p className="external-empty" role="status">
      <LoaderCircle size={16} className="spin" />
      正在读取…
    </p>
  )
}
function Descriptor({ value, hash }: { value: ModelDescriptor; hash: string }) {
  return (
    <div className="external-descriptor">
      <dl>
        <div>
          <dt>算法</dt>
          <dd>{value.algorithm}</dd>
        </div>
        <div>
          <dt>发布版本</dt>
          <dd>{value.release_id}</dd>
        </div>
        <div>
          <dt>输入 / 输出</dt>
          <dd>
            {value.input_profile}
            <br />
            {value.output_profile}
          </dd>
        </div>
        <div>
          <dt>预测 / 执行步数</dt>
          <dd>
            {value.prediction_horizon} / {value.execution_horizon}
          </dd>
        </div>
      </dl>
      <p>
        <span>声明目标</span> {value.targets.join(' / ')}
      </p>
      <p>
        <span>服务方声明的权重 SHA256</span>
        <code>{value.weights_sha256}</code>
      </p>
      <p>
        <span>固定内容 SHA256</span>
        <code>{hash}</code>
      </p>
      {value.provenance && (
        <p>
          <span>来源 / 许可</span> {value.provenance.source || '未声明'} / {value.provenance.license || '未声明'}
        </p>
      )}
      <p className="external-note">权重摘要由服务方声明。登记和 I/O 检查不证明权重真实性、模型质量或原生任务成功。</p>
    </div>
  )
}
function EndpointFields({
  endpoint,
  auth,
  onEndpoint,
  onAuth,
}: {
  endpoint: string
  auth: string
  onEndpoint: (value: string) => void
  onAuth: (value: string) => void
}) {
  return (
    <div className="external-form-grid">
      <label>
        本机推理服务地址
        <input
          aria-label="本机推理服务地址"
          type="url"
          required
          maxLength={2048}
          placeholder="http://127.0.0.1:9001"
          value={endpoint}
          onChange={(event) => onEndpoint(event.target.value)}
        />
        <small>使用 loopback HTTP，并明确端口。</small>
      </label>
      <label>
        鉴权环境变量名
        <input
          aria-label="鉴权环境变量名"
          required
          maxLength={128}
          pattern="[A-Z_][A-Z0-9_]*"
          placeholder="如 MY_POLICY_TOKEN"
          autoComplete="off"
          value={auth}
          onChange={(event) => onAuth(event.target.value)}
        />
        <small>填写平台进程已配置的变量名，不填写密钥值。</small>
      </label>
    </div>
  )
}

export default function ExternalModelRegistry({
  algorithm,
  refreshToken,
  onChanged,
  onSelect,
  active = true,
}: {
  active?: boolean
  algorithm: { id: ModelAlgorithm; name: string }
  refreshToken: number
  onChanged: () => void
  onSelect: (id: string) => void
}) {
  const [revision, setRevision] = useState(0),
    [page, setPage] = useState(1),
    [query, setQuery] = useState(''),
    [archived, setArchived] = useState(false)
  const [familyId, setFamilyId] = useState(''),
    [creating, setCreating] = useState(false),
    [name, setName] = useState(''),
    [description, setDescription] = useState('')
  const { busy, error, act } = useRegistryAction()
  const resource = useRegistryResource<RegistryPage<ModelFamily>>(
    `/model-registry/families?page=${page}&page_size=${size}&archived=${archived}&algorithm=${algorithm.id}&q=${encodeURIComponent(query)}`,
    revision + refreshToken,
    0,
    active,
  )
  const changed = () => {
    setRevision((value) => value + 1)
    onChanged()
  }
  useEffect(() => {
    if (resource.data && page > Math.max(1, resource.data.pages)) setPage(Math.max(1, resource.data.pages))
  }, [resource.data, page])
  return (
    <section className="section-panel external-model-registry" aria-label={`${shown(algorithm.name)} 外部模型接入`}>
      <div className="section-heading">
        <div>
          <h2>
            <Boxes size={16} />
            {shown(algorithm.name)}，外部模型接入
          </h2>
          <p>按来源建立版本分组，登记固定版本，再连接推理部署。</p>
        </div>
        <button className="button secondary" onClick={() => setCreating((value) => !value)}>
          <Plus size={14} />
          新建版本分组
        </button>
      </div>
      <div className="external-body">
        <p className="external-note">
          当前支持 LIBERO Panda 的外部推理接入。固定版本保存权重与输入输出声明；部署保存服务地址。当前部署通过 I/O
          检查后，才能选择任务评测。
        </p>
        {creating && (
          <form
            className="external-card"
            onSubmit={(event) => {
              event.preventDefault()
              void act('创建版本分组', async (signal) => {
                const created = await registryRequest<ModelFamily>('/model-registry/families', {
                  method: 'POST',
                  signal,
                  body: json({ name: name.trim(), description }),
                })
                if (signal.aborted) return
                setFamilyId(created.id)
                setName('')
                setDescription('')
                setCreating(false)
                setArchived(false)
                setQuery('')
                setPage(1)
                changed()
              })
            }}
          >
            <fieldset disabled={!!busy}>
              <legend>新建版本分组</legend>
              <p className="external-note">同一来源的固定版本放在一个分组中，例如团队微调版本。分组不改变当前算法。</p>
              <div className="external-form-grid">
                <label>
                  版本分组名称
                  <input required maxLength={200} value={name} onChange={(event) => setName(event.target.value)} />
                </label>
                <label>
                  说明（可选）
                  <input
                    maxLength={4000}
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                  />
                </label>
              </div>
              <button className="button primary" disabled={!name.trim()} type="submit">
                {busy || '创建版本分组'}
              </button>
            </fieldset>
          </form>
        )}
        <ErrorMessage text={error} />
        <div className="external-toolbar">
          <label>
            查找版本分组
            <input
              maxLength={200}
              placeholder="按名称搜索"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value)
                setPage(1)
              }}
            />
          </label>
          <label className="external-checkbox">
            <input
              type="checkbox"
              checked={archived}
              onChange={(event) => {
                setArchived(event.target.checked)
                setPage(1)
                setFamilyId('')
              }}
            />
            查看已归档
          </label>
          <button className="button secondary" onClick={changed}>
            <RefreshCw size={14} />
            刷新目录
          </button>
        </div>
        <ErrorMessage text={resource.error} />
        {resource.loading ? (
          <Loading />
        ) : (
          resource.data && (
            <>
              {!resource.data.items.length ? (
                <p className="external-empty">
                  {query
                    ? '没有匹配的版本分组。'
                    : archived
                      ? '暂无已归档版本分组。'
                      : '暂无外部版本。先建立版本分组，再从推理服务读取固定版本声明。'}
                </p>
              ) : (
                <div className="external-family-list">
                  {resource.data.items.map((family) => (
                    <button
                      className={family.id === familyId ? 'selected' : ''}
                      aria-pressed={family.id === familyId}
                      key={family.id}
                      onClick={() => setFamilyId(family.id)}
                    >
                      <span>
                        <strong>{shown(family.name)}</strong>
                        <small>{family.archived ? '已归档' : '查看此算法的固定版本'}</small>
                      </span>
                      <ChevronRight size={16} />
                    </button>
                  ))}
                </div>
              )}
              <Pagination page={page} total={resource.data.total} pageSize={size} onPageChange={setPage} />
            </>
          )
        )}
        {familyId && (
          <FamilyDetail
            active={active}
            key={familyId}
            id={familyId}
            algorithm={algorithm.id}
            revision={revision + refreshToken}
            onChanged={changed}
            onSelect={onSelect}
          />
        )}
      </div>
    </section>
  )
}

function FamilyDetail({
  id,
  algorithm,
  revision,
  onChanged,
  onSelect,
  active = true,
}: {
  active?: boolean
  id: string
  algorithm: ModelAlgorithm
  revision: number
  onChanged: () => void
  onSelect: (id: string) => void
}) {
  const [versionId, setVersionId] = useState(''),
    [page, setPage] = useState(1),
    [creating, setCreating] = useState(false),
    [editing, setEditing] = useState(false),
    [name, setName] = useState(''),
    [description, setDescription] = useState('')
  const [initialConnection, setInitialConnection] = useState<(ServiceConnection & { versionId: string }) | null>(null)
  const family = useRegistryResource<ModelFamily>(`/model-registry/families/${id}`, revision, 0, active)
  const versions = useRegistryResource<RegistryPage<ModelVersion>>(
    `/model-registry/versions?family_id=${id}&algorithm=${algorithm}&page=${page}&page_size=${size}`,
    revision,
    5000,
    active,
  )
  const { busy, error, act } = useRegistryAction()
  useEffect(() => {
    if (!versionId && versions.data?.items.length) setVersionId(versions.data.items[0].id)
  }, [versions.data, versionId])
  const value = family.data
  const update = (patch: { name?: string; description?: string; archived?: boolean }) =>
    void act('保存版本分组', async (signal) => {
      try {
        await registryRequest(`/model-registry/families/${id}`, {
          method: 'PATCH',
          signal,
          body: json({ expected_revision: value!.revision, ...patch }),
        })
        if (!signal.aborted) {
          setEditing(false)
          setCreating(false)
        }
      } finally {
        if (!signal.aborted) onChanged()
      }
    })
  return (
    <div className="external-family-detail">
      <ErrorMessage text={family.error} />
      {!value ? (
        family.loading && <Loading />
      ) : (
        <>
          <div className="external-heading">
            <div>
              <h3>
                {shown(value.name)}
                {value.archived && <span className="badge status-cancelled">已归档</span>}
              </h3>
              <p>{value.description || '暂无说明'}</p>
              <small className="mono">
                {value.id}，修订 {value.revision}
              </small>
            </div>
            <div className="external-actions">
              <button
                className="button secondary"
                disabled={!!busy || family.loading || !!family.error}
                onClick={() => {
                  setEditing((old) => !old)
                  setName(value.name)
                  setDescription(value.description)
                }}
              >
                编辑名称与说明
              </button>
              <button
                className="button secondary"
                disabled={!!busy || family.loading || !!family.error}
                onClick={() => update({ archived: !value.archived })}
              >
                <Archive size={14} />
                {value.archived ? '解除归档' : '归档版本分组'}
              </button>
            </div>
          </div>
          <p className="external-note">归档后保留所有固定版本与历史记录，暂停新增部署、检查和评测准入。</p>
          {editing && (
            <form
              onSubmit={(event) => {
                event.preventDefault()
                update({ name: name.trim(), description })
              }}
            >
              <fieldset disabled={!!busy || family.loading || !!family.error}>
                <div className="external-form-grid">
                  <label>
                    版本分组名称
                    <input required maxLength={200} value={name} onChange={(event) => setName(event.target.value)} />
                  </label>
                  <label>
                    说明
                    <input
                      maxLength={4000}
                      value={description}
                      onChange={(event) => setDescription(event.target.value)}
                    />
                  </label>
                </div>
                <button className="button secondary" type="submit" disabled={!name.trim()}>
                  {busy || '保存名称与说明'}
                </button>
              </fieldset>
            </form>
          )}
          <ErrorMessage text={error} />
          <div className="external-heading">
            <h4>不可变模型版本</h4>
            <button
              className="button secondary"
              disabled={value.archived || !!busy || family.loading || !!family.error}
              onClick={() => setCreating((old) => !old)}
            >
              <Plus size={14} />
              从服务新建版本
            </button>
          </div>
          {creating && !value.archived && (
            <CreateVersion
              key={id}
              family={value}
              algorithm={algorithm}
              onCreated={(created, connection) => {
                setInitialConnection({ ...connection, versionId: created.id })
                setVersionId(created.id)
                setCreating(false)
                setPage(1)
                onChanged()
              }}
              onRefresh={onChanged}
            />
          )}
          <ErrorMessage text={versions.error} />
          {versions.loading && !versions.data ? (
            <Loading />
          ) : (
            versions.data && (
              <>
                {!versions.data.items.length ? (
                  <p className="external-empty">尚无固定版本。从推理服务读取声明后，可保存首个版本。</p>
                ) : (
                  <div className="external-version-list">
                    {versions.data.items.map((version) => (
                      <button
                        className={version.id === versionId ? 'selected' : ''}
                        key={version.id}
                        aria-pressed={version.id === versionId}
                        onClick={() => setVersionId(version.id)}
                      >
                        <span>
                          <strong>
                            v{version.version} / {shown(version.name)}
                          </strong>
                          <small>
                            {version.descriptor.algorithm} / {version.descriptor.release_id}
                          </small>
                        </span>
                        <span className={`badge status-${version.status === 'READY' ? 'succeeded' : 'queued'}`}>
                          {version.status === 'READY' ? '仅 I/O 准入' : '未准入'}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
                <Pagination page={page} pageSize={size} total={versions.data.total} onPageChange={setPage} />
              </>
            )
          )}
          {versionId && (
            <VersionDetail
              active={active}
              key={versionId}
              id={versionId}
              revision={revision}
              initialConnection={initialConnection?.versionId === versionId ? initialConnection : undefined}
              onDeploymentSaved={() => setInitialConnection(null)}
              onChanged={onChanged}
              onSelect={onSelect}
            />
          )}
        </>
      )}
    </div>
  )
}

function CreateVersion({
  family,
  algorithm,
  onCreated,
  onRefresh,
}: {
  family: ModelFamily
  algorithm: ModelAlgorithm
  onCreated: (version: ModelVersion, connection: ServiceConnection) => void
  onRefresh: () => void
}) {
  const [endpoint, setEndpoint] = useState(''),
    [auth, setAuth] = useState(''),
    [label, setLabel] = useState('')
  const [discovery, setDiscovery] = useState<ModelDiscovery | null>(null)
  const { busy, error, act } = useRegistryAction()
  const discover = () =>
    void act('读取服务声明', async (signal) => {
      setDiscovery(null)
      const value = await registryRequest<ModelDiscovery>('/external-model-services/describe', {
        method: 'POST',
        signal,
        body: json({ endpoint_url: endpoint.trim(), auth_env_var: auth.trim() || null }),
      })
      if (!signal.aborted) {
        if (value.descriptor.algorithm !== algorithm)
          throw new Error(
            `服务声明的算法 ${value.descriptor.algorithm} 与当前算法 ${algorithm} 不一致，请选择对应算法后登记`,
          )
        setDiscovery(value)
        if (!label.trim()) setLabel(value.descriptor.release_id)
      }
    })
  return (
    <div className="external-card">
      <h4>读取服务声明并固定版本</h4>
      <form
        onSubmit={(event) => {
          event.preventDefault()
          discover()
        }}
      >
        <fieldset disabled={!!busy}>
          <EndpointFields
            endpoint={endpoint}
            auth={auth}
            onEndpoint={(value) => {
              setEndpoint(value)
              setDiscovery(null)
            }}
            onAuth={(value) => {
              setAuth(value)
              setDiscovery(null)
            }}
          />
          <button className="button secondary" type="submit" disabled={!endpoint.trim() || !auth.trim()}>
            {busy === '读取服务声明' ? <LoaderCircle size={14} className="spin" /> : <FileCheck2 size={14} />}
            读取服务声明
          </button>
        </fieldset>
      </form>
      <ErrorMessage text={error} />
      {discovery && (
        <>
          <p className="external-note">
            已读取声明，尚未进行 I/O 检查。保存后版本内容不可修改；新权重或新发布需另建版本。
          </p>
          <details>
            <summary>查看服务声明与校验摘要</summary>
            <Descriptor value={discovery.descriptor} hash={discovery.content_sha256} />
          </details>
          <form
            onSubmit={(event) => {
              event.preventDefault()
              void act('保存固定版本', async (signal) => {
                try {
                  const version = await registryRequest<ModelVersion>(
                    `/model-registry/families/${family.id}/versions`,
                    {
                      method: 'POST',
                      signal,
                      body: json({
                        name: label.trim(),
                        expected_revision: family.revision,
                        descriptor: discovery.descriptor,
                      }),
                    },
                  )
                  if (!signal.aborted) onCreated(version, { endpoint: endpoint.trim(), auth: auth.trim() })
                } catch (error) {
                  if (!signal.aborted) onRefresh()
                  throw error
                }
              })
            }}
          >
            <fieldset disabled={!!busy}>
              <label>
                固定版本标签
                <input required maxLength={200} value={label} onChange={(event) => setLabel(event.target.value)} />
              </label>
              <button className="button primary" type="submit" disabled={!label.trim()}>
                {busy === '保存固定版本' ? '保存中…' : '保存为新的固定版本'}
              </button>
            </fieldset>
          </form>
        </>
      )}
    </div>
  )
}

function VersionDetail({
  id,
  revision,
  onChanged,
  onSelect,
  initialConnection,
  onDeploymentSaved,
  active = true,
}: {
  active?: boolean
  id: string
  revision: number
  onChanged: () => void
  onSelect: (id: string) => void
  initialConnection?: ServiceConnection
  onDeploymentSaved?: () => void
}) {
  const [localRevision, setLocalRevision] = useState(0),
    [endpoint, setEndpoint] = useState(initialConnection?.endpoint || ''),
    [auth, setAuth] = useState(initialConnection?.auth || ''),
    [addingDeployment, setAddingDeployment] = useState(!!initialConnection)
  const [deploymentPage, setDeploymentPage] = useState(1),
    [checkPage, setCheckPage] = useState(1),
    [deploymentId, setDeploymentId] = useState(''),
    [jobId, setJobId] = useState('')
  const token = revision + localRevision
  const version = useRegistryResource<ModelVersion>(`/model-registry/versions/${id}`, token, 3000, active)
  const deployments = useRegistryResource<RegistryPage<ModelDeployment>>(
    `/model-registry/versions/${id}/deployments?page=${deploymentPage}&page_size=${size}`,
    token,
    0,
    active,
  )
  const checks = useRegistryResource<RegistryPage<ModelCheck>>(
    `/external-model-validations?version_id=${id}&page=${checkPage}&page_size=${size}`,
    token,
    3000,
    active,
  )
  const { busy, error, act } = useRegistryAction()
  const checkKey = useRef<{ deployment: string; key: string } | null>(null)
  const deploymentDraftInitialized = useRef(!!initialConnection)
  const value = version.data
  const selectedDeployment = deployments.data?.items.find((item) => item.id === deploymentId)
  useEffect(() => {
    if (deployments.data && !deployments.data.items.some((item) => item.id === deploymentId))
      setDeploymentId(deployments.data.items[0]?.id || '')
  }, [deployments.data, deploymentId])
  const refresh = () => {
    setLocalRevision((old) => old + 1)
    onChanged()
  }
  const submitCheck = () =>
    void act('提交 I/O 检查', async (signal) => {
      if (checkKey.current?.deployment !== deploymentId)
        checkKey.current = { deployment: deploymentId, key: crypto.randomUUID() }
      const job = await registryRequest<ModelCheck>(`/model-registry/versions/${id}/validate`, {
        method: 'POST',
        signal,
        headers: { 'Idempotency-Key': checkKey.current.key },
        body: json({ deployment_id: deploymentId }),
      })
      if (!signal.aborted) {
        checkKey.current = null
        setJobId(job.id)
        setCheckPage(1)
        refresh()
      }
    })
  return (
    <div className="external-version-detail">
      <ErrorMessage text={version.error} />
      {!value ? (
        version.loading && <Loading />
      ) : (
        <>
          <div className="external-heading">
            <div>
              <h3>
                {value.family_name} / v{value.version} / {shown(value.name)}
              </h3>
              <code>{value.id}</code>
            </div>
            <span className={`badge status-${value.status === 'READY' ? 'succeeded' : 'queued'}`}>
              {value.status === 'READY' ? 'READY，仅 I/O 准入' : 'UNVERIFIED，待检查'}
            </span>
          </div>
          <p className="external-note">
            已接入目标：{value.supported_targets.join(' / ') || '无'}。I/O 检查不代表任务成功率，也不代表服务当前在线。
          </p>
          <details>
            <summary>查看固定版本声明与校验摘要</summary>
            <Descriptor value={value.descriptor} hash={value.content_sha256} />
          </details>
          {value.unsupported_targets.length > 0 && (
            <p className="external-note">尚未接入的声明目标：{value.unsupported_targets.join(' / ')}</p>
          )}
          {value.status === 'READY' && !version.error && (
            <button className="button secondary" onClick={() => onSelect(id)}>
              选择此版本进行原生任务评测
              <ArrowRight size={14} />
            </button>
          )}
          <div className="external-heading">
            <h4>推理部署</h4>
            <button
              className="button secondary"
              disabled={value.archived || !!busy || !!version.error}
              onClick={() => {
                if (!addingDeployment && !deploymentDraftInitialized.current) {
                  setEndpoint(value.deployment?.endpoint_url || '')
                  setAuth(value.deployment?.auth_env_var || '')
                  deploymentDraftInitialized.current = true
                }
                setAddingDeployment((old) => !old)
              }}
            >
              <Plus size={14} />
              新增部署修订
            </button>
          </div>
          <p className="external-note">
            当前部署为最新修订。新增部署后需重新检查；旧部署的通过结果不会使新部署获得 READY。
          </p>
          {addingDeployment && (
            <form
              className="external-card"
              onSubmit={(event) => {
                event.preventDefault()
                void act('保存部署', async (signal) => {
                  try {
                    const deployment = await registryRequest<ModelDeployment>(
                      `/model-registry/versions/${id}/deployments`,
                      {
                        method: 'POST',
                        signal,
                        body: json({
                          endpoint_url: endpoint.trim(),
                          auth_env_var: auth.trim() || null,
                          expected_revision: value.deployment_revision,
                        }),
                      },
                    )
                    if (!signal.aborted) {
                      setDeploymentId(deployment.id)
                      setDeploymentPage(1)
                      setAddingDeployment(false)
                      setEndpoint('')
                      setAuth('')
                      deploymentDraftInitialized.current = false
                      onDeploymentSaved?.()
                    }
                  } finally {
                    if (!signal.aborted) refresh()
                  }
                })
              }}
            >
              <fieldset disabled={!!busy || value.archived || !!version.error}>
                {initialConnection && !value.deployment && (
                  <p className="external-note">已带入读取服务声明时的连接信息。核对后保存首个部署，再发起 I/O 检查。</p>
                )}
                <EndpointFields endpoint={endpoint} auth={auth} onEndpoint={setEndpoint} onAuth={setAuth} />
                <button className="button primary" type="submit" disabled={!endpoint.trim() || !auth.trim()}>
                  {busy === '保存部署' ? '保存中…' : '保存部署修订'}
                </button>
              </fieldset>
            </form>
          )}
          <ErrorMessage text={error} />
          <ErrorMessage text={deployments.error} />
          {deployments.loading ? (
            <Loading />
          ) : (
            deployments.data && (
              <>
                {!deployments.data.items.length ? (
                  <p className="external-empty">尚无部署。添加服务地址与环境变量引用后可发起检查。</p>
                ) : (
                  <div className="external-deployments">
                    {deployments.data.items.map((deployment) => (
                      <label key={deployment.id} className={deploymentId === deployment.id ? 'selected' : ''}>
                        <input
                          type="radio"
                          name={`deployment-${id}`}
                          value={deployment.id}
                          checked={deploymentId === deployment.id}
                          disabled={!!busy}
                          onChange={() => setDeploymentId(deployment.id)}
                        />
                        <span>
                          <strong>
                            修订 {deployment.revision}
                            {deployment.id === value.deployment?.id ? '，当前部署' : '，历史部署'}
                          </strong>
                          <code>{deployment.endpoint_url}</code>
                          <small>
                            鉴权变量：{deployment.auth_env_var || '未设置'} / {time(deployment.created_at)}
                          </small>
                          <small>{deployment.id}</small>
                        </span>
                      </label>
                    ))}
                  </div>
                )}
                <Pagination
                  page={deploymentPage}
                  pageSize={size}
                  total={deployments.data.total}
                  onPageChange={setDeploymentPage}
                />
              </>
            )
          )}
          <div className="external-actions">
            <button
              className="button primary"
              disabled={
                !selectedDeployment ||
                value.archived ||
                !value.supported_targets.length ||
                !!busy ||
                !!version.error ||
                !!deployments.error ||
                deployments.loading
              }
              onClick={submitCheck}
            >
              <ShieldCheck size={16} />
              {busy === '提交 I/O 检查' ? '提交中…' : '检查所选部署的真实 I/O'}
            </button>
            <button className="button secondary" onClick={refresh}>
              <RefreshCw size={14} />
              刷新状态
            </button>
          </div>
          {selectedDeployment && selectedDeployment.id !== value.deployment?.id && (
            <p className="external-note">当前选中历史部署，检查结果仅记录于该修订，不会变更当前部署的准入状态。</p>
          )}
          <div className="external-heading">
            <h4>异步检查历史</h4>
            <span>{checks.data?.total ?? 0} 次检查</span>
          </div>
          <ErrorMessage text={checks.error} />
          {checks.loading && !checks.data ? (
            <Loading />
          ) : (
            checks.data && (
              <>
                {!checks.data.items.length ? (
                  <p className="external-empty">尚未发起检查。登记服务声明不会自动开放评测。</p>
                ) : (
                  <div className="external-check-list">
                    {checks.data.items.map((check) => (
                      <button
                        key={check.id}
                        aria-pressed={check.id === jobId}
                        className={check.id === jobId ? 'selected' : ''}
                        onClick={() => setJobId(check.id)}
                      >
                        <span>
                          <strong>{time(check.created_at)}</strong>
                          <small>部署 {check.deployment_id}</small>
                          <small>{check.id}</small>
                        </span>
                        <span className={`badge status-${checkClasses[check.status]}`}>
                          {checkNames[check.status]}
                          {check.cleanup_pending ? '，等待资源释放' : ''}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
                <Pagination page={checkPage} pageSize={size} total={checks.data.total} onPageChange={setCheckPage} />
              </>
            )
          )}
          {jobId && (
            <CheckDetail active={active} key={jobId} id={jobId} versionId={id} revision={token} onChanged={refresh} />
          )}
        </>
      )}
    </div>
  )
}

function CheckDetail({
  id,
  versionId,
  revision,
  onChanged,
  active = true,
}: {
  active?: boolean
  id: string
  versionId: string
  revision: number
  onChanged: () => void
}) {
  const check = useRegistryResource<ModelCheck>(`/external-model-validations/${id}`, revision, 2500, active)
  const { busy, error, act } = useRegistryAction()
  const value = check.data?.version_id === versionId ? check.data : null
  return (
    <div className="external-card" aria-label="I/O 检查详情">
      <ErrorMessage text={check.error} />
      <ErrorMessage text={error} />
      {!value ? (
        check.loading && <Loading />
      ) : (
        <>
          <div className="external-heading">
            <h4>检查详情，{checkNames[value.status]}</h4>
            {checkActive(value) && (
              <button
                className="button secondary"
                disabled={!!busy || !!check.error}
                onClick={() =>
                  void act('取消检查', async (signal) => {
                    await registryRequest(`/external-model-validations/${id}/cancel`, { method: 'POST', signal })
                    if (!signal.aborted) onChanged()
                  })
                }
              >
                <Square size={13} />
                {busy || '取消检查'}
              </button>
            )}
          </div>
          <p>
            <code>{value.id}</code>
          </p>
          <p className="external-note">
            开始 {time(value.started_at)}，结束 {time(value.finished_at)}
            <br />
            检查仅覆盖真实观测、协议调用与动作输出，未评估原生任务成功。
          </p>
          <ErrorMessage text={value.error || ''} />
          {value.cleanup_pending && (
            <p className="external-error" role="status">
              检查已结束，但推理会话尚未确认关闭，资源可能仍被占用。等待服务端清理完成后再发起新的检查。
            </p>
          )}
          {checkActive(value) && (
            <p role="status">
              <LoaderCircle size={14} className="spin" /> 检查在后台运行，可切换版本或离开页面，稍后查看历史。
            </p>
          )}
          {(value.report || value.validation) && (
            <details>
              <summary>查看 I/O 检查证据</summary>
              <pre>{JSON.stringify({ report: value.report, validation: value.validation }, null, 2)}</pre>
            </details>
          )}
        </>
      )}
    </div>
  )
}
