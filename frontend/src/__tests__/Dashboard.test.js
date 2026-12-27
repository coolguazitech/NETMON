import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

const routeState = vi.hoisted(() => ({ query: {} }))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
  useRoute: () => routeState,
}))
vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), put: vi.fn() },
}))
vi.mock('@/utils/auth', async () => {
  const { ref } = await import('vue')
  return { canWrite: ref(true) }
})

import Dashboard from '../views/Dashboard.vue'
import api from '@/utils/api'

const MID = 'MAINT-001'

const check = (title, total, pass, fail = 0, pending = 0) => ({
  title, total_count: total, pass_count: pass, fail_count: fail, pending_count: pending,
  ignored_count: 0, pass_rate: total ? Math.floor((pass / total) * 100) : 0,
  status: !total ? 'no-data' : fail ? 'error' : pending ? 'pending' : 'success',
  summary: '', collection_errors: 0,
})

const summary = (extra = {}) => ({
  maintenance_id: MID,
  indicators: {
    ping: check('設備 Ping', 10, 10),
    version: check('版本', 8, 6, 1, 1),
    uplink: check('UPLINK', 4, 3, 0, 1),
    transceiver: check('光模組', 10, 10),
    power: check('電源', 10, 10),
    fan: check('風扇', 10, 10),
    error_count: check('介面錯誤', 10, 10),
  },
  overall: { total_count: 62, pass_count: 59, fail_count: 1, pending_count: 2, pass_rate: 95, status: 'warning' },
  clients: { total: 200, ok: 150, moved: 40, fail: 10, pass_count: 190, pass_rate: 95 },
  devices: { in_scope: 10, not_in_scope: 3 },
  setup: {
    version: { models: 3, models_without_standard: ['N9K'] },
    links: { confirmed: 3, to_confirm: 1, changed: 0, no_upstream: 0, unmarked_gateways: [] },
    ai: { enabled: true, waiting_parse: 0, waiting_version: 1 },
  },
  ...extra,
})

const details = {
  version: {
    failures: [
      { device_id: 7, device: 'SW-7', ip: '10.0.0.7', state: 'fail', reason: '目前 17.6.5，標準 17.9.4', ignored: false },
      { device_id: 8, device: 'SW-8', ip: '10.0.0.8', state: 'pending', reason: '等待 AI 判定', ignored: false },
    ],
  },
  ping: { failures: [] },
}

let server

function install() {
  api.get.mockImplementation(async (url) => {
    if (url === '/dashboard/config/frontend') return { data: { polling_interval_seconds: 30 } }
    if (url.endsWith('/summary')) return { data: structuredClone(server.summary) }
    if (url.endsWith('/history')) return { data: { points: structuredClone(server.history || []), interval_seconds: 600 } }
    const match = url.match(/indicator\/(\w+)\/details$/)
    if (match) return { data: structuredClone(server.details[match[1]] || { failures: [] }) }
    if (url === `/inventory/${MID}/uplinks`) return { data: { devices: [], unmarked_gateways: [], counts: {} } }
    if (url === `/inventory/${MID}/devices/7/data`) return { data: structuredClone(server.deviceData) }
    if (url === `/inventory/${MID}`) return { data: { devices: [] } }
    if (url.endsWith('/version-standards')) return { data: { standards: {}, models: [], results: {}, ai_enabled: true } }
    if (url === '/maintenance') return { data: [] }
    throw new Error(`unexpected GET ${url}`)
  })
}

async function mountPage(maintenanceId = MID) {
  const wrapper = mount(Dashboard, {
    global: {
      provide: { maintenanceId: ref(maintenanceId) },
      stubs: { teleport: true, 'router-link': { template: '<a><slot /></a>' } },
    },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  server = { summary: summary(), details: structuredClone(details) }
  install()
})
afterEach(() => vi.useRealTimers())

describe('Dashboard', () => {
  it('asks for a maintenance when none is selected', async () => {
    const wrapper = await mountPage('')
    expect(wrapper.find('[data-test="no-maintenance"]').exists()).toBe(true)
    expect(api.get).not.toHaveBeenCalledWith(expect.stringContaining('/summary'))
  })

  it('says how old the device acceptance data is and flags an overdue refresh', async () => {
    vi.setSystemTime(new Date('2026-12-20T10:00:00Z'))
    const age = async (at) => {
      server.summary.setup.last_full_collect = at
      return (await mountPage()).find('[data-test="full-collect-age"]')
    }
    expect((await age(null)).exists()).toBe(false)
    const fresh = await age('2026-12-20T09:48:00Z')
    expect(fresh.text()).toContain('12 分鐘前')
    expect(fresh.classes()).not.toContain('text-amber-300')
    const old = await age('2026-12-20T07:45:00Z')
    expect(old.text()).toContain('2 小時 15 分鐘前')
    expect(old.classes()).toContain('text-amber-300')
  })

  it('shows client acceptance and device acceptance as two separate rates', async () => {
    const wrapper = await mountPage()
    const clients = wrapper.find('[data-test="clients"]')
    expect(clients.find('[data-test="client-rate"]').text()).toBe('95%')
    expect(clients.text()).toContain('190 通過')
    expect(clients.text()).toContain('其中 40 個換了位置')
    expect(clients.text()).toContain('10 不通過')

    const devices = wrapper.find('[data-test="devices"]')
    expect(devices.find('[data-test="device-rate"]').text()).toBe('95%')
    await devices.find('[data-test="device-help"]').trigger('click')
    expect(devices.text()).toContain('只看列入驗收的 10 台設備')
    expect(devices.text()).toContain('另有 3 台')
    expect(devices.text()).toContain('2 待確認')
  })

  it('renders one card per check, with failed and pending counted apart', async () => {
    const wrapper = await mountPage()
    expect(wrapper.findAll('[data-test^="card-"]').length).toBe(7)
    const version = wrapper.find('[data-test="card-version"]').text()
    // 圓環寫通過率，旁邊寫幾台過、幾台不過；沒有待確認的就不列那一行
    expect(wrapper.find('[data-test="main-version"]').text().replace(/\s+/g, ' ')).toBe('75%6 通過1 不通過1 待確認')
    expect(wrapper.find('[data-test="main-version"] .ico').exists()).toBe(false)
    expect(version).toContain('版本')
    expect(wrapper.find('[data-test="main-uplink"]').text().replace(/\s+/g, ' ')).toBe('75%3 通過0 不通過1 待確認')
    expect(wrapper.find('[data-test="main-ping"]').text().replace(/\s+/g, ' ')).toBe('100%10 通過0 不通過')
    expect(wrapper.find('[data-test="card-port_channel"]').exists()).toBe(false)
  })

  it('opens the first check that has a problem and lists why', async () => {
    const wrapper = await mountPage()
    const panel = wrapper.find('[data-test="details"]')
    expect(panel.text()).toContain('版本')
    expect(panel.find('[data-test="item-SW-7"]').text()).toContain('不通過')
    expect(panel.find('[data-test="item-SW-7"]').text()).toContain('目前 17.6.5，標準 17.9.4')
    // 先看不通過的；待確認的在自己的分頁
    expect(panel.find('[data-test="item-SW-8"]').exists()).toBe(false)
    await wrapper.find('[data-test="tab-pending"]').trigger('click')
    expect(panel.find('[data-test="item-SW-8"]').text()).toContain('待確認')

    await wrapper.find('[data-test="card-ping"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="all-pass"]').text()).toBe('全部通過。')
  })

  it('opens the collected data of a device when its row is clicked', async () => {
    server.deviceData = { data: { get_version: {
      collected_at: '2026-12-20T02:30:00', error: null,
      rows: [{ packages: ['boot-17.6.5.bin', 'system-17.6.5.bin'] }],
    } } }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="raw-SW-7"]').exists()).toBe(false)

    await wrapper.find('[data-test="item-SW-7"]').trigger('click')
    await flushPromises()
    const raw = wrapper.find('[data-test="raw-SW-7"]')
    expect(raw.text()).toContain('設備回報的版本')
    expect(raw.text()).toContain('system-17.6.5.bin')
    expect(raw.text()).toContain('撈取時間')

    await wrapper.find('[data-test="item-SW-7"]').trigger('click')
    expect(wrapper.find('[data-test="raw-SW-7"]').exists()).toBe(false)

    // Ping 沒有原始資料可看
    await wrapper.find('[data-test="card-ping"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="details"]').find('tr.cursor-pointer').exists()).toBe(false)
  })

  it('shows a change the moment the numbers move, without waiting for the next record', async () => {
    // 上一次記錄時是 3 不通過、0 待確認；現在的摘要是 1 不通過、2 待確認
    server.history = [
      { at: '2026-01-01T00:00:00', device_total: 62, device_fail: 3, device_pending: 0, client_total: 200, client_fail: 10, client_pending: 0 },
      { at: '2026-01-01T00:10:00', device_total: 62, device_fail: 3, device_pending: 0, client_total: 200, client_fail: 10, client_pending: 0 },
    ]
    const wrapper = await mountPage()
    const device = wrapper.find('[data-test="device-changes"]')
    expect(device.findAll('li')).toHaveLength(1)
    expect(device.find('[data-test="change-fail"]').text()).toBe('3→1')
    expect(device.find('[data-test="change-pending"]').text()).toBe('0→2')
    // 客戶端的數字沒變：不多出一筆
    expect(wrapper.find('[data-test="client-changes"]').find('li').exists()).toBe(false)
  })

  it('searches the devices of any check by name or IP', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="tab-all"]').trigger('click')
    const shown = () => ['SW-7', 'SW-8'].filter((n) => wrapper.find(`[data-test="item-${n}"]`).exists())
    expect(shown()).toEqual(['SW-7', 'SW-8'])

    await wrapper.find('[data-test="detail-search"]').setValue('sw-8')
    expect(shown()).toEqual(['SW-8'])
    await wrapper.find('[data-test="detail-search"]').setValue('10.0.0.7')
    expect(shown()).toEqual(['SW-7'])
    // 分頁上的數量不跟著搜尋變
    expect(wrapper.find('[data-test="tab-all"]').text()).toContain('2')
  })

  it('lets a writer tick devices and exclude them from one check in one go', async () => {
    api.put.mockResolvedValue({ data: { ignored: true } })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
    // 勾選本身不問、不送
    window.confirm = vi.fn(() => false)
    await wrapper.find('[data-test="pick-SW-7"]').setValue(true)
    expect(window.confirm).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 1 台')
    expect(wrapper.find('[data-test="unskip-picked"]').exists()).toBe(false)

    // 整批只問一次；按取消就不送
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(window.confirm.mock.calls[0][0]).toContain('所選 1 台設備的「版本」都略過')
    expect(api.put).not.toHaveBeenCalled()

    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="tab-all"]').trigger('click')
    await wrapper.find('[data-test="pick-all"]').setValue(true)
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.put.mock.calls.map((c) => c[0])).toEqual([
      `/dashboard/maintenance/${MID}/device/7/toggle-ignore/version`,
      `/dashboard/maintenance/${MID}/device/8/toggle-ignore/version`,
    ])
  })

  it('puts skipped devices back without asking, and leaves the others alone', async () => {
    server.details.version = { failures: [
      { device_id: 7, device: 'SW-7', ip: '10.0.0.7', state: 'fail', reason: '目前 17.6.5，標準 17.9.4', ignored: true },
      { device_id: 8, device: 'SW-8', ip: '10.0.0.8', state: 'fail', reason: '目前 17.6.5，標準 17.9.4', ignored: false },
    ] }
    api.put.mockResolvedValue({ data: {} })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="tab-all"]').trigger('click')
    await wrapper.find('[data-test="pick-all"]').setValue(true)
    await wrapper.find('[data-test="unskip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(api.put.mock.calls.map((c) => c[0])).toEqual([
      `/dashboard/maintenance/${MID}/device/7/toggle-ignore/version`,
    ])
    expect(wrapper.find('[data-test="picked-bar"]').exists()).toBe(false)
  })

  it('judges versions without opening each device', async () => {
    server.summary.indicators.version = check('版本', 10, 8, 0)
    server.details.version = { failures: [
      { device_id: 7, device: 'SW-7', ip: '10.0.0.7', state: 'pending', reason: '待確認：目前 17.9.4a，標準 17.9.4', ignored: false },
      { device_id: 8, device: 'SW-8', ip: '10.0.0.8', state: 'pending', reason: '待確認：目前 17.9.4a，標準 17.9.4', ignored: false },
    ] }
    api.put.mockResolvedValue({ data: {} })
    window.confirm = vi.fn(() => true)
    const wrapper = await mountPage()
    await wrapper.find('[data-test="card-version"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-test="version-match-SW-7"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/version-override`, { device_id: 7, verdict: 'match' })
    expect(window.confirm).not.toHaveBeenCalled()

    api.put.mockClear()
    await wrapper.find('[data-test="version-match-all"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledTimes(2)

  })

  it('lists devices that passed too, so a verdict can be overturned', async () => {
    server.summary.indicators.version = check('版本', 10, 10, 0)
    server.details.version = { failures: [], passed: [
      { device_id: 7, device: 'SW-7', ip: '10.0.0.7', state: 'pass', reason: '', detail: '目前 17.9.4，標準 17.9.4', manual: false, ai: '', ignored: false },
      { device_id: 9, device: 'SW-9', ip: '10.0.0.9', state: 'pass', reason: '', detail: '目前 17.09.04，標準 17.9.4', manual: false, ai: 'AI 判定', ignored: false },
      { device_id: 8, device: 'SW-8', ip: '10.0.0.8', state: 'pass', reason: '', detail: '目前 17.9.4a，標準 17.9.4', manual: true, ignored: false },
    ] }
    api.put.mockResolvedValue({ data: {} })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="card-version"]').trigger('click')
    await flushPromises()

    // 沒有不通過也沒有待確認：直接停在已通過，看得到每一台是拿什麼比的
    expect(wrapper.find('[data-test="tab-passed"]').text()).toContain('3')
    expect(wrapper.find('[data-test="reason-SW-7"]').text()).toContain('目前 17.9.4，標準 17.9.4')
    expect(wrapper.find('[data-test="pick-SW-7"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="version-match-SW-7"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="version-clear-SW-7"]').exists()).toBe(false)

    // 字面一模一樣的不用人判；AI 判的才給改
    expect(wrapper.find('[data-test="version-mismatch-SW-7"]').exists()).toBe(false)
    await wrapper.find('[data-test="version-mismatch-SW-9"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/version-override`, { device_id: 9, verdict: 'mismatch' })
    await wrapper.find('[data-test="version-clear-SW-8"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/version-override`, { device_id: 8, verdict: null })

    await wrapper.find('[data-test="tab-pending"]').trigger('click')
    expect(wrapper.find('[data-test="tab-empty"]').exists()).toBe(true)
  })

  it('lets a writer start the interface error count over, for one device or all', async () => {
    server.summary.indicators.error_count = check('介面錯誤', 10, 9, 1)
    server.details.error_count = { failures: [
      { device_id: 7, device: 'SW-7', ip: '10.0.0.7', state: 'fail', reason: '比第一次撈到時增加：Gi1/0/1 錯誤數 +5', ignored: false },
    ] }
    api.put.mockResolvedValue({ data: { updated: 1 } })
    const original = window.confirm
    const confirm = vi.fn(() => true)
    window.confirm = confirm
    const wrapper = await mountPage()
    await wrapper.find('[data-test="card-error_count"]').trigger('click')
    await flushPromises()
    // 原因拆成標籤：出問題的介面最醒目，不是整句話
    const reason = wrapper.find('[data-test="reason-SW-7"]')
    expect(reason.find('.why').classes()).toContain('bad')
    expect(reason.find('.why b').text()).toBe('Gi1/0/1')
    expect(reason.find('.why').text()).toContain('錯誤數 +5')

    await wrapper.find('[data-test="rebase-SW-7"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/error-baseline`, { device_ids: [7] })

    await wrapper.find('[data-test="rebase-all"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/error-baseline`, { device_ids: null })

    // 沒按確定就不送
    api.put.mockClear()
    confirm.mockReturnValue(false)
    await wrapper.find('[data-test="rebase-all"]').trigger('click')
    expect(api.put).not.toHaveBeenCalled()
    window.confirm = original
  })

  it('keeps the numbers fresh and says so when the server is unreachable', async () => {
    const wrapper = await mountPage()
    server.summary.clients.fail = 11
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(wrapper.find('[data-test="clients"]').text()).toContain('11 不通過')

    api.get.mockRejectedValue(new Error('down'))
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(wrapper.find('[data-test="fetch-error"]').text()).toBe('無法連線伺服器')
  })
})


describe('Dashboard — 匯出', () => {
  it('offers the report and the device sheet, and downloads the sheet', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:x')
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const wrapper = await mountPage()
    await wrapper.find('[data-test="export"] button').trigger('click')
    expect(wrapper.find('[data-test="export-preview"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="export-html"]').exists()).toBe(true)

    api.get.mockResolvedValueOnce({ data: new Blob(['csv']) })
    await wrapper.find('[data-test="export-devices-csv"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenLastCalledWith(
      `/reports/maintenance/${MID}/devices-csv`, { responseType: 'blob' },
    )
    expect(click).toHaveBeenCalled()
    expect(wrapper.find('[data-test="export-devices-csv"]').exists()).toBe(false)
    click.mockRestore()
  })
})


describe('Dashboard — 客戶端自動發現', () => {
  it('顯示消失、位置不確定、沒有 IP，並提醒還沒指定閘道', async () => {
    Object.assign(server.summary.clients, { uncertain: 2, no_ip: 7, outside: 3 })
    server.summary.setup.gateways = 0
    const wrapper = await mountPage()

    // 不通過不再細分；位置的事只在下面列數字
    expect(wrapper.find('[data-test="client-fail-kinds"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="clients"]').text()).not.toContain('曾通過')
    expect(wrapper.find('[data-test="clients"]').text()).not.toContain('從未通')
    const notes = wrapper.find('[data-test="client-notes"]').text()
    expect(notes).toContain('3 個不在這批設備底下')
    expect(notes).toContain('2 個位置不確定')
    expect(notes).toContain('7 個沒有 IP')
  })

  it('有閘道而且沒有異常時不多顯示任何東西', async () => {
    server.summary.setup.gateways = 1
    const wrapper = await mountPage()

    expect(wrapper.find('[data-test="client-fail-kinds"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="client-pending"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="client-notes"]').exists()).toBe(false)
  })

  it('有待確認的客戶端時另外列出來，沒有就不佔位置', async () => {
    Object.assign(server.summary.clients, {
      total: 200, ok: 150, moved: 30, fail: 6, pending: 14, pass_count: 180, pass_rate: 90,
    })
    const wrapper = await mountPage()
    const clients = wrapper.find('[data-test="clients"]')
    const pending = clients.find('[data-test="client-pending"]')
    expect(pending.text().replace(/\s+/g, ' ')).toBe('14 待確認')
    expect(pending.attributes('title')).toContain('從來沒有 Ping 通過')
    // 三個數字分開寫，待確認不混進不通過或通過
    expect(clients.text()).toContain('6 不通過')
    expect(clients.text()).toContain('180 通過')
    expect(clients.find('[data-test="client-rate"]').text()).toBe('90%')
    expect(clients.find('[data-test="client-fail-kinds"]').exists()).toBe(false)

    // 待確認的都處理完了：那一格跟著消失
    server.summary.clients.pending = 0
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(wrapper.find('[data-test="client-pending"]').exists()).toBe(false)

    // 後端舊版本沒有這個欄位時也一樣不顯示
    delete server.summary.clients.pending
    const old = await mountPage()
    expect(old.find('[data-test="client-pending"]').exists()).toBe(false)
  })
})


describe('Dashboard — 標示 AI 參與的地方', () => {
  it('只在明細列標出 AI，卡片和客戶端區塊不標', async () => {
    server.summary.indicators.version.ai_count = 3
    server.summary.clients.ai = 5
    server.details.version = {
      ...server.details.version,
      failures: [
        { device: 'sw-ai', ip: '10.0.0.9', device_id: 9, state: 'fail', reason: '目前 9.3(8)，標準 9.3.9', ignored: false, ai: 'AI 判定' },
        { device: 'sw-rule', ip: '10.0.0.8', device_id: 8, state: 'pending', reason: '還沒撈到資料', ignored: false, ai: '' },
      ],
    }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="card-ai-version"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="client-ai"]').exists()).toBe(false)

    await wrapper.find('[data-test="card-version"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="item-ai-sw-ai"]').text()).toBe('AI 判定')
    expect(wrapper.findAll('[data-ai-badge]')).toHaveLength(1)
  })

  it('suggests moving a replaced switch out of acceptance and does it in one click', async () => {
    const data = summary()
    data.setup.replaced = [
      { device_id: 7, hostname: 'OLD-ACC', ip: '10.0.0.7', clients: 12, moved: 11 },
    ]
    api.get.mockImplementation(async (url) => {
      if (url.includes('/summary')) return { data: structuredClone(data) }
      return { data: { items: [] } }
    })
    api.put.mockImplementation(async () => {
      data.setup.replaced = []
      return { data: { updated: 1 } }
    })
    const wrapper = mount(Dashboard, {
      global: { provide: { maintenanceId: ref(MID) }, stubs: { RouterLink: true, teleport: true } },
    })
    await flushPromises()

    const row = wrapper.find('[data-test="replaced-10.0.0.7"]')
    expect(row.text()).toContain('OLD-ACC')
    expect(row.text()).toContain('12 個客戶端中 11 個已在別台設備')

    await wrapper.find('[data-test="replaced-confirm-10.0.0.7"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/acceptance-scope`, {
      device_ids: [7], in_acceptance: false,
    })
    expect(wrapper.find('[data-test="replaced"]').exists()).toBe(false)
  })

  it('opens the check the assistant pointed at', async () => {
    routeState.query = { check: 'ping' }
    const wrapper = await mountPage()
    expect(api.get).toHaveBeenCalledWith(`/dashboard/maintenance/${MID}/indicator/ping/details`)
    routeState.query = {}
    wrapper.unmount()
  })
})
