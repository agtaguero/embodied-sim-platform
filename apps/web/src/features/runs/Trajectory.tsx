import { useMemo } from 'react'
import { Activity } from 'lucide-react'
import type { RunResult } from '../../shared/api'
import { Empty } from '../../shared/EmptyState'

export function Trajectory({
  result,
  title = '数值观测随控制步变化',
  description = '首回合观测，最多显示前 6 个分量；各维度独立缩放，仅展示执行器记录的数据。',
  labels,
}: {
  result?: RunResult | null
  title?: string
  description?: string
  labels?: string[]
}) {
  const points = useMemo(() => (result?.trajectory || []).filter((p) => p.values?.length), [result])
  if (result?.trajectory_error)
    return (
      <p className="run-error" role="alert">
        {result.trajectory_error}
      </p>
    )
  if (!points.length) return <Empty icon={Activity} title="暂无观测轨迹" />
  const channels = Math.min(6, Math.max(...points.map((p) => p.values.length)))
  // Radix Colors step 9 (solid) of six distinguishable hues.
  const colors = [
    'var(--indigo-9)',
    'var(--orange-9)',
    'var(--teal-9)',
    'var(--violet-9)',
    'var(--crimson-9)',
    'var(--slate-9)',
  ]
  const width = 900,
    height = 230,
    pad = 28
  const minStep = Math.min(...points.map((p) => p.step)),
    maxStep = Math.max(...points.map((p) => p.step))
  return (
    <div className="trajectory-view">
      <div className="chart-heading">
        <div>
          <strong>{title}</strong>
          <p>{description}</p>
        </div>
        <span className="count-badge">{points.length} 个采样点</span>
      </div>
      <svg
        className="trajectory-chart"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`包含 ${points.length} 个真实采样点的观测轨迹折线图`}
      >
        {[0, 1, 2, 3, 4].map((i) => (
          <line
            key={i}
            x1={pad}
            y1={pad + (i * (height - 2 * pad)) / 4}
            x2={width - pad}
            y2={pad + (i * (height - 2 * pad)) / 4}
            style={{ stroke: 'var(--border)' }}
            strokeDasharray="4 4"
          />
        ))}
        {Array.from({ length: channels }, (_, c) => {
          const values = points.map((p) => p.values[c]).filter(Number.isFinite)
          if (!values.length) return null
          const min = Math.min(...values),
            max = Math.max(...values)
          const coordinates = points
            .filter((p) => Number.isFinite(p.values[c]))
            .map((p) => [
              pad + ((p.step - minStep) / (maxStep - minStep || 1)) * (width - pad * 2),
              max === min ? height / 2 : height - pad - ((p.values[c] - min) / (max - min)) * (height - pad * 2),
            ])
          if (coordinates.length === 1) {
            const [x, y] = coordinates[0]
            return <circle key={c} cx={x} cy={y} r={3} style={{ fill: colors[c] }} />
          }
          return (
            <polyline
              key={c}
              points={coordinates.join(' ')}
              style={{ stroke: colors[c] }}
              fill="none"
              strokeWidth="2"
              strokeLinejoin="round"
            />
          )
        })}
      </svg>
      <div className="chart-axis">
        <span>step {minStep}</span>
        <span>step {maxStep}</span>
      </div>
      <div className="chart-legend">
        {Array.from({ length: channels }, (_, c) => (
          <span key={c}>
            <i style={{ backgroundColor: colors[c] }} />
            {labels?.[c] || `观测 [${c}]`}
          </span>
        ))}
      </div>
    </div>
  )
}
