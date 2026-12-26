import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import MaintenanceManager from '../components/MaintenanceManager.vue'
import api from '@/utils/api'

const list = () => [
  { id: 'M-1', name: '年度歲修', is_active: true, created_at: '2026-12-01T00:00:00', active_seconds: 97200 },
  { id: 'M-2', name: null, is_active: false, created_at: '2026-12-10T00:00:00', active_seconds: 0 },
]

function mountManager() {
  return mount(MaintenanceManager, { props: { list: list(), selectedId: 'M-1' } })
}

beforeEach(() => {
  vi.clearAllMocks()
  api.post.mockResolvedValue({ data: {} })
  api.patch.mockResolvedValue({ data: {} })
  api.delete.mockResolvedValue({ data: {} })
  api.get.mockResolvedValue({ data: { devices: 8, clients: 120, users: 3, contacts: 45 } })
})

describe('歲修管理', () => {
  it('shows how long each maintenance has been active, with no countdown', () => {
    const wrapper = mountManager()
    expect(wrapper.find('[data-test="active-M-1"]').text()).toBe('1 天 3 小時')
    expect(wrapper.find('[data-test="active-M-2"]').text()).toBe('還沒啟用過')
    expect(wrapper.find('[data-test="toggle-M-1"]').text()).toBe('啟用中')
    expect(wrapper.find('[data-test="toggle-M-2"]').text()).toBe('已暫停')
    expect(wrapper.text()).not.toContain('剩餘')
    expect(wrapper.text()).not.toContain('到期')
  })

  it('refuses an ID that would break links before asking the server', async () => {
    const wrapper = mountManager()
    await wrapper.find('[data-test="new-id"]').setValue('2026/Q1')
    expect(wrapper.find('[data-test="new-id-problem"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="new-submit"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="new-id"]').trigger('keydown.enter')
    expect(api.post).not.toHaveBeenCalled()
  })

  it('creates, selects the new one and says what to do next', async () => {
    const wrapper = mountManager()
    await wrapper.find('[data-test="new-id"]').setValue(' 2026Q1 ')
    await wrapper.find('[data-test="new-name"]').setValue('春季歲修')
    await wrapper.find('[data-test="new-submit"]').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith('/maintenance', { id: '2026Q1', name: '春季歲修' })
    expect(wrapper.emitted('created')).toEqual([['2026Q1']])
    expect(wrapper.find('[data-test="created-hint"]').text()).toContain('到「設備」頁加入設備')
    expect(wrapper.find('[data-test="new-id"]').element.value).toBe('')
  })

  it('shows the reason on the page when the server refuses', async () => {
    api.post.mockRejectedValueOnce({ response: { data: { detail: '這個歲修 ID 已經有了' } } })
    const wrapper = mountManager()
    await wrapper.find('[data-test="new-id"]').setValue('M-1')
    await wrapper.find('[data-test="new-submit"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="manager-error"]').text()).toBe('建立失敗：這個歲修 ID 已經有了')
    expect(wrapper.emitted('created')).toBeUndefined()
  })

  it('toggles and asks for the list again', async () => {
    const wrapper = mountManager()
    await wrapper.find('[data-test="toggle-M-2"]').trigger('click')
    await flushPromises()
    expect(api.patch).toHaveBeenCalledWith('/maintenance/M-2/toggle-active')
    expect(wrapper.emitted('changed')).toHaveLength(1)
  })

  it('says exactly what a delete takes with it, accounts included, and needs the ID typed', async () => {
    const wrapper = mountManager()
    await wrapper.find('[data-test="delete-M-1"]').trigger('click')
    await flushPromises()

    expect(api.get).toHaveBeenCalledWith('/maintenance/M-1/delete-preview')
    const preview = wrapper.find('[data-test="delete-preview"]').text()
    expect(preview).toContain('8 台設備')
    expect(preview).toContain('120 個客戶端')
    expect(preview).toContain('3 個指派給這場歲修的使用者帳號')
    expect(preview).toContain('45 位通訊錄聯絡人')
    expect(wrapper.find('[data-test="delete-dialog"]').text()).toContain('正在跑的撈取會被中止')

    const confirm = wrapper.find('[data-test="delete-confirm"]')
    expect(confirm.attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="delete-typed"]').setValue('M-1')
    await confirm.trigger('click')
    await flushPromises()

    expect(api.delete).toHaveBeenCalledWith('/maintenance/M-1')
    expect(wrapper.emitted('changed')).toHaveLength(1)
    expect(wrapper.find('[data-test="delete-dialog"]').exists()).toBe(false)
  })
})
