import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}))
vi.mock('@/utils/auth', () => ({ canWrite: { value: true, __v_isRef: true } }))

import Clients from '../views/Clients.vue'
import api from '@/utils/api'

const MID = 'MAINT-001'
const T = ['2026-01-01T01:00:00', '2026-01-01T01:20:00', '2026-01-01T01:40:00']

const row = (id, mac, status, extra = {}) => ({
  client_id: id, case_id: id + 100, mac_address: mac, ip_address: `10.1.1.${id}`,
  description: null, status, ping: status === 'ping_fail' ? 'fail' : 'ok',
  missing: false, uncertain: false, lost: [], changed: [],
  pings: ['ok', 'ok', status === 'ping_fail' ? 'fail' : 'ok'],
  switch_hostname: 'SW-A', interface_name: `GE1/0/${id}`, note_count: 0, ...extra,
})

const listing = () => ({
  times: T, snapshot_count: 3, total: 4, page: 1, limit: 50,
  counts: { ping_fail: 1, lost: 1, changed: 1, ok: 1 },
  items: [
    row(1, 'AA:00:00:00:00:01', 'ping_fail'),
    row(2, 'AA:00:00:00:00:02', 'lost', { lost: ['ACL'] }),
    row(3, 'AA:00:00:00:00:03', 'changed', { changed: ['速率', '介面'] }),
    row(4, 'AA:00:00:00:00:04', 'ok'),
  ],
})

const cell = (value, state = 'value') => ({ value, state })
const detail = () => ({
  client_id: 3, case_id: 103, mac_address: 'AA:00:00:00:00:03', ip_address: '10.1.1.3',
  status: 'changed', ping: 'ok', missing: false, uncertain: false, lost: [], changed: ['速率'],
  columns: T.map((time, i) => ({
    time, ping: 'ok', location: 'located', candidates: [],
    not_collected: i === 1 ? ['interface'] : [], ai: [],
  })),
  rows: [
    { attribute: 'switch_hostname', label: '交換器', cells: [cell('SW-A'), cell('SW-A'), cell('SW-A')] },
    { attribute: 'speed', label: '速率', cells: [cell('1G'), cell(null, 'none'), cell('100M', 'changed')] },
    { attribute: 'acl_rules_applied', label: 'ACL', cells: [cell('3001'), cell('3001'), cell(null, 'lost')] },
  ],
})

let server

function wire() {
  api.get.mockImplementation(async (url) => {
    if (url === `/clients/${MID}`) return { data: structuredClone(server.listing) }
    if (url === `/clients/${MID}/3`) return { data: structuredClone(server.detail) }
    if (url.endsWith('/notes')) return { data: { notes: structuredClone(server.notes) } }
    throw new Error(`unexpected GET ${url}`)
  })
}

async function mountPage() {
  const wrapper = mount(Clients, { global: { provide: { maintenanceId: ref(MID) } } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  server = { listing: listing(), detail: detail(), notes: [] }
  wire()
})
afterEach(() => vi.useRealTimers())

describe('client snapshots', () => {
  it('lists clients in the order the server ranked them, ping failures first', async () => {
    const wrapper = await mountPage()
    const rows = wrapper.findAll('tbody tr.row')
    expect(rows).toHaveLength(4)
    expect(rows[0].text()).toContain('Ping 不通')
    expect(rows[0].classes()).toContain('ping_fail')
    expect(wrapper.find('[data-test="snapshot-info"]').text()).toContain('共 3 次快照')
  })

  it('says what needs attention on each row', async () => {
    const wrapper = await mountPage()
    // 不寫句子：每個指標一格，有事的那一格上色
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:02-ACL"]').classes()).toContain('lost')
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:02-速率"]').classes()).toContain('ok')
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:03-速率"]').classes()).toContain('changed')
    expect(wrapper.findAll('[data-test^="ind-AA:00:00:00:00:04-"]').every((k) => k.classes().includes('ok'))).toBe(true)
    expect(wrapper.find('[data-test="attention-AA:00:00:00:00:03"]').text()).not.toContain('有變化')
  })

  it('says in words how ping went from the first snapshot to now', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="ping-AA:00:00:00:00:01"]').text().replace(/\s+/g, ' ')).toBe('通 → 不通')
    // 最後一次快照之後 Ping 又變了：以目前的結果為準，不和狀態欄打架
    server.listing.items[0].pings = ['ok', 'ok', 'ok']
    const again = await mountPage()
    expect(again.find('[data-test="ping-AA:00:00:00:00:01"]').text().replace(/\s+/g, ' ')).toBe('通 → 不通')
  })

  it('shows one ping light per snapshot', async () => {
    const wrapper = await mountPage()
    const dots = wrapper.find('[data-test="row-AA:00:00:00:00:01"]').findAll('.strip .dot')
    expect(dots.map((d) => d.classes().find((c) => ['ok', 'fail', 'none'].includes(c)))).toEqual(['ok', 'ok', 'fail'])
  })

  it('filters by status through the server', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="filter-ping_fail"]').text()).toContain('1')
    await wrapper.find('[data-test="filter-changed"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, {
      params: { search: '', status: 'changed', page: 1, limit: 50 },
    })
  })

  it('expands a client into every snapshot and marks changes, gaps and losses differently', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    const speed = wrapper.find('[data-test="grid-speed"]').findAll('td')
    expect(speed.map((c) => c.text())).toEqual(['1G', '┄', '100M'])
    expect(speed[1].classes()).toContain('none')      // 沒採集到：不醒目
    expect(speed[2].classes()).toContain('changed')   // 值變了：醒目

    const acl = wrapper.find('[data-test="grid-acl_rules_applied"]').findAll('td')
    expect(acl[2].text()).toBe('最新無資料')
    expect(acl[2].classes()).toContain('lost')

    // 哪一次沒採集到，欄位標題看得出來
    const heads = wrapper.find('[data-test="detail"]').findAll('thead th')
    expect(heads[2].text()).toContain('沒撈到')
    expect(heads[1].text()).not.toContain('沒撈到')
  })

  it('keeps notes with the client', async () => {
    server.notes = [{ id: 1, author: 'amy', content: '已通知使用者', created_at: T[0] }]
    api.post.mockResolvedValue({ data: { note: { id: 2, author: 'me', content: '重開機後正常', created_at: T[2] } } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-test="note"]')).toHaveLength(1)

    await wrapper.find('[data-test="note-input"]').setValue('重開機後正常')
    await wrapper.find('[data-test="note-add"]').trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith(`/cases/${MID}/103/notes`, { content: '重開機後正常' })
    expect(wrapper.findAll('[data-test="note"]')).toHaveLength(2)
  })

  it('exports what is on screen, either the latest state or every snapshot', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const wrapper = await mountPage()
    await wrapper.find('[data-test="filter-changed"]').trigger('click')
    await flushPromises()
    api.get.mockResolvedValueOnce({ data: new Blob(['csv']) })

    await wrapper.find('[data-test="export-open"]').trigger('click')
    await wrapper.find('[data-test="export-history"]').trigger('click')
    await flushPromises()

    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}/export-csv`, {
      params: { search: '', status: 'changed', history: true },
      responseType: 'blob',
    })
    expect(click).toHaveBeenCalled()
    expect(wrapper.find('[data-test="export-history"]').exists()).toBe(false) // 選完就收起來
    click.mockRestore()
  })

  it('explains an empty list instead of showing a blank table', async () => {
    server.listing = { times: [], snapshot_count: 0, total: 0, page: 1, limit: 50, counts: {}, items: [] }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="snapshot-info"]').text()).toContain('還沒有快照')
  })

  it('opens the detail beside the list instead of pushing rows down, and closes again', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="drawer"]').exists()).toBe(false)
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="drawer"]').text()).toContain('AA:00:00:00:00:03')
    expect(wrapper.findAll('tbody tr.row')).toHaveLength(4) // 清單沒有被撐開
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:03"]').classes()).toContain('open')
    await wrapper.find('[data-test="detail-close"]').trigger('click')
    expect(wrapper.find('[data-test="drawer"]').exists()).toBe(false)
  })

  it('keeps the legend out of the way until asked', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="legend"]').exists()).toBe(false)
    await wrapper.find('[data-test="legend-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="legend"]').exists()).toBe(true)
  })

  it('does not call a single missed collection a disappearance', async () => {
    server.listing.counts.unseen = 1
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'unseen', { unseen: true })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('待確認')
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').attributes('title')).toContain('等下一次撈取確認')
    expect(wrapper.find('[data-test="filter-unseen"]').text()).toContain('1')
  })

  it('does not blame the maintenance for a client that never answered ping', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', {
      ping: 'fail', ping_was_down: true, pings: ['fail', 'fail', 'fail'],
    })
    const wrapper = await mountPage()
    const attention = wrapper.find('[data-test="attention-AA:00:00:00:00:04"]').text()
    expect(attention).not.toContain('歲修前就不通')   // 狀態那一欄已經寫了，不重複

    // 第一次快照還沒 Ping 過時，基準是第一次有結果的那次
    server.listing.items[3].pings = ['none', 'fail', 'fail']
    const again = await mountPage()
    expect(again.find('[data-test="ping-AA:00:00:00:00:04"]').text().replace(/\s+/g, ' ')).toBe('不通 → 不通')
    // 明明不通，不能寫「正常」；也和正常的分開數
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('歲修前就不通')
    expect(wrapper.find('[data-test="filter-was_down"]').exists()).toBe(false)
    server.listing.counts = { ...server.listing.counts, was_down: 1 }
    const counted = await mountPage()
    expect(counted.find('[data-test="filter-was_down"]').text()).toContain('1')
  })

  it('says when a client is no longer under these devices', async () => {
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'lost', {
      outside: true, switch_hostname: null, interface_name: null,
    })
    Object.assign(server.detail, { status: 'lost', outside: true, changed: [] })
    server.detail.columns[2] = { ...server.detail.columns[2], location: 'outside', candidates: ['SW-A BAGG1'] }
    server.detail.rows[0].cells[2] = cell(null, 'lost')
    const wrapper = await mountPage()
    const line = wrapper.find('[data-test="row-AA:00:00:00:00:03"]')
    expect(line.text()).toContain('不在這批設備底下')
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('不在這批設備底下')

    await line.trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="outside-note"]').text()).toContain('SW-A BAGG1')
  })

  it('notes an IP change quietly and points at the MAC that took over an IP', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', { ip_changed: true })
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'lost', {
      missing: true, ip_taken_by: 'AA:00:00:00:00:99',
    })
    Object.assign(server.detail, {
      status: 'lost', missing: true, changed: [], ip_taken_by: 'AA:00:00:00:00:99', ip_changed: true,
    })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="ip-AA:00:00:00:00:04"]').classes()).not.toContain('flag')
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('正常')
    const taken = wrapper.find('[data-test="ip-AA:00:00:00:00:03"]')
    expect(taken.classes()).toContain('flag')
    expect(taken.attributes('title')).toContain('這個 IP 現在是 AA:00:00:00:00:99')

    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="ip-taken-note"]').text()).toContain('AA:00:00:00:00:99')
    expect(wrapper.find('[data-test="ip-changed-note"]').exists()).toBe(true)
  })

  it('mentions a change that went back, without failing it', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', { flapped: ['VLAN'] })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:04-VLAN"]').classes()).toContain('flapped')
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('正常')
  })

  it('marks clients that showed up after the start and offers a filter only when there are some', async () => {
    const before = await mountPage()
    expect(before.find('[data-test="filter-new"]').exists()).toBe(false)
    expect(before.find('[data-test="filter-ignored"]').exists()).toBe(false)

    server.listing.counts.new = 1
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', { new: true })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:04"]').text()).toContain('新出現')
    await wrapper.find('[data-test="filter-new"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, {
      params: { search: '', status: 'new', page: 1, limit: 50 },
    })
  })

  it('skips every ticked client in one go', async () => {
    api.put.mockResolvedValue({ data: { changed: 2 } })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:03"]').setValue(true)
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 2 個')

    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm.mock.calls[0][0]).toContain('2 個客戶端')
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/ignore`, { client_ids: [1, 3], ignored: true })
    // 選取留著：按錯了旁邊的「取消略過」馬上改得回來
    await wrapper.find('[data-test="unskip-picked"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/ignore`, { client_ids: [1, 3], ignored: false })
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
  })

  it('skips a client only after asking, and can take it back', async () => {
    api.put.mockResolvedValue({ data: { ignored: true } })
    const ask = vi.fn(() => false)
    window.confirm = ask
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    const button = () => wrapper.find('[data-test="skip-AA:00:00:00:00:03"]')
    expect(button().text()).toBe('略過這個客戶端')
    await button().trigger('click')
    expect(api.put).not.toHaveBeenCalled() // 按了取消就什麼都不做

    ask.mockReturnValue(true)
    server.listing.counts = { ...server.listing.counts, changed: 0, ignored: 1 }
    server.listing.items[2].ignored = true
    await button().trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/3/ignore`, { ignored: true })
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('已略過')
    expect(wrapper.find('[data-test="filter-ignored"]').text()).toContain('1')
    expect(wrapper.find('[data-test="filter-all"]').text()).toContain('4') // 略過的還是算在全部裡
    expect(wrapper.find('[data-test="ignored-note"]').exists()).toBe(true)

    // 取消略過不用再問一次
    ask.mockClear()
    await button().trigger('click')
    await flushPromises()
    expect(button().text()).toBe('略過這個客戶端')
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/3/ignore`, { ignored: false })
    expect(ask).not.toHaveBeenCalled()
  })

  it('does not paint indicators as fine when the client cannot be seen', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'lost', { missing: true })
    const wrapper = await mountPage()
    const chips = wrapper.findAll('[data-test^="ind-AA:00:00:00:00:04-"]')
    expect(chips.length).toBe(5)
    expect(chips.every((k) => k.classes().includes('na'))).toBe(true)
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('消失')
  })
})
