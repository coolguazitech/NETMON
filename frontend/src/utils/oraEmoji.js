// Ora 的表情貼圖：備註裡寫 :ora-happy: 這種代號，顯示時換成那個表情的 Ora
export const ORA_EMOJI = [
  { code: ':ora:', mood: '', label: '看著', say: '我在看' },
  { code: ':ora-happy:', mood: 'happy', label: '開心', say: '好耶' },
  { code: ':ora-worried:', mood: 'worried', label: '擔心', say: '不妙' },
  { code: ':ora-thinking:', mood: 'thinking', label: '在想', say: '嗯…' },
  { code: ':ora-wow:', mood: 'wow', label: '嚇一跳', say: '咦！' },
  { code: ':ora-shy:', mood: 'shy', label: '沒看到', say: '沒看到' },
]
const BY_CODE = new Map(ORA_EMOJI.map((e) => [e.code, e]))
const PATTERN = /(:ora(?:-[a-z]+)?:)/

// 把一段文字切成 [{ text }] 和 [{ emoji }]；不認得的代號照原樣當文字
export function splitOra(text) {
  return String(text ?? '').split(PATTERN).filter((part) => part !== '').map((part) => {
    const emoji = BY_CODE.get(part)
    return emoji ? { emoji } : { text: part }
  })
}
