import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({ default: { post: vi.fn() } }))

import LivePing from '../components/LivePing.vue'
import api from '@/utils/api'

const URL = '/clients/MAINT-001/3/ping'

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
})
afterEach(() => vi.useRealTimers())

describe('ping once', () => {
  it('pings once per click and makes you wait 10 seconds before the next one', async () => {
    const answers = ['ok', 'fail']
    api.post.mockImplementation(async () => ({ data: { ping: answers.shift() } }))
    const wrapper = mount(LivePing, { props: { url: URL } })
    const button = () => wrapper.find('[data-test="live-ping-toggle"]')
    const lights = () => wrapper.findAll('[data-test="live-ping-lights"] .dot')
      .map((d) => d.classes().find((c) => ['ok', 'fail', 'none'].includes(c)))

    // 沒點就不 Ping
    expect(button().text()).toBe('Ping 一下')
    vi.advanceTimersByTime(30000)
    expect(api.post).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="live-ping-lights"]').exists()).toBe(false)

    await button().trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(api.post).toHaveBeenCalledWith(URL)
    expect(lights()).toEqual(['ok'])
    // 冷卻中：按鈕按不下去，放著也不會自己再 Ping
    expect(button().attributes('disabled')).toBeDefined()
    expect(button().text()).toBe('Ping 一下（10）')
    await button().trigger('click')
    vi.advanceTimersByTime(9000)
    await flushPromises()
    expect(button().text()).toBe('Ping 一下（1）')
    expect(api.post).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(1000)
    await flushPromises()
    expect(button().attributes('disabled')).toBeUndefined()
    vi.advanceTimersByTime(600000) // 忘了關也沒關係：沒有東西在跑
    expect(api.post).toHaveBeenCalledTimes(1)

    await button().trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledTimes(2)
    expect(lights()).toEqual(['ok', 'fail'])
    expect(wrapper.find('[data-test="live-ping-lights"]').text()).toBe('不通')
  })

  it('counts a ping that could not be sent as no result, and starts clean on another target', async () => {
    api.post.mockRejectedValue(new Error('down'))
    const wrapper = mount(LivePing, { props: { url: URL } })
    await wrapper.find('[data-test="live-ping-toggle"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="live-ping-lights"] .dot').classes()).toContain('none')

    // 換了一個對象：燈號清掉，不用等冷卻
    await wrapper.setProps({ url: '/clients/MAINT-001/4/ping' })
    expect(wrapper.find('[data-test="live-ping-toggle"]').text()).toBe('Ping 一下')
    expect(wrapper.find('[data-test="live-ping-lights"]').exists()).toBe(false)
    await wrapper.find('[data-test="live-ping-toggle"]').trigger('click')
    expect(api.post).toHaveBeenCalledTimes(2)
    expect(api.post).toHaveBeenLastCalledWith('/clients/MAINT-001/4/ping')
    wrapper.unmount()
    vi.advanceTimersByTime(30000)
    expect(api.post).toHaveBeenCalledTimes(2)
  })
})
