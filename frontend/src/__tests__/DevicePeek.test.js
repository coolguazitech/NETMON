import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const route = { path: '/clients' }
vi.mock('vue-router', () => ({ useRoute: () => route }))
vi.mock('@/utils/api', () => ({ default: { get: vi.fn() } }))

import api from '@/utils/api'
import DevicePeek from '../components/DevicePeek.vue'

const device = { id: 7, hostname: 'sw-1', ip_address: '10.0.0.1', probe_status: 'ok', vendor: 'HPE', model: 'X', is_gateway: true }
const stubs = { teleport: true, DeviceDetail: { template: '<div data-test="detail-stub" />' }, RouterLink: { template: '<a><slot /></a>' } }
const open = (name) => window.dispatchEvent(new CustomEvent('open-device', { detail: name }))

describe('DevicePeek', () => {
  beforeEach(() => {
    route.path = '/clients'
    api.get.mockImplementation((url) => Promise.resolve({
      data: url.endsWith('/summary') ? { 7: { version: 'v1' } } : { devices: [device] },
    }))
  })

  it('opens the device in place when its name is clicked on another page, and Esc closes only this', async () => {
    const wrapper = mount(DevicePeek, { props: { maintenanceId: 'M' }, global: { stubs } })
    expect(wrapper.find('[data-test="device-peek"]').exists()).toBe(false)

    open('SW-1')
    await flushPromises()
    expect(wrapper.find('[data-test="peek-basics"]').text()).toContain('10.0.0.1')
    expect(wrapper.find('[data-test="peek-basics"]').text()).toContain('HPE')
    expect(wrapper.find('[data-test="detail-stub"]').exists()).toBe(true)

    const behind = vi.fn()
    window.addEventListener('keydown', behind)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[data-test="device-peek"]').exists()).toBe(false)
    expect(behind).not.toHaveBeenCalled()
    window.removeEventListener('keydown', behind)
    wrapper.unmount()
  })

  it('says so when the device is not in the list, and stays out of the way on the devices page', async () => {
    const wrapper = mount(DevicePeek, { props: { maintenanceId: 'M' }, global: { stubs } })
    open('nope')
    await flushPromises()
    expect(wrapper.find('[data-test="peek-missing"]').text()).toContain('nope')
    await wrapper.find('[data-test="peek-close"]').trigger('click')

    route.path = '/inventory'
    open('sw-1')
    await flushPromises()
    expect(wrapper.find('[data-test="device-peek"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
