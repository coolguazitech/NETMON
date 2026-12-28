import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

// Mock vue-router (Login.vue uses useRouter)
vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: vi.fn(),
    currentRoute: ref({ query: {} }),
  }),
}))

// Mock api module
vi.mock('@/utils/api', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ data: [] }),
    post: vi.fn().mockResolvedValue({ data: {} }),
  },
}))

// Mock auth module — define inline, no external variable
vi.mock('@/utils/auth', () => ({
  login: vi.fn(),
  enterAsGuest: vi.fn(async () => ({ ok: true })),
  guestName: { value: '' },
}))

import Login from '../views/Login.vue'
import api from '@/utils/api'
import { login as mockLogin, enterAsGuest } from '@/utils/auth'

describe('Login', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // Default: loadMaintenances returns a list
    api.get.mockResolvedValue({
      data: [
        { id: 'MAINT-001', name: '2026 Spring Maintenance' },
        { id: 'MAINT-002', name: '2026 Fall Maintenance' },
      ],
    })
  })

  const createWrapper = () => {
    return mount(Login, {
      global: {
        stubs: {
          Transition: false,
        },
      },
    })
  }

  it('lets Ora pull a random face now and then when idle, then go back', async () => {
    vi.useFakeTimers()
    const random = vi.spyOn(Math, 'random').mockReturnValue(0.5)
    const wrapper = createWrapper()
    const ora = () => wrapper.find('[data-test="login-mascot"]').attributes('data-mood')
    expect(ora()).toBeUndefined()
    await vi.advanceTimersByTimeAsync(25000)
    await wrapper.vm.$nextTick()
    const first = ora()
    expect(['happy', 'worried', 'thinking', 'wow']).toContain(first)
    await vi.advanceTimersByTimeAsync(3500)
    await wrapper.vm.$nextTick()
    expect(ora()).toBeUndefined()
    // 下一次不會連續出同一個
    await vi.advanceTimersByTimeAsync(25000)
    await wrapper.vm.$nextTick()
    expect(ora()).toBeTruthy()
    expect(ora()).not.toBe(first)
    wrapper.unmount()
    random.mockRestore()
    vi.useRealTimers()
  })

  it('renders login form with username and password inputs', async () => {
    const wrapper = createWrapper()
    await flushPromises()

    const inputs = wrapper.findAll('input')
    // Login tab has username + password inputs
    expect(inputs.length).toBeGreaterThanOrEqual(2)

    const usernameInput = inputs.find(i => i.attributes('placeholder') === '請輸入帳號')
    const passwordInput = inputs.find(i => i.attributes('placeholder') === '請輸入密碼')
    expect(usernameInput).toBeTruthy()
    expect(passwordInput).toBeTruthy()
  })

  it('shows password toggle button', async () => {
    const wrapper = createWrapper()
    await flushPromises()

    // The password toggle button is a button with tabindex="-1"
    const toggleBtn = wrapper.find('button[tabindex="-1"]')
    expect(toggleBtn.exists()).toBe(true)

    // Initially password is hidden (type="password")
    const passwordInput = wrapper.find('input[placeholder="請輸入密碼"]')
    expect(passwordInput.attributes('type')).toBe('password')

    // Click toggle to show password
    await toggleBtn.trigger('click')
    expect(passwordInput.attributes('type')).toBe('text')
  })

  it('login button is present', async () => {
    const wrapper = createWrapper()
    await flushPromises()

    const submitBtn = wrapper.find('button[type="submit"]')
    expect(submitBtn.exists()).toBe(true)
    expect(submitBtn.text()).toContain('登入')
  })

  it('calls login from auth.js when form is submitted', async () => {
    mockLogin.mockResolvedValue({ ok: true })

    const wrapper = createWrapper()
    await flushPromises()

    // Fill in the login form
    const usernameInput = wrapper.find('input[placeholder="請輸入帳號"]')
    const passwordInput = wrapper.find('input[placeholder="請輸入密碼"]')
    await usernameInput.setValue('testuser')
    await passwordInput.setValue('testpass')

    // Submit the form
    const form = wrapper.find('form')
    await form.trigger('submit.prevent')
    await flushPromises()

    expect(mockLogin).toHaveBeenCalledWith('testuser', 'testpass')
  })

  it('greets with a happy Ora for a moment before going in', async () => {
    vi.useFakeTimers()
    try {
      mockLogin.mockResolvedValue({ ok: true })
      const wrapper = createWrapper()
      await flushPromises()
      expect(wrapper.find('[data-test="welcome"]').exists()).toBe(false)

      await wrapper.find('input[placeholder="請輸入帳號"]').setValue('amy')
      await wrapper.find('input[placeholder="請輸入密碼"]').setValue('secret')
      await wrapper.find('form').trigger('submit.prevent')
      await flushPromises()

      expect(wrapper.find('[data-test="welcome"]').text()).toContain('amy')
      expect(wrapper.find('[data-test="welcome-mascot"]').attributes('data-mood')).toBe('happy')
      expect(wrapper.find('[data-test="login-mascot"]').attributes('data-mood')).toBe('happy')

      // 登入失敗不會有過場
      await vi.advanceTimersByTimeAsync(2000)
      mockLogin.mockResolvedValue({ ok: false, error: '帳號或密碼錯誤' })
      const failed = createWrapper()
      await failed.find('input[placeholder="請輸入帳號"]').setValue('amy')
      await failed.find('input[placeholder="請輸入密碼"]').setValue('wrong')
      await failed.find('form').trigger('submit.prevent')
      await flushPromises()
      expect(failed.find('[data-test="welcome"]').exists()).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('lets a visitor in without an account, and has no registration form any more', async () => {
    const wrapper = createWrapper()
    await flushPromises()

    expect(wrapper.text()).not.toContain('訪客註冊')
    expect(wrapper.find('select').exists()).toBe(false)
    // 沒取名字不能進：寫備註時才知道是誰
    expect(wrapper.find('[data-test="enter-guest"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="guest-form"]').trigger('submit')
    expect(enterAsGuest).not.toHaveBeenCalled()
    await wrapper.find('[data-test="guest-name"]').setValue('小明')
    // 名字已經有人用：留在這頁，出錯的那一格標紅
    enterAsGuest.mockResolvedValueOnce({ ok: false, error: '「小明」已經有人用了，換一個名字' })
    await wrapper.find('[data-test="guest-form"]').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-test="guest-error"]').text()).toContain('已經有人用了')
    expect(wrapper.find('[data-test="guest-name"]').classes()).toContain('bad')

    await wrapper.find('[data-test="guest-name"]').setValue('小明2')
    expect(wrapper.find('[data-test="guest-error"]').exists()).toBe(false)
    await wrapper.find('[data-test="guest-form"]').trigger('submit')
    await flushPromises()
    expect(enterAsGuest).toHaveBeenLastCalledWith('小明2')
    expect(mockLogin).not.toHaveBeenCalled()
  })
})
