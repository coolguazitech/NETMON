import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))
vi.mock('@/utils/auth', () => ({ canWrite: ref(true), isRoot: ref(true) }))

import Contacts from '../views/Contacts.vue'
import api from '@/utils/api'
import { canWrite, isRoot } from '@/utils/auth'

const book = () => ({
  categories: [
    { id: 1, parent_id: null, name: '廠商', color: '#22d3ee', children: [
      { id: 2, parent_id: 1, name: '網路組', color: '#22d3ee', children: [] },
    ] },
    { id: 3, parent_id: null, name: '內部', color: '#10b981', children: [] },
  ],
  contacts: [
    { id: 11, category_id: 2, name: '王小明', title: '工程師', department: '網路部', company: '甲公司', phone: '02-1111', mobile: '0911', extension: '123', notes: '夜班' },
    { id: 12, category_id: 1, name: '李大華', title: null, department: null, company: null, phone: null, mobile: '0922', extension: null, notes: null },
    { id: 13, category_id: 3, name: '陳三', title: null, department: '機房', company: null, phone: null, mobile: null, extension: '777', notes: null },
    { id: 14, category_id: null, name: '林四', title: null, department: null, company: null, phone: null, mobile: null, extension: null, notes: null },
  ],
})

let saved
async function mountPage(maintenanceId = 'M-1') {
  const wrapper = mount(Contacts, { global: { provide: { maintenanceId: ref(maintenanceId) } } })
  await flushPromises()
  return wrapper
}
const names = (wrapper) => wrapper.findAll('tbody tr').map(row => row.attributes('data-test').replace('contact-', ''))
const click = async (wrapper, name) => {
  await wrapper.find(`[data-test="${name}"]`).trigger('click')
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  canWrite.value = true
  isRoot.value = true
  api.get.mockImplementation((url) => {
    if (url.endsWith('/copy-sources')) return Promise.resolve({ data: [{ id: 'OLD', name: '去年', contacts: 40 }] })
    return Promise.resolve({ data: book() })
  })
  api.post.mockResolvedValue({ data: {} })
  api.put.mockResolvedValue({ data: {} })
  api.delete.mockResolvedValue({ data: {} })
  saved = []
  globalThis.URL.createObjectURL = vi.fn((blob) => { saved.push(blob); return 'blob:x' })
  globalThis.URL.revokeObjectURL = vi.fn()
  HTMLAnchorElement.prototype.click = vi.fn()
})

describe('通訊錄', () => {
  it('shows everything about a person in the list, with buttons always there', async () => {
    const wrapper = await mountPage()
    expect(api.get).toHaveBeenCalledWith('/contacts/M-1')
    const row = wrapper.find('[data-test="contact-王小明"]').text()
    for (const text of ['王小明', '夜班', '廠商 › 網路組', '工程師', '甲公司', '網路部', '02-1111', '分機 123', '0911']) {
      expect(row).toContain(text)
    }
    expect(wrapper.find('[data-test="edit-王小明"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="delete-王小明"]').exists()).toBe(true)
  })

  it('filters by category (sub-categories included) and searches every field', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="category-廠商"]').text()).toContain('2')
    await click(wrapper, 'category-廠商')
    expect(names(wrapper)).toEqual(['王小明', '李大華'])
    await click(wrapper, 'category-廠商/網路組')
    expect(names(wrapper)).toEqual(['王小明'])
    await click(wrapper, 'filter-none')
    expect(names(wrapper)).toEqual(['林四'])
    await click(wrapper, 'filter-all')

    const search = wrapper.find('[data-test="search"]')
    for (const [words, expected] of [['機房', ['陳三']], ['777', ['陳三']], ['夜班', ['王小明']], ['網路組', ['王小明']], ['內部', ['陳三']]]) {
      await search.setValue(words)
      expect(names(wrapper)).toEqual(expected)
    }
    await search.setValue('沒有這個人')
    expect(wrapper.find('[data-test="empty"]').text()).toContain('沒有符合的聯絡人')
  })

  it('lets a guest look and export, nothing else', async () => {
    canWrite.value = false
    isRoot.value = false
    const wrapper = await mountPage()
    expect(names(wrapper)).toHaveLength(4)
    expect(wrapper.find('[data-test="export"]').exists()).toBe(true)
    for (const name of ['add-contact', 'open-import', 'open-copy', 'add-category', 'edit-王小明', 'select-all', 'delete-category-廠商']) {
      expect(wrapper.find(`[data-test="${name}"]`).exists()).toBe(false)
    }
  })

  it('hides copying from people who are not root', async () => {
    isRoot.value = false
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="open-copy"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="open-import"]').exists()).toBe(true)
  })

  it('adds a person into the category being looked at and shows why a save was refused', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'category-內部')
    await click(wrapper, 'add-contact')
    expect(wrapper.find('[data-test="contact-category"]').element.value).toBe('3')
    expect(wrapper.find('[data-test="contact-save"]').attributes('disabled')).toBeDefined()

    await wrapper.find('[data-test="contact-name"]').setValue('新同事')
    await wrapper.find('[data-test="contact-extension"]').setValue('555')
    api.post.mockRejectedValueOnce({ response: { data: { detail: '分機太長（最多 20 個字）' } } })
    await wrapper.find('[data-test="contact-dialog"]').trigger('submit')
    await flushPromises()
    expect(wrapper.find('[data-test="form-error"]').text()).toBe('分機太長（最多 20 個字）')

    await wrapper.find('[data-test="contact-dialog"]').trigger('submit')
    await flushPromises()
    expect(api.post).toHaveBeenLastCalledWith('/contacts/M-1', expect.objectContaining({
      name: '新同事', extension: '555', category_id: 3,
    }))
    expect(wrapper.find('[data-test="contact-dialog"]').exists()).toBe(false)
  })

  it('edits a person with every field filled in from the list', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'edit-王小明')
    expect(wrapper.find('[data-test="contact-department"]').element.value).toBe('網路部')
    expect(wrapper.find('[data-test="contact-notes"]').element.value).toBe('夜班')
    await wrapper.find('[data-test="contact-notes"]').setValue('')
    await wrapper.find('[data-test="contact-dialog"]').trigger('submit')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('/contacts/M-1/11', {
      name: '王小明', notes: '', category_id: 2, title: '工程師', company: '甲公司',
      department: '網路部', phone: '02-1111', extension: '123', mobile: '0911',
    })
  })

  it('moves and deletes many people with one request each, after asking', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="select-王小明"]').trigger('change')
    await wrapper.find('[data-test="select-林四"]').trigger('change')
    await wrapper.find('[data-test="bulk-target"]').setValue('3')
    api.post.mockResolvedValueOnce({ data: { moved: 2 } })
    await click(wrapper, 'bulk-move')
    expect(wrapper.find('[data-test="confirm-dialog"]').text()).toContain('把選取的 2 位移到「內部」')
    expect(api.post).not.toHaveBeenCalled()
    await click(wrapper, 'confirm-ok')
    expect(api.post).toHaveBeenCalledWith('/contacts/M-1/bulk-move', { ids: [11, 14], category_id: 3 })
    expect(wrapper.find('[data-test="notice"]').text()).toContain('已把 2 位聯絡人移到「內部」')
    expect(wrapper.find('[data-test="bulk-bar"]').exists()).toBe(false)

    await wrapper.find('[data-test="select-all"]').trigger('change')
    api.post.mockResolvedValueOnce({ data: { deleted: 4 } })
    await click(wrapper, 'bulk-delete')
    await click(wrapper, 'confirm-cancel')
    expect(api.post).toHaveBeenCalledTimes(1)
    await click(wrapper, 'bulk-delete')
    await click(wrapper, 'confirm-ok')
    expect(api.post).toHaveBeenLastCalledWith('/contacts/M-1/bulk-delete', { ids: [11, 12, 13, 14] })
  })

  it('says what deleting a category does before doing it', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'delete-category-廠商')
    const text = wrapper.find('[data-test="confirm-dialog"]').text()
    expect(text).toContain('底下的 1 個子分類會一起刪掉')
    expect(text).toContain('裡面的 2 位聯絡人不會被刪，會變成「未分類」')
    await click(wrapper, 'confirm-ok')
    expect(api.delete).toHaveBeenCalledWith('/contacts/M-1/categories/1')
  })

  it('creates categories and sub-categories', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'add-sub-廠商')
    expect(wrapper.find('[data-test="category-dialog"]').text()).toContain('在「廠商」底下新增子分類')
    await wrapper.find('[data-test="category-name"]').setValue('機電組')
    await wrapper.find('[data-test="category-dialog"]').trigger('submit')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith('/contacts/M-1/categories', { name: '機電組', color: '#22d3ee', parent_id: 1 })

    await click(wrapper, 'edit-category-內部')
    await wrapper.find('[data-test="category-name"]').setValue('自己人')
    await wrapper.find('[data-test="category-dialog"]').trigger('submit')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith('/contacts/M-1/categories/3', { name: '自己人', color: '#10b981' })
  })

  it('tells the user what an import did, skipped rows included', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'open-import')
    expect(wrapper.find('[data-test="import-submit"]').attributes('disabled')).toBeDefined()
    const input = wrapper.find('[data-test="import-file"]')
    Object.defineProperty(input.element, 'files', { value: [new File(['x'], 'a.csv')] })
    await input.trigger('change')

    api.post.mockRejectedValueOnce({ response: { data: { detail: '第一列找不到「姓名」欄' } } })
    await click(wrapper, 'import-submit')
    expect(wrapper.find('[data-test="form-error"]').text()).toContain('找不到「姓名」欄')

    api.post.mockResolvedValueOnce({ data: {
      added: 3, updated: 2, categories_created: 1, skipped_total: 25,
      skipped: [{ row: 5, reason: '姓名不能空白' }],
    } })
    await click(wrapper, 'import-submit')
    expect(api.post.mock.calls.at(-1)[0]).toBe('/contacts/M-1/import-csv')
    expect(wrapper.find('[data-test="import-result"]').text()).toBe('新增 3 位、更新 2 位、新建 1 個分類')
    const skipped = wrapper.find('[data-test="import-skipped"]').text()
    expect(skipped).toContain('有 25 列沒有匯入')
    expect(skipped).toContain('第 5 列：姓名不能空白')
    expect(skipped).toContain('還有 24 列')
    expect(api.get).toHaveBeenCalledTimes(2) // 匯完重新載入
    await click(wrapper, 'import-done')
    expect(wrapper.find('[data-test="import-dialog"]').exists()).toBe(false)
  })

  it('copies the address book of another maintenance', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'open-copy')
    expect(api.get).toHaveBeenCalledWith('/contacts/M-1/copy-sources')
    expect(wrapper.find('[data-test="copy-source"]').text()).toContain('OLD（去年） — 40 位')
    api.post.mockResolvedValueOnce({ data: { added: 38, updated: 2, categories_created: 5 } })
    await click(wrapper, 'copy-submit')
    expect(api.post).toHaveBeenCalledWith('/contacts/M-1/copy-from/OLD')
    expect(wrapper.find('[data-test="notice"]').text()).toBe('已從「OLD」複製：新增 38 位、更新 2 位、新建 5 個分類關閉')
    expect(wrapper.find('[data-test="copy-dialog"]').exists()).toBe(false)
  })

  it('exports what is on screen with the headers the import reads', async () => {
    const wrapper = await mountPage()
    await click(wrapper, 'category-廠商')
    await click(wrapper, 'export')
    const text = await saved[0].text()
    expect(text.replace('﻿', '').split('\r\n')).toEqual([
      '分類,子分類,姓名,角色,部門,公司,電話,手機,分機,備註',
      '廠商,網路組,王小明,工程師,網路部,甲公司,02-1111,0911,123,夜班',
      '廠商,,李大華,,,,,0922,,',
    ])
  })

  it('says so when the address book cannot be loaded', async () => {
    api.get.mockRejectedValueOnce({ response: { data: { detail: '您沒有權限訪問此專案' } } })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="load-error"]').text()).toContain('您沒有權限訪問此專案')
  })

  it('asks for a maintenance first', async () => {
    const wrapper = await mountPage(null)
    expect(wrapper.text()).toContain('請先在上方選擇專案')
    expect(api.get).not.toHaveBeenCalled()
  })
})
