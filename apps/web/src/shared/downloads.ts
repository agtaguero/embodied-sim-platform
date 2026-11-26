export function downloadFilename(disposition: string | null, fallback: string): string {
  const encoded = disposition?.match(/filename\*\s*=\s*UTF-8''([^;]+)/i)?.[1]
  const plain = disposition?.match(/filename\s*=\s*(?:"([^"]*)"|([^;]+))/i)
  let filename = plain?.[1] || plain?.[2] || fallback
  if (encoded) {
    try {
      filename = decodeURIComponent(encoded.trim())
    } catch {
      filename = fallback
    }
  }
  return filename.trim().replace(/[\\/\x00-\x1f\x7f]/g, '_') || fallback
}
