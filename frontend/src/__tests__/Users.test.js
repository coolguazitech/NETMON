import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

// Mock the api module — define inline to avoid hoisting issues
vi.mock('@/utils/api', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({ data: {} }),
    put: vi.fn().mockResolvedValue({ data: {} }),
    delete: vi.fn().mockResolvedValue({ data: {} }),
  },
  downloadFile: vi.fn(),
}))

vi.mock('@/utils/auth', () => ({
  canWrite: ref(true),
  isRoot: ref(true),
  currentUser: ref({ id: 1, display_name: 'Root', role: 'ROOT' }),
  isAuthenticated: ref(true),
  hasPermission: vi.fn(() => true),
}))

vi.mock('@/composables/useToast', () => ({
  useToast: () => ({
    showMessage: vi.fn(),
    closeMessage: vi.fn(),
    showConfirm: vi.fn().mockResolvedValue(true),
    handleConfirm: vi.fn(),
    cancelConfirm: vi.fn(),
    messageModal: ref({ visible: false }),
    confirmModal: ref({ visible: false }),
  }),
}))

vi.mock('@/composables/usePendingUsersBadge', () => ({
  usePendingUsersBadge: () => ({
    pendingCount: ref(0),
    refreshPending: vi.fn(),
  }),
}))

vi.mock('dayjs', () => {
  const dayjs = (val) => ({
    local: () => ({
      format: () => '2026-01-01 12:00',
    }),
  })
  dayjs.extend = vi.fn()
  dayjs.utc = (val) => ({
    local: () => ({
      format: () => '2026-01-01 12:00',
    }),
  })
  return { default: dayjs }
})

vi.mock('dayjs/plugin/utc', () => ({ default: {} }))

import Users from '../views/Users.vue'
import api from '@/utils/api'

describe('Users', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.get.mockImplementation((url) => {
      if (url === '/users') return Promise.resolve({ data: [] })
      if (url === '/users/roles/available') return Promise.resolve({ data: [
        { value: 'ROOT', label: 'ROOT', description: 'Admin' },
        { value: 'PM', label: 'PM', description: 'Project Manager' },
        { value: 'GUEST', label: 'GUEST', description: 'Guest' },
      ] })
      if (url === '/maintenance') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: {} })
    })
  })

  const createWrapper = () => mount(Users, {
    global: {
      stubs: {
        Transition: false,
      },
    },
  })

  it('renders page title', async () => {
    const wrapper = createWrapper()
    await flushPromises()
    expect(wrapper.find('h1').text()).toContain('使用者管理')
  })

  it('renders create user button', async () => {
    const wrapper = createWrapper()
    await flushPromises()
    const addButton = wrapper.findAll('button').find(b => b.text().includes('新增使用者'))
    expect(addButton).toBeTruthy()
    expect(addButton.text()).toContain('新增使用者')
  })

  it('renders users table headers', async () => {
    const wrapper = createWrapper()
    await flushPromises()
    const html = wrapper.html()
    expect(html).toContain('帳號')
    expect(html).toContain('顯示名稱')
    expect(html).toContain('Email')
    expect(html).toContain('角色')
  })

  it('shows pending users section when inactive users exist', async () => {
    api.get.mockImplementation((url) => {
      if (url === '/users') return Promise.resolve({ data: [
        { id: 1, username: 'active1', display_name: 'Active', role: 'PM', is_active: true, maintenance_id: 'M1' },
        { id: 2, username: 'pending1', display_name: 'Pending', role: 'GUEST', is_active: false, maintenance_id: 'M2' },
      ] })
      if (url === '/users/roles/available') return Promise.resolve({ data: [
        { value: 'ROOT', label: 'ROOT', description: 'Admin' },
        { value: 'PM', label: 'PM', description: 'PM' },
        { value: 'GUEST', label: 'GUEST', description: 'Guest' },
      ] })
      if (url === '/maintenance') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: {} })
    })

    const wrapper = createWrapper()
    await flushPromises()

    const html = wrapper.html()
    expect(html).toContain('已停用')
    expect(html).toContain('pending1')
  })

  it('shows empty state when no users', async () => {
    const wrapper = createWrapper()
    await flushPromises()
    expect(wrapper.html()).toContain('尚無使用者資料')
  })

  it('displays active users in the list', async () => {
    api.get.mockImplementation((url) => {
      if (url === '/users') return Promise.resolve({ data: [
        { id: 1, username: 'admin', display_name: 'Admin User', role: 'ROOT', email: 'admin@test.com', is_active: true, maintenance_id: null },
      ] })
      if (url === '/users/roles/available') return Promise.resolve({ data: [] })
      if (url === '/maintenance') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: {} })
    })

    const wrapper = createWrapper()
    await flushPromises()

    const html = wrapper.html()
    expect(html).toContain('admin')
    expect(html).toContain('Admin User')
  })

  describe('規則', () => {
    const people = [
      { id: 1, username: 'root', display_name: 'Root', role: 'ROOT', is_active: true, maintenance_id: null },
      { id: 2, username: 'amy', display_name: 'Amy', role: 'PM', is_active: true, maintenance_id: 'M1' },
      { id: 3, username: 'boss2', display_name: 'Boss2', role: 'ROOT', is_active: true, maintenance_id: null },
    ]
    const roles = [
      { value: 'ROOT', label: '管理員', description: '' },
      { value: 'PM', label: '專案負責人', description: '' },
      { value: 'GUEST', label: '訪客', description: '' },
    ]

    beforeEach(() => {
      api.get.mockImplementation((url) => {
        if (url === '/users') return Promise.resolve({ data: structuredClone(people) })
        if (url === '/users/roles/available') return Promise.resolve({ data: roles })
        if (url === '/maintenance') return Promise.resolve({ data: [{ id: 'M1', name: 'M1' }, { id: 'M2', name: 'M2' }] })
        return Promise.resolve({ data: {} })
      })
    })

    it('offers delete for everyone but yourself, other roots included', async () => {
      const wrapper = createWrapper()
      await flushPromises()
      expect(wrapper.find('[data-test="delete-root"]').exists()).toBe(false)
      expect(wrapper.find('[data-test="delete-amy"]').exists()).toBe(true)
      expect(wrapper.find('[data-test="delete-boss2"]').exists()).toBe(true)
    })

    it('sends the role the server understands and needs a real password for a new account', async () => {
      const wrapper = createWrapper()
      await flushPromises()
      await wrapper.findAll('button').find((b) => b.text().includes('新增使用者')).trigger('click')
      await flushPromises()

      expect(wrapper.find('[data-test="user-role"]').element.value).toBe('PM')
      const inputs = wrapper.findAll('form input')
      await inputs[0].setValue('newbie')
      await wrapper.find('[data-test="user-password"]').setValue('short')
      await inputs[2].setValue('Newbie')
      await wrapper.find('[data-test="user-maintenance"]').setValue('M1')
      expect(wrapper.find('[data-test="user-save"]').attributes('disabled')).toBeDefined()

      await wrapper.find('[data-test="user-password"]').setValue('long-enough')
      await wrapper.find('[data-test="user-role"]').setValue('PM')
      expect(wrapper.find('[data-test="user-save"]').attributes('disabled')).toBeUndefined()
      await wrapper.find('form').trigger('submit')
      await flushPromises()

      // M1 已經有一位專案負責人（amy）也照樣可以再加
      expect(api.post).toHaveBeenCalledWith('/users', expect.objectContaining({
        username: 'newbie', password: 'long-enough', role: 'PM', maintenance_id: 'M1',
      }))
    })

    it('does not let a project owner be moved to another project', async () => {
      const wrapper = createWrapper()
      await flushPromises()
      await wrapper.find('[data-test="edit-amy"]').trigger('click')
      await flushPromises()
      const project = wrapper.find('[data-test="user-maintenance"]')
      expect(project.attributes('disabled')).toBeDefined()
      expect(project.attributes('title')).toContain('不能換專案')
      // 也不能升成管理員
      const role = wrapper.find('[data-test="user-role"]')
      expect(role.attributes('disabled')).toBeDefined()
      expect(role.attributes('title')).toContain('不能改成管理員')
    })

    it('lets root change someone else\'s role and maintenance, but not their own', async () => {
      const wrapper = createWrapper()
      await flushPromises()
      await wrapper.find('[data-test="edit-boss2"]').trigger('click')
      await flushPromises()
      await wrapper.find('[data-test="user-role"]').setValue('PM')
      await wrapper.find('[data-test="user-maintenance"]').setValue('M2')
      await wrapper.find('form').trigger('submit')
      await flushPromises()
      expect(api.put).toHaveBeenCalledWith('/users/3', expect.objectContaining({
        role: 'PM', maintenance_id: 'M2', is_active: true,
      }))

      await wrapper.find('[data-test="edit-root"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-test="user-role"]').attributes('disabled')).toBeDefined()
      await wrapper.find('form').trigger('submit')
      await flushPromises()
      const [, payload] = api.put.mock.calls.at(-1)
      expect(payload.role).toBeUndefined()
      expect(payload.is_active).toBeUndefined()
    })

    it('refuses a reset password that is too short', async () => {
      const wrapper = createWrapper()
      await flushPromises()
      await wrapper.findAll('button[title="重設密碼"]')[1].trigger('click')
      await wrapper.find('[data-test="reset-password"]').setValue('short')
      expect(wrapper.find('[data-test="reset-submit"]').attributes('disabled')).toBeDefined()
      await wrapper.find('[data-test="reset-password"]').setValue('long-enough')
      await wrapper.find('[data-test="reset-submit"]').trigger('click')
      await flushPromises()
      expect(api.post).toHaveBeenCalledWith('/users/2/reset-password', { new_password: 'long-enough' })
    })
  })
})
