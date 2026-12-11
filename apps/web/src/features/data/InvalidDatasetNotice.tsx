export default function InvalidDatasetNotice({ ids }: { ids: string[] }) {
  if (!ids.length) return null
  return (
    <details className="dataset-manifest-notice">
      <summary>{ids.length} 个数据集的清单无法读取，已从列表跳过</summary>
      <ul>
        {ids.map((id) => (
          <li key={id}>
            <code>{id}</code>
          </li>
        ))}
      </ul>
      <p>核对这些数据集的清单，恢复后刷新列表。</p>
    </details>
  )
}
