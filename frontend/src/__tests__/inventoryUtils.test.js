import { describe, it, expect } from 'vitest'
import {
  columnsOf,
  count,
  deviceFlags,
  diffRows,
  formatCell,
  formatTime,
  majorityVersions,
  parseUtc,
  ratio,
} from '@/utils/inventory'

const dev = (id, model = 'FF 5710', extra = {}) => ({
  id, vendor: 'HPE', model, ...extra,
})

describe('majorityVersions', () => {
  it('finds the version most devices of a model run', () => {
    const devices = [dev(1), dev(2), dev(3), dev(4, 'N9K')]
    const summary = {
      1: { version: 'R1' }, 2: { version: 'R1' }, 3: { version: 'R2' },
      4: { version: 'X9' },
    }
    expect(majorityVersions(devices, summary)).toEqual({ 'HPE|FF 5710': 'R1' })
  })

  it('does not guess with fewer than three devices of a model', () => {
    const summary = { 1: { version: 'R1' }, 2: { version: 'R2' } }
    expect(majorityVersions([dev(1), dev(2)], summary)).toEqual({})
  })

  it('does not call a tie a majority', () => {
    const devices = [dev(1), dev(2), dev(3), dev(4)]
    const summary = {
      1: { version: 'R1' }, 2: { version: 'R1' },
      3: { version: 'R2' }, 4: { version: 'R2' },
    }
    expect(majorityVersions(devices, summary)).toEqual({})
  })

  it('ignores devices out of acceptance and devices without a version', () => {
    const devices = [dev(1), dev(2), dev(3, 'FF 5710', { in_acceptance: false }), dev(4)]
    const summary = {
      1: { version: 'R1' }, 2: { version: 'R1' }, 3: { version: 'R1' },
      4: { version: null },
    }
    expect(majorityVersions(devices, summary)).toEqual({})
  })
})

describe('deviceFlags follows the acceptance result', () => {
  const entry = (accept) => ({
    version: 'R1', port_channel: { ok: 1, total: 2 }, fan: { ok: 1, total: 2 }, accept,
  })

  it('does not colour a down Port-Channel the acceptance has no objection to', () => {
    const flags = deviceFlags({ id: 1 }, entry({ uplink: 'pass', fan: 'fail' }), {})
    expect(flags.port_channel.tone).toBe('')
    expect(flags.port_channel.hint).toContain('不影響驗收')
    expect(flags.fan.tone).toBe('bad')
  })

  it('colours the column by the check it belongs to', () => {
    const flags = deviceFlags({ id: 1 }, entry({ uplink: 'pending', fan: 'ignored', transceiver: 'fail' }), {})
    // UPLINK 標在鄰居欄；Port-Channel 自己沒有驗收項目，不上色
    expect(flags.neighbors).toEqual({ tone: 'warn', hint: 'UPLINK待確認' })
    expect(flags.port_channel.tone).toBe('')
    expect(flags.fan.tone).toBe('')
    expect(flags.fan.hint).toContain('已略過')
    expect(flags.transceivers).toEqual({ tone: 'bad', hint: '光模組不通過' })
  })
})

describe('deviceFlags', () => {
  const majority = { 'HPE|FF 5710': 'R1' }

  it('flags nothing on a healthy device', () => {
    const entry = {
      version: 'R1', fan: { ok: 2, total: 2 }, power: { ok: 2, total: 2 },
      port_channel: { ok: 1, total: 1 }, error_interfaces: 0, failed_items: [],
    }
    expect(deviceFlags(dev(1), entry, majority)).toEqual({})
  })

  it('flags the odd version out and says what the others run', () => {
    const flags = deviceFlags(dev(1), { version: 'R2' }, majority)
    expect(flags.version.tone).toBe('warn')
    expect(flags.version.hint).toContain('R1')
  })

  it('flags unhealthy hardware, down port-channels, errors and failed items', () => {
    const flags = deviceFlags(dev(1), {
      version: 'R1', fan: { ok: 1, total: 2 }, power: { ok: 0, total: 2 },
      port_channel: { ok: 1, total: 3 }, error_interfaces: 4, error_growing: 2,
      failed_items: ['get_fan', 'something_new'],
    }, majority)
    expect(flags.fan.tone).toBe('bad')
    expect(flags.power.hint).toContain('2')
    expect(flags.port_channel.hint).toContain('2')
    expect(flags.error_interfaces.tone).toBe('bad')
    // 有計數但沒有比基準增加：不標
    expect(deviceFlags(dev(1), { version: 'R1', error_interfaces: 4, error_growing: 0 }, majority).error_interfaces).toBeUndefined()
    expect(flags.failed_items.hint).toContain('風扇')
    expect(flags.failed_items.hint).toContain('something_new')
  })

  it('treats "not collected yet" as nothing to flag', () => {
    expect(deviceFlags(dev(1), {
      version: null, fan: null, power: null, port_channel: null,
      error_interfaces: null, failed_items: [],
    }, majority)).toEqual({})
    expect(deviceFlags(dev(1), undefined, majority)).toEqual({})
  })
})

describe('diffRows', () => {
  it('marks rows only on the new device as added and only on the old as removed', () => {
    const before = [{ fan_id: '1', status: 'ok' }, { fan_id: '2', status: 'ok' }]
    const after = [{ fan_id: '1', status: 'ok' }, { fan_id: '3', status: 'ok' }]
    const diff = diffRows(before, after)
    expect(diff.added).toBe(1)
    expect(diff.removed).toBe(1)
    expect(diff.rows.map((r) => [r.row.fan_id, r.change])).toEqual([
      ['1', 'same'], ['3', 'added'], ['2', 'removed'],
    ])
  })

  it('ignores key order and the inventory link when comparing', () => {
    const before = [{ a: 1, b: 2, remote_device_id: 7 }]
    const after = [{ b: 2, a: 1, remote_device_id: null }]
    expect(diffRows(before, after)).toMatchObject({ added: 0, removed: 0 })
  })

  it('handles a side with no data', () => {
    expect(diffRows(undefined, [{ a: 1 }])).toMatchObject({ added: 1, removed: 0 })
    expect(diffRows([{ a: 1 }], [])).toMatchObject({ added: 0, removed: 1 })
  })
})

describe('formatting', () => {
  it('distinguishes "not collected" from zero', () => {
    expect(count(null)).toBe('—')
    expect(count(undefined)).toBe('—')
    expect(count(0)).toBe('0')
    expect(ratio(null)).toBe('—')
    expect(ratio({ ok: 0, total: 0 })).toBe('0/0')
  })

  it('formats cells of any shape', () => {
    expect(formatCell(null)).toBe('—')
    expect(formatCell('')).toBe('—')
    expect(formatCell(0)).toBe('0')
    expect(formatCell(['a', 'b'])).toBe('a, b')
    expect(formatCell({ 'GE1/0/1': 'up' })).toBe('GE1/0/1: up')
  })

  it('lists columns in first-seen order without the inventory link', () => {
    expect(columnsOf([
      { local_interface: 'x', remote_device_id: 1 },
      { local_interface: 'y', extra: 1 },
    ])).toEqual(['local_interface', 'extra'])
  })

  it('reads server times as UTC', () => {
    expect(parseUtc('2026-12-16T03:00:00').toISOString()).toBe('2026-12-16T03:00:00.000Z')
    expect(parseUtc('2026-12-16T03:00:00Z').toISOString()).toBe('2026-12-16T03:00:00.000Z')
    expect(parseUtc('2026-12-16T11:00:00+08:00').toISOString()).toBe('2026-12-16T03:00:00.000Z')
    expect(parseUtc(null)).toBeNull()
    expect(formatTime(null)).toBe('—')
    expect(formatTime('not a date')).toBe('—')
  })
})

describe('formatCell numbers', () => {
  it('drops floating point noise from measurements', () => {
    expect(formatCell(-3.4000000000000004)).toBe('-3.4')
    expect(formatCell(40.800000000000004)).toBe('40.8')
    expect(formatCell(-6.46)).toBe('-6.46')
    expect(formatCell(41)).toBe('41')
  })
})

import { valueTone } from '@/utils/inventory'

describe('valueTone', () => {
  it('paints good words green and bad words red, and leaves the rest alone', () => {
    for (const word of ['up', 'UP', 'normal', 'OK', ' connected ']) expect(valueTone(word)).toBe('good')
    for (const word of ['down', 'Fail', 'failed', 'administratively down', 'err-disabled']) expect(valueTone(word)).toBe('bad')
    for (const value of ['1G', 'full', 'GE1/0/1', 'download', '', null, 3, ['down']]) expect(valueTone(value)).toBe('')
  })
})

describe('status words reported with extra detail', () => {
  it('colours them the same as the plain word', async () => {
    const { valueTone, isBadCheck } = await import('@/utils/inventory')
    for (const bad of ['down(notconnect)', 'lowerLayerDown', 'notconnec', 'disabled', 'failed (1)', '異常']) {
      expect(valueTone(bad), bad).toBe('bad')
    }
    for (const good of ['up(s)', 'OK(Active)', '正常']) expect(valueTone(good), good).toBe('good')
    expect(valueTone('0 failed')).toBe('')
    expect(valueTone('download')).toBe('')
    expect(isBadCheck('check', '通過（介面沒有 up，不判收發光）')).toBe(false)
    expect(isBadCheck('check', 'Rx 過低')).toBe(true)
  })
})
