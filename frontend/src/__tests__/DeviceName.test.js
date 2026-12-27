import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import DeviceName from '../components/DeviceName.vue'

describe('DeviceName', () => {
  it('is plain text unless the device is in the inventory', () => {
    const wrapper = mount(DeviceName, { props: { name: 'sw-1' } })
    expect(wrapper.find('[data-test="name-link"]').exists()).toBe(false)
  })

  it('jumps to the device when clicked, but selecting text does not jump', async () => {
    const opened = vi.fn()
    window.addEventListener('open-device', (e) => opened(e.detail))
    const wrapper = mount(DeviceName, { props: { name: 'sw-1', link: true } })

    const selection = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'sw' })
    await wrapper.find('[data-test="name-link"]').trigger('click')
    expect(opened).not.toHaveBeenCalled()
    selection.mockReturnValue({ toString: () => '' })

    await wrapper.find('[data-test="name-link"]').trigger('click')
    expect(opened).toHaveBeenCalledWith('sw-1')
    selection.mockRestore()
  })
})
