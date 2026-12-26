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
        MealStatus: true, Assistant: true, MeteorShower: true, ToastContainer: true,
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
    { id: 'M-1', name: '年度歲修', is_active: false, created_at: '2026-12-01T00:00:00', active_seconds: 0 },
    { id: 'M-2', name: null, is_active: true, created_at: '2026-12-02T00:00:00', active_seconds: 60 },
  ]
  api.get.mockImplementation(async () => ({ data: structuredClone(server) }))
  api.patch.mockImplementation(async (url) => {
    const m = server.find((x) => url.includes(`/${x.id}/`))
    m.is_active = !m.is_active
    return { data: m }
  })
})

describe('App — 歲修', () => {
  it('warns on every page while the selected maintenance is paused, and root can start it there', async () => {
    const wrapper = await mountApp()
    const banner = wrapper.find('[data-test="paused-banner"]')
    expect(banner.text()).toContain('這場歲修已暫停')

    await wrapper.find('[data-test="paused-activate"]').trigger('click')
    await flushPromises()
    expect(api.patch).toHaveBeenCalledWith('/maintenance/M-1/toggle-active')
    expect(wrapper.find('[data-test="paused-banner"]').exists()).toBe(false)
  })

  it('shows no warning for an active maintenance, and no button to people who cannot start it', async () => {
    localStorage.setItem('selectedMaintenanceId', 'M-2')
    const active = await mountApp()
    expect(active.find('[data-test="paused-banner"]').exists()).toBe(false)

    isRoot.value = false
    localStorage.setItem('selectedMaintenanceId', 'M-1')
    const guest = await mountApp()
    expect(guest.find('[data-test="paused-banner"]').text()).toContain('要啟用請找管理員')
    expect(guest.find('[data-test="paused-activate"]').exists()).toBe(false)
  })

  it('selects a maintenance as soon as it is created', async () => {
    localStorage.setItem('selectedMaintenanceId', 'M-2')
    const wrapper = await mountApp()
    await wrapper.find('button[title="管理歲修"]').trigger('click')
    server.unshift({ id: 'NEW', name: null, is_active: false, created_at: '2026-12-20T00:00:00', active_seconds: 0 })
    wrapper.findComponent('[data-test="manager-stub"]').vm.$emit('created', 'NEW')
    await flushPromises()

    expect(wrapper.find('select').element.value).toBe('NEW')
    expect(localStorage.getItem('selectedMaintenanceId')).toBe('NEW')
    expect(wrapper.find('[data-test="paused-banner"]').exists()).toBe(true)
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
