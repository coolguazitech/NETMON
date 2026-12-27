import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import TrendChart from '../components/TrendChart.vue'
import Sparkline from '../components/Sparkline.vue'

const point = (minute, extra = {}) => ({
  at: `2026-12-20T02:${String(minute).padStart(2, '0')}:00`,
  client_rate: 100, client_fail: 0, client_pending: 0, client_total: 10,
  device_rate: 100, device_fail: 0, device_pending: 0, device_total: 20, ...extra,
})

describe('TrendChart', () => {
  it('says there is nothing yet instead of drawing empty bars', () => {
    const wrapper = mount(TrendChart, { props: { points: [] } })
    expect(wrapper.find('[data-test="trend-empty"]').text()).toContain('—')
    expect(wrapper.find('[data-test="trend-empty"]').text()).toContain('每 10 分鐘記一次')
    expect(wrapper.find('[data-test="trend-lane-client"]').exists()).toBe(false)
  })

  it('draws one column per record for clients and devices, split by how many passed', () => {
    const wrapper = mount(TrendChart, {
      props: {
        points: [
          point(0, { client_total: 0, client_rate: null, device_total: 0, device_rate: null }),
          point(10),
          point(20, { device_pending: 2, device_rate: 90 }),
          point(30, { client_fail: 1, client_rate: 90, device_pending: 2, device_rate: 90 }),
        ],
      },
    })
    const states = (lane) => wrapper.find(`[data-test="trend-lane-${lane}"]`).findAll('i').map((c) => c.classes()[1])
    expect(states('client')).toEqual(['none', 'all-ok', 'all-ok', 'has-bad'])
    expect(states('device')).toEqual(['none', 'all-ok', 'has-warn', 'has-warn'])
    // 1 / 10 不通過：紅色那一段照比例，但再少也看得到
    const last = wrapper.find('[data-test="trend-lane-client"]').findAll('i')[3]
    expect(last.find('.bad').attributes('style')).toContain('height: 10%')
    expect(last.find('.ok').attributes('style')).toContain('height: 90%')
    // 左邊只寫這一排是誰，不寫數字（數字是現在的，跟右邊的歷史無關）
    expect(wrapper.find('[data-test="trend-now-client"]').text()).toBe('客戶端')
    expect(wrapper.find('[data-test="trend-now-device"]').text()).toBe('設備')
  })

  it('shows the numbers of the record under the pointer, and asks for another range', async () => {
    const wrapper = mount(TrendChart, {
      props: { hours: 6, points: [point(0), point(30, { client_fail: 3, client_pending: 1, client_rate: 60 })] },
    })
    const area = wrapper.find('.area')
    area.element.getBoundingClientRect = () => ({ left: 0, top: 0, width: 600, height: 160 })
    expect(wrapper.find('[data-test="trend-tip"]').exists()).toBe(false)
    await area.trigger('mousemove', { clientX: 500 })
    const tip = wrapper.find('[data-test="trend-tip"]').text()
    expect(tip).toContain('6 / 10 通過')
    expect(tip).toContain('通過 3')
    expect(wrapper.find('[data-test="trend-tip"] .ico.warn').exists()).toBe(true)

    expect(wrapper.find('[data-test="range-6"]').attributes('aria-pressed')).toBe('true')
    await wrapper.find('[data-test="range-24"]').trigger('click')
    expect(wrapper.emitted('update:hours')[0]).toEqual([24])
  })

  it('zooms into the stretch the user drags across, and goes back', async () => {
    const wrapper = mount(TrendChart, { props: { points: [0, 10, 20, 30, 40, 50].map((m) => point(m)) } })
    const area = wrapper.find('.area')
    area.element.getBoundingClientRect = () => ({ left: 0, top: 0, width: 600, height: 160 })
    const columns = () => wrapper.find('[data-test="trend-lane-client"]').findAll('i')
    // 六格各 100 寬：從第 2 格拖到第 4 格
    await area.trigger('mousedown', { clientX: 150 })
    await area.trigger('mousemove', { clientX: 350 })
    expect(wrapper.find('[data-test="trend-band"]').exists()).toBe(true)
    await area.trigger('mouseup', { clientX: 350 })
    expect(columns()).toHaveLength(3)
    expect(wrapper.find('[data-test="trend-band"]').exists()).toBe(false)

    await wrapper.find('[data-test="trend-reset"]').trigger('click')
    expect(columns()).toHaveLength(6)

    // 只是點一下不算拖曳
    await area.trigger('mousedown', { clientX: 150 })
    await area.trigger('mouseup', { clientX: 150 })
    expect(wrapper.find('[data-test="trend-reset"]').exists()).toBe(false)
  })
})

describe('Sparkline', () => {
  it('is a dash until there are two values to join', () => {
    expect(mount(Sparkline, { props: { values: [] } }).text()).toBe('—')
    expect(mount(Sparkline, { props: { values: [null, 80] } }).text()).toBe('—')
    const drawn = mount(Sparkline, { props: { values: [80, null, 90, 100] } })
    expect(drawn.find('path').attributes('d').match(/[ML]/g)).toEqual(['M', 'M', 'L'])
  })
})
