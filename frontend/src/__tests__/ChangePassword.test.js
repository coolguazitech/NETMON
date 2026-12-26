import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/auth', () => ({ changePassword: vi.fn() }))

import ChangePassword from '../components/ChangePassword.vue'
import { changePassword } from '@/utils/auth'

async function fill(wrapper, current, next, again = next) {
  await wrapper.find('[data-test="current-password"]').setValue(current)
  await wrapper.find('[data-test="new-password"]').setValue(next)
  await wrapper.find('[data-test="new-password-again"]').setValue(again)
}

beforeEach(() => {
  vi.clearAllMocks()
  changePassword.mockResolvedValue({ ok: true })
})

describe('變更密碼', () => {
  it('holds the button until the new password is long enough, different and typed twice the same', async () => {
    const wrapper = mount(ChangePassword)
    const submit = () => wrapper.find('[data-test="password-submit"]')

    await fill(wrapper, 'old-password', 'short')
    expect(wrapper.find('[data-test="password-problem"]').text()).toBe('新密碼至少要 8 個字元')
    expect(submit().attributes('disabled')).toBeDefined()

    await fill(wrapper, 'old-password', 'old-password')
    expect(wrapper.find('[data-test="password-problem"]').text()).toBe('新密碼不能和目前的一樣')

    await fill(wrapper, 'old-password', 'brand-new-pw', 'brand-new-px')
    expect(wrapper.find('[data-test="password-problem"]').text()).toBe('兩次輸入的新密碼不一樣')
    expect(submit().attributes('disabled')).toBeDefined()

    await fill(wrapper, 'old-password', 'brand-new-pw')
    expect(submit().attributes('disabled')).toBeUndefined()
  })

  it('changes the password and says so', async () => {
    const wrapper = mount(ChangePassword)
    await fill(wrapper, 'old-password', 'brand-new-pw')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(changePassword).toHaveBeenCalledWith('old-password', 'brand-new-pw')
    expect(wrapper.find('[data-test="password-done"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="password-submit"]').exists()).toBe(false)
    await wrapper.find('[data-test="password-cancel"]').trigger('click')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('shows why the server refused', async () => {
    changePassword.mockResolvedValueOnce({ ok: false, error: '目前的密碼不對' })
    const wrapper = mount(ChangePassword)
    await fill(wrapper, 'wrong-one', 'brand-new-pw')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-test="password-error"]').text()).toBe('目前的密碼不對')
    expect(wrapper.find('[data-test="password-done"]').exists()).toBe(false)
  })

  it('cannot be dismissed when the factory password is still in use', async () => {
    const wrapper = mount(ChangePassword, { props: { forced: true } })
    expect(wrapper.find('[data-test="forced-note"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="password-cancel"]').exists()).toBe(false)
    await wrapper.find('[data-test="change-password"]').trigger('mousedown')
    expect(wrapper.emitted('close')).toBeUndefined()
  })
})
