import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
  useRoute: () => ({ name: 'Dashboard', path: '/' }),
}))
vi.mock('@/utils/auth', () => ({
  isAuthenticated: ref(true),
  currentUser: ref({ username: 'root', display_name: 'Root', must_change_password: false }),
  isRoot: ref(true),
  isLoggedIn: ref(true),
  guestName: ref(''),
  canWrite: ref(true),
  setCurrentMaintenance: vi.fn(),
  logout: vi.fn(),
}))
vi.mock('@/composables/usePendingUsersBadge', () => ({
  usePendingUsersBadge: () => ({ pendingCount: ref(0) }),
}))

import App from '../App.vue'
import api from '@/utils/api'
import { isRoot, currentUser } from '@/utils/auth'

let server

async function mountApp() {
  const wrapper = mount(App, {
    global: {
      stubs: {
        'router-link': { template: '<a><slot /></a>' },
        'router-view': true,
        Assistant: true, MeteorShower: true, ToastContainer: true,
        ChangePassword: { template: '<div data-test="password-stub" :data-forced="String(forced)" />', props: ['forced'] },
        MaintenanceManager: {
          template: '<div data-test="manager-stub" />', emits: ['created', 'changed', 'close'],
        },
      },
    },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  isRoot.value = true
  currentUser.value = { username: 'root', display_name: 'Root', must_change_password: false }
  globalThis.fetch = vi.fn().mockResolvedValue({ ok: false })
  server = [
    { id: 'M-1', name: '年度專案', is_active: false, created_at: '2026-12-01T00:00:00', active_seconds: 0 },
    { id: 'M-2', name: null, is_active: true, created_at: '2026-12-02T00:00:00', active_seconds: 60 },
  ]
  api.get.mockImplementation(async () => ({ data: structuredClone(server) }))
  api.patch.mockImplementation(async (url) => {
    const m = server.find((x) => url.includes(`/${x.id}/`))
    m.is_active = !m.is_active
    return { data: m }
  })
})

describe('App — 專案', () => {
  it('never shows a paused warning: every maintenance is always running', async () => {
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="paused-banner"]').exists()).toBe(false)
    expect(wrapper.find('select').text()).not.toContain('已暫停')
  })

  it('selects a maintenance as soon as it is created', async () => {
    localStorage.setItem('selectedMaintenanceId', 'M-2')
    const wrapper = await mountApp()
    await wrapper.find('button[title="管理專案"]').trigger('click')
    server.unshift({ id: 'NEW', name: null, is_active: false, created_at: '2026-12-20T00:00:00', active_seconds: 0 })
    wrapper.findComponent('[data-test="manager-stub"]').vm.$emit('created', 'NEW')
    await flushPromises()

    expect(wrapper.find('select').element.value).toBe('NEW')
    expect(localStorage.getItem('selectedMaintenanceId')).toBe('NEW')
  })
})

describe('App — 背景工作', () => {
  const withHealth = (health) => {
    api.get.mockImplementation(async (url) => (
      url === '/health' ? { data: health } : { data: structuredClone(server) }
    ))
  }

  it('says nothing while the background jobs are running', async () => {
    withHealth({ status: 'ok', scheduler_running: true, scheduler_idle_seconds: 12 })
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="background-down"]').exists()).toBe(false)
  })

  it('marks it when the background jobs are not running', async () => {
    withHealth({ status: 'ok', scheduler_running: false, scheduler_idle_seconds: null })
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="background-down"]').exists()).toBe(true)
  })

  it('marks it when the jobs have not moved for minutes', async () => {
    withHealth({ status: 'ok', scheduler_running: true, scheduler_idle_seconds: 900 })
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="background-down"]').exists()).toBe(true)
  })
})

describe('App — 變更密碼', () => {
  it('is reachable from the user menu for everyone', async () => {
    isRoot.value = false
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="password-stub"]').exists()).toBe(false)
    await wrapper.find('.user-menu-container button').trigger('click')
    await wrapper.find('[data-test="open-change-password"]').trigger('click')
    expect(wrapper.find('[data-test="password-stub"]').attributes('data-forced')).toBe('false')
  })

  it('is forced on a root who still uses the factory password, until it is changed', async () => {
    currentUser.value = { username: 'root', display_name: 'Root', must_change_password: true }
    const wrapper = await mountApp()
    expect(wrapper.find('[data-test="password-stub"]').attributes('data-forced')).toBe('true')

    currentUser.value = { ...currentUser.value, must_change_password: false }
    await flushPromises()
    expect(wrapper.find('[data-test="password-stub"]').exists()).toBe(false)
  })
})
