import { describe, it, expect } from 'vitest'
import { midEllipsis } from '../utils/names'

describe('midEllipsis', () => {
  it('leaves short names alone', () => {
    expect(midEllipsis('sw-01', 30)).toBe('sw-01')
    expect(midEllipsis('', 30)).toBe('')
    expect(midEllipsis(null, 30)).toBe('')
  })

  it('keeps both ends of a long name and never exceeds the limit', () => {
    const short = midEllipsis('S1-L1_B_R01-M2-0-11-AGG-X.example.com', 20)
    expect(short).toHaveLength(20)
    expect(short.startsWith('S1-L1_B_R0')).toBe(true)
    expect(short.endsWith('ample.com')).toBe(true)
    expect(short).toContain('…')
  })
})
