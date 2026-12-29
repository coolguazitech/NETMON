import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

vi.mock('@/utils/api', () => ({
  default: { get: vi.fn(), put: vi.fn(), post: vi.fn() },
}))

import UplinkReview from '../components/acceptance/UplinkReview.vue'
import api from '@/utils/api'

const MID = 'MAINT-001'

const member = (local, peer, remote, extra = {}) => ({
  local, peer, remote, up: true, uplink: true, port_channel: 'Po1', ...extra,
})

const device = (id, name, extra = {}) => ({
  device_id: id, device: name, ip: `10.0.0.${id}`, role: 'EDGE', collected: true, channel_data: true,
  groups: [{
    port_channel: 'Po1', status: 'up',
    members: [
      member('Te1/0/49', id === 1 ? 'S1-L1_B_R01-M2-0-11-AGG-X.example.com' : 'agg-1', 'Te1/0/1', { peer_role: id === 1 ? 'AGG' : null }),
      member('Te1/0/50', 'agg-2', 'Te1/0/1'),
    ],
  }],
  uplink_count: 2, state: 'pending', reason: '等你核對', changes: [], removed: [],
  ignored: false, confirmed: null, confirmable: true, expected: [], neighbors: ['agg-1', 'agg-2'],
  level: 'ok', score: 0, findings: [], tracked: false, ai: null, ...extra,
})

let server

async function mountIt(canWrite = true) {
  const wrapper = mount(UplinkReview, { props: { maintenanceId: MID, canWrite } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  server = {
    devices: [
      device(1, 'edge-1'),
      device(2, 'edge-2', {
        state: 'pass', confirmed: { by: 'pm', at: '2026-12-20T02:30:00' },
      }),
      device(3, 'edge-3', {
        confirmed: { by: 'pm', at: '2026-12-20T02:30:00' },
        reason: '跟確認時不一樣：少了 Te1/0/50 → agg-2 Te1/0/1（Po1）',
        changes: ['少了 Te1/0/50 → agg-2 Te1/0/1（Po1）', '少了 Te1/0/3 → agg-9 Te1/0/3（Po7）', '多了 Te1/0/50 → 沒有鄰居（Po1）'],
        removed: [
          { port_channel: 'Po1', local: 'Te1/0/50', peer: 'agg-2', remote: 'Te1/0/1' },
          { port_channel: 'Po7', local: 'Te1/0/3', peer: 'agg-9', remote: 'Te1/0/3' },
        ],
        groups: [{
          port_channel: 'Po1', status: 'up',
          members: [
            member('Te1/0/49', 'agg-1', 'Te1/0/1'),
            member('Te1/0/50', null, '', { up: false, uplink: false, added: true }),
          ],
        }],
        uplink_count: 1,
      }),
      device(4, 'edge-4', {
        collected: false, groups: [], uplink_count: 0, confirmable: false, reason: '設備連不到，無法判定',
      }),
      device(5, 'edge-5', {
        groups: [], uplink_count: 0, confirmable: false, reason: '沒有看到 UPLINK：請確認線路',
      }),
    ],
    unmarked_gateways: [],
    inventory: ['agg-1', 'agg-2', 'agg-9', 'edge-1'],
    pairs: [],
    ai_enabled: false,
  }
  api.get.mockImplementation(async () => ({ data: structuredClone(server) }))
  api.put.mockImplementation(async (url, body) => {
    if (url.endsWith('/indicator/uplink/ignore')) {
      for (const unit of body.units) {
        server.devices.find((d) => d.device_id === unit.device_id).ignored = body.ignored
      }
      return { data: { changed: body.units.length } }
    }
    if (url.endsWith('/uplinks/pairs')) {
      body = { ...body, device_ids: [...body.device_ids] }   // 畫面傳來的是 reactive 陣列
      const key = body.device_ids.join('-')
      server.pairs = server.pairs.filter((p) => !p.device_ids.some((id) => body.device_ids.includes(id)))
      if (body.confirmed) {
        server.pairs.unshift({
          key: body.device_ids[0], device_ids: body.device_ids, confirmed: true, shared: 0, downstream: 0,
          devices: body.device_ids.map((id) => ({ device_id: id, device: `agg-${id}`, ip: '', role: 'AGG' })),
        })
      }
      return { data: { ...structuredClone(server), updated: key.length } }
    }
    if (url.endsWith('/uplinks/track')) {
      for (const d of server.devices) if (body.device_ids.includes(d.device_id)) d.tracked = body.tracked
      return { data: { ...structuredClone(server), updated: 1 } }
    }
    for (const d of server.devices) {
      if (!body.device_ids.includes(d.device_id) || !d.collected) continue
      d.state = !body.confirmed ? 'pending' : body.verdict === 'fail' ? 'fail' : 'pass'
      d.changes = []
      // 和伺服器一樣：指定的和現在接的一樣的埠不記
      const current = Object.fromEntries(d.groups.flatMap((g) => g.members.map((m) => [m.local, m.peer])))
      d.expected = body.confirmed && body.verdict === 'fail'
        ? (body.expected || []).filter((w) => !w.local || current[w.local] !== w.peer).map((w) => ({ ...w })) : []
      d.confirmed = body.confirmed ? { by: 'me', at: '2026-12-20T03:00:00' } : null
    }
    return { data: { ...structuredClone(server), updated: body.device_ids.length } }
  })
})

describe('UplinkReview', () => {
  it('lists what each device is wired to, one port-channel at a time', async () => {
    const wrapper = await mountIt()

    expect(api.get).toHaveBeenCalledWith(`/inventory/${MID}/uplinks`)
    expect(wrapper.find('[data-test="tab-todo"]').text()).toContain('4')
    expect(wrapper.find('[data-test="device-2"]').exists()).toBe(false)   // 已通過的收在另一頁

    const card = wrapper.find('[data-test="device-1"]')
    expect(card.text()).toContain('EDGE')
    // 名稱太長時省略中間，全名留在滑鼠提示
    const long = card.find('[data-test="member-1-Te1/0/49"] [title]')
    expect(long.attributes('title')).toBe('S1-L1_B_R01-M2-0-11-AGG-X.example.com')
    expect(long.text()).toContain('AGG')
    expect(long.text()).toContain('…')
    expect(card.text()).toContain('UPLINK 2 條')
    expect(card.find('[data-test="group-1-Po1"]').text()).toContain('2 個成員')
        expect(card.find('[data-test="member-1-Te1/0/50"]').text()).toContain('agg-2')
    expect(card.find('[data-test="state-1"]').text()).toBe('等你核對')
  })

  it('shows what changed since the user confirmed, and members as they are', async () => {
    const wrapper = await mountIt()

    const card = wrapper.find('[data-test="device-3"]')
    expect(card.find('[data-test="state-3"]').text()).toBe('內容變了，請重新核對')
    expect(card.find('[data-test="changes-3"]').text().replace(/\s+/g, '')).toBe('−2＋1')
    // 差異直接標在表格上：少掉的那條留在原本的 Port-Channel 裡，整組不見的另外列
    const gone = card.find('[data-test="removed-3-Te1/0/50"]')
    expect(gone.text()).toContain('agg-2')
    expect(gone.text()).toContain('這次不見了')
    expect(card.find('[data-test="group-3-Po1"]').attributes('rowspan')).toBe('3')
    expect(card.find('[data-test="group-3-Po7"]').text()).toContain('現在沒有了')
    const broken = card.find('[data-test="member-3-Te1/0/50"]').text()
    expect(broken).toContain('沒看到鄰居')
    expect(broken).toContain('這次新增')
    expect(broken).toContain('down')
    expect(broken).not.toContain('埠 Down')   // 格子上已經寫了，右邊不重複
    // 出問題的那一格直接上色
    expect(card.find('[data-test="spot-3-Te1/0/50-local"]').classes()).toContain('spot')
    expect(card.find('[data-test="pass-3"]').text()).toBe('重新核對，通過')
  })

  it('passes one device and moves it out of the to-do list', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="pass-1"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/confirm`, { device_ids: [1], confirmed: true })
    expect(wrapper.emitted('changed')).toHaveLength(1)
    // 剛判定的先留在原地（按錯了可以馬上取消），換分頁才離開待確認
    expect(wrapper.find('[data-test="state-1"]').text()).toContain('通過（')
    expect(wrapper.find('[data-test="undo-1"]').exists()).toBe(true)

    await wrapper.find('[data-test="tab-passed"]').trigger('click')
    await wrapper.find('[data-test="tab-todo"]').trigger('click')
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(false)
    await wrapper.find('[data-test="tab-passed"]').trigger('click')
    expect(wrapper.find('[data-test="state-1"]').text()).toContain('通過（')
    await wrapper.find('[data-test="undo-1"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/confirm`, { device_ids: [1], confirmed: false })
  })

  it('opens on the tab an alert pointed at', async () => {
    server.devices[0].state = 'fail'
    const wrapper = mount(UplinkReview, { props: { maintenanceId: MID, canWrite: true, show: { tab: 'fail' } } })
    await flushPromises()
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="device-3"]').exists()).toBe(false)

    await wrapper.setProps({ show: { tab: 'pending' } })
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="device-3"]').exists()).toBe(true)
  })

  it('cannot pass devices with nothing to look at', async () => {
    const wrapper = await mountIt()

    expect(wrapper.find('[data-test="pass-4"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="state-4"]').text()).toBe('設備連不到，無法判定')
    expect(wrapper.find('[data-test="pass-5"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="device-5"]').text()).toContain('沒有看到 UPLINK')
  })

  it('skips ticked devices that have no upstream by design, asking once', async () => {
    const wrapper = await mountIt()
    expect(wrapper.find('[data-test="skip-picked"]').exists()).toBe(false)
    window.confirm = vi.fn(() => false)
    await wrapper.find('[data-test="pick-5"]').setValue(true)
    expect(window.confirm).not.toHaveBeenCalled()   // 勾選本身不問
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 1 台')
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.put).not.toHaveBeenCalled()

    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="skip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledTimes(1)
    expect(api.put).toHaveBeenCalledWith(
      `/dashboard/maintenance/${MID}/indicator/uplink/ignore`, { ignored: true, units: [{ device_id: 5, part: '' }] },
    )
    expect(wrapper.emitted('changed')).toHaveLength(1)
    // 留在原地、還勾著，可以馬上改回來
    expect(wrapper.find('[data-test="device-5"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="unskip-picked"]').exists()).toBe(true)

    await wrapper.find('[data-test="tab-skipped"]').trigger('click')
    await wrapper.find('[data-test="tab-todo"]').trigger('click')
    expect(wrapper.find('[data-test="device-5"]').exists()).toBe(false)   // 不再算待確認
    await wrapper.find('[data-test="tab-skipped"]').trigger('click')
    expect(wrapper.find('[data-test="state-5"]').text()).toBe('已略過，不驗收')

    // 改回來不用問
    api.put.mockClear()
    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="unskip-picked"]').trigger('click')
    await flushPromises()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(api.put).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-test="clear-picked"]').exists()).toBe(false)
  })

  it('keeps the long explanation folded until asked, and reloads when told to', async () => {
    const wrapper = await mountIt()
    expect(wrapper.find('[data-test="uplink-help-text"]').exists()).toBe(false)
    await wrapper.find('[data-test="uplink-help"]').trigger('click')
    expect(wrapper.find('[data-test="uplink-help-text"]').text()).toContain('等級是固定規則算的')

    await wrapper.setProps({ tick: 1 })
    await flushPromises()
    expect(api.get).toHaveBeenCalledTimes(2)
  })

  it('passes everything listed only after asking', async () => {
    const wrapper = await mountIt()
    window.confirm = vi.fn(() => false)
    await wrapper.find('[data-test="pass-all"]').trigger('click')
    expect(api.put).not.toHaveBeenCalled()

    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="pass-all"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/confirm`, { device_ids: [1, 3], confirmed: true })
  })

  it('is read-only for users who cannot write, and can be searched', async () => {
    const wrapper = await mountIt(false)
    expect(wrapper.find('[data-test="pass-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="pass-all"]').exists()).toBe(false)

    await wrapper.find('[data-test="uplink-search"]').setValue('edge-3')
    expect(wrapper.findAll('[data-test^="device-"]')).toHaveLength(1)
  })

  const pair = (ids, confirmed, extra = {}) => ({
    key: ids[0], device_ids: ids, confirmed, shared: 3, downstream: 3,
    devices: ids.map((id) => ({ device_id: id, device: `agg-${id}`, ip: `10.0.9.${id}`, role: 'AGG' })),
    ...extra,
  })

  it('uses the pairs the system worked out, and lets the user confirm or pick by hand', async () => {
    server.pairs = [pair([11, 12], false), pair([13, 14], false), pair([15], false, { shared: 0 })]
    const wrapper = await mountIt()

    // 系統推測的直接採用：不是待辦，面板也不自動打開
    expect(wrapper.find('[data-test="pairs-guessed"]').text()).toContain('系統推測 3 個')
    expect(wrapper.find('[data-test="pair-11-12"]').exists()).toBe(false)
    await wrapper.find('[data-test="pairs-toggle"]').trigger('click')
    expect(wrapper.find('[data-test="pair-11-12"]').text()).toContain('系統推測')
    const row = wrapper.find('[data-test="pair-11-12"]')
    expect(row.text()).toContain('下游 3 台，其中 3 台的 Port-Channel 同時接到這兩台')
    expect(wrapper.find('[data-test="pair-15"]').text()).toContain('單獨一台')

    await wrapper.find('[data-test="pair-confirm-11-12"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/pairs`, { device_ids: [11, 12], confirmed: true })
    expect(wrapper.find('[data-test="pair-11-12"]').text()).toContain('你確認的')
    await wrapper.find('[data-test="pair-undo-11-12"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/pairs`, { device_ids: [11, 12], confirmed: false })

    // 候選不對時自己選兩台（用選的，不用打字）
    expect(wrapper.find('[data-test="pair-add"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="pair-a"]').findAll('option')[1].setSelected()
    await wrapper.find('[data-test="pair-b"]').findAll('option')[3].setSelected()
    await wrapper.find('[data-test="pair-add"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/pairs`, { device_ids: [13, 15], confirmed: true })
  })

  it('shows how suspicious each device is and why, and filters by it', async () => {
    server.devices[0] = device(1, 'edge-1', {
      level: 'suspect', score: 50,
      findings: [
        { code: 'split', level: 'suspect', text: 'UPLINK 接到 2 個不同的上游對：a / b；c / d' },
        { code: 'single', level: 'watch', text: '只有一條 UPLINK' },
      ],
      ai: '第二條可能接錯櫃。',
    })
    server.devices.push(device(6, 'edge-6'))
    const wrapper = await mountIt()

    expect(wrapper.find('[data-test="level-1"]').text()).toBe('可疑')
    // 說明不寫成句子：短標籤 + 滑鼠提示，條數的問題標在條數上
    const split = wrapper.find('[data-test="finding-1-split"]')
    expect(split.text()).toBe('接到不同上游對')
    expect(split.attributes('title')).toContain('2 個不同的上游對')
    expect(wrapper.find('[data-test="finding-1-single"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="count-1"]').classes()).toContain('warn')
    expect(wrapper.find('[data-test="ai-1"]').text()).toContain('僅供參考')
    expect(wrapper.find('[data-test="level-6"]').text()).toBe('正常')
    expect(wrapper.find('[data-test="level-filter-suspect"]').text()).toContain('1')

    await wrapper.find('[data-test="level-filter-suspect"]').trigger('click')
    expect(wrapper.findAll('[data-test^="device-"]').map((d) => d.attributes('data-test'))).toEqual(['device-1'])
    await wrapper.find('[data-test="level-filter-suspect"]').trigger('click')

    // 整批通過只收正常的，可疑的留下來一台一台看
    window.confirm = vi.fn(() => true)
    await wrapper.find('[data-test="pass-all"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/confirm`, { device_ids: [3, 6], confirmed: true })
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(true)
  })

  it('rejects outright in one click, without opening the form', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="reject-plain-1"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/confirm`, {
      device_ids: [1], confirmed: true, verdict: 'fail', expected: [],
    })
    expect(wrapper.find('[data-test="reject-form-1"]').exists()).toBe(false)
  })

  it('rejects a device, lists it under its own tab, and tracks one to keep it on top', async () => {
    const wrapper = await mountIt()
    await wrapper.find('[data-test="reject-1"]').trigger('click')
    // 一個埠一列，預設是它現在接的那一台；只改接錯的那一個
    expect(api.put).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="reject-form-1"]').findAll('.want-row')).toHaveLength(2)
    const choices = wrapper.find('[data-test="want-1-1"]').findAll('option').map((o) => o.text())
    expect(choices).toEqual(['agg-2（現在接的，沒接錯）', '目前都沒看到正確的鄰居', 'agg-1', 'agg-9'])
    await wrapper.find('[data-test="want-1-1"]').setValue('agg-9')
    await wrapper.find('[data-test="reject-confirm-1"]').trigger('click')
    await flushPromises()

    expect(api.put).toHaveBeenCalledWith(`/inventory/${MID}/uplinks/confirm`, {
      device_ids: [1], confirmed: true, verdict: 'fail',
      expected: [
        { port_channel: 'Po1', local: 'Te1/0/49', peer: 'S1-L1_B_R01-M2-0-11-AGG-X.example.com' },
        { port_channel: 'Po1', local: 'Te1/0/50', peer: 'agg-9' },
      ],
    })
    expect(wrapper.find('[data-test="reject-form-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="expected-1-Te1/0/50"]').text()).toBe('應接 agg-9')
    expect(wrapper.find('[data-test="expected-1-Te1/0/49"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="undo-1"]').text()).toBe('取消不通過')
    await wrapper.find('[data-test="tab-failed"]').trigger('click')
    await wrapper.find('[data-test="tab-todo"]').trigger('click')
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(false)
    await wrapper.find('[data-test="tab-failed"]').trigger('click')
    expect(wrapper.find('[data-test="state-1"]').text()).toContain('不通過（')
    expect(wrapper.find('[data-test="undo-1"]').text()).toBe('取消不通過')
    expect(wrapper.find('[data-test="reject-1"]').exists()).toBe(false)

    await wrapper.find('[data-test="track-1"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/track`, { device_ids: [1], tracked: true })
    expect(wrapper.find('[data-test="track-1"]').text()).toBe('★')
  })

  it('asks the AI for explanations only when it is set up and something is suspect', async () => {
    let wrapper = await mountIt()
    expect(wrapper.find('[data-test="explain"]').exists()).toBe(false)

    server.ai_enabled = true
    server.devices[0] = device(1, 'edge-1', { level: 'suspect', findings: [{ code: 'split', level: 'suspect', text: 'x' }] })
    wrapper = await mountIt()
    expect(wrapper.find('[data-test="explain"]').text()).toContain('1 台')

    api.post.mockRejectedValueOnce({ response: { data: { detail: '連不上 AI 服務' } } })
    await wrapper.find('[data-test="explain"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="explain-note"]').text()).toBe('連不上 AI 服務')
    expect(wrapper.find('[data-test="level-1"]').text()).toBe('可疑')   // 畫面照常

    server.devices[0].ai = '說明'
    api.post.mockResolvedValueOnce({ data: { ...structuredClone(server), asked: 1, explained: 1, left: 0 } })
    await wrapper.find('[data-test="explain"]').trigger('click')
    await flushPromises()
    expect(api.post).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/explain`)
    expect(wrapper.find('[data-test="ai-1"]').text()).toContain('說明')
    expect(wrapper.find('[data-test="explain"]').exists()).toBe(false)
  })

  it('marks the exact cell a finding points at', async () => {
    server.devices[0] = device(1, 'edge-1', {
      level: 'suspect',
      findings: [{
        code: 'not_upstream', level: 'suspect', text: 'Port-Channel 裡有成員接到不是上游的設備：Te1/0/50 → agg-2',
        ports: ['Te1/0/50'], where: 'peer',
      }],
    })
    const wrapper = await mountIt()
    const row = wrapper.find('[data-test="member-1-Te1/0/50"]')
    expect(row.classes()).toContain('row-bad')
    expect(wrapper.find('[data-test="spot-1-Te1/0/50-peer"]').classes()).toEqual(expect.arrayContaining(['spot', 'bad']))
    expect(wrapper.find('[data-test="spot-1-Te1/0/50-local"]').classes()).not.toContain('spot')
    expect(row.text()).toContain('不是上游')
    // 已經標在那一格上，設備那一行不再重複
    expect(wrapper.find('[data-test="findings-1"]').exists()).toBe(false)
  })

  it('lists confirmed upstream pairs without opening the panel, and lets a wrong one be undone', async () => {
    server.pairs = [pair([11, 12], true), pair([13, 14], false)]
    const original = window.confirm
    window.confirm = vi.fn(() => true)
    const wrapper = await mountIt({ canWrite: true })
    const chip = wrapper.find('[data-test="pair-chip-11-12"]')
    expect(chip.exists()).toBe(true)
    expect(wrapper.find('[data-test="pair-chip-13-14"]').exists()).toBe(false)

    await wrapper.find('[data-test="pair-chip-undo-11-12"]').trigger('click')
    await flushPromises()
    expect(api.put).toHaveBeenLastCalledWith(`/inventory/${MID}/uplinks/pairs`, { device_ids: [11, 12], confirmed: false })
    window.confirm = original
  })

  it('counts the links in use, leaves spare members alone, and lets any verdict be changed', async () => {
    const spare = (local) => member(local, null, '', { up: false, uplink: false })
    const groups = [{
      port_channel: 'Po1', status: 'up',
      members: [member('Te1/0/49', 'agg-1', 'Te1/0/1'), member('Te1/0/50', 'agg-2', 'Te1/0/1'), spare('Te1/0/51'), spare('Te1/0/52')],
    }]
    const one = [{ port_channel: 'Po1', status: 'up', members: [member('Te1/0/49', 'agg-1', 'Te1/0/1'), spare('Te1/0/50')] }]
    server.devices = [
      // 綁了四條、兩條在用：自動通過
      device(1, 'edge-1', { groups, required: 2, working: 2, state: 'pass', auto: true }),
      // 只剩一條在用：等人核對
      device(2, 'edge-2', { groups: one, required: 2, working: 1, uplink_count: 1, reason: '在用的 UPLINK 只有 1 條，等你核對' }),
      // 人判了不通過
      device(3, 'edge-3', { groups, required: 2, working: 2, state: 'fail', confirmed: { by: 'pm', at: '2026-01-01T00:00:00' } }),
    ]
    const wrapper = await mountIt()

    expect(wrapper.find('[data-test="count-2"]').classes()).toContain('warn')
    expect(wrapper.find('[data-test="state-2"]').text()).toBe('在用的 UPLINK 只有 1 條，等你核對')
    expect(wrapper.find('[data-test="down-2-Te1/0/50"]').exists()).toBe(true)
    // 待確認的：通過、不通過都可以按
    expect(wrapper.find('[data-test="pass-2"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="reject-plain-2"]').exists()).toBe(true)

    // 判了不通過的可以改回通過
    await wrapper.find('[data-test="tab-failed"]').trigger('click')
    expect(wrapper.find('[data-test="pass-3"]').exists()).toBe(true)

    // 系統自動通過的可以改成不通過；多綁、沒在用的成員不算問題
    await wrapper.find('[data-test="tab-passed"]').trigger('click')
    expect(wrapper.find('[data-test="count-1"]').text()).toBe('UPLINK 2 條')
    expect(wrapper.find('[data-test="state-1"]').text()).toBe('通過（系統自動）')
    expect(wrapper.find('[data-test="reject-plain-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="down-1-Te1/0/51"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="spare-1-Te1/0/51"]').text()).toBe('沒在用')
  })

  it('shows a page of devices at a time, and ticks every listed device at once', async () => {
    server.devices = Array.from({ length: 45 }, (_, i) => device(i + 1, `edge-${String(i + 1).padStart(2, '0')}`))
    const wrapper = await mountIt()
    expect(wrapper.findAll('[data-test^="device-"]')).toHaveLength(20)
    const jump = () => wrapper.find('[data-test="uplink-page-jump"]')
    expect(jump().element.value + wrapper.find('[data-test="uplink-page"]').text()).toBe('1/ 3')
    await wrapper.find('[data-test="uplink-page-next"]').trigger('click')
    expect(wrapper.find('[data-test="device-21"]').exists()).toBe(true)
    // 和其他項目一樣：最後一頁、第一頁、直接打頁數（超過就停在最後一頁）
    await wrapper.find('[data-test="uplink-page-last"]').trigger('click')
    expect(wrapper.findAll('[data-test^="device-"]')).toHaveLength(5)
    expect(wrapper.find('[data-test="uplink-page-last"]').attributes('disabled')).toBeDefined()
    await wrapper.find('[data-test="uplink-page-first"]').trigger('click')
    expect(wrapper.find('[data-test="device-1"]').exists()).toBe(true)
    await jump().setValue('2')
    expect(wrapper.find('[data-test="device-21"]').exists()).toBe(true)
    await jump().setValue('99')
    expect(wrapper.find('[data-test="device-45"]').exists()).toBe(true)
    // 一頁放得下也看得到總數和一頁幾台
    await wrapper.find('[data-test="uplink-page-size"]').setValue('50')
    expect(wrapper.findAll('[data-test^="device-"]')).toHaveLength(45)
    expect(wrapper.find('[data-test="uplink-pager"]').text()).toContain('共 45 台')
    // 全選是列出的全部，不只這一頁
    await wrapper.find('[data-test="pick-all"]').setValue(true)
    expect(wrapper.find('[data-test="picked-bar"]').text()).toContain('已選 45 台')
  })
})
