import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({ default: { get: vi.fn() } }))

import SystemLogs from '../views/SystemLogs.vue'
import api from '@/utils/api'

const OPERATIONS = [
  { id: 3, level: 'WARNING', source: 'user', summary: '刪除專案「M-9」和它所有的資料', username: 'root', maintenance_id: 'M-9', created_at: '2026-12-20T03:00:00', detail: null },
  { id: 2, level: 'INFO', source: 'user', summary: '把 2 台設備移出驗收', username: 'amy', maintenance_id: 'M-1', created_at: '2026-12-20T02:00:00', detail: null },
]
const SYSTEM = [
  { id: 9, level: 'ERROR', source: 'api', summary: '程式錯誤（ValueError）：GET /x', username: 'amy', maintenance_id: null, created_at: '2026-12-20T01:00:00', detail: 'Traceback…', request_method: 'GET', request_path: '/x', status_code: 500 },
  { id: 8, level: 'WARNING', source: 'service', summary: 'sw-1 開始撈不到：風扇', username: null, maintenance_id: 'M-1', created_at: '2026-12-20T00:30:00', detail: null },
]

let listCalls
const lastParams = () => listCalls.at(-1)
const rows = (wrapper) => wrapper.findAll('[data-test="row"]').map(row => row.text())

describe('日誌', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listCalls = []
    api.get.mockImplementation((url, options) => {
      if (url === '/system-logs/diagnostics') {
        return Promise.resolve({ data: { text: '=== NETMON 診斷報告 ===\ndev-1-EDGE ip-1', replaced: {} } })
      }
      if (url === '/maintenance') return Promise.resolve({ data: [{ id: 'M-1', name: '年度' }, { id: 'M-9', name: null }] })
      const params = options?.params || {}
      listCalls.push(params)
      const system = params.kind === 'system'
      return Promise.resolve({ data: {
        kind: params.kind, items: system ? SYSTEM : OPERATIONS, total: system ? 2 : 120, page: params.page,
        total_pages: system ? 1 : 3, counts: { ERROR: 1, WARNING: 1, INFO: 0 },
        kept_days: system ? 14 : 180, ...(system ? {} : { users: ['amy', 'root'] }),
      } })
    })
  })
  afterEach(() => vi.useRealTimers())

  const createWrapper = async () => {
    const wrapper = mount(SystemLogs)
    await flushPromises()
    return wrapper
  }

  it('opens on who did what, newest first', async () => {
    const wrapper = await createWrapper()
    expect(lastParams()).toEqual({ kind: 'operations', page: 1, page_size: 50, hide_logins: true })
    const [first, second] = rows(wrapper)
    expect(first).toContain('root')
    expect(first).toContain('刪除專案「M-9」和它所有的資料')
    expect(first).toContain('M-9')
    expect(second).toContain('amy')
    expect(second).toContain('把 2 台設備移出驗收')
    expect(wrapper.find('[data-test="kept"]').text()).toContain('保留 180 天')
    expect(wrapper.find('[data-test="levels"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('清理舊日誌')
  })

  it('applies a filter as soon as it is changed and goes back to the first page', async () => {
    const wrapper = await createWrapper()
    await wrapper.find('[data-test="next"]').trigger('click')
    await flushPromises()
    expect(lastParams().page).toBe(2)

    await wrapper.find('[data-test="filter-user"]').setValue('amy')
    await flushPromises()
    expect(lastParams()).toEqual({ kind: 'operations', page: 1, page_size: 50, username: 'amy', hide_logins: true })

    await wrapper.find('[data-test="filter-maintenance"]').setValue('M-1')
    await wrapper.find('[data-test="days-3"]').trigger('click')
    await flushPromises()
    expect(lastParams()).toEqual({ kind: 'operations', page: 1, page_size: 50, username: 'amy', maintenance_id: 'M-1', days: 3, hide_logins: true })
  })

  it('searches a moment after typing stops, not on every key', async () => {
    const wrapper = await createWrapper()
    vi.useFakeTimers()
    const before = listCalls.length
    const search = wrapper.find('[data-test="search"]')
    await search.setValue('歲')
    await search.setValue('專案')
    expect(listCalls.length).toBe(before)
    vi.advanceTimersByTime(400)
    await flushPromises()
    expect(listCalls.length).toBe(before + 1)
    expect(lastParams().search).toBe('專案')
  })

  it('shows system messages in Chinese with numbers per level and details on demand', async () => {
    const wrapper = await createWrapper()
    await wrapper.find('[data-test="filter-user"]').setValue('amy')
    await flushPromises()
    await wrapper.find('[data-test="tab-system"]').trigger('click')
    await flushPromises()
    expect(lastParams()).toEqual({ kind: 'system', page: 1, page_size: 50 }) // 「誰」不帶到這一頁
    expect(wrapper.find('[data-test="filter-user"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="kept"]').text()).toContain('保留 14 天')

    const [first, second] = rows(wrapper)
    expect(first).toContain('錯誤')
    expect(first).toContain('程式')
    expect(second).toContain('警告')
    expect(second).toContain('撈取')
    expect(wrapper.find('[data-test="level-all"]').text()).toBe('全部 2')
    expect(wrapper.find('[data-test="level-ERROR"]').text()).toBe('錯誤 1')
    expect(wrapper.find('[data-test="level-INFO"]').text()).toBe('一般 0')

    await wrapper.find('[data-test="level-ERROR"]').trigger('click')
    await flushPromises()
    expect(lastParams()).toEqual({ kind: 'system', page: 1, page_size: 50, level: 'ERROR' })

    expect(wrapper.find('[data-test="detail-9"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="more-8"]').exists()).toBe(false) // 沒有細節的不給展開
    await wrapper.findAll('[data-test="row"]')[0].trigger('click')
    const detail = wrapper.find('[data-test="detail-9"]').text()
    expect(detail).toContain('Traceback…')
    expect(detail).toContain('GET /x（500）')
    expect(detail).toContain('當時登入的人：amy')
  })

  it('says so when the logs cannot be loaded, and when there is nothing', async () => {
    api.get.mockRejectedValueOnce({ response: { data: { detail: '此操作需要管理員權限' } } })
    const wrapper = await createWrapper()
    expect(wrapper.find('[data-test="load-error"]').text()).toContain('此操作需要管理員權限')
    expect(wrapper.find('[data-test="empty"]').exists()).toBe(false)

    api.get.mockImplementation((url) => Promise.resolve({
      data: url === '/maintenance' ? [] : { items: [], total: 0, page: 1, total_pages: 0, counts: {}, users: [] },
    }))
    await wrapper.find('[data-test="reload"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="empty"]').text()).toBe('還沒有操作紀錄')
    expect(wrapper.find('[data-test="pager"]').exists()).toBe(false)
  })

  it('offers a diagnostic report as plain text that can be copied out', async () => {
    const writeText = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const wrapper = await createWrapper()
    await flushPromises()
    expect(wrapper.find('[data-test="diag"]').exists()).toBe(false)

    await wrapper.find('[data-test="diag-open"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenCalledWith('/system-logs/diagnostics', { params: { hours: 72 } })
    expect(wrapper.find('[data-test="diag-text"]').element.value).toContain('dev-1-EDGE ip-1')

    // 使用者可以先改掉不想帶走的字，複製的是改過的內容
    await wrapper.find('[data-test="diag-text"]').setValue('已手動修改')
    await wrapper.find('[data-test="diag-copy"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith('已手動修改')
    expect(wrapper.find('[data-test="diag-copy"]').text()).toBe('已複製')
  })

  it('falls back to select-and-copy when the clipboard API is not available', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    document.execCommand = vi.fn(() => false)
    const wrapper = await createWrapper()
    await wrapper.find('[data-test="diag-open"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-test="diag-copy"]').trigger('click')
    await flushPromises()
    expect(document.execCommand).toHaveBeenCalledWith('copy')
    expect(wrapper.find('[data-test="diag-error"]').text()).toContain('Ctrl+C')
  })

  it('hides successful logins unless asked to show them', async () => {
    const wrapper = await createWrapper()
    expect(lastParams().hide_logins).toBe(true)
    await wrapper.find('[data-test="hide-logins"]').setValue(false)
    await flushPromises()
    expect(lastParams().hide_logins).toBeUndefined()
  })

  it('can list only the suggestions people sent to the developers', async () => {
    const wrapper = await createWrapper()
    expect(lastParams().feedback_only).toBeUndefined()
    await wrapper.find('[data-test="feedback-only"]').setValue(true)
    await flushPromises()
    expect(lastParams().feedback_only).toBe(true)
  })
})
