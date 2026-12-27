import { describe, expect, it } from 'vitest'
import { trendChanges } from '@/utils/trend'

const point = (at, fail, pending, total = 10) => ({ at, device_total: total, device_fail: fail, device_pending: pending })

describe('trendChanges', () => {
  it('lists only the moments a number moved, newest first', () => {
    const found = trendChanges([point('t1', 1, 2), point('t2', 1, 2), point('t3', 2, 0), point('t4', 1, 0)], 'device')
    // 一個時間點一筆，三種狀態都在：從幾個變成幾個
    expect(found.map((e) => [e.at, e.parts.map((p) => [p.label, p.from, p.to, p.changed])])).toEqual([
      ['t4', [['不通過', 2, 1, true], ['待確認', 0, 0, false], ['通過', 8, 9, true]]],
      ['t3', [['不通過', 1, 2, true], ['待確認', 2, 0, true], ['通過', 7, 8, true]]],
    ])
    expect(found[0].parts.map((p) => p.tone)).toEqual(['bad', 'warn', 'ok'])
  })

  it('ignores records without data, the other side, and keeps the list short', () => {
    expect(trendChanges([point('t1', 1, 0), point('t2', 0, 0, 0)], 'device')).toEqual([])
    expect(trendChanges([point('t1', 1, 0), point('t2', 3, 0)], 'client')).toEqual([])
    const many = Array.from({ length: 9 }, (_, i) => point(`t${i}`, i, 0))
    expect(trendChanges(many, 'device')).toHaveLength(4)
  })
})
