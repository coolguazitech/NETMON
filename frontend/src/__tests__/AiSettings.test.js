import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), put: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

import AiSettings from '../components/AiSettings.vue'
import api from '@/utils/api'

const LIMITS = {
  max_concurrency: [1, 10], min_interval_seconds: [0, 600],
  parse_batch_size: [1, 50], parse_batch_chars: [1000, 200000],
}
const settings = (over = {}) => ({
  base_url: '', has_api_key: false, model: 'default', max_concurrency: 2, min_interval_seconds: 1,
  parse_batch_size: 8, parse_batch_chars: 24000, enabled: false, source: 'env', limits: LIMITS, ...over,
})
const URL = 'http://ai.test/v1'

async function open(data = settings()) {
  api.get.mockResolvedValue({ data })
  const wrapper = mount(AiSettings)
  await flushPromises()
  return wrapper
}
const find = (wrapper, name) => wrapper.find(`[data-test="${name}"]`)

beforeEach(() => vi.clearAllMocks())

describe('AI 設定', () => {
  it('starts from the deployed values and says AI is off without a URL', async () => {
    const wrapper = await open()
    expect(find(wrapper, 'ai-state').text()).toBe('不使用 AI')
    expect(find(wrapper, 'ai-from-env').exists()).toBe(true)
    expect(find(wrapper, 'ai-test').attributes('disabled')).toBeDefined()
    expect(find(wrapper, 'ai-reset').exists()).toBe(false)
  })

  it('saves the URL, model and pacing, and the key only when typed', async () => {
    const wrapper = await open()
    await find(wrapper, 'ai-url').setValue(`  ${URL} `)
    await find(wrapper, 'ai-model').setValue('m-1')
    await find(wrapper, 'ai-interval').setValue('5')
    await find(wrapper, 'ai-key').setValue('secret')
    expect(find(wrapper, 'ai-state').text()).toBe('使用 AI')

    api.put.mockResolvedValue({ data: settings({ base_url: URL, model: 'm-1', min_interval_seconds: 5, has_api_key: true, source: 'ui', enabled: true }) })
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith('/settings/ai', expect.objectContaining({
      base_url: URL, model: 'm-1', min_interval_seconds: 5, api_key: 'secret',
    }))
    expect(find(wrapper, 'ai-saved').exists()).toBe(true)
    expect(find(wrapper, 'ai-from-env').exists()).toBe(false)
    // 金鑰不留在畫面上；沒再打字就不會再送
    expect(find(wrapper, 'ai-key').element.value).toBe('')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.put.mock.calls[1][1]).not.toHaveProperty('api_key')
  })

  it('can clear a stored key', async () => {
    const wrapper = await open(settings({ base_url: URL, has_api_key: true, source: 'ui' }))
    await find(wrapper, 'ai-clear-key').setValue(true)
    api.put.mockResolvedValue({ data: settings({ base_url: URL, source: 'ui' }) })
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.put.mock.calls[0][1].api_key).toBe('')
    expect(find(wrapper, 'ai-clear-key').exists()).toBe(false)
  })

  it('refuses a bad URL or out-of-range numbers before sending', async () => {
    const wrapper = await open()
    await find(wrapper, 'ai-url').setValue('ai.test/v1')
    expect(find(wrapper, 'ai-problem').text()).toContain('http://')
    expect(find(wrapper, 'ai-save').attributes('disabled')).toBeDefined()

    await find(wrapper, 'ai-url').setValue(URL)
    await find(wrapper, 'ai-concurrency').setValue('0')
    expect(find(wrapper, 'ai-problem').text()).toBe('同時請求數要在 1 到 10 之間')
    await find(wrapper, 'ai-concurrency').setValue('1')
    await find(wrapper, 'ai-batch-chars').setValue('')
    expect(find(wrapper, 'ai-problem').text()).toBe('一次請求的字數要填數字')
    await wrapper.find('form').trigger('submit')
    expect(api.put).not.toHaveBeenCalled()
  })

  it('tests the typed values without saving and shows what came back', async () => {
    const wrapper = await open()
    await find(wrapper, 'ai-url').setValue(URL)
    api.post.mockResolvedValue({ data: { ok: true, seconds: 1.2, format: '純文字', reply: '{"ok": true}' } })
    await find(wrapper, 'ai-test').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/settings/ai/test', expect.objectContaining({ base_url: URL }), expect.anything())
    expect(api.put).not.toHaveBeenCalled()
    const result = find(wrapper, 'ai-test-result').text()
    expect(result).toContain('連得上') 
    expect(result).toContain('純文字')

    api.post.mockResolvedValue({ data: { ok: false, seconds: 0.3, error: 'AI 服務回應 HTTP 401' } })
    await find(wrapper, 'ai-test').trigger('click')
    await flushPromises()
    expect(find(wrapper, 'ai-test-result').text()).toContain('沒有成功：AI 服務回應 HTTP 401')
  })

  it('shows the server reason when saving fails, and can go back to the deployed values', async () => {
    const wrapper = await open(settings({ base_url: URL, source: 'ui', enabled: true }))
    api.put.mockRejectedValue({ response: { data: { detail: '網址太長' } } })
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(find(wrapper, 'ai-error').text()).toBe('網址太長')

    api.delete.mockResolvedValue({ data: settings() })
    await find(wrapper, 'ai-reset').trigger('click')
    await flushPromises()
    expect(find(wrapper, 'ai-from-env').exists()).toBe(true)
    expect(find(wrapper, 'ai-url').element.value).toBe('')
  })

  it('says so when the settings cannot be read', async () => {
    api.get.mockRejectedValue({ response: { status: 500 } })
    const wrapper = mount(AiSettings)
    await flushPromises()
    expect(find(wrapper, 'ai-load-error').text()).toContain('讀不到 AI 設定')
    expect(find(wrapper, 'ai-save').exists()).toBe(false)
  })
})
