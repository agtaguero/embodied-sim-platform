/** Server catalogs keep their frozen names; the workbench shows their middle-dot separators as slashes. */
export function shown<T>(value: T): T {
  return (typeof value === 'string' ? value.replace(/\s*·\s*/g, ' / ') : value) as T
}
