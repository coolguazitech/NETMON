// 趨勢紀錄裡，數字有變的那幾次（最新的在前）。
// 一個時間點一筆，三種狀態都列：從幾個變成幾個直接寫出來，不用自己加減。
const STATES = [['fail', '不通過', 'bad'], ['pending', '待確認', 'warn'], ['pass', '通過', 'ok']]

const countOf = (point, side, state) => (state === 'pass'
  ? (point[`${side}_total`] || 0) - (point[`${side}_fail`] || 0) - (point[`${side}_pending`] || 0)
  : point[`${side}_${state}`] || 0)

export function trendChanges(points, side, max = 4) {
  const found = []
  for (let i = 1; i < points.length; i++) {
    if (!points[i][`${side}_total`]) continue
    const parts = STATES.map(([state, label, tone]) => {
      const from = countOf(points[i - 1], side, state), to = countOf(points[i], side, state)
      return { state, label, tone, from, to, delta: to - from, changed: from !== to }
    })
    if (parts.some((p) => p.changed)) found.push({ at: points[i].at, parts })
  }
  return found.reverse().slice(0, max)
}
