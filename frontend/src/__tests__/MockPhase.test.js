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

describe('模擬資料的標示', () => {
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

  it('only says the data is simulated; there is no before / after switch', async () => {
    const wrapper = await open({ enabled: true, phase: 'before', can_switch: true })
    expect(find(wrapper, 'mock-phase').text()).toBe('模擬資料')
    expect(find(wrapper, 'mock-after').exists()).toBe(false)
    expect(api.put).not.toHaveBeenCalled()
  })
})
