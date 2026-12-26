import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import MealStatus from '../components/MealStatus.vue'

// Mock the api module
vi.mock('@/utils/api', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: { zones: [] } }),
    put: vi.fn().mockResolvedValue({ data: {} }),
  },
}))

// Mock auth module
vi.mock('@/utils/auth', () => ({
  canWrite: ref(true),
}))

describe('MealStatus', () => {
  const createWrapper = (maintenanceId = 'TEST-001', open = true) => {
    // 預設是收起來的小圖示；大部分測試看展開後的內容
    localStorage.setItem('mealWidgetOpen', open ? '1' : '0')
    return mount(MealStatus, {
      global: {
        provide: {
          maintenanceId: ref(maintenanceId),
        },
      },
    })
  }

  it('renders three zones', () => {
    const wrapper = createWrapper()
    const zones = wrapper.findAll('.zone-item')
    expect(zones.length).toBe(3)
  })

  it('renders zone labels', () => {
    const wrapper = createWrapper()
    const labels = wrapper.findAll('.zone-label')
    const texts = labels.map(l => l.text())
    expect(texts).toContain('竹')
    expect(texts).toContain('中')
    expect(texts).toContain('南')
  })

  it('renders bento icon', () => {
    const wrapper = createWrapper()
    expect(wrapper.find('.bento-icon').text()).toContain('🍱')
  })

  it('renders title', () => {
    const wrapper = createWrapper()
    expect(wrapper.find('.title').text()).toContain('便當')
  })

  it('starts with all lights gray', () => {
    const wrapper = createWrapper()
    const lights = wrapper.findAll('.light-gray')
    expect(lights.length).toBe(3)
  })

  it('stays out of the way as a small icon until opened, and remembers the choice', async () => {
    const wrapper = createWrapper('TEST-001', false)
    expect(wrapper.findAll('.zone-item').length).toBe(0)

    await wrapper.find('[data-test="meal-open"]').trigger('click')
    expect(wrapper.findAll('.zone-item').length).toBe(3)
    expect(localStorage.getItem('mealWidgetOpen')).toBe('1')

    await wrapper.find('[data-test="meal-close"]').trigger('click')
    expect(wrapper.find('[data-test="meal-open"]').exists()).toBe(true)
    expect(localStorage.getItem('mealWidgetOpen')).toBe('0')
  })
})
