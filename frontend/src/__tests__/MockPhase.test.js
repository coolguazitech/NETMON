import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({ default: { get: vi.fn(), put: vi.fn() } }))

import MockPhase from '../components/MockPhase.vue'
import api from '@/utils/api'

const find = (wrapper, name) => wrapper.find(`[data-test="${name}"]`)
async function open(data) {
  api.get.mockResolvedValue({ data })
  const wrapper = mount(MockPhase)
  await flushPromises()
  return wrapper
}

beforeEach(() => vi.clearAllMocks())

describe('模擬資料的歲修前 / 歲修後', () => {
  it('is invisible outside mock mode, or when the state cannot be read', async () => {
    expect(find(await open({ enabled: false, phase: null, can_switch: false }), 'mock-phase').exists()).toBe(false)
    api.get.mockRejectedValue(new Error('down'))
    const wrapper = mount(MockPhase)
    await flushPromises()
    expect(find(wrapper, 'mock-phase').exists()).toBe(false)
    api.get.mockResolvedValue(undefined)
    const other = mount(MockPhase)
    await flushPromises()
    expect(find(other, 'mock-phase').exists()).toBe(false)
  })

  it('switches to after and says a new collection is needed', async () => {
    const wrapper = await open({ enabled: true, phase: 'before', can_switch: true })
    expect(find(wrapper, 'mock-before').classes()).toContain('bg-cyan-600')

    api.put.mockResolvedValue({ data: { enabled: true, phase: 'after', can_switch: true } })
    await find(wrapper, 'mock-after').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith('/settings/mock', { phase: 'after' })
    expect(find(wrapper, 'mock-after').classes()).toContain('bg-cyan-600')
    expect(find(wrapper, 'mock-note').text()).toContain('撈取全部')

    // 已經在這一邊：再按不會重送
    await find(wrapper, 'mock-after').trigger('click')
    expect(api.put).toHaveBeenCalledTimes(1)
  })

  it('shows the phase to everyone but only the administrator can switch', async () => {
    const wrapper = await open({ enabled: true, phase: 'after', can_switch: false })
    expect(find(wrapper, 'mock-before').attributes('disabled')).toBeDefined()
    await find(wrapper, 'mock-before').trigger('click')
    expect(api.put).not.toHaveBeenCalled()
  })

  it('says why when switching fails', async () => {
    const wrapper = await open({ enabled: true, phase: 'before', can_switch: true })
    api.put.mockRejectedValue({ response: { data: { detail: '現在不是模擬模式，沒有情境可以切換' } } })
    await find(wrapper, 'mock-after').trigger('click')
    await flushPromises()
    expect(find(wrapper, 'mock-note').text()).toBe('現在不是模擬模式，沒有情境可以切換')
    expect(find(wrapper, 'mock-before').classes()).toContain('bg-cyan-600')
  })
})
