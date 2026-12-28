import { describe, it, expect } from 'vitest'
import { plainDetail } from '@/utils/api'

describe('validation errors', () => {
  it('shows only the explanation, not the whole payload', () => {
    const detail = [
      { type: 'value_error', loc: ['body', 'standards'], msg: 'Value error, 型號最長 255 個字，標準版本最長 1000 個字', input: { a: 'x'.repeat(5000) } },
      { type: 'value_error', loc: ['body', 'standards'], msg: 'Value error, 型號最長 255 個字，標準版本最長 1000 個字' },
    ]
    expect(plainDetail(detail)).toBe('型號最長 255 個字，標準版本最長 1000 個字')
    expect(plainDetail([{}])).toBe('送出的內容不符合格式')
  })
})
