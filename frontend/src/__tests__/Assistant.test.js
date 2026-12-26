import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const push = vi.fn()
vi.mock('@/utils/api', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

import Assistant from '../components/Assistant.vue'
import api from '@/utils/api'

const MID = 'M1'
const alert = (key, level, title, sig = 's1', to = '/') => ({ key, level, title, sig, to })
let server

async function mountIt() {
  const wrapper = mount(Assistant, { props: { maintenanceId: MID } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  document.title = 'APP'
  server = {
    alerts: [
      alert('check:fan:fail', 'bad', '風扇 1 台不通過', 's1', '/?check=fan'),
      alert('clients:pending', 'info', '客戶端 2 個待確認', 's1', '/clients'),
    ],
    ai_enabled: true,
  }
  api.get.mockImplementation(async () => ({ data: structuredClone(server) }))
})

describe('Assistant', () => {
  it('shows a red dot when there is something the user has not seen, and nothing else', async () => {
    const wrapper = await mountIt()
    expect(wrapper.find('[data-test="assistant-badge"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="assistant-bubble"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="assistant-toggle"]').attributes('title')).toBe('2 件新的事要注意')
    expect(document.title).toBe('APP')
    wrapper.unmount()
  })

  it('stops nagging once the list was opened, until something changes', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="assistant-badge"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="new-check:fan:fail"]').exists()).toBe(true)
    await wrapper.find('[data-test="assistant-close"]').trigger('click')
    wrapper.unmount()

    // 重新整理頁面：看過的不再提醒
    const again = await mountIt()
    expect(again.find('[data-test="assistant-badge"]').exists()).toBe(false)
    again.unmount()

    // 又多壞一台（sig 變了）：再提醒一次
    server.alerts[0] = alert('check:fan:fail', 'bad', '風扇 2 台不通過', 's2', '/?check=fan')
    const later = await mountIt()
    expect(later.find('[data-test="assistant-badge"]').exists()).toBe(true)
    later.unmount()
  })

  it('takes the user to the place an alert is about', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    await wrapper.find('[data-test="alert-check:fan:fail"]').trigger('click')
    expect(push).toHaveBeenCalledWith('/?check=fan')
    expect(wrapper.find('[data-test="assistant-panel"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('answers questions and keeps the conversation', async () => {
    api.post.mockResolvedValueOnce({ data: { text: '先看風扇。' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    await wrapper.find('[data-test="assistant-input"]').setValue('現在先看哪個？')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith(`/assistant/${MID}/ask`, { question: '現在先看哪個？', history: [] })
    expect(wrapper.find('[data-test="turn-assistant"]').text()).toBe('先看風扇。')

    api.post.mockRejectedValueOnce({ response: { data: { detail: 'AI 服務連不上' } } })
    await wrapper.find('[data-test="assistant-input"]').setValue('再問一次')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.post.mock.calls[1][1].history).toHaveLength(2)   // 第一輪成功的一問一答
    expect(wrapper.findAll('[data-test="turn-assistant"]')[1].text()).toBe('AI 服務連不上')
    wrapper.unmount()
  })

  it('still reminds without AI, and says why it cannot answer', async () => {
    server.ai_enabled = false
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="alert-check:fan:fail"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="assistant-input"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="assistant-no-ai"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('lights up again when a problem that went away comes back', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    await wrapper.find('[data-test="assistant-close"]').trigger('click')
    wrapper.unmount()

    const gone = server.alerts.shift()        // 風扇好了
    const calm = await mountIt()
    expect(calm.find('[data-test="assistant-badge"]').exists()).toBe(false)
    calm.unmount()

    server.alerts.unshift(gone)               // 同一台又壞了
    const back = await mountIt()
    expect(back.find('[data-test="assistant-badge"]').exists()).toBe(true)
    back.unmount()
  })

  it('does not send failed turns back as conversation', async () => {
    api.post.mockRejectedValueOnce({ response: { data: { detail: [{ msg: 'x' }] } } })
    api.post.mockResolvedValueOnce({ data: { text: '好' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    await wrapper.find('[data-test="assistant-input"]').setValue('第一題')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-test="turn-assistant"]').text()).toBe('AI 沒有回應，請再試一次。')
    await wrapper.find('[data-test="assistant-input"]').setValue('第二題')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.post.mock.calls[1][1]).toEqual({ question: '第二題', history: [] })
    wrapper.unmount()
  })
})
