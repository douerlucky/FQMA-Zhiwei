// The API exports RFC-style CSV with quoted commas, escaped quotes and embedded newlines.
export function readResultCsv(csv) {
  const records = []
  const text = (csv || '').replace(/^\uFEFF/, '')
  let row = [], field = '', quoted = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (ch === '"') {
      if (quoted && text[i + 1] === '"') { field += '"'; i++ }
      else quoted = !quoted
    } else if (!quoted && ch === ',') {
      row.push(field)
      field = ''
    } else if (!quoted && (ch === '\r' || ch === '\n')) {
      if (ch === '\r' && text[i + 1] === '\n') i++
      records.push([...row, field])
      row = []
      field = ''
    } else field += ch
  }
  if (quoted) return null
  if (row.length || field || (text && !/[\r\n]$/.test(text))) records.push([...row, field])
  const [columns, ...rows] = records
  return columns?.length && rows.every(r => r.length === columns.length) ? { columns, rows } : null
}
