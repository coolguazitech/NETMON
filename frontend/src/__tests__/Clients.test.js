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
    if (url === `/clients/${MID}/ids`) return { data: { client_ids: structuredClone(server.ids || []) } }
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

  it('shows the last few ping lights oldest to newest, ending with the result now', async () => {
    const wrapper = await mountPage()
    const ping = wrapper.find('[data-test="ping-AA:00:00:00:00:01"]')
    expect(ping.text()).toBe('不通')
    const lights = (el) => el.findAll('.dot').map((d) => d.classes().find((c) => ['ok', 'fail', 'none', 'absent'].includes(c)))
    // 一眼看得出變化：最後一顆是現在
    expect(lights(ping).length).toBeGreaterThan(1)
    expect(lights(ping).at(-1)).toBe('fail')
    expect(ping.attributes('title')).toBe('第一次有結果：通 → 現在：不通')
    // 最後一次快照之後 Ping 又變了：以目前的結果為準，不和狀態欄打架
    server.listing.items[0].pings = ['ok', 'ok', 'ok']
    const again = await mountPage()
    expect(again.find('[data-test="ping-AA:00:00:00:00:01"]').text()).toBe('不通')
    expect(lights(again.find('[data-test="ping-AA:00:00:00:00:01"]'))).toEqual(['ok', 'ok', 'fail'])
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:01"]').find('.strip').exists()).toBe(false)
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
    // 略過的自己一類，不在通過 / 不通過裡；「全部」把它加進來
    expect(skipped.find('[data-test="filter-all"]').text()).toContain('5')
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

    // 每一次快照的整張表直接攤在下面（要在裡面選基準），可以收起來
    expect(wrapper.find('[data-test="grid-speed"]').exists()).toBe(true)
    // 變化紀錄的時間是連結：跳到變化的那一次快照，整欄標起來
    expect(wrapper.findAll('table.snaps .jumped')).toHaveLength(0)
    await wrapper.find('[data-test="event-jump-0"]').trigger('click')
    await flushPromises()
    const marked = wrapper.findAll('table.snaps thead th.jumped')
    expect(marked).toHaveLength(1)
    expect(marked[0].attributes('data-test')).toBe('snap-col-2')
    expect(wrapper.findAll('table.snaps tbody td.jumped').length).toBeGreaterThan(1)
    await wrapper.find('[data-test="all-snaps-toggle"]').trigger('click')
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
      // 基準快照那一行一直都在，不是在說這個客戶端有什麼事
      return wrapper.findAll('[data-test="detail"] .note-line.quiet')
        .filter((n) => n.attributes('data-test') !== 'baseline-note').map((n) => n.text())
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
    // 基準時通、現在不通的：不通過
    const was = wrapper.find('[data-test="status-AA:00:00:00:00:01"]')
    expect(was.text()).toBe('不通過')
    expect(was.classes()).toEqual(expect.arrayContaining(['status', 'fail']))
    expect(was.find('small').exists()).toBe(false)
    expect(was.attributes('title')).toBe('基準時 Ping 得到，現在 Ping 不到。現在這樣才是對的話，把基準換成最新的快照')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:01"]').classes()).toContain('fail')
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('3')
    expect(wrapper.find('[data-test="filter-never"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="filter-was_down"]').exists()).toBe(false)
    for (const old of ['維修前就不通', '出現時就不通', '曾通過', '從未通']) {
      expect(wrapper.text()).not.toContain(old)
    }

    // 第一次快照還沒 Ping 過時，基準是第一次有結果的那次
    expect(wrapper.find('[data-test="ping-AA:00:00:00:00:04"]').attributes('title')).toBe('第一次有結果：不通 → 現在：不通')
  })

  it('says on the status why a client fails or is waiting, always against the baseline', async () => {
    server.listing.items[0] = row(1, 'AA:00:00:00:00:01', 'pending', {
      ip_address: null, ping: 'none', pings: ['none', 'none', 'none'], base_ping: 'none',
    })
    // 和基準不一樣是不通過，不是待確認
    server.listing.items[1] = { ...server.listing.items[1], status: 'fail', base_ping: 'ok' }
    server.listing.items[2] = { ...server.listing.items[2], status: 'fail', base_ping: 'ok' }
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'pending', {
      not_collected: ['連線狀態', '速率', '雙工'], base_ping: 'ok',
    })
    const wrapper = await mountPage()
    const status = (mac) => wrapper.find(`[data-test="status-${mac}"]`)
    // 沒有 IP：沒辦法 Ping，待確認
    expect(status('AA:00:00:00:00:01').text()).toBe('待確認')
    expect(status('AA:00:00:00:00:01').attributes('title')).toBe('沒有 IP，沒辦法 Ping')
    expect(wrapper.find('[data-test="ip-AA:00:00:00:00:01"]').text()).toBe('沒有 IP')
    // 指標和基準不一樣：不通過，說是哪幾個，並說怎麼辦
    expect(status('AA:00:00:00:00:02').classes()).toContain('fail')
    expect(status('AA:00:00:00:00:02').attributes('title')).toBe('基準有、現在沒有值：ACL。現在這樣才是對的話，把基準換成最新的快照')
    expect(status('AA:00:00:00:00:03').classes()).toContain('fail')
    expect(status('AA:00:00:00:00:03').attributes('title')).toBe('和基準不一樣：速率。現在這樣才是對的話，把基準換成最新的快照')
    // 系統知道這次撈取失敗：沒得比，待確認，原因寫哪些沒撈到
    expect(status('AA:00:00:00:00:04').classes()).toContain('pending')
    expect(status('AA:00:00:00:00:04').attributes('title')).toBe('這次撈取失敗：連線狀態、速率、雙工，沒得比')
    expect(wrapper.find('[data-test="ind-AA:00:00:00:00:04-速率"]').classes()).toContain('unread')
  })

  it('marks a passing client whose indicators were never there, even one seen nowhere', async () => {
    // 一直沒有 ACL：通過，但那一格標出來
    server.listing.items[0] = row(1, 'AA:00:00:00:00:01', 'ok', { blank: ['ACL'] })
    // 看不到接在哪裡、基準和現在什麼指標都沒有：合成一格「全部指標」
    server.listing.items[1] = row(2, 'AA:00:00:00:00:02', 'ok', {
      missing: true, switch_hostname: null, interface_name: null,
      blank: ['連線狀態', '速率', '雙工', 'VLAN', 'ACL'],
    })
    const wrapper = await mountPage()
    const acl = wrapper.find('[data-test="ind-AA:00:00:00:00:01-ACL"]')
    expect(acl.classes()).toContain('blank')
    expect(acl.attributes('title')).toContain('基準和現在都沒有值')
    const all = wrapper.find('[data-test="ind-AA:00:00:00:00:02-全部指標"]')
    expect(all.classes()).toContain('blank')
    expect(wrapper.findAll('[data-test^="ind-AA:00:00:00:00:02-"]')).toHaveLength(1)
  })

  it('compares the ping with the baseline too: down then and now passes, down then and up now waits', async () => {
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', { ping: 'fail', pings: ['fail', 'fail', 'fail'], base_ping: 'fail' })
    server.listing.items[3] = row(4, 'AA:00:00:00:00:04', 'pending', { ping: 'ok', pings: ['fail', 'fail', 'ok'], base_ping: 'fail' })
    const wrapper = await mountPage()
    const status = (mac) => wrapper.find(`[data-test="status-${mac}"]`)
    expect(status('AA:00:00:00:00:03').text()).toBe('通過')
    expect(status('AA:00:00:00:00:03').attributes('title')).toBe('基準時就 Ping 不到，現在也一樣：和基準一樣，通過')
    expect(status('AA:00:00:00:00:04').text()).toBe('待確認')
    expect(status('AA:00:00:00:00:04').attributes('title')).toBe('基準時 Ping 不到，現在通了：把基準換成一張正常的快照')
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
    server.listing.counts = { fail: 0, pending: 2, ok: 0, ignored: 2 }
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
    expect(wrapper.find('[data-test="filter-all"]').text()).toContain('4')
    expect(wrapper.find('[data-test="filter-fail"]').text()).toContain('0')
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('2')
  })

  it('marks a client whose baseline snapshot someone picked', async () => {
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', {
      accepted: { by: 'pm', at: '2026-01-01T02:00:00', snapshot: T[2] },
    })
    const wrapper = await mountPage()
    const status = wrapper.find('[data-test="status-AA:00:00:00:00:03"]')
    expect(status.text()).toBe('通過自選基準')
    expect(status.find('small').text()).toBe('自選基準')
    expect(status.attributes('title')).toBe('pm 選了基準快照；和它一樣，通過')
    expect(wrapper.find('[data-test="row-AA:00:00:00:00:03"]').classes()).toContain('ok')
    // 系統自己抓的基準不多寫
    const plain = wrapper.find('[data-test="status-AA:00:00:00:00:04"]')
    expect(plain.text()).toBe('通過')
    expect(plain.find('small').exists()).toBe(false)

    // 舊版留下的人工通過（沒有記是哪一張快照）照舊標「人工」
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', { accepted: { by: 'pm', at: '2026-01-01T02:00:00' } })
    const old = await mountPage()
    expect(old.find('[data-test="status-AA:00:00:00:00:03"] small').text()).toBe('人工')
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
    // 選取留著：按錯了旁邊的「取消略過」馬上改得回來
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

  it('re-bases every ticked client on one snapshot, asking only once', async () => {
    api.put.mockResolvedValue({ data: { changed: 2, skipped: 0 } })
    window.confirm = vi.fn(() => false)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:03"]').setValue(true)
    // 沒有「通過」按鈕了：選一張快照當基準
    expect(wrapper.find('[data-test="accept-picked"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="unaccept-picked"]').exists()).toBe(false)
    const select = () => wrapper.find('[data-test="baseline-picked"]')
    // 最新的那張一項，其餘舊的快照新 → 舊；沒有人選過基準就沒有「改回系統抓的」
    expect(select().findAll('option').map((o) => o.attributes('value'))).toEqual(['', 'latest', T[1], T[0]])

    // 按了取消就什麼都不做
    await select().setValue('latest')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.put).not.toHaveBeenCalled()
    expect(select().element.value).toBe('') // 下拉選單當按鈕用：選完回到原位

    window.confirm = vi.fn(() => true)
    const before = api.get.mock.calls.length
    await select().setValue('latest')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1) // 整批只問一次
    expect(window.confirm.mock.calls[0][0]).toContain('2 個客戶端')
    expect(window.confirm.mock.calls[0][0]).toContain('最新的快照')
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/baseline`, { client_ids: [1, 3] })
    expect(api.get.mock.calls.length).toBeGreaterThan(before) // 改完重新撈清單

    // 也可以選比較早的那一張
    await select().setValue(T[0])
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/baseline`, { client_ids: [1, 3], at: T[0] })
    expect(select().element.value).toBe('')
    expect(api.put.mock.calls.every(([url]) => !url.endsWith('/accept'))).toBe(true)
  })

  it('puts ticked clients back on the system baseline, and takes a skip back, each named for what it does', async () => {
    api.put.mockResolvedValue({ data: { changed: 2, skipped: 0 } })
    window.confirm = vi.fn(() => true)
    server.listing.items[1].accepted = { by: 'pm', at: '2026-01-01T00:00:00Z', snapshot: T[1] }
    server.listing.items[3].ignored = true
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:02"]').setValue(true)
    await wrapper.find('[data-test="pick-AA:00:00:00:00:04"]').setValue(true)
    // 不寫「復原」：直接說做的是什麼；也沒有「移除」
    const auto = wrapper.find('[data-test="baseline-picked"] option[value="auto"]')
    expect(auto.text()).toBe('改回系統抓的基準')
    expect(wrapper.find('[data-test="unskip-picked"]').text()).toBe('取消略過')
    expect(wrapper.find('[data-test="remove-picked"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="picked-bar"]').text()).not.toContain('復原')

    await wrapper.find('[data-test="baseline-picked"]').setValue('auto')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(window.confirm.mock.calls[0][0]).toContain('改回系統抓的')
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/baseline`, { client_ids: [2, 4], auto: true })

    window.confirm.mockClear()
    await wrapper.find('[data-test="unskip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/ignore`, { client_ids: [2, 4], ignored: false })
  })

  it('reports a batch change the server refused', async () => {
    api.put.mockRejectedValue({ response: { status: 403, data: { detail: '沒有權限' } } })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    await wrapper.find('[data-test="baseline-picked"]').setValue('latest')
    await flushPromises()
    expect(wrapper.find('[data-test="error"]').text()).toBe('沒有權限')
    // 失敗後要能再選
    expect(wrapper.find('[data-test="baseline-picked"]').attributes('disabled')).toBeUndefined()
  })

  it('says how many clients were not in the chosen snapshot and kept their baseline', async () => {
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="pick-AA:00:00:00:00:01"]').setValue(true)
    api.put.mockResolvedValue({ data: { changed: 0, skipped: 1 } })
    await wrapper.find('[data-test="baseline-picked"]').setValue(T[0])
    await flushPromises()
    expect(wrapper.find('[data-test="error"]').text()).toBe('1 個不在那張快照裡，基準沒有改')
  })

  it('skips a client with one toggle that is always there: asks before skipping, not before taking it back', async () => {
    api.put.mockResolvedValue({ data: { ignored: true } })
    const ask = vi.fn(() => false)
    window.confirm = ask
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    const toggle = () => wrapper.find('[data-test="skip-toggle-AA:00:00:00:00:03"]')
    // 舊的兩顆（略過 / 取消略過）合成一顆開關
    expect(wrapper.find('[data-test="skip-AA:00:00:00:00:03"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="unskip-AA:00:00:00:00:03"]').exists()).toBe(false)
    expect(toggle().text()).toBe('略過')
    expect(toggle().attributes('aria-pressed')).not.toBe('true')
    expect(wrapper.find('[data-test="ignored-note"]').exists()).toBe(false)
    await toggle().trigger('click')
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0][0]).toContain('AA:00:00:00:00:03')
    expect(api.put).not.toHaveBeenCalled() // 按了取消就什麼都不做

    ask.mockReturnValue(true)
    server.listing.counts = { ...server.listing.counts, pending: 1, ignored: 1 }
    server.listing.items[2].ignored = true
    server.detail.ignored = true
    await toggle().trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/3/ignore`, { ignored: true })
    // 狀態照舊，只多一個「略過」的小標
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('待確認')
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:03"]').text()).toBe('略過')
    expect(wrapper.find('[data-test="filter-ignored"]').text()).toContain('1')
    expect(wrapper.find('[data-test="filter-all"]').text()).toContain('4') // 略過的還是在全部裡
    expect(wrapper.find('[data-test="filter-pending"]').text()).toContain('1') // 不再算待確認
    expect(wrapper.find('[data-test="ignored-note"]').text()).toBe('已略過：排到最後面，照常監控、不計入通過率。你略過的系統不會自己取消，要按「取消略過」。')
    expect(toggle().text()).toBe('取消略過')
    expect(toggle().attributes('aria-pressed')).toBe('true')
    expect(toggle().classes()).toContain('on')

    // 取消不用再問一次
    ask.mockClear()
    server.listing.counts = { ...server.listing.counts, ignored: 0 }
    server.listing.items[2].ignored = false
    server.detail.ignored = false
    await toggle().trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/3/ignore`, { ignored: false })
    expect(ask).not.toHaveBeenCalled()
    expect(toggle().text()).toBe('略過')
    expect(wrapper.find('[data-test="ignored-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="skipped-AA:00:00:00:00:03"]').exists()).toBe(false)
  })

  it('picks the baseline snapshot of one client in its detail, and can go back to the system one', async () => {
    api.put.mockResolvedValue({ data: { changed: 1, skipped: 0 } })
    const ask = vi.fn(() => true)
    window.confirm = ask
    server.listing.items[2] = { ...server.listing.items[2], status: 'fail', base_ping: 'ok' }
    Object.assign(server.detail, { status: 'fail', base_ping: 'ok' })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()

    // 沒有人工通過：通過的方法是把「現在這張」選成基準
    expect(wrapper.find('[data-test="accept-AA:00:00:00:00:03"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="unaccept-AA:00:00:00:00:03"]').exists()).toBe(false)
    // 不用下拉選單：每一次快照的表格直接攤開，在看得到內容的那一張上面選
    expect(wrapper.find('[data-test="baseline-select"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="grid-speed"]').exists()).toBe(true)
    const pick = (i) => wrapper.find(`[data-test="set-baseline-${i}"]`)
    expect([0, 1, 2].map((i) => pick(i).exists())).toEqual([true, true, true])
    expect(pick(2).text()).toBe('設為基準')
    expect(wrapper.find('[data-test="baseline-time"]').text()).toBe('還沒有')
    expect(wrapper.find('[data-test="accepted-note"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="baseline-auto"]').exists()).toBe(false)
    // 為什麼不通過寫在明細最上面，紅色
    const why = wrapper.find('[data-test="status-note"]')
    expect(why.text()).toBe('和基準不一樣：速率。現在這樣才是對的話，把基準換成最新的快照。')
    expect(why.classes()).toContain('bad')

    const accepted = { by: 'pm', at: '2026-01-01T02:00:00', snapshot: T[2] }
    server.listing.counts = { fail: 1, pending: 1, ok: 2, ignored: 0 }
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'ok', { accepted, base_ping: 'ok' })
    Object.assign(server.detail, { status: 'ok', changed: [], accepted, base_ping: 'ok' })
    server.detail.columns[2].baseline = true
    await pick(2).trigger('click')
    await flushPromises()
    expect(ask).not.toHaveBeenCalled() // 只改一個不用問
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/baseline`, { client_ids: [3], at: T[2] })
    // 清單和明細都換成新的
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('通過自選基準')
    expect(wrapper.find('[data-test="baseline-time"]').text()).not.toBe('還沒有')
    expect(wrapper.find('[data-test="accepted-note"]').text()).toBe('pm 選的')
    expect(wrapper.find('[data-test="status-note"]').exists()).toBe(false)
    // 選的那一張標出來，它上面沒有「設為基準」；別張還可以選
    expect(wrapper.find('[data-test="baseline-col-2"]').text()).toBe('基準')
    expect(wrapper.find('[data-test="baseline-col-0"]').exists()).toBe(false)
    expect([0, 1, 2].map((i) => pick(i).exists())).toEqual([true, true, false])
    // 對照表的左邊就是基準那一張
    expect(wrapper.find('[data-test="compare"] thead').text()).toContain('基準快照')
    expect(wrapper.find('[data-test="compare"] thead').text()).not.toContain('維修前')

    // 改回系統抓的
    server.listing = listing()
    server.detail = detail()
    await wrapper.find('[data-test="baseline-auto"]').trigger('click')
    await flushPromises()
    expect(ask).not.toHaveBeenCalled()
    expect(api.put).toHaveBeenLastCalledWith(`/clients/${MID}/baseline`, { client_ids: [3], auto: true })
    expect(wrapper.find('[data-test="status-AA:00:00:00:00:03"]').text()).toBe('待確認')
    expect(wrapper.find('[data-test="accepted-note"]').exists()).toBe(false)
    expect(api.put.mock.calls.every(([url]) => !url.endsWith('/accept'))).toBe(true)
  })

  it('keeps the skip toggle and the baseline choice there whatever the status', async () => {
    const open = async (status, extra = {}) => {
      server.listing.items[2] = row(3, 'AA:00:00:00:00:03', status, extra)
      server.detail = { ...detail(), status, changed: [], ...extra }
      const wrapper = await mountPage()
      await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
      await flushPromises()
      return wrapper
    }
    const always = (wrapper) => {
      expect(wrapper.find('[data-test="skip-toggle-AA:00:00:00:00:03"]').text()).toBe('略過')
      expect(wrapper.find('[data-test="set-baseline-2"]').exists()).toBe(true)
      expect(wrapper.find('[data-test="accept-AA:00:00:00:00:03"]').exists()).toBe(false)
    }

    // 不通過：紅色的狀態、紅色的說明
    const failed = await open('fail', { ping: 'fail', base_ping: 'ok' })
    expect(failed.find('[data-test="status-AA:00:00:00:00:03"]').classes()).toEqual(
      expect.arrayContaining(['tag', 'status', 'fail']),
    )
    expect(failed.find('[data-test="drawer"] header .status').classes()).toContain('fail')
    expect(failed.find('[data-test="drawer"] header .status').text()).toBe('不通過')
    expect(failed.find('[data-test="status-note"]').text()).toBe('基準時 Ping 得到，現在 Ping 不到。現在這樣才是對的話，把基準換成最新的快照。')
    expect(failed.find('[data-test="status-note"]').classes()).toContain('bad')
    always(failed)

    // 待確認（從來沒通過）
    const waiting = await open('pending', { ping: 'fail', base_ping: 'none' })
    expect(waiting.find('[data-test="drawer"] header .status').classes()).toContain('pending')
    expect(waiting.find('[data-test="drawer"] header .status').text()).toBe('待確認')
    expect(waiting.find('[data-test="status-note"]').text()).toBe('從來沒有 Ping 通過。')
    expect(waiting.find('[data-test="status-note"]').classes()).toContain('warn')
    always(waiting)

    // 通過：一樣可以略過、可以換基準
    const fine = await open('ok')
    expect(fine.find('[data-test="drawer"] header .status').classes()).toContain('ok')
    expect(fine.find('[data-test="status-note"]').exists()).toBe(false)
    always(fine)
  })

  it('offers a live ping in the detail of a client that has an IP', async () => {
    api.post.mockResolvedValue({ data: { ip: '10.1.1.3', ping: 'ok' } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(api.post).not.toHaveBeenCalled() // 打開明細不會自己開始 Ping
    await wrapper.find('[data-test="live-ping-toggle"]').trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith(`/clients/${MID}/3/ping`)
    expect(wrapper.find('[data-test="live-ping-lights"] .dot').classes()).toContain('ok')
    // 點一次只 Ping 一次，不會自己一直打
    vi.advanceTimersByTime(60000)
    await flushPromises()
    expect(api.post).toHaveBeenCalledTimes(1)

    // 沒有 IP 的沒得 Ping：沒有這顆
    server.listing.items[2] = row(3, 'AA:00:00:00:00:03', 'pending', { ip_address: null, ping: 'none' })
    const bare = await mountPage()
    await bare.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(bare.find('[data-test="live-ping-toggle"]').exists()).toBe(false)
  })

  it('offers no drawer actions for a client that has no case yet', async () => {
    // 沒有案件編號（還沒建檔）時，沒有東西可以按
    server.detail.case_id = null
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="detail"]').exists()).toBe(true)
    for (const name of ['accept', 'skip', 'skip-toggle', 'restore']) {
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

  it('says so when the system skipped a client by itself', async () => {
    server.listing.counts = { ...server.listing.counts, pending: 1, ignored: 1 }
    server.listing.items[2].ignored = true
    server.listing.items[2].ignored_by = 'system'
    server.listing.items[2].ignored_reason = 'no_ip'
    server.detail.ignored = true
    server.detail.ignored_by = 'system'
    const wrapper = await mountPage()

    const tag = wrapper.find('[data-test="skipped-AA:00:00:00:00:03"]')
    expect(tag.text()).toBe('自動略過：沒有 IP')
    expect(tag.attributes('title')).toContain('沒有 IP')
    await wrapper.find('[data-test="row-AA:00:00:00:00:03"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="ignored-note"]').text()).toContain('系統自動略過')
    expect(wrapper.find('[data-test="skip-toggle-AA:00:00:00:00:03"]').text()).toBe('取消略過')

    // 只在 Port-Channel 上看得到的：原因寫在標籤上
    server.listing.items[2].ignored_reason = 'port_channel'
    const other = await mountPage()
    expect(other.find('[data-test="skipped-AA:00:00:00:00:03"]').text()).toBe('自動略過：Port-Channel')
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

  it('searches every column from one box, adds conditions as chips, and picks everything that matches', async () => {
    api.put.mockResolvedValue({ data: { changed: 3 } })
    server.listing.total = 2400
    server.listing.items[0].switch_hostname = 'F1-B2-C3-D4-E5-TOR-0123456789-LONG-NAME'
    server.ids = [1, 2, 3, 4, 5, 6]
    server.listing.facets = { 'has_ip:no': 7, 'place:outside': 3, 'ping:fail': 0 }
    const wrapper = await mountPage()
    // 交換器名稱寫全名，不省略
    expect(wrapper.find('[data-test="where-AA:00:00:00:00:01"]').text()).toBe('F1-B2-C3-D4-E5-TOR-0123456789-LONG-NAME')
    expect(wrapper.find('[data-test="clear-filters"]').exists()).toBe(false)
    // 沒有每一欄各自的輸入框：一個搜尋框搜全部欄位
    expect(wrapper.find('[data-test="column-filters"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="search"]').attributes('title')).toContain('每一欄都搜得到')
    // 條件藥丸：有這種客戶端的才出現，帶數量
    expect(wrapper.find('[data-test="cond-has_ip-no"]').text().replace(/\s+/g, ' ')).toBe('沒有 IP 7')
    expect(wrapper.find('[data-test="cond-ping-fail"]').exists()).toBe(false)

    // 打字停一下才送；按藥丸馬上送。條件一起帶
    await wrapper.find('[data-test="search"]').setValue(' TOR vlan ')
    vi.advanceTimersByTime(300)
    await flushPromises()
    await wrapper.find('[data-test="cond-has_ip-no"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-test="cond-place-outside"]').trigger('click')
    await flushPromises()
    const wanted = { search: 'TOR vlan', status: '', has_ip: 'no', place: 'outside' }
    expect(wrapper.find('[data-test="cond-has_ip-no"]').classes()).toContain('on')
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, { params: { ...wanted, page: 1, limit: 50 } })

    // 這一頁全勾 → 可以一次選到符合條件的全部，再整批略過
    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="pick-all"]').setValue(true)
    await wrapper.find('[data-test="pick-everything"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenCalledWith(`/clients/${MID}/ids`, { params: wanted })
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 6 個')
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/clients/${MID}/ignore`, { client_ids: [1, 2, 3, 4, 5, 6], ignored: true })

    await wrapper.find('[data-test="clear-filters"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, { params: { search: 'TOR vlan', status: '', page: 1, limit: 50 } })
    // 再按一次同一顆就取消
    await wrapper.find('[data-test="cond-has_ip-no"]').trigger('click')
    await wrapper.find('[data-test="cond-has_ip-no"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(`/clients/${MID}`, { params: { search: 'TOR vlan', status: '', page: 1, limit: 50 } })
  })
})