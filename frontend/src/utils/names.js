/** 名稱太長時省略中間，頭尾留著（頭尾最好認）。 */
export function midEllipsis(name, max = 30) {
  const text = name || ''
  if (text.length <= max) return text
  const keep = max - 1
  const head = Math.ceil(keep / 2)
  return `${text.slice(0, head)}…${text.slice(text.length - (keep - head))}`
}
