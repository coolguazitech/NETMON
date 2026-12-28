/**
 * 設備頁的純函式：狀態文字、時間、「跟別台不一樣」的判斷、換機前後差異。
 * 不碰 API、不碰元件狀態，方便單獨測試。
 */
import dayjs from 'dayjs'

// ── 探索狀態 ─────────────────────────────────────────

export const PROBE_STATUS = {
  ok: { label: '連線正常', tone: 'ok', hint: 'Ping 得到，而且拿得到設備資料' },
  no_serial: { label: '無序號', tone: 'warn', hint: 'SNMP 與 API 都取不到序號，無法偵測換機' },
  unconfirmed: { label: '未確認', tone: 'warn', hint: '有回應但取不到序號，無法確認是否仍是同一台；這次沒有更新它的資料' },
  unreachable: { label: 'Ping 不通', tone: 'bad', hint: 'Ping 不通' },
  no_access: { label: '無法存取', tone: 'bad', hint: 'Ping 通，但 SNMP 與 API 都取不到資料' },
  pending: { label: '待探測', tone: 'idle' },
}

export const TONE_CLASS = {
  // 正常的不搶眼：畫面上有顏色的只剩需要看的
  ok: 'text-slate-400 border-slate-700',
  warn: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  bad: 'bg-red-500/15 text-red-300 border-red-500/30',
  idle: 'bg-slate-700/40 text-slate-400 border-slate-600/40',
}

// 同一組嚴重度用在狀態標籤（.tag）上
export const TONE_TAG = { ok: 'fine', warn: 'warn', bad: 'bad', idle: '' }

// 版本檢查結果的呈現
export const VERSION_VERDICT = {
  match: { mark: '✓', label: '符合標準', tone: 'ok' },
  mismatch: { mark: '✕', label: '不符合標準', tone: 'bad' },
  uncertain: { mark: '?', label: '待確認', tone: 'warn' },
  pending: { mark: '…', label: 'AI 判定中', tone: 'idle' },
}
// 判定結果畫成圖示；AI 還在判的沒有圖示，照舊顯示 …
export const VERDICT_ICON = { ok: 'ok', bad: 'bad', warn: 'warn' }
export const VERDICT_SOURCE = { ai: 'AI 判定', human: '人工判定', exact: '和標準一樣' }

export const STAGE_LABEL = {
  ping: 'Ping 中',
  identify: '辨識設備',
  collect: '撈取資料',
  assemble: '整理客戶端狀態',
  done: '完成',
}

export const TRIGGER_LABEL = {
  manual: '手動',
  hourly: '定時自動',
  activation: '專案啟動',
}

// 執行結果摘要裡值得顯示的項目（順序即顯示順序）
export const RUN_SUMMARY_LABELS = [
  ['replaced', '換機', 'warn'],
  ['renamed', '改名', 'idle'],
  ['unreachable', '不通', 'bad'],
  ['no_access', '無法存取', 'bad'],
  ['no_serial', '無序號', 'warn'],
  ['unconfirmed', '未確認', 'warn'],
  ['collected_partial', '部分項目失敗', 'warn'],
  ['collected_failed', '撈取失敗', 'bad'],
  ['assemble_failed', '客戶端整理失敗', 'bad'],
]

// ── 撈取項目 ─────────────────────────────────────────

// 顯示順序：先放最常拿來比對的
export const ITEMS = [
  { key: 'get_version', label: '版本' },
  { key: 'get_fan', label: '風扇' },
  { key: 'get_power', label: '電源' },
  { key: 'get_uplink_lldp', label: '鄰居' },
  { key: 'get_channel_group', label: 'Port-Channel' },
  { key: 'get_gbic_details', label: '光模組' },
  { key: 'get_error_count', label: '介面錯誤計數', large: true },
  { key: 'get_interface_status', label: '介面狀態', large: true },
  { key: 'get_static_acl', label: 'Static ACL', large: true },
  { key: 'get_dynamic_acl', label: 'Dynamic ACL', large: true },
  { key: 'get_mac_table', label: 'MAC 表', large: true },
]

export const ITEM_LABEL = Object.fromEntries(ITEMS.map((i) => [i.key, i.label]))

export const COLUMN_LABEL = {
  thresholds: '模組自己的門檻',
  interface_name: '介面',
  status: '狀態',
  fan_id: '風扇',
  ps_id: '電源',
  packages: '套件',
  local_interface: '本機介面',
  remote_hostname: '鄰居',
  remote_interface: '鄰居介面',
  members: '成員',
  member_status: '成員狀態',
  crc_errors: 'CRC',
  input_errors: '輸入錯誤',
  output_errors: '輸出錯誤',
  collisions: '碰撞',
  giants: 'Giants',
  runts: 'Runts',
  mac_address: 'MAC',
  vlan_id: 'VLAN',
  link_status: '連線',
  speed: '速率',
  duplex: '雙工',
  acl_number: 'ACL',
  tx_power: 'Tx (dBm)',
  rx_power: 'Rx (dBm)',
  temperature: '溫度',
  voltage: '電壓',
  check: '判定',
}

// 不當成一般欄位顯示的鍵
const HIDDEN_COLUMNS = new Set(['remote_device_id'])

/** 「判定」欄：不是通過就要醒目。 */
export function isBadCheck(column, value) {
  return column === 'check' && !!value && !String(value).startsWith('通過')
}

export function columnsOf(rows) {
  const seen = []
  for (const row of rows) {
    for (const key of Object.keys(row)) {
      if (!HIDDEN_COLUMNS.has(key) && !seen.includes(key)) seen.push(key)
    }
  }
  return seen
}

export function formatCell(value) {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value)) return value.join(', ')
  if (typeof value === 'object') {
    const entries = Object.entries(value)
    // 每個成員狀態都一樣時只寫一次，不重複列成員名稱（左邊那欄已經有了）
    const same = new Set(entries.map(([, v]) => String(v)))
    if (entries.length > 1 && same.size === 1) return `全部 ${[...same][0]}`
    return entries.map(([k, v]) => `${k}: ${v}`).join(', ')
  }
  // 量測值（光功率、溫度）最多顯示兩位小數，去掉浮點誤差的尾巴
  if (typeof value === 'number' && !Number.isInteger(value)) return String(Number(value.toFixed(2)))
  return String(value)
}

// ── 時間 ─────────────────────────────────────────────

/** 後端回傳的時間是不帶時區的 UTC。 */
export function parseUtc(value) {
  if (!value) return null
  const hasZone = /[zZ]|[+-]\d\d:?\d\d$/.test(value)
  const parsed = dayjs(hasZone ? value : `${value}Z`)
  return parsed.isValid() ? parsed : null
}

export function formatTime(value) {
  const parsed = parseUtc(value)
  return parsed ? parsed.format('MM/DD HH:mm') : '—'
}

// ── 「跟別台不一樣」 ─────────────────────────────────

export function modelKey(device) {
  return `${device.vendor || ''}|${device.model || ''}`
}

/**
 * 每個型號最多設備使用的版本。
 * 只在同型號至少 3 台、且有一個版本過半時才算「多數」— 兩台各一個版本
 * 無法判斷誰才是不一樣的那台。
 *
 * @returns {Object<string, string>} modelKey → 多數版本
 */
export function majorityVersions(devices, summary) {
  const groups = {}
  for (const device of devices) {
    if (device.in_acceptance === false) continue
    const version = summary[device.id]?.version
    if (!version) continue
    const group = (groups[modelKey(device)] ||= {})
    group[version] = (group[version] || 0) + 1
  }
  const majority = {}
  for (const [key, counts] of Object.entries(groups)) {
    const total = Object.values(counts).reduce((a, b) => a + b, 0)
    const [version, count] = Object.entries(counts).sort((a, b) => b[1] - a[1])[0]
    if (total >= 3 && count * 2 > total) majority[key] = version
  }
  return majority
}

/**
 * 一台設備需要注意的地方。
 * @returns {Object<string, {tone: string, hint: string}>} 欄位 → 提示
 */
export function deviceFlags(device, entry, majority) {
  const flags = {}
  if (!entry) return flags

  const check = entry.version_check
  if (check) {
    // 有設標準 → 以標準為準，不再用「同型號多數」猜
    if (check.verdict === 'mismatch') {
      flags.version = { tone: 'bad', hint: `不符合標準 ${check.standard}：${check.reason || ''}` }
    } else if (check.verdict === 'uncertain') {
      flags.version = { tone: 'warn', hint: `待確認（標準 ${check.standard}）：${check.reason || ''}` }
    }
  } else {
    const expected = majority[modelKey(device)]
    if (expected && entry.version && entry.version !== expected) {
      flags.version = { tone: 'warn', hint: `同型號多數為：${expected}` }
    }
  }
  for (const [key, label] of [['fan', '風扇'], ['power', '電源']]) {
    const value = entry[key]
    if (value && value.ok < value.total) {
      flags[key] = { tone: 'bad', hint: `${value.total - value.ok} 個${label}不正常` }
    }
  }
  if (entry.port_channel && entry.port_channel.ok < entry.port_channel.total) {
    const down = entry.port_channel.total - entry.port_channel.ok
    flags.port_channel = { tone: 'warn', hint: `${down} 個 Port-Channel 未 up` }
  }
  if (entry.transceiver_alarms > 0) {
    flags.transceivers = {
      tone: 'bad', hint: `${entry.transceiver_alarms} 個介面的光模組超出模組自己的告警門檻`,
    }
  }
  // 有錯誤計數不等於有問題：比基準增加的才標
  if (entry.error_growing > 0) {
    flags.error_interfaces = {
      tone: 'bad', hint: `${entry.error_growing} 個介面的錯誤計數比基準增加`,
    }
  }
  if (entry.failed_items?.length) {
    flags.failed_items = {
      tone: 'bad',
      hint: `撈取失敗：${entry.failed_items.map((k) => ITEM_LABEL[k] || k).join('、')}`,
    }
  }
  return entry.accept ? byAcceptance(flags, entry.accept) : flags
}

// 這一頁的欄位 → 「總覽」的驗收項目。UPLINK 標在鄰居那一欄；
// Port-Channel 沒有自己的驗收項目，沒 up 的只留說明
const COLUMN_CHECK = {
  version: 'version', fan: 'fan', power: 'power', transceivers: 'transceiver',
  error_interfaces: 'error_count', neighbors: 'uplink', port_channel: '',
}
const ACCEPT_TONE = { fail: 'bad', pending: 'warn' }
const ACCEPT_WORD = { fail: '不通過', pending: '待確認' }
const CHECK_NAME = {
  version: '版本', fan: '風扇', power: '電源', transceiver: '光模組', error_count: '介面錯誤', uplink: 'UPLINK',
}

// 顏色以驗收結果為準：紅 = 不通過、黃 = 待確認，和「總覽」同一個答案。
// 驗收沒有意見的（例如不在 UPLINK 上的 Port-Channel 沒 up）只留說明，不上色。
function byAcceptance(flags, accept) {
  for (const [column, check] of Object.entries(COLUMN_CHECK)) {
    const state = accept[check]
    const tone = ACCEPT_TONE[state] || ''
    const had = flags[column]
    if (tone) {
      const note = `${CHECK_NAME[check]}${ACCEPT_WORD[state]}`
      flags[column] = { tone, hint: had?.hint ? `${note}：${had.hint}` : note }
    } else if (had) {
      const why = state === 'ignored' ? '已略過' : '不影響驗收'
      flags[column] = { tone: '', hint: `${had.hint}（${why}）` }
    }
  }
  return flags
}

export function ratio(value) {
  return value ? `${value.ok}/${value.total}` : '—'
}

export function count(value) {
  return value === null || value === undefined ? '—' : String(value)
}

// ── 換機前後差異 ─────────────────────────────────────

function rowKey(row) {
  const copy = { ...row }
  delete copy.remote_device_id
  return JSON.stringify(copy, Object.keys(copy).sort())
}

/**
 * 比較同一個項目換機前後的列。
 * @returns {{rows: Array<{row: object, change: 'same'|'added'|'removed'}>,
 *            added: number, removed: number}}
 */
export function diffRows(beforeRows, afterRows) {
  const before = new Map((beforeRows || []).map((r) => [rowKey(r), r]))
  const rows = []
  let added = 0
  for (const row of afterRows || []) {
    const key = rowKey(row)
    if (before.has(key)) {
      before.delete(key)
      rows.push({ row, change: 'same' })
    } else {
      added += 1
      rows.push({ row, change: 'added' })
    }
  }
  for (const row of before.values()) rows.push({ row, change: 'removed' })
  return { rows, added, removed: before.size }
}

// 設備回報的狀態字：好的綠色、壞的紅色，其他不上色
const GOOD_WORDS = new Set([
  'up', 'ok', 'normal', 'good', 'connected', 'active', 'online', 'pass', 'passed', 'success', 'reachable',
  'up/up', 'up(s)', '正常',
])
const BAD_WORDS = new Set([
  'down', 'fail', 'failed', 'failure', 'fault', 'faulty', 'abnormal', 'error', 'bad', 'critical',
  'alarm', 'notconnect', 'notconnected', 'not connected', 'unreachable', 'err-disabled', 'errdisabled',
  'offline', 'not ok', 'warning', 'degraded', 'shutdown', 'off', 'notconnec', 'disabled',
  'suspended', 'absent', 'not present', 'lowerlayerdown', '異常', '告警',
])
function wordTone(value) {
  const word = value.trim().toLowerCase()
  if (GOOD_WORDS.has(word) || /^(ok|up)\s*\(/.test(word)) return 'good'
  // 「admin down」「up/down」這類帶 down 的也是紅的；「0 failed」這種計數不算
  if (BAD_WORDS.has(word) || /(^|[^a-z])down($|[^a-z])/.test(word) || /^fail(ed|ure)?\s*\(/.test(word)) return 'bad'
  return ''
}
export function valueTone(value) {
  if (typeof value === 'string') return wordTone(value)
  // 每個成員各一個狀態（Port-Channel 成員）：有一個壞就紅，全部好才綠
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const tones = Object.values(value).map((v) => (typeof v === 'string' ? wordTone(v) : ''))
    if (tones.includes('bad')) return 'bad'
    return tones.length && tones.every((t) => t === 'good') ? 'good' : ''
  }
  return ''
}
export const TONE_TEXT = { good: 'text-emerald-300', bad: 'text-red-300 font-semibold' }
