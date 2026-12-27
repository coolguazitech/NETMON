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
  it('shows how many things need attention on a red dot, and nothing else', async () => {
    const wrapper = await mountIt()
    expect(wrapper.find('[data-test="assistant-badge"]').classes()).toContain('fresh')
    expect(wrapper.find('[data-test="assistant-bubble"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="assistant-toggle"]').attributes('title')).toBe('2 件要注意')
    expect(wrapper.find('[data-test="assistant-badge"]').text()).toBe('2')
    expect(document.title).toBe('APP')
    wrapper.unmount()
  })

  it('stops nagging once the list was opened, until something changes', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="assistant-badge"]').classes()).not.toContain('fresh')
    expect(wrapper.find('[data-test="new-check:fan:fail"]').exists()).toBe(true)
    await wrapper.find('[data-test="assistant-close"]').trigger('click')
    wrapper.unmount()

    // 重新整理頁面：看過的不再提醒
    const again = await mountIt()
    expect(again.find('[data-test="assistant-badge"]').classes()).not.toContain('fresh')
    again.unmount()

    // 又多壞一台（sig 變了）：再提醒一次
    server.alerts[0] = alert('check:fan:fail', 'bad', '風扇 2 台不通過', 's2', '/?check=fan')
    const later = await mountIt()
    expect(later.find('[data-test="assistant-badge"]').classes()).toContain('fresh')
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

  it('puts the steps away once every one of them is done', async () => {
    server.steps = [
      { key: 'devices', title: '加入設備並撈取', done: true, current: false, summary: '3 台列入驗收', todos: [] },
      { key: 'uplink', title: '核對 UPLINK', done: true, current: false, summary: '都核對過了', todos: [] },
    ]
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="assistant-steps"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="alert-check:fan:fail"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('lists the steps of a maintenance, marks the next one and goes where its to-do points', async () => {
    server.steps = [
      { key: 'devices', title: '加入設備並撈取', done: true, current: false, summary: '5 台列入驗收', todos: [] },
      { key: 'version', title: '設定版本標準', done: false, current: true, summary: '', todos: [{ key: 'version', text: '1 個型號還沒設定', to: '/?check=version' }] },
      { key: 'uplink', title: '核對 UPLINK', done: false, current: false, summary: '', todos: [] },
    ]
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="step-devices"]').text()).toContain('5 台列入驗收')
    expect(wrapper.find('[data-test="step-version"] [data-test="next-step"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="step-uplink"] [data-test="next-step"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="todo-uplink-wait"]').text()).toBe('先完成前面的步驟')
    await wrapper.find('[data-test="todo-version"]').trigger('click')
    expect(push).toHaveBeenCalledWith('/?check=version')
    wrapper.unmount()
  })

  it('lists only the alert title: the details are on the page it links to', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="more-check:fan:fail"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="details-check:fan:fail"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('opens by itself once with a quick start when the maintenance has no devices yet', async () => {
    server.alerts = []
    server.steps = [
      { key: 'devices', title: '加入設備並撈取', done: false, current: true, summary: '', todos: [{ key: 'devices', text: '到「設備」加入 IP 並撈取', to: '/inventory' }] },
    ]
    const wrapper = await mountIt()
    expect(wrapper.find('[data-test="quick-start"]').text()).toContain('快速開始')
    await wrapper.find('[data-test="quick-start-go"]').trigger('click')
    expect(push).toHaveBeenCalledWith('/inventory')
    wrapper.unmount()

    // 第二次不再自己跳出來，但點開還看得到
    const again = await mountIt()
    expect(again.find('[data-test="assistant-panel"]').exists()).toBe(false)
    await again.find('[data-test="assistant-toggle"]').trigger('click')
    expect(again.find('[data-test="quick-start"]').exists()).toBe(true)
    again.unmount()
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
    // 回答要留在對話區：外框的樣式不能套到回答那一則上
    const answer = wrapper.find('[data-test="turn-assistant"]')
    expect(wrapper.find('[data-test="assistant-panel"]').element.contains(answer.element)).toBe(true)
    expect(wrapper.find('[data-test="assistant"]').classes().some((c) => answer.classes().includes(c))).toBe(false)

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
    expect(calm.find('[data-test="assistant-badge"]').classes()).not.toContain('fresh')
    calm.unmount()

    server.alerts.unshift(gone)               // 同一台又壞了
    const back = await mountIt()
    expect(back.find('[data-test="assistant-badge"]').classes()).toContain('fresh')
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

  it('recomputes right after the user changes something instead of waiting for the next poll', async () => {
    vi.useFakeTimers()
    try {
      api.get.mockResolvedValue({ data: { alerts: [], steps: [], ai_enabled: false } })
      const wrapper = mount(Assistant, { props: { maintenanceId: MID } })
      await flushPromises()
      api.get.mockClear()
      window.dispatchEvent(new CustomEvent('data-changed'))
      window.dispatchEvent(new CustomEvent('data-changed'))   // 連續幾次只問一次
      vi.advanceTimersByTime(500)
      await flushPromises()
      expect(api.get).toHaveBeenCalledTimes(1)
      expect(api.get).toHaveBeenCalledWith(`/assistant/${MID}`, { params: { fresh: true } })
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('takes a suggestion for the developers and says where client notes go', async () => {
    api.post.mockResolvedValue({ data: { status: 'ok' } })
    const wrapper = await mountIt()
    await wrapper.find('[data-test="assistant-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="note-tip"]').text()).toContain('備註')

    await wrapper.find('[data-test="suggest-open"]').trigger('click')
    expect(wrapper.find('[data-test="suggest-send"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="suggest-input"]').setValue('表格想要可以排序')
    await wrapper.find('[data-test="suggest"] form').trigger('submit')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith('/assistant/feedback', expect.objectContaining({
      text: '表格想要可以排序', maintenance_id: MID,
    }))
    expect(wrapper.find('[data-test="suggest-open"]').text()).toContain('收到了')
    wrapper.unmount()
  })
})
