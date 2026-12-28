import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))
const routeState = vi.hoisted(() => ({ query: {} }))
vi.mock('vue-router', () => ({
  useRouter: () => ({ replace: vi.fn() }),
  useRoute: () => routeState,
}))
vi.mock('@/utils/auth', () => ({ canWrite: { value: true, __v_isRef: true } }))

import Clients from '../views/Clients.vue'
import api from '@/utils/api'

const MID = 'MAINT-001'
const T = ['2026-01-01T01:00:00', '2026-01-01T01:20:00', '2026-01-01T01:40:00']

const row = (id, mac, status, extra = {}) => ({
  client_id: id, case_id: id + 100, mac_address: mac, ip_address: `10.1.1.${id}`,
  description: null, status, ping: 'ok',
  // 三種狀態：不通過（以前 Ping 得到、現在不通）、待確認、通過
  missing: false, uncertain: false, lost: [], changed: [], changes: {},
  pings: ['ok', 'ok', 'ok'],
  switch_hostname: 'SW-A', interface_name: `GE1/0/${id}`, note_count: 0, ...extra,
})

const listing = () => ({
  times: T, snapshot_count: 3, total: 4, page: 1, limit: 50,
  counts: { fail: 1, pending: 2, ok: 1, ignored: 0 },
  items: [
    row(1, 'AA:00:00:00:00:01', 'fail', { ping: 'fail', pings: ['ok', 'ok', 'fail'] }),
    row(2, 'AA:00:00:00:00:02', 'pending', { lost: ['ACL'], changes: { ACL: { from: '3001', to: null } } }),
    row(3, 'AA:00:00:00:00:03', 'pending', {
      changed: ['速率'], moved: true, changes: { 速率: { from: '1G', to: '100M' } },
    }),
    row(4, 'AA:00:00:00:00:04', 'ok'),
  ],
})

const cell = (value, state = 'value') => ({ value, state })
const detail = () => ({
  client_id: 3, case_id: 103, mac_address: 'AA:00:00:00:00:03', ip_address: '10.1.1.3',
  status: 'pending', ping: 'ok', missing: false, uncertain: false, lost: [], changed: ['速率'],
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
  routeState.query = {}
  server = { listing: listing(), detail: detail(), notes: [] }
  wire()
})
afterEach(() => vi.useRealTimers())

describe('client snapshots', () => {
  it('lists clients in the order the server ranked them, failures first', async () => {
    const wrapper = await mountPage()
    const rows = wrapper.findAll('tbody tr.row')
    expect(rows).toHaveLength(4)
    expect(rows[0].text()).toContain('不通過')
    expect(rows[0].classes()).toContain('fail')
    expect(rows[1].text()).toContain('待確認')
    expect(rows[1].classes()).toContain('pending')
    expect(rows[2].classes()).toContain('pending')
    expect(rows[3].text()).toContain('通過')
    expect(rows[3].classes()).toContain('ok')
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

  it('writes what a changed or lost indicator was and what it is now', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'pending', {
      // 伺服器沒有給「原本 → 現在」的那一格只寫名稱；沒變的就算有給也不寫
      changed: ['VLAN', '雙工'], flapped: ['連線狀態'],
      changes: { 雙工: { from: null, to: 'half' }, 連線狀態: { from: 'up', to: 'up' }, 速率: { from: '1G', to: '1G' } },
    })
    const wrapper = await mountPage()
    const chip = (mac, label) => wrapper.find(`[data-test="ind-${mac}-${label}"]`)
    const text = (mac, label) => chip(mac, label).text().replace(/\s+/g, ' ')
    // 變了的：簡稱 原本 → 現在
    expect(text('AA:00:00:00:00:03', '速率')).toBe('速率 1G → 100M')
    expect(chip('AA:00:00:00:00:03', '速率').classes()).toContain('changed')
    // 沒了值的：現在寫「無」
    expect(text('AA:00:00:00:00:02', 'ACL')).toBe('ACL 3001 → 無')
    expect(chip('AA:00:00:00:00:02', 'ACL').classes()).toContain('lost')
    // 原本沒有值的：原本寫「無」
    expect(text('AA:00:00:00:00:04', '雙工')).toBe('雙工 無 → half')
    expect(text('AA:00:00:00:00:04', 'VLAN')).toBe('VLAN')
    expect(chip('AA:00:00:00:00:04', 'VLAN').classes()).toContain('changed')
    expect(text('AA:00:00:00:00:04', '連線狀態')).toBe('連線')
    expect(chip('AA:00:00:00:00:04', '連線狀態').classes()).toContain('flapped')
    expect(text('AA:00:00:00:00:04', '速率')).toBe('速率')
    // 沒事的那幾格只有簡稱
    expect(wrapper.findAll('[data-test^="ind-AA:00:00:00:00:01-"]').map((k) => k.text())).toEqual(
      ['連線', '速率', '雙工', 'VLAN', 'ACL'],
    )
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
    expect(dots.every((d) => d.classes().includes('ping-light'))).toBe(true)
    expect(dots.map((d) => d.classes().find((c) => ['ok', 'fail', 'none'].includes(c)))).toEqual(['ok', 'ok', 'fail'])
  })

  it('filters by status through the server', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="filter-fail"]').text()).toContain('1')
    await wrapper.find('[data-test="filter-pending"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, {
      params: { search: '', status: 'pending', page: 1, limit: 50 },
    })
    expect(wrapper.find('[data-test="filter-pending"]').classes()).toContain('on')
    expect(wrapper.find('[data-test="filter-fail"]').classes()).not.toContain('on')
    // 「全部」就是不帶條件
    await wrapper.find('[data-test="filter-all"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, {
      params: { search: '', status: '', page: 1, limit: 50 },
    })
  })

  it('offers one chip per status, and the skipped chip only when something is skipped', async () => {
    const wrapper = await mountPage()
    const chip = (key) => wrapper.find(`[data-test="filter-${key}"]`)
    expect(chip('all').text().replace(/\s+/g, ' ')).toBe('全部 4') // 不通過 + 待確認 + 通過
    expect(chip('fail').text().replace(/\s+/g, ' ')).toBe('不通過 1')
    expect(chip('pending').text().replace(/\s+/g, ' ')).toBe('待確認 2')
    expect(chip('ok').text().replace(/\s+/g, ' ')).toBe('通過 1')
    expect(chip('ignored').exists()).toBe(false)
    expect(wrapper.findAll('[data-test^="filter-"]').map((c) => c.attributes('data-test'))).toEqual(
      ['filter-all', 'filter-fail', 'filter-pending', 'filter-ok'],
    )
    // 舊的分類都拿掉了
    for (const key of ['was_ok', 'never', 'ping_fail', 'lost', 'unseen', 'changed', 'was_down', 'new']) {
      expect(chip(key).exists()).toBe(false)
    }
    await wrapper.find('[data-test="legend-toggle"]').trigger('click')
    expect(wrapper.text()).not.toContain('曾通過')
    expect(wrapper.text()).not.toContain('從未通')

    server.listing.counts.ignored = 1
    const skipped = await mountPage()
    expect(skipped.find('[data-test="filter-ignored"]').text().replace(/\s+/g, ' ')).toBe('略過 1')
    // 略過的照常算在全部裡，不另外加
    expect(skipped.find('[data-test="filter-all"]').text()).toContain('4')
    await skipped.find('[data-test="filter-ignored"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, {
      params: { search: '', status: 'ignored', page: 1, limit: 50 },
    })
    // 正在看那一類時，就算變成 0 個也留著，才按得回來
    server.listing.counts.ignored = 0
    await skipped.find('[data-test="reload"]').trigger('click')
    await flushPromises()
    expect(skipped.find('[data-test="filter-ignored"]').classes()).toContain('on')
  })

  it('opens on the category an alert pointed at', async () => {
    // 「待確認」的提醒停在待確認，其他的一律停在「不通過」；而且只問伺服器一次
    const listCalls = () => api.get.mock.calls.filter(([url]) => url === `/clients/${MID}`)
    routeState.query = { show: 'pending' }
    let wrapper = await mountPage()
    expect(listCalls()).toEqual([
      [`/clients/${MID}`, { params: { search: '', status: 'pending', page: 1, limit: 50 } }],
    ])
    expect(wrapper.find('[data-test="filter-pending"]').classes()).toContain('on')
    expect(wrapper.find('[data-test="filter-fail"]').classes()).not.toContain('on')
    wrapper.unmount()

    for (const show of ['fail', 'never', 'was_ok']) {
      api.get.mockClear()
      routeState.query = { show }
      wrapper = await mountPage()
      expect(listCalls()).toEqual([
        [`/clients/${MID}`, { params: { search: '', status: 'fail', page: 1, limit: 50 } }],
      ])
      expect(wrapper.find('[data-test="filter-fail"]').classes()).toContain('on')
      expect(wrapper.find('[data-test="filter-pending"]').classes()).not.toContain('on')
      wrapper.unmount()
    }

    // 沒有指定：不篩選
    api.get.mockClear()
    routeState.query = {}
    wrapper = await mountPage()
    expect(listCalls()).toEqual([
      [`/clients/${MID}`, { params: { search: '', status: '', page: 1, limit: 50 } }],
    ])
  })

  it('expands a client into every snapshot and marks changes, gaps and losses differently', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    // 先看到的是「維修前 / 現在」對照：不一樣的那一列標起來，換位置的不算
    const compare = (key) => wrapper.find(`[data-test="compare-${key}"]`)
    expect(compare('speed').findAll('td').map((c) => c.text())).toEqual(['1G', '100M', ''])
    expect(compare('speed').find('td.mark .ico').classes()).toContain('bad')   // 結論畫成圖示，不用字
    expect(compare('speed').classes()).toContain('bad')
    expect(compare('acl_rules_applied').classes()).toContain('bad')
    expect(compare('switch_hostname').classes()).not.toContain('bad')
    expect(compare('ping').findAll('td').map((c) => c.text())).toEqual(['通', '通', ''])
    // 什麼時候變的：最新的在最上面
    const events = wrapper.find('[data-test="events"]').findAll('li').map((e) => e.text().replace(/\s+/g, ''))
    expect(events).toHaveLength(2)
    expect(events.some((e) => e.includes('速率1G→100M'))).toBe(true)
    expect(events.some((e) => e.includes('ACL3001→最新無資料'))).toBe(true)

    // 每一次快照的整張表收在下面，要看再打開
    expect(wrapper.find('[data-test="grid-speed"]').exists()).toBe(false)
    await wrapper.find('[data-test="all-snaps-toggle"]').trigger('click')
    const speed = wrapper.find('[data-test="grid-speed"]').findAll('td')
    expect(speed.map((c) => c.text())).toEqual(['1G', '┄', '100M'])
    expect(speed[1].classes()).toContain('none')      // 沒採集到：不醒目
    expect(speed[2].classes()).toContain('changed')   // 值變了：醒目

    const acl = wrapper.find('[data-test="grid-acl_rules_applied"]').findAll('td')
    expect(acl[2].text()).toBe('最新無資料')
    expect(acl[2].classes()).toContain('lost')

    // 哪一次沒採集到，欄位標題看得出來
    const heads = wrapper.find('[data-test="detail"] table.snaps').findAll('thead th')
    expect(heads[2].text()).toContain('沒撈到')
    expect(heads[1].text()).not.toContain('沒撈到')
  })

  it('lets you change or remove a note you may edit, and never overwrites someone else\'s change', async () => {
    server.notes = [
      { id: 1, author: 'amy', content: '已通知使用者', created_at: T[0], editable: true },
      { id: 2, author: '小明（訪客）', content: '別人寫的', created_at: T[0], editable: false },
    ]
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="note-edit-2"]').exists()).toBe(false)

    // 改：連同開始改時看到的內容一起送，後端才知道有沒有被別人改過
    api.put.mockResolvedValue({ data: { note: { id: 1, author: 'amy', content: '已換線', created_at: T[0], editable: true } } })
    await wrapper.find('[data-test="note-edit-1"]').trigger('click')
    // 正在改的時候按表情：加到這一則，不是加到下面新的那一則
    await wrapper.find('[data-test="note-editing-1"] [data-test="ora-pick-happy"]').trigger('click')
    expect(wrapper.find('[data-test="note-edit-input-1"]').element.value).toBe('已通知使用者 :ora-happy:')
    expect(wrapper.find('[data-test="note-input"]').element.value).toBe('')
    expect(wrapper.find('[data-test="note-edit-preview"] [data-test="ora-emoji-happy"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="new-note-picker"]').exists()).toBe(false)
    await wrapper.find('[data-test="note-edit-input-1"]').setValue('已換線')
    await wrapper.find('[data-test="note-save-1"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/cases/${MID}/103/notes/1`, { content: '已換線', previous: '已通知使用者' })
    expect(wrapper.findAll('[data-test="note"]')[0].text()).toContain('已換線')

    // 同時有人改了同一則：不蓋掉，換成最新的
    api.put.mockRejectedValue({ response: { status: 409, data: { detail: '這則備註剛被別人改過' } } })
    server.notes[0].content = '別人剛改的'
    await wrapper.find('[data-test="note-edit-1"]').trigger('click')
    await wrapper.find('[data-test="note-edit-input-1"]').setValue('我的版本')
    await wrapper.find('[data-test="note-save-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-test="note"]')[0].text()).toContain('別人剛改的')
    expect(wrapper.text()).toContain('這則備註剛被別人改過')

    // 刪：要按兩次
    api.delete.mockResolvedValue({ data: {} })
    await wrapper.find('[data-test="note-delete-1"]').trigger('click')
    expect(api.delete).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="note-delete-1"]').text()).toBe('確定刪除')
    await wrapper.find('[data-test="note-delete-1"]').trigger('click')
    await flushPromises()
    expect(api.delete).toHaveBeenCalledWith(`/cases/${MID}/103/notes/1`)
    expect(wrapper.findAll('[data-test="note"]')).toHaveLength(1)
  })

  it('lets people claim a client by watching it', async () => {
    server.detail = { ...server.detail, watchers: ['小明（訪客）'], watching: false }
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="watchers"]').findAll('li').map((li) => li.text())).toEqual(['小明（訪客）'])
    expect(wrapper.find('[data-test="watchers-count"]').text()).toBe('1')

    api.put.mockResolvedValue({ data: { watchers: ['小明（訪客）', 'Amy'], watching: true } })
    await wrapper.find('[data-test="watch"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/3/watch`, { watching: true })
    expect(wrapper.find('[data-test="watch"]').text()).toContain('關注中')
    expect(wrapper.find('[data-test="heat-AA:00:00:00:00:03"]').text()).toBe('2')
    expect(wrapper.find('[data-test="watchers-count"]').text()).toBe('2')
  })

  it('lists the people watching one per item instead of one long sentence', async () => {
    server.detail = { ...server.detail, watchers: ['小明（訪客）', 'Amy', 'Bob'], watching: false }
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    const list = wrapper.find('[data-test="watchers"]')
    expect(list.element.tagName).toBe('UL')
    expect(list.findAll('li').map((li) => li.text())).toEqual(['小明（訪客）', 'Amy', 'Bob'])
    expect(wrapper.find('[data-test="watchers-count"]').text()).toBe('3')
    expect(wrapper.find('[data-test="follow"]').text()).not.toContain('在關注')

    // 沒有人關注時，列表和人數都不佔位置
    server.detail = { ...server.detail, watchers: [] }
    const nobody = await mountPage()
    await nobody.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(nobody.find('[data-test="watchers"]').exists()).toBe(false)
    expect(nobody.find('[data-test="watchers-count"]').exists()).toBe(false)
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
    await wrapper.find('[data-test="filter-pending"]').trigger('click')
    await flushPromises()
    api.get.mockResolvedValueOnce({ data: new Blob(['csv']) })

    await wrapper.find('[data-test="export-open"]').trigger('click')
    await wrapper.find('[data-test="export-history"]').trigger('click')
    await flushPromises()

    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}/export-csv`, {
      params: { search: '', status: 'pending', history: true },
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
    // 這次沒看到是位置的事：Ping 得到就是通過，只在明細裡安靜地說一聲
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', { unseen: true })
    Object.assign(server.detail, { status: 'ok', unseen: true, changed: [] })
    const wrapper = await mountPage()
    const status = wrapper.find('[data-test="status-AA:00:00:00:00:03"]')
    expect(status.text()).toBe('通過')
    expect(status.attributes('title') || '').toBe('')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:03"]').classes()).toContain('ok')
    expect(wrapper.find('[data-test="filter-unseen"]').exists()).toBe(false)

    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    const note = wrapper.find('[data-test="unseen-note"]')
    expect(note.text()).toBe('最新一次撈取沒有設備看到這個 MAC。位置不影響驗收。')
    expect(note.text()).not.toContain('連續兩次')
    expect(note.classes()).toContain('quiet')
    expect(note.classes()).not.toContain('bad')
    expect(wrapper.find('[data-test="status-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="detail"] .note-line.bad').exists()).toBe(false)
  })

  it('keeps a disappeared or unplaceable client quiet too', async () => {
    const notes = async (flags) => {
      server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', flags)
      Object.assign(server.detail, { status: 'ok', changed: [], ...flags })
      server.detail.columns[2] = { ...server.detail.columns[2], candidates: ['SW-A GE1/0/3', 'SW-B XGE1/0/49'] }
      const wrapper = await mountPage()
      await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('通過')
      expect(wrapper.find('[data-test="detail"] .note-line.bad').exists()).toBe(false)
      expect(wrapper.find('[data-test="detail"] .note-line.warn').exists()).toBe(false)
      return wrapper.findAll('[data-test="detail"] .note-line.quiet').map((n) => n.text())
    }
    expect(await notes({ missing: true })).toEqual([
      '連續兩次撈取都沒有任何設備看到這個 MAC（以前看得到）。位置不影響驗收。',
    ])
    server.detail = detail()
    expect(await notes({ uncertain: true })).toEqual([
      '最新一次同時出現在不只一個介面，系統不猜：SW-A GE1/0/3、SW-B XGE1/0/49',
    ])
  })

  it('tells a client that never answered ping apart from one that used to', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'pending', {
      ping: 'fail', pings: ['none', 'fail', 'fail'],
    })
    server.listing.counts = { fail: 1, pending: 3, ok: 0, ignored: 0 }
    const wrapper = await mountPage()
    // 從來沒通過的：待確認，不是不通過
    const never = wrapper.find('[data-test="status-AA:00:00:00:00:04"]')
    expect(never.text()).toBe('待確認')
    expect(never.classes()).toEqual(expect.arrayContaining(['status', 'pending']))
    expect(never.find('small').exists()).toBe(false)
    expect(never.attributes('title')).toBe('從來沒有 Ping 通過')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:04"]').classes()).toContain('pending')
    // 以前通、現在不通的：不通過
    const was = wrapper.find('[data-test="status-AA:00:00:00:00:01"]')
    expect(was.text()).toBe('不通過')
    expect(was.classes()).toEqual(expect.arrayContaining(['status', 'fail']))
    expect(was.find('small').exists()).toBe(false)
    expect(was.attributes('title')).toBe('以前 Ping 得到，現在 Ping 不到')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:01"]').classes()).toContain('fail')
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('3')
    expect(wrapper.find('[data-test="filter-never"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="filter-was_down"]').exists()).toBe(false)
    for (const old of ['維修前就不通', '出現時就不通', '曾通過', '從未通']) {
      expect(wrapper.text()).not.toContain(old)
    }

    // 第一次快照還沒 Ping 過時，基準是第一次有結果的那次
    expect(wrapper.find('[data-test="ping-AA:00:00:00:00:04"]').text().replace(/\s+/g, ' ')).toBe('不通 → 不通')
  })

  it('says on the status why a client is waiting to be confirmed', async () => {
    server.listing.items[0] = row(1, 'AA:00:00:00:00:01', 'pending', {
      ip_address: null, ping: 'none', pings: ['none', 'none', 'none'],
    })
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'pending', { not_collected: ['連線狀態', '速率', '雙工'] })
    const wrapper = await mountPage()
    const status = (mac) => wrapper.find(`[data-test="status-${mac}"]`)
    // 沒有 IP：沒辦法 Ping，待確認
    expect(status('AA:00:00:00:00:01').text()).toBe('待確認')
    expect(status('AA:00:00:00:00:01').attributes('title')).toBe('沒有 IP，沒辦法 Ping')
    expect(wrapper.find('[data-test="ip-AA:00:00:00:00:01"]').text()).toBe('沒有 IP')
    // Ping 得到但指標不一樣：說是哪幾個
    expect(status('AA:00:00:00:00:02').attributes('title')).toBe('Ping 得到，但以前有、現在沒有值：ACL')
    expect(status('AA:00:00:00:00:03').attributes('title')).toBe('Ping 得到，但和基準不一樣：速率')
    expect(status('AA:00:00:00:00:04').attributes('title')).toBe('Ping 得到，但這次沒撈到：連線狀態、速率、雙工')
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:04-速率"]').classes()).toContain('pending')
    for (const mac of ['AA:00:00:00:00:01', 'AA:00:00:00:00:02', 'AA:00:00:00:00:03', 'AA:00:00:00:00:04']) {
      expect(status(mac).classes()).toContain('pending')
      expect(status(mac).classes()).not.toContain('fail')
    }
  })

  it('says when a client is no longer under these devices', async () => {
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', {
      outside: true, switch_hostname: null, interface_name: null,
    })
    Object.assign(server.detail, { status: 'ok', outside: true, changed: [] })
    server.detail.columns[2] = { ...server.detail.columns[2], location: 'outside', candidates: ['SW-A BAGG1'] }
    server.detail.rows[0].cells[2] = cell(null, 'lost')
    const wrapper = await mountPage()
    const line = wrapper.find('[data-test="row-AA:00:00:00:00:03"]')
    // 位置不影響驗收：Ping 得到就是通過，位置那一格是空的
    const status = wrapper.find('[data-test="status-AA:00:00:00:00:03"]')
    expect(status.text()).toBe('通過')
    expect(wrapper.find('[data-test="place-AA:00:00:00:00:03"]').text()).toBe('—')
    // 看不到它接在哪：指標那幾格不能畫成「一樣」
    expect(wrapper.findAll('[data-test^="ind-AA:00:00:00:00:03-"]').every((k) => k.classes().includes('na'))).toBe(true)

    await line.trigger('click')
    await flushPromises()
    const note = wrapper.find('[data-test="outside-note"]')
    expect(note.text()).toContain('SW-A BAGG1')
    expect(note.text()).toContain('它接的設備不在這批設備裡')
    expect(note.classes()).toContain('quiet')
    expect(note.classes()).not.toContain('bad')
  })

  it('notes an IP change quietly and points at the MAC that took over an IP', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', { ip_changed: true })
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'fail', {
      ping: 'fail', missing: true, ip_taken_by: 'AA:00:00:00:00:99',
    })
    Object.assign(server.detail, {
      status: 'fail', ping: 'fail', missing: true, changed: [],
      ip_taken_by: 'AA:00:00:00:00:99', ip_changed: true,
    })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="ip-AA:00:00:00:00:04"]').classes()).not.toContain('flag')
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('通過')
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
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('通過')
  })

  it('shows a skipped client with its real status plus a separate tag', async () => {
    server.listing.counts.ignored = 2
    server.listing.items[0].ignored = true
    server.listing.items[3].ignored = true
    const wrapper = await mountPage()
    // 略過只影響排序：狀態照實寫，旁邊多一個小標
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:01"]').text()).toBe('不通過')
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:01"]').text()).toBe('略過')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:01"]').classes()).toEqual(expect.arrayContaining(['fail', 'ignored']))
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:04"]').text()).toBe('通過')
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:04"]').text()).toBe('略過')
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:02"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('已略過')
    // 照常算在裡面
    expect(wrapper.find('[data-test="filter-all"]').text()).toContain('4')
    expect(wrapper.find('[data-test="filter-fail"]').text()).toContain('1')
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('2')
  })

  it('marks a client someone passed by hand', async () => {
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', {
      changed: ['速率'], accepted: { by: 'pm', at: '2026-01-01T02:00:00' },
    })
    const wrapper = await mountPage()
    const status = wrapper.find('[data-test="status-AA:00:00:00:00:03"]')
    expect(status.text()).toBe('通過人工')
    expect(status.find('small').text()).toBe('人工')
    expect(status.attributes('title')).toContain('pm 按了通過')
    expect(status.attributes('title')).toContain('之後再變要再確認一次')
    expect(status.attributes('title')).not.toContain('不通過')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:03"]').classes()).toContain('ok')
    // 系統自己判通過的不多寫
    const plain = wrapper.find('[data-test="status-AA:00:00:00:00:04"]')
    expect(plain.text()).toBe('通過')
    expect(plain.find('small').exists()).toBe(false)
  })

  it('skips every ticked client in one go', async () => {
    api.put.mockResolvedValue({ data: { changed: 2 } })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:03"]').setValue(true)
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 2 個')
    expect(wrapper.find('[data-test="unskip-picked"]').exists()).toBe(false)

    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(window.confirm.mock.calls[0][0]).toContain('2 個客戶端')
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/ignore`, { client_ids: [1, 3], ignored: true })
    // 選取留著：按錯了旁邊的「復原」馬上改得回來
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 2 個')

    // 按了取消就什麼都不做
    api.put.mockClear()
    window.confirm = vi.fn(() => false)
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(api.put).not.toHaveBeenCalled()

    await wrapper.find('[data-test="clear-picked"]').trigger('click')
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
  })

  it('passes every ticked client in one go, asking only once', async () => {
    api.put.mockResolvedValue({ data: { changed: 2 } })
    window.confirm = vi.fn(() => false)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:03"]').setValue(true)
    expect(wrapper.find('[data-test="accept-picked"]').text()).toBe('通過')

    // 按了取消就什麼都不做
    await wrapper.find('[data-test="accept-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.put).not.toHaveBeenCalled()

    window.confirm = vi.fn(() => true)
    const before = api.get.mock.calls.length
    await wrapper.find('[data-test="accept-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1) // 整批只問一次
    expect(window.confirm.mock.calls[0][0]).toContain('2 個客戶端')
    expect(window.confirm.mock.calls[0][0]).toContain('之後再變要再確認一次')
    expect(window.confirm.mock.calls[0][0]).not.toContain('會變回不通過')
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/accept`, { client_ids: [1, 3], accepted: true })
    expect(api.get.mock.calls.length).toBeGreaterThan(before) // 改完重新撈清單
  })

  it('restores every ticked client without asking', async () => {
    api.put.mockResolvedValue({ data: { changed: 2 } })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:02"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:04"]').setValue(true)
    expect(wrapper.find('[data-test="restore-picked"]').text()).toBe('復原')

    await wrapper.find('[data-test="restore-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/accept`, { client_ids: [2, 4], accepted: false })
  })

  it('reports a batch change the server refused', async () => {
    api.put.mockRejectedValue({ response: { status: 403, data: { detail: '沒有權限' } } })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="accept-picked"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="error"]').text()).toBe('沒有權限')
    // 失敗後按鈕要能再按
    expect(wrapper.find('[data-test="accept-picked"]').attributes('disabled')).toBeUndefined()
  })

  it('skips a client only after asking, and can take it back', async () => {
    api.put.mockResolvedValue({ data: { ignored: true } })
    const ask = vi.fn(() => false)
    window.confirm = ask
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    const skip = () => wrapper.find('[data-test="skip-AA:00:00:00:00:03"]')
    const restore = () => wrapper.find('[data-test="restore-AA:00:00:00:00:03"]')
    expect(skip().text()).toBe('略過')
    expect(restore().exists()).toBe(false) // 沒略過、沒人工通過：沒有東西可以復原
    expect(wrapper.find('[data-test="ignored-note"]').exists()).toBe(false)
    await skip().trigger('click')
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0][0]).toContain('AA:00:00:00:00:03')
    expect(api.put).not.toHaveBeenCalled() // 按了取消就什麼都不做

    ask.mockReturnValue(true)
    server.listing.counts = { ...server.listing.counts, ignored: 1 }
    server.listing.items[2].ignored = true
    server.detail.ignored = true
    await skip().trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/3/ignore`, { ignored: true })
    // 狀態照舊，只多一個「略過」的小標
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('待確認')
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:03"]').text()).toBe('略過')
    expect(wrapper.find('[data-test="filter-ignored"]').text()).toContain('1')
    expect(wrapper.find('[data-test="filter-all"]').text()).toContain('4') // 略過的還是算在全部裡
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('2') // 也照常算待確認
    expect(wrapper.find('[data-test="ignored-note"]').text()).toBe('已略過：只是排到最後面，照常監控、照常驗收。')
    expect(skip().exists()).toBe(false)
    expect(restore().text()).toBe('復原')

    // 復原不用再問一次
    ask.mockClear()
    server.listing.counts = { ...server.listing.counts, ignored: 0 }
    server.listing.items[2].ignored = false
    server.detail.ignored = false
    await restore().trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/accept`, { client_ids: [3], accepted: false })
    expect(ask).not.toHaveBeenCalled()
    expect(skip().text()).toBe('略過')
    expect(restore().exists()).toBe(false)
    expect(wrapper.find('[data-test="ignored-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:03"]').exists()).toBe(false)
  })

  it('passes a pending client by hand only after asking, and can take it back', async () => {
    api.put.mockResolvedValue({ data: { changed: 1 } })
    const ask = vi.fn(() => false)
    window.confirm = ask
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    const accept = () => wrapper.find('[data-test="accept-AA:00:00:00:00:03"]')
    const restore = () => wrapper.find('[data-test="restore-AA:00:00:00:00:03"]')
    expect(accept().text()).toBe('通過')
    expect(accept().attributes('title')).toContain('之後再變要再確認一次')
    expect(restore().exists()).toBe(false)
    expect(wrapper.find('[data-test="accepted-note"]').exists()).toBe(false)
    // 待確認的原因寫在明細最上面，是提醒不是警告
    const why = wrapper.find('[data-test="status-note"]')
    expect(why.text()).toBe('Ping 得到，但和基準不一樣：速率。')
    expect(why.classes()).toContain('warn')
    expect(why.classes()).not.toContain('bad')
    await accept().trigger('click')
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0][0]).toContain('之後再變要再確認一次')
    expect(ask.mock.calls[0][0]).not.toContain('會變回不通過')
    expect(api.put).not.toHaveBeenCalled() // 按了取消就什麼都不做

    ask.mockClear()
    ask.mockReturnValue(true)
    const accepted = { by: 'pm', at: '2026-01-01T02:00:00' }
    server.listing.counts = { fail: 1, pending: 1, ok: 2, ignored: 0 }
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', { accepted })
    Object.assign(server.detail, { status: 'ok', changed: [], accepted })
    await accept().trigger('click')
    await flushPromises()
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0][0]).toContain('1 個客戶端')
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/accept`, { client_ids: [3], accepted: true })
    // 清單和明細都換成新的
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('通過人工')
    expect(wrapper.find('[data-test="accepted-note"]').text()).toContain('pm 按了通過')
    expect(wrapper.find('[data-test="accepted-note"]').text()).toContain('之後再變要再確認一次')
    expect(wrapper.find('[data-test="accepted-note"]').text()).not.toContain('不通過')
    expect(wrapper.find('[data-test="status-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('1')
    expect(accept().exists()).toBe(false)   // 已經通過了，沒有東西可以再按通過
    expect(restore().text()).toBe('復原')
    expect(wrapper.find('[data-test="skip-AA:00:00:00:00:03"]').exists()).toBe(true)

    // 復原不用再問一次：回到系統自己的判定
    ask.mockClear()
    server.listing = listing()
    server.detail = detail()
    await restore().trigger('click')
    await flushPromises()
    expect(ask).not.toHaveBeenCalled()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/accept`, { client_ids: [3], accepted: false })
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('待確認')
    expect(wrapper.find('[data-test="accepted-note"]').exists()).toBe(false)
    expect(accept().exists()).toBe(true)
    expect(restore().exists()).toBe(false)
  })

  it('offers the pass button for anything that is not passing, failed or pending', async () => {
    const open = async (status, extra = {}) => {
      server.listing.items[2] = row(3, 'AA:00:00:00:00:03', status, extra)
      server.detail = { ...detail(), status, changed: [], ...extra }
      const wrapper = await mountPage()
      await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
      await flushPromises()
      return wrapper
    }
    const accept = (wrapper) => wrapper.find('[data-test="accept-AA:00:00:00:00:03"]')

    // 不通過：紅色的狀態、紅色的說明，一樣可以按通過
    const failed = await open('fail', { ping: 'fail' })
    expect(failed.find('[data-test="status-AA:00:00:00:00:03"]').classes()).toEqual(
      expect.arrayContaining(['tag', 'status', 'fail']),
    )
    expect(failed.find('[data-test="drawer"] header .status').classes()).toContain('fail')
    expect(failed.find('[data-test="drawer"] header .status').text()).toBe('不通過')
    expect(accept(failed).exists()).toBe(true)
    expect(failed.find('[data-test="status-note"]').text()).toBe('以前 Ping 得到，現在 Ping 不到。')
    expect(failed.find('[data-test="status-note"]').classes()).toContain('bad')
    api.put.mockResolvedValue({ data: { changed: 1 } })
    window.confirm = vi.fn(() => true)
    await accept(failed).trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/accept`, { client_ids: [3], accepted: true })

    // 待確認（從來沒通過）
    const waiting = await open('pending', { ping: 'fail' })
    expect(waiting.find('[data-test="drawer"] header .status').classes()).toContain('pending')
    expect(waiting.find('[data-test="drawer"] header .status').text()).toBe('待確認')
    expect(accept(waiting).exists()).toBe(true)
    expect(waiting.find('[data-test="status-note"]').text()).toBe('從來沒有 Ping 通過。')
    expect(waiting.find('[data-test="status-note"]').classes()).toContain('warn')

    // 通過：沒有東西可以按
    const fine = await open('ok')
    expect(fine.find('[data-test="drawer"] header .status').classes()).toContain('ok')
    expect(accept(fine).exists()).toBe(false)
    expect(fine.find('[data-test="status-note"]').exists()).toBe(false)
    expect(fine.find('[data-test="skip-AA:00:00:00:00:03"]').exists()).toBe(true)
  })

  it('offers no drawer actions for a client that has no case yet', async () => {
    // 沒有案件編號（還沒建檔）時，沒有東西可以按
    server.detail.case_id = null
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="detail"]').exists()).toBe(true)
    for (const name of ['accept', 'skip', 'restore']) {
      expect(wrapper.find(`[data-test="${name}-AA:00:00:00:00:03"]`).exists()).toBe(false)
    }
  })

  it('does not paint indicators as fine when the client cannot be seen', async () => {
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'ok', { missing: true })
    const wrapper = await mountPage()
    const chips = wrapper.findAll('[data-test^="ind-AA:00:00:00:00:04-"]')
    expect(chips.length).toBe(5)
    expect(chips.every((k) => k.classes().includes('na'))).toBe(true)
    expect(chips.every((k) => k.attributes('title').includes('無法核對'))).toBe(true)
    // 消失只標出來：Ping 得到就還是通過
    const status = wrapper.find('[data-test="status-AA:00:00:00:00:04"]')
    expect(status.text()).toBe('通過')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:04"]').classes()).toContain('ok')
  })

  it('removes every ticked client after one confirm', async () => {
    api.post.mockResolvedValue({ data: { removed: 2 } })
    window.confirm = vi.fn(() => false)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:03"]').setValue(true)

    await wrapper.find('[data-test="remove-picked"]').trigger('click')
    await flushPromises()
    expect(api.post).not.toHaveBeenCalledWith(`/clients/${MID}/remove`, expect.anything())

    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="remove-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm.mock.calls[0][0]).toContain('2 個客戶端')
    expect(api.post).toHaveBeenCalledWith(`/clients/${MID}/remove`, { client_ids: [1, 3] })
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
  })

  it('jumps to a page, to either end, and changes how many a page shows', async () => {
    localStorage.removeItem('clients.pageSize')
    server.listing.total = 1234
    const wrapper = await mountPage()
    const asked = () => api.get.mock.calls.filter(([url]) => url === `/clients/${MID}`).at(-1)[1].params
    expect(wrapper.find('[data-test="pager"]').text()).toContain('/ 25')

    await wrapper.find('[data-test="page-last"]').trigger('click')
    await flushPromises()
    expect(asked().page).toBe(25)

    const jump = wrapper.find('[data-test="page-jump"]')
    await jump.setValue('7')
    await flushPromises()
    expect(asked().page).toBe(7)
    // 超過最後一頁就停在最後一頁
    await jump.setValue('999')
    await flushPromises()
    expect(asked().page).toBe(25)
    await wrapper.find('[data-test="page-first"]').trigger('click')
    await flushPromises()
    expect(asked().page).toBe(1)

    await wrapper.find('[data-test="page-size"]').setValue('200')
    await flushPromises()
    expect(asked()).toMatchObject({ page: 1, limit: 200 })
    expect(wrapper.find('[data-test="pager"]').text()).toContain('/ 7')
    expect(localStorage.getItem('clients.pageSize')).toBe('200')
    localStorage.removeItem('clients.pageSize')
  })

  it('marks a place that was only seen on a port-channel', async () => {
    server.listing.items[3] = { ...server.listing.items[3], status: 'pending', suspect: true, switch_hostname: 'SW-A', interface_name: 'BAGG1' }
    const wrapper = await mountPage()
    const where = wrapper.find('[data-test="where-AA:00:00:00:00:04"]')
    expect(where.classes()).toEqual(expect.arrayContaining(['spot', 'warn']))
    expect(where.attributes('title')).toContain('Port-Channel')
    expect(wrapper.find('[data-test="where-AA:00:00:00:00:01"]').classes()).not.toContain('spot')
  })
})
