import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

// vi.mock is hoisted above the imports, so shared mocks are created with vi.hoisted
const { canWrite, showMessage, showConfirm } = vi.hoisted(() => ({
  canWrite: { value: true, __v_isRef: true },
  showMessage: vi.fn(),
  showConfirm: vi.fn(),
}))
vi.mock('@/utils/auth', async () => {
  const { ref } = await import('vue')
  const state = ref(true)
  // keep one reactive ref but let tests flip it through the hoisted handle
  Object.defineProperty(canWrite, 'value', {
    get: () => state.value,
    set: (v) => { state.value = v },
  })
  return { canWrite: state }
})
vi.mock('@/composables/useToast', () => ({
  useToast: () => ({ showMessage, showConfirm }),
}))

import Inventory from '../views/Inventory.vue'
import api from '@/utils/api'

const MID = 'MAINT-001'

const device = (id, ip, extra = {}) => ({
  id, ip_address: ip, hostname: `SW-${id}`, vendor: 'HPE', model: 'FF 5710',
  serial_number: `SN-${id}`, access_method: 'snmp', is_reachable: true,
  probe_status: 'ok', probe_error: null, last_probed_at: null,
  description: null, ...extra,
})

const entry = (extra = {}) => ({
  version: 'R1', fan: { ok: 2, total: 2 }, power: { ok: 2, total: 2 },
  port_channel: { ok: 1, total: 1 }, interfaces: { ok: 10, total: 48 },
  transceivers: 4, neighbors: 2, mac_count: 30, error_interfaces: 0,
  last_collected_at: '2026-12-16T03:00:00', failed_items: [], ...extra,
})

// What the fake backend currently holds; tests mutate these.
let server

function install() {
  api.get.mockImplementation(async (url) => {
    if (url === `/inventory/${MID}`) return { data: structuredClone(server.inventory) }
    if (url === `/inventory/${MID}/summary`) return { data: structuredClone(server.summary) }
    if (url.endsWith('/data')) return { data: structuredClone(server.detail) }
    if (url.endsWith('/removal-impact')) return { data: structuredClone(server.impact || {}) }
    if (url === '/maintenance') return { data: structuredClone(server.maintenances || []) }
    if (url === '/inventory/OLD-MAINT/version-standards') return { data: { standards: server.otherStandards } }
    if (url.endsWith('/version-standards')) return { data: structuredClone(server.standards) }
    throw new Error(`unexpected GET ${url}`)
  })
}

async function mountPage(maintenanceId = MID) {
  const wrapper = mount(Inventory, {
    global: {
      provide: { maintenanceId: ref(maintenanceId) },
      stubs: { teleport: true },
    },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  showConfirm.mockResolvedValue(true)
  canWrite.value = true
  server = {
    inventory: { maintenance_id: MID, tenant_group: 'F12', devices: [], run: null },
    summary: {},
    detail: { device: null, identities: [], identity_id: null, data: {} },
    standards: { standards: {}, models: [], ai_enabled: true },
  }
  install()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('empty maintenance', () => {
  it('refuses an IP that is filled in as both a two-uplink and a four-uplink device', async () => {
    server.inventory.tenant_group = null
    api.post.mockResolvedValue({ data: { added: ['10.0.0.1', '10.0.0.9'], already_present: [], duplicates: [], invalid: [], run_id: 1 } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="fab-select"]').setValue('F12')
    await wrapper.find('[data-test="ip-text"]').setValue('10.0.0.1 10.0.0.2')
    await wrapper.find('[data-test="four-text"]').setValue('10.0.0.2 10.0.0.9')

    expect(wrapper.find('[data-test="four-clash"]').text()).toContain('10.0.0.2')
    expect(wrapper.find('[data-test="add-submit"]').attributes('disabled')).toBeDefined()

    await wrapper.find('[data-test="four-text"]').setValue('10.0.0.9')
    expect(wrapper.find('[data-test="four-clash"]').exists()).toBe(false)
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(api.post.mock.calls[0][1].four_uplink_ips).toBe('10.0.0.9')
  })

  it('lets the user start with just a fab and an IP list', async () => {
    server.inventory.tenant_group = null
    api.post.mockResolvedValue({
      data: { added: ['10.0.0.1', '10.0.0.2'], already_present: [], duplicates: [], invalid: ['x'], run_id: 1 },
    })
    const wrapper = await mountPage()

    expect(wrapper.find('[data-test="empty-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="add-submit"]').attributes('disabled')).toBeDefined()

    await wrapper.find('[data-test="fab-select"]').setValue('F12')
    await wrapper.find('[data-test="ip-text"]').setValue('10.0.0.1\n10.0.0.2 x')
    await wrapper.find('[data-test="gateway-text"]').setValue('10.0.0.254')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(`/inventory/${MID}/devices`, {
      ips: '10.0.0.1\n10.0.0.2 x', gateway_ips: '10.0.0.254', four_uplink_ips: '',
      tenant_group: 'F12', discover: true,
    })
    // 格式不正確的要告訴使用者是哪些
    expect(showMessage.mock.calls[0][0]).toContain('x')
  })

  it('shows no form to read-only users', async () => {
    canWrite.value = false
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="empty-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="ip-text"]').exists()).toBe(false)
  })

  it('asks for a maintenance when none is selected', async () => {
    const wrapper = await mountPage('')
    expect(wrapper.text()).toContain('請先在右上角選擇專案')
    expect(api.get).not.toHaveBeenCalled()
  })
})

describe('device table', () => {
  beforeEach(() => {
    server.inventory.devices = [
      device(1, '10.0.0.1'), device(2, '10.0.0.2'), device(3, '10.0.0.3'),
      device(4, '10.0.0.4', { probe_status: 'unreachable', is_reachable: false,
        hostname: null, serial_number: null, model: null, vendor: null }),
      device(5, '10.0.0.5', { in_acceptance: false }),
    ]
    server.summary = {
      1: entry(), 2: entry(),
      3: entry({ version: 'R2-OLD', fan: { ok: 1, total: 2 }, failed_items: ['get_power'] }),
      4: undefined, 5: entry(),
    }
  })

  it('shows one comparable line per device', async () => {
    const wrapper = await mountPage()
    const row = wrapper.find('[data-test="row-10.0.0.1"]').text()
    // 序號不佔一欄（展開明細才看），但還是搜得到
    // 風扇、電源都正常：只有一顆綠點，數字在提示裡
    expect(wrapper.find('[data-test="hardware-10.0.0.1"] span').attributes('title')).toContain('2/2')
    expect(wrapper.find('[data-test="hardware-10.0.0.1"] .ico').classes()).toContain('ok')
    for (const text of ['10.0.0.1', 'SW-1', 'FF 5710', 'R1', '10/48', '30']) {
      expect(row).toContain(text)
    }
    expect(row).not.toContain('SN-1')
    // 沒撈過的顯示破折號，不是 0
    expect(wrapper.find('[data-test="row-10.0.0.4"]').text()).toContain('—')
    expect(wrapper.find('[data-test="row-10.0.0.4"]').text()).toContain('不通')
  })

  it('makes the odd one out visible at a glance', async () => {
    const wrapper = await mountPage()
    const odd = wrapper.find('[data-test="version-10.0.0.3"]')
    expect(odd.classes()).toContain('text-amber-300')
    expect(odd.attributes('title')).toContain('R1')
    expect(wrapper.find('[data-test="version-10.0.0.1"]').classes()).not.toContain('text-amber-300')
    expect(wrapper.find('[data-test="failed-10.0.0.3"]').attributes('title')).toContain('電源')
    expect(wrapper.find('[data-test="failed-10.0.0.1"]').exists()).toBe(false)
  })

  it('filters to the devices that need attention', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="filter-attention"]').text()).toContain('1')

    await wrapper.find('[data-test="filter-attention"]').trigger('click')
    const text = wrapper.find('tbody').text()
    expect(text).toContain('10.0.0.3')
    expect(text).not.toContain('10.0.0.1')
    expect(text).not.toContain('10.0.0.4') // Ping 不通照實顯示，不算問題
    expect(text).not.toContain('10.0.0.5') // 不列入驗收的不算問題
  })

  it('lets the user choose how often client data is collected', async () => {
    server.inventory.auto_collect_minutes = 20
    api.put.mockResolvedValue({ data: { auto_collect_minutes: 10 } })
    const wrapper = await mountPage()
    const select = wrapper.find('[data-test="auto-collect"]')
    expect(select.element.value).toBe('20')
    expect(select.text()).toContain('關閉（只手動）')

    await select.setValue('10')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/auto-collect`, { minutes: 10 })
    expect(wrapper.find('[data-test="auto-collect"]').element.value).toBe('10')
  })

  it('lists unreachable devices under their own filter', async () => {
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="filter-unreachable"]').text()).toContain('1')

    await wrapper.find('[data-test="filter-unreachable"]').trigger('click')
    const text = wrapper.find('tbody').text()
    expect(text).toContain('10.0.0.4')
    expect(text).not.toContain('10.0.0.3')
  })

  it('searches across ip, name and serial', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="search"]').setValue('sn-2')
    const text = wrapper.find('tbody').text()
    expect(text).toContain('10.0.0.2')
    expect(text).not.toContain('10.0.0.1')

    await wrapper.find('[data-test="search"]').setValue('nothing-matches')
    expect(wrapper.find('tbody').text()).toContain('沒有符合條件的設備')
  })

  it('puts devices that are out of acceptance last', async () => {
    server.inventory.devices.unshift(device(9, '10.0.0.0', { in_acceptance: false }))
    const wrapper = await mountPage()
    const ips = wrapper.findAll('tbody tr').map((r) => r.attributes('data-test'))
    expect(ips.slice(-2)).toEqual(['row-10.0.0.0', 'row-10.0.0.5'])
  })

  it('hides write actions from read-only users', async () => {
    canWrite.value = false
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="collect-full"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="open-add"]').exists()).toBe(false)
  })
})

describe('collecting', () => {
  beforeEach(() => {
    server.inventory.devices = [device(1, '10.0.0.1')]
    server.summary = { 1: entry({ version: 'OLD' }) }
  })

  it('says the list changed and waits for the user to collect', async () => {
    let wrapper = await mountPage()
    expect(wrapper.find('[data-test="list-changed-banner"]').exists()).toBe(false)
    wrapper.unmount()

    server.inventory.list_changed = true
    api.post.mockResolvedValue({ data: { run_id: 7, started: true } })
    wrapper = await mountPage()
    await wrapper.find('[data-test="list-changed-collect"]').trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenCalledWith(`/inventory/${MID}/collect`, { scope: 'full' })
  })

  it('starts a collection, follows progress and refreshes when it ends', async () => {
    api.post.mockImplementation(async () => {
      server.inventory.run = {
        id: 7, trigger: 'manual', status: 'running', scope: 'full', stage: 'collect',
        total_devices: 4, processed_devices: 1, summary: null, error: null,
        started_at: '2026-12-16T03:00:00', finished_at: null,
      }
      return { data: { run_id: 7, started: true } }
    })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="progress"]').exists()).toBe(false)

    await wrapper.find('[data-test="collect-full"]').trigger('click')
    await flushPromises()

    expect(api.post).toHaveBeenCalledWith(`/inventory/${MID}/collect`, { scope: 'full' })
    const progress = wrapper.find('[data-test="progress"]')
    expect(progress.text()).toContain('撈取資料')
    expect(progress.text()).toContain('1 / 4')
    expect(wrapper.find('[data-test="collect-full"]').attributes('disabled')).toBeDefined()

    // 後端跑完了
    server.inventory.run = {
      ...server.inventory.run, status: 'done', stage: 'done', processed_devices: 4,
      summary: { ok: 1, replaced: 1, collected_ok: 1 }, finished_at: '2026-12-16T03:01:00',
    }
    server.summary = { 1: entry({ version: 'NEW' }) }
    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()

    expect(wrapper.find('[data-test="progress"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="run-result"]').text()).toContain('換機 1')
    expect(wrapper.find('[data-test="version-10.0.0.1"]').text()).toBe('NEW')
    expect(wrapper.find('[data-test="collect-full"]').attributes('disabled')).toBeUndefined()
  })

  it('can collect only the client-related items', async () => {
    api.post.mockResolvedValue({ data: { run_id: 1, started: true } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="collect-client"]').trigger('click')
    expect(api.post).toHaveBeenCalledWith(`/inventory/${MID}/collect`, { scope: 'client' })
  })

  it('says so when a run is already in progress', async () => {
    api.post.mockResolvedValue({ data: { run_id: 1, started: false } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="collect-full"]').trigger('click')
    await flushPromises()
    expect(showMessage).toHaveBeenCalledWith('已經有一次撈取在進行中', 'info')
  })

  it('queues a full collection behind an automatic one instead of ignoring the click', async () => {
    server.inventory.run = {
      id: 9, trigger: 'hourly', status: 'running', scope: 'client', stage: 'collect',
      total_devices: 4, processed_devices: 1, summary: null, error: null,
      started_at: '2026-12-16T03:00:00', finished_at: null,
    }
    api.post.mockImplementation(async () => {
      server.inventory.full_queued = true
      return { data: { run_id: 9, started: false, queued: true } }
    })
    const wrapper = await mountPage()
    const button = () => wrapper.find('[data-test="collect-full"]')
    // 進行中的只是客戶端項目：完整撈取還是按得下去
    expect(button().attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-test="collect-client"]').attributes('disabled')).toBeDefined()

    await button().trigger('click')
    await flushPromises()
    expect(showMessage).toHaveBeenCalledWith('目前這次撈取結束後，會接著撈取全部項目', 'info')
    expect(button().text()).toBe('完整撈取排隊中…')
    expect(button().attributes('disabled')).toBeDefined()
  })

  it('polls slowly while idle and stops after leaving the page', async () => {
    const wrapper = await mountPage()
    const calls = () => api.get.mock.calls.filter(([u]) => u === `/inventory/${MID}`).length
    const start = calls()

    await vi.advanceTimersByTimeAsync(29000)
    expect(calls()).toBe(start)
    await vi.advanceTimersByTimeAsync(2000)
    expect(calls()).toBe(start + 1)

    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(120000)
    expect(calls()).toBe(start + 1)
  })

  it('surfaces a failed run', async () => {
    server.inventory.run = {
      id: 1, trigger: 'hourly', status: 'failed', scope: 'client', stage: 'collect',
      total_devices: 1, processed_devices: 0, summary: null, error: 'RuntimeError: boom',
      started_at: '2026-12-16T03:00:00', finished_at: '2026-12-16T03:00:05',
    }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="last-run"]').text()).toContain('失敗')
    expect(wrapper.find('[data-test="last-run"]').text()).toContain('定時自動')
    expect(wrapper.find('[data-test="run-result"]').text()).toContain('boom')
  })
})

describe('one device, everything laid out', () => {
  const identity = (id, serial, current) => ({
    id, serial_number: serial, hostname: 'SW-1', vendor: 'HPE', model: 'FF 5710',
    is_current: current, first_seen_at: '2026-12-01T00:00:00',
    last_seen_at: '2026-12-16T00:00:00', previous_hostname: null, hostname_changed_at: null,
  })
  const item = (rows, extra = {}) => ({
    collected_at: '2026-12-16T03:00:00', last_checked_at: null, error: null, rows, ...extra,
  })

  beforeEach(() => {
    server.inventory.devices = [device(1, '10.0.0.1')]
    server.summary = { 1: entry() }
    server.detail = {
      device: device(1, '10.0.0.1'),
      identities: [identity(11, 'SN-NEW', true), identity(10, 'SN-OLD', false)],
      identity_id: 11,
      data: {
        get_fan: item([{ fan_id: '1', status: 'ok' }, { fan_id: '2', status: 'ok' }]),
        get_uplink_lldp: item([
          { local_interface: 'XGE1/0/49', remote_hostname: 'SW-2', remote_interface: 'XGE1/0/1', remote_device_id: 2 },
          { local_interface: 'XGE1/0/50', remote_hostname: 'CORE', remote_interface: 'E1/1', remote_device_id: null },
        ]),
        get_mac_table: item([{ mac_address: 'AA:BB:CC:00:00:01', interface_name: 'GE1/0/1', vlan_id: 10 }]),
        get_power: item([{ ps_id: '1', status: 'ok' }], { error: 'SNMP: timeout' }),
      },
    }
  })

  async function open() {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-10.0.0.1"]').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('lays out every collected item when a row is opened', async () => {
    const wrapper = await open()
    expect(api.get).toHaveBeenCalledWith('/inventory/MAINT-001/devices/1/data', { params: {} })

    const fan = wrapper.find('[data-test="section-get_fan"]')
    expect(fan.text()).toContain('風扇')
    expect(fan.text()).toContain('2 筆')
    expect(fan.findAll('tbody tr')).toHaveLength(2)

    // 鄰居標出在不在清單內
    const neighbors = wrapper.find('[data-test="section-get_uplink_lldp"]').text()
    expect(neighbors).toContain('清單內')
    expect(neighbors).toContain('清單外')

    // 大表預設收合，點了才展開
    const mac = wrapper.find('[data-test="section-get_mac_table"]')
    expect(mac.find('table').exists()).toBe(false)
    await mac.find('header').trigger('click')
    expect(mac.find('table').exists()).toBe(true)

    // 失敗的項目要說明畫面上是舊資料
    expect(wrapper.find('[data-test="section-get_power"]').text()).toContain('上次撈取失敗')
    expect(wrapper.find('[data-test="section-get_power"] [data-test="item-error"]').text()).toBe('SNMP: timeout')
    // 沒撈過的項目不佔版面
    expect(wrapper.find('[data-test="section-get_version"]').exists()).toBe(false)
  })

  it('compares against the replaced device', async () => {
    const wrapper = await open()
    const before = {
      ...server.detail,
      identity_id: 10,
      data: { get_fan: item([{ fan_id: '1', status: 'ok' }, { fan_id: '9', status: 'ok' }]) },
    }
    api.get.mockImplementation(async (url, config) => {
      if (url.endsWith('/data')) {
        return { data: structuredClone(config?.params?.identity_id === 10 ? before : server.detail) }
      }
      if (url.endsWith('/summary')) return { data: server.summary }
      return { data: server.inventory }
    })

    await wrapper.find('[data-test="compare-toggle"]').setValue(true)
    await flushPromises()

    expect(wrapper.find('[data-test="diff-get_fan"]').text()).toContain('+1')
    expect(wrapper.find('[data-test="diff-get_fan"]').text()).toContain('−1')
    expect(wrapper.find('[data-test="section-get_fan"]').findAll('tbody tr')).toHaveLength(3)

    // 直接切到換機前那台
    await wrapper.find('[data-test="identity-SN-OLD"]').trigger('click')
    await flushPromises()
    expect(api.get).toHaveBeenCalledWith(
      '/inventory/MAINT-001/devices/1/data', { params: { identity_id: 10 } },
    )
  })

  it('takes one device out of acceptance from its detail', async () => {
    api.patch.mockResolvedValue({ data: {} })
    const wrapper = await open()
    expect(wrapper.find('[data-test="scope"]').text()).toBe('不列入驗收')
    await wrapper.find('[data-test="scope"]').trigger('click')
    await flushPromises()
    expect(api.patch).toHaveBeenCalledWith(`/inventory/${MID}/devices/1`, { in_acceptance: false })
  })

  it('says what else changes before removing a device, and stops when the user cancels', async () => {
    server.impact = { clients: 4, is_gateway: true, other_gateways: 0, downstream: 2, pair_with: ['SW-B'] }
    showConfirm.mockResolvedValueOnce(false)
    const wrapper = await open()
    await wrapper.find('[data-test="remove"]').trigger('click')
    await flushPromises()
    const text = showConfirm.mock.calls.at(-1)[0]
    expect(text).toContain('撈到的資料會一起刪掉')
    expect(text).toContain('4 個客戶端')
    expect(text).toContain('唯一的閘道')
    expect(text).toContain('2 台設備的上游是它')
    expect(text).toContain('SW-B')
    expect(api.delete).not.toHaveBeenCalled()
  })

  it('does not claim to show earlier data for an item that never succeeded', async () => {
    server.detail.data = {
      get_static_acl: { collected_at: null, last_checked_at: null, error: 'API: 503', rows: [] },
    }
    const wrapper = await open()
    const section = wrapper.find('[data-test="section-get_static_acl"]')
    expect(section.text()).toContain('撈取失敗，還沒有資料')
    expect(section.text()).not.toContain('之前的資料')
  })

  it('explains an empty device', async () => {
    server.detail = { ...server.detail, identities: [], identity_id: null, data: {} }
    const wrapper = await open()
    expect(wrapper.find('[data-test="no-data"]').text()).toContain('還沒辨識出')
  })
})

describe('version standard', () => {
  const check = (verdict, extra = {}) => ({
    standard: 'R6728P06', verdict, reason: '理由', source: 'ai', hash: 'h', ...extra,
  })

  beforeEach(() => {
    server.inventory.devices = [device(1, '10.0.0.1'), device(2, '10.0.0.2'), device(3, '10.0.0.3')]
    server.summary = {
      1: entry({ version: '6728P06', version_check: check('match') }),
      2: entry({ version: '6728P05', version_check: check('mismatch') }),
      3: entry({ version: 'weird', version_check: check('uncertain', { source: null }) }),
    }
  })

  it('shows the role the server read from the name, or a dash', async () => {
    server.inventory.devices[0].role = 'AGG'
    const wrapper = await mountPage()
    const [first, second] = server.inventory.devices
    expect(wrapper.find(`[data-test="role-${first.ip_address}"]`).text()).toBe('AGG')
    expect(wrapper.find(`[data-test="role-${second.ip_address}"]`).text()).toBe('—')
  })

  it('marks each device against the standard', async () => {
    const wrapper = await mountPage()

    expect(wrapper.find('[data-test="verdict-10.0.0.1"] .ico').classes()).toContain('ok')
    expect(wrapper.find('[data-test="verdict-10.0.0.2"] .ico').classes()).toContain('bad')
    // 先講結論和標準，設備回報的原始字串排在後面
    const said = wrapper.find('[data-test="verdict-text-10.0.0.2"]').text()
    expect(said).toContain('不符合標準')
    expect(said).toContain('標準 ')
    expect(wrapper.find('[data-test="verdict-10.0.0.3"] .ico').classes()).toContain('warn')
    expect(wrapper.find('[data-test="version-10.0.0.2"]').classes()).toContain('text-red-300')
    expect(wrapper.find('[data-test="version-10.0.0.3"]').classes()).toContain('text-amber-300')
    // 符合的不算「需要注意」
    expect(wrapper.find('[data-test="filter-attention"]').text()).toContain('2')
  })

  it('shows no mark when no standard applies', async () => {
    server.summary = { 1: entry(), 2: entry(), 3: entry() }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="verdict-10.0.0.1"]').exists()).toBe(false)
  })

  it('keeps refreshing while the AI is still judging', async () => {
    server.summary[1] = entry({ version: 'x', version_check: check('pending', { source: null }) })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="verdict-10.0.0.1"]').text()).toBe('…')

    server.summary[1] = entry({ version: 'x', version_check: check('match') })
    await vi.advanceTimersByTimeAsync(2100)
    await flushPromises()

    expect(wrapper.find('[data-test="verdict-10.0.0.1"] .ico').classes()).toContain('ok')
  })

  it('edits standards per model, adopting a version that is already running', async () => {
    server.standards = {
      standards: { '*': 'ANY' },
      models: [{ model: '5130', devices: 3, versions: [{ version: '6728P06', devices: 2 }] }],
      ai_enabled: false,
    }
    // 存檔後後端照新標準判定，視窗留著顯示每個型號的結果
    api.put.mockImplementation(async (url, body) => {
      server.standards.standards = body.standards
      server.standards.results = { 5130: { match: 2, mismatch: 1 } }
      return { data: {} }
    })
    const wrapper = await mountPage()

    await wrapper.find('[data-test="open-standards"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-test="standards-help"]').trigger('click')
    expect(wrapper.find('[data-test="version-standards"]').text()).toContain('AI 尚未設定')
    expect(wrapper.find('[data-test="standard-input-*"]').element.value).toBe('ANY')
    expect(wrapper.find('[data-test="result-5130"]').exists()).toBe(false)

    await wrapper.find('[data-test="adopt-5130"]').trigger('click')
    await wrapper.find('[data-test="standard-input-*"]').setValue('  ')
    await wrapper.find('[data-test="save-standards"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(
      `/inventory/${MID}/version-standards`, { standards: { 5130: '6728P06' } },
    )
    await flushPromises()
    // 視窗沒有關掉，直接顯示照新標準判定的結果
    expect(wrapper.find('[data-test="result-5130"]').text()).toBe('2 台符合 · 1 台不符合')

    // 輸入框改了但還沒存：舊結果不再顯示，避免誤會
    await wrapper.find('[data-test="standard-input-5130"]').setValue('7.1')
    expect(wrapper.find('[data-test="result-5130"]').exists()).toBe(false)
  })

  it('brings in the standards of another maintenance for the models that exist here', async () => {
    server.standards = {
      standards: {},
      models: [{ model: '5130', devices: 3, versions: [] }],
      ai_enabled: true,
    }
    server.maintenances = [{ id: MID, name: 'this one' }, { id: 'OLD-MAINT', name: '去年' }]
    server.otherStandards = { 5130: '6728P06', 9300: '17.9.4', '*': 'ANY' }
    const wrapper = await mountPage()
    await wrapper.find('[data-test="open-standards"]').trigger('click')
    await flushPromises()

    const select = wrapper.find('[data-test="copy-from"]')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['選擇專案…', '去年'])
    await select.setValue('OLD-MAINT')
    await flushPromises()

    expect(wrapper.find('[data-test="standard-input-5130"]').element.value).toBe('6728P06')
    expect(wrapper.find('[data-test="standard-input-*"]').element.value).toBe('ANY')
    expect(wrapper.find('[data-test="standard-input-9300"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="copy-note"]').text()).toContain('已帶入 2 個型號')
    expect(api.put).not.toHaveBeenCalled() // 只帶入，還沒儲存
  })

  it('marks picked devices as gateways and shows the badge', async () => {
    api.put.mockImplementation(async (url, body) => {
      for (const d of server.inventory.devices) {
        if (body.device_ids.includes(d.id)) d.is_gateway = body.is_gateway
      }
      return { data: { updated: body.device_ids.length } }
    })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="gateway-10.0.0.1"]').exists()).toBe(false)

    await wrapper.find('[data-test="pick-10.0.0.1"]').setValue(true)
    await wrapper.find('[data-test="mark-gateway"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(
      `/inventory/${MID}/gateways`, { device_ids: [1], is_gateway: true },
    )
    expect(wrapper.find('[data-test="gateway-10.0.0.1"]').text()).toBe('閘道')
    expect(wrapper.find('[data-test="gateway-10.0.0.2"]').exists()).toBe(false)
  })

  it('takes several devices out of acceptance in one go', async () => {
    api.put.mockImplementation(async (url, body) => {
      for (const d of server.inventory.devices) {
        if (body.device_ids.includes(d.id)) d.in_acceptance = body.in_acceptance
      }
      return { data: { updated: body.device_ids.length } }
    })
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="pick-bar"]').exists()).toBe(false)

    await wrapper.find('[data-test="pick-10.0.0.1"]').setValue(true)
    await wrapper.find('[data-test="pick-10.0.0.2"]').setValue(true)
    expect(wrapper.find('[data-test="pick-bar"]').text()).toContain('已選 2 台')
    await wrapper.find('[data-test="mark-out"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(
      `/inventory/${MID}/acceptance-scope`, { device_ids: [1, 2], in_acceptance: false },
    )
    expect(wrapper.find('[data-test="out-10.0.0.1"]').text()).toBe('不列入驗收')
    expect(wrapper.find('[data-test="out-10.0.0.3"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="filter-out"]').text()).toContain('2')
    expect(wrapper.find('[data-test="pick-bar"]').exists()).toBe(false)
  })

  it('lets a person overrule the verdict from the device detail', async () => {
    server.detail = {
      device: null, identity_id: 10, data: {},
      identities: [{ id: 10, serial_number: 'S', is_current: true }],
    }
    api.put.mockResolvedValue({ data: { ok: true } })
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-10.0.0.2"]').trigger('click')
    await flushPromises()

    const banner = wrapper.find('[data-test="version-check"]')
    expect(banner.text()).toContain('不符合標準')
    expect(banner.text()).toContain('R6728P06')
    expect(banner.find('[data-test="judge-mismatch"]').exists()).toBe(false)

    await banner.find('[data-test="judge-match"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(
      `/inventory/${MID}/version-override`, { device_id: 2, verdict: 'match' },
    )
  })
})

describe('transceivers and AI parsing', () => {
  beforeEach(() => {
    server.inventory.devices = [device(1, '10.0.0.1'), device(2, '10.0.0.2')]
    server.summary = {
      1: entry({ transceivers: 4, transceiver_alarms: 1 }),
      2: entry({ transceivers: 2, transceiver_alarms: 0 }),
    }
    server.detail = {
      device: null, identity_id: 10,
      identities: [{ id: 10, serial_number: 'S', is_current: true }],
      data: {
        get_gbic_details: {
          collected_at: '2026-12-18T01:00:00', error: null, parsed_by_ai: true,
          rows: [
            { interface_name: 'Te1/1/1', rx_power: -18.2, check: 'Rx 過低（-18.2，下限 -14.4）' },
            { interface_name: 'Te1/1/2', rx_power: -3.1, check: '通過' },
          ],
        },
        get_static_acl: {
          collected_at: '2026-12-18T01:00:00', error: null, rows: [], ai_status: 'pending',
        },
      },
    }
  })

  it('flags a device whose module is outside its own limits', async () => {
    const wrapper = await mountPage()

    expect(wrapper.find('[data-test="transceivers-10.0.0.1"]').classes()).toContain('text-red-300')
    expect(wrapper.find('[data-test="transceivers-10.0.0.2"]').classes()).not.toContain('text-red-300')
    expect(wrapper.find('[data-test="filter-attention"]').text()).toContain('1')
  })

  it('shows the verdict per module, and which data came from the AI', async () => {
    const wrapper = await mountPage()
    await wrapper.find('[data-test="row-10.0.0.1"]').trigger('click')
    await flushPromises()

    const section = wrapper.find('[data-test="section-get_gbic_details"]')
    expect(section.text()).toContain('判定')
    const bad = section.findAll('td').filter((td) => td.text().includes('Rx 過低'))
    expect(bad[0].classes()).toContain('text-red-300')
    expect(section.find('[data-test="ai-parsed-get_gbic_details"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="ai-pending-get_static_acl"]').exists()).toBe(true)
  })


  it('follows the item progress while collecting, not the number of finished devices', async () => {
    server.inventory.devices = [device(1, '10.0.0.1')]
    server.inventory.run = {
      id: 9, trigger: 'manual', status: 'running', scope: 'full', stage: 'collect',
      total_devices: 6, processed_devices: 0, progress: 0.4, summary: null, error: null,
      started_at: '2026-12-20T02:30:00', finished_at: null,
    }
    const wrapper = await mountPage()
    expect(wrapper.find('[data-test="progress-fill"]').attributes('style')).toContain('width: 40%')
  })

  it('removes the ticked devices in one go', async () => {
    server.inventory.devices = [device(1, '10.0.0.1'), device(2, '10.0.0.2')]
    api.post.mockResolvedValue({ data: { removed: 2, clients: 3 } })
    const wrapper = await mountPage()
    for (const box of wrapper.findAll('tbody input[type="checkbox"]')) await box.setValue(true)
    await wrapper.find('[data-test="remove-picked"]').trigger('click')
    await flushPromises()
    expect(showConfirm.mock.calls[0][0]).toContain('2 台設備')
    expect(api.post).toHaveBeenCalledWith(`/inventory/${MID}/devices/remove`, { device_ids: [1, 2] })
    expect(showMessage.mock.calls.at(-1)[0]).toContain('連同 3 個客戶端')
  })

  it('pages the device list, and ticking all only takes the page on screen', async () => {
    localStorage.removeItem('devices.pageSize')
    server.inventory.devices = Array.from({ length: 60 }, (_, i) => device(i + 1, `10.0.1.${i + 1}`))
    const wrapper = await mountPage()
    const rows = () => wrapper.findAll('tbody input[type="checkbox"]').length
    expect(wrapper.find('[data-test="pager"]').text()).toContain('共 60 台')
    expect(rows()).toBe(50)

    await wrapper.find('thead input[type="checkbox"]').setValue(true)
    expect(wrapper.text()).toContain('已選 50 台')

    await wrapper.find('[data-test="page-next"]').trigger('click')
    expect(rows()).toBe(10)
    expect(wrapper.text()).not.toContain('已選')
    expect(wrapper.find('[data-test="page-next"]').attributes('disabled')).toBeDefined()

    const size = wrapper.find('[data-test="page-size"]')
    size.element.value = '20'
    await size.trigger('change')
    expect(rows()).toBe(20)
    expect(wrapper.find('[data-test="pager"]').text()).toContain('/ 3')
    expect(localStorage.getItem('devices.pageSize')).toBe('20')
    localStorage.removeItem('devices.pageSize')
  })
})
