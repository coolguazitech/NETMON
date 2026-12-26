<!-- 客戶端快照：每次撈取是一欄，最需要注意的客戶端排最前。
     比的是「第一次」和「現在」。嚴重程度：Ping 不通 > 最新無資料 / 消失 >
     這次沒看到（等下一次）> 有變化 > 正常；略過的排最後。 -->
<template>
  <div class="px-3 py-3">
    <div class="flex flex-wrap items-center gap-3 mb-3">
      <h1 class="text-lg font-semibold text-slate-100">客戶端比對</h1>
      <span class="text-xs text-slate-500" data-test="snapshot-info">{{ snapshotInfo }}</span>
      <MockPhase />
      <div class="ml-auto flex items-center gap-2">
        <input
          v-model="search"
          class="search"
          placeholder="搜尋 MAC / IP"
          data-test="search"
          @input="onSearch"
        >
        <button class="btn-quiet" data-test="reload" @click="load">重新整理</button>
        <div class="relative" data-test="export">
          <button class="btn-quiet" :disabled="!total || exporting" data-test="export-open" @click.stop="showExport = !showExport">
            {{ exporting ? '匯出中…' : '匯出 CSV' }}
          </button>
          <div v-if="showExport" class="menu">
            <button data-test="export-latest" @click="exportCsv(false)">
              目前狀況<span>每個客戶端一列</span>
            </button>
            <button data-test="export-history" @click="exportCsv(true)">
              所有快照<span>每次快照各一列</span>
            </button>
            <div class="hint">依照目前的搜尋與篩選匯出</div>
          </div>
        </div>
      </div>
    </div>

    <!-- 篩選：數字就是各種狀況的客戶端數 -->
    <div class="flex flex-wrap items-center gap-2 mb-2">
      <button
        v-for="f in filters"
        :key="f.key"
        class="chip"
        :class="[{ on: filter === f.key }, f.tone]"
        :data-test="`filter-${f.key || 'all'}`"
        @click="setFilter(f.key)"
      >{{ f.label }} <b>{{ f.count }}</b></button>
      <button class="btn-mini ml-auto" data-test="legend-toggle" @click="showLegend = !showLegend">
        {{ showLegend ? '收起圖例 ▴' : '圖例 ▾' }}
      </button>
    </div>

    <!-- 圖例 -->
    <div v-if="showLegend" class="flex flex-wrap items-center gap-x-4 gap-y-1 mb-2 text-[11px] text-slate-400" data-test="legend">
      <span><i class="dot ok" /> Ping 通</span>
      <span><i class="dot fail" /> Ping 不通</span>
      <span><i class="dot none" /> 沒有 Ping 結果</span>
      <span><span class="ind ok">指標</span> 和第一次一樣</span>
      <span><span class="ind changed">指標</span> 和第一次不一樣</span>
      <span><span class="ind lost">指標</span> 以前有、最新一次沒有</span>
      <span><span class="ind pending">指標</span> 這次沒撈到，等下一次</span>
      <span><span class="ind na">指標</span> 看不到它接在哪裡，無法核對</span>
      <span><span class="ind flapped">指標</span> 中途變過、已恢復（通過）</span>
      <span><span class="flag warn">IP</span> 這個 IP 被別的 MAC 拿去用</span>
      <span><span class="flag info">?</span> 位置不確定</span>
      <span><span class="flag quiet">⇄</span> 換了交換器或介面（不影響驗收）</span>
    </div>

    <div v-if="error" class="banner error" data-test="error">{{ error }}</div>
    <div v-if="picked.size" class="picked-bar" data-test="picked-bar">
      <span>已選 {{ picked.size }} 個</span>
      <button class="btn-quiet" :disabled="skipping" data-test="skip-picked" @click="setPickedIgnored(true)">略過所選</button>
      <button class="btn-quiet" :disabled="skipping" data-test="unskip-picked" @click="setPickedIgnored(false)">取消略過</button>
      <button class="btn-quiet ml-auto" data-test="clear-picked" @click="picked = new Set()">取消選取</button>
    </div>
    <div v-if="!maintenanceId" class="banner">請先選擇歲修。</div>
    <div v-else-if="loaded && !total && !search && !filter" class="banner" data-test="empty">
      還沒有客戶端。加入設備並撈取後，MAC 表裡看到的客戶端會自動出現在這裡。
    </div>

    <div v-else-if="loaded" class="table-wrap">
      <table class="list">
        <thead>
          <tr>
            <th v-if="canWrite" class="w-8">
              <input
                type="checkbox"
                title="選取這一頁全部"
                :checked="items.length > 0 && items.every((r) => picked.has(r.client_id))"
                data-test="pick-all"
                @change="pickAll($event.target.checked)"
              />
            </th>
            <th class="w-28">狀態</th>
            <th>MAC / IP</th>
            <th>指標</th>
            <th>位置</th>
            <th>
              Ping
              <span v-if="times.length > 1" class="font-normal text-slate-500">
                第一次有結果 → 現在
              </span>
            </th>
            <th class="w-14 text-right">備註</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in items" :key="row.client_id">
            <tr
              class="row"
              :class="[row.status, { open: openId === row.client_id, ignored: row.ignored }]"
              :data-test="`row-${row.mac_address}`"
              @click="toggle(row)"
            >
              <td v-if="canWrite" @click.stop>
                <input
                  type="checkbox"
                  :checked="picked.has(row.client_id)"
                  :data-test="`pick-${row.mac_address}`"
                  @change="pick(row, $event.target.checked)"
                />
              </td>
              <td>
                <span v-if="row.ignored" class="status ignored" :data-test="`status-${row.mac_address}`">已略過</span>
                <span v-else-if="wasDown(row)" class="status was-down" title="一開始 Ping 就不通，不算歲修造成的，驗收上算通過" :data-test="`status-${row.mac_address}`">{{ downLabel(row) }}</span>
                <span v-else class="status" :class="row.status" :title="statusTitle(row)" :data-test="`status-${row.mac_address}`">{{ statusText(row) }}</span>
              </td>
              <td>
                <span class="font-mono text-slate-100">{{ row.mac_address }}</span>
                <span v-if="row.new" class="tag-new" title="歲修開始後才第一次出現；不影響通過率">新出現</span>
                <span class="ml-2 text-xs" :class="row.ip_address ? 'text-slate-400' : 'text-slate-600'">
                  <span
                    :class="row.ip_taken_by ? 'flag warn' : ''"
                    :title="ipTitle(row)"
                    :data-test="`ip-${row.mac_address}`"
                  >{{ row.ip_address || '沒有 IP' }}</span>
                  <span v-if="row.description" class="text-slate-500"> · {{ row.description }}</span>
                </span>
              </td>
              <td class="whitespace-nowrap" :data-test="`attention-${row.mac_address}`">
                <span
                  v-for="k in indicators(row)"
                  :key="k.label"
                  class="ind"
                  :class="k.state"
                  :title="k.title"
                  :data-test="`ind-${row.mac_address}-${k.label}`"
                >{{ k.short }}</span>
              </td>
              <td class="text-xs text-slate-500 whitespace-nowrap" :data-test="`place-${row.mac_address}`">
                <template v-if="row.switch_hostname">
                  <span :title="`${row.switch_hostname} ${row.interface_name || ''}`">{{ midEllipsis(row.switch_hostname, 24) }} {{ row.interface_name }}</span>
                </template>
                <template v-else>—</template>
                <span v-if="row.uncertain" class="flag info ml-1" title="同時出現在不只一個介面，位置不確定（速率、雙工、ACL 無法核對）" :data-test="`uncertain-${row.mac_address}`">?</span>
                <span v-if="row.moved" class="flag quiet ml-1" title="換了交換器或介面（不影響驗收）" :data-test="`moved-${row.mac_address}`">⇄</span>
              </td>
              <td>
                <div class="flex items-center gap-2">
                <div class="ping-words text-xs whitespace-nowrap" :data-test="`ping-${row.mac_address}`">
                  <template v-if="row.pings.length > 1">
                    <span :class="PING_TONE[firstPing(row)]">{{ PING_WORD[firstPing(row)] }}</span>
                    <span class="text-slate-600"> → </span>
                  </template>
                  <!-- 「現在」用目前的 Ping 結果：最後一次快照之後還會持續 Ping -->
                  <span :class="PING_TONE[nowPing(row)]">{{ PING_WORD[nowPing(row)] }}</span>
                </div>
                <!-- 超過兩次快照時，中間每一次的結果 -->
                <div v-if="row.pings.length > 2" class="strip">
                  <i
                    v-for="(p, i) in row.pings"
                    :key="i"
                    class="dot"
                    :class="p"
                    :title="`${fullTime(times[i])}　${PING[p]}`"
                  />
                </div>
                </div>
              </td>
              <td class="text-right text-slate-400">{{ row.note_count || '' }}</td>
            </tr>

          </template>
          <tr v-if="!items.length">
            <td :colspan="canWrite ? 7 : 6" class="text-center text-slate-500 py-6">沒有符合條件的客戶端</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 詳細資料開在右邊：清單留在原位，不用上下捲 -->
    <aside v-if="openRow" class="drawer" data-test="drawer" @click.stop>
      <div class="drawer-head">
        <span v-if="openRow.ignored" class="status ignored">已略過</span>
        <span v-else-if="wasDown(openRow)" class="status was-down">{{ downLabel(openRow) }}</span>
        <span v-else class="status" :class="openRow.status">{{ statusText(openRow) }}</span>
        <span class="font-mono text-slate-100">{{ openRow.mac_address }}</span>
        <span class="text-xs text-slate-400">{{ openRow.ip_address || '沒有 IP' }}</span>
        <button class="btn-quiet ml-auto" data-test="detail-close" @click="close">關閉</button>
      </div>
      <div class="drawer-body">
        <!-- 清單被蓋住的兩欄（位置、需要注意）在這裡再寫一次 -->
        <div class="mb-2 text-xs text-slate-300" data-test="drawer-summary">
          <span v-if="openRow.switch_hostname" class="mr-3">{{ openRow.switch_hostname }} <span class="text-slate-500">{{ openRow.interface_name }}</span></span>
          <span
            v-for="k in indicators(openRow)"
            :key="k.label"
            class="ind"
            :class="k.state"
            :title="k.title"
          >{{ k.short }}</span>
        </div>
      <div v-if="!detail" class="text-sm text-slate-500 py-3">載入中…</div>
      <div v-else data-test="detail">
        <div v-if="detail.ignored" class="note-line quiet" data-test="ignored-note">
          這個客戶端已略過，不列入驗收。
        </div>
        <div v-if="detail.missing" class="note-line bad">
          連續兩次撈取都沒有任何設備看到這個 MAC（以前看得到）。
        </div>
        <div v-else-if="detail.unseen" class="note-line info" data-test="unseen-note">
          最新一次撈取沒有設備看到這個 MAC。可能只是它暫時沒有流量；下一次撈取還是沒有才算消失。
        </div>
        <div v-else-if="detail.outside" class="note-line bad" data-test="outside-note">
          最新一次只在往上層的介面看得到它（{{ lastCandidates.join('、') }}）：它接的設備不在這批設備裡。
        </div>
        <div v-else-if="detail.uncertain" class="note-line warn">
          最新一次同時出現在不只一個介面，系統不猜：{{ lastCandidates.join('、') }}
        </div>
        <div v-if="detail.ip_taken_by" class="note-line warn" data-test="ip-taken-note">
          這個 IP 現在是 {{ detail.ip_taken_by }} 在用，可能是換了網卡。這個 MAC 仍然照「消失」判定；確認是同一台機器的話，可以把這一筆略過。
        </div>
        <div v-if="detail.ip_changed" class="note-line quiet" data-test="ip-changed-note">
          IP 和第一次不一樣（依閘道的 ARP 表更新，不影響驗收）。
        </div>
        <div v-if="detail.ping_was_down" class="note-line quiet">
          {{ detail.new ? '歲修開始後才出現，而且一出現就 Ping 不通，所以不算歲修造成的。' : '第一次 Ping 就不通，所以現在不通不算歲修造成的。' }}
        </div>
        <div v-if="detail.flapped?.length" class="note-line quiet" data-test="flapped-note">
          {{ detail.flapped.join('、') }}中途變過，現在已經和第一次一樣（通過）。
        </div>
        <div v-if="detail.new && !detail.ping_was_down" class="note-line quiet">
          歲修開始後才第一次出現的客戶端。
        </div>
        <div v-if="!detail.columns.length" class="text-sm text-slate-500 py-2">
          這個客戶端還沒有快照（下一次撈取後就會有）。
        </div>

        <div v-else ref="snapsWrap" class="snaps-wrap">
          <table class="snaps">
            <thead>
              <tr>
                <th class="sticky-col">指標</th>
                <th
                  v-for="(col, i) in detail.columns"
                  :key="col.time"
                  :class="{ latest: i === detail.columns.length - 1 }"
                >
                  <div>{{ shortTime(col.time) }}</div>
                  <div class="sub">{{ dayOf(col.time) }}{{ i === detail.columns.length - 1 ? ' 最新' : '' }}</div>
                  <div
                    v-if="col.not_collected.length"
                    class="miss"
                    :title="`這次沒撈到：${col.not_collected.map((k) => NOT_COLLECTED[k] || k).join('、')}`"
                  >沒撈到</div>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th class="sticky-col">Ping</th>
                <td
                  v-for="col in detail.columns"
                  :key="col.time"
                  class="cell"
                  :class="`ping-${col.ping}`"
                >{{ PING_TEXT[col.ping] }}</td>
              </tr>
              <tr
                v-for="r in orderedRows"
                :key="r.attribute"
                :class="{ secondary: LOCATION.includes(r.attribute) }"
                :data-test="`grid-${r.attribute}`"
              >
                <th class="sticky-col">
                  {{ r.label }}
                  <AiBadge v-if="r.attribute === 'acl_rules_applied' && aclByAi" kind="mark" />
                </th>
                <td
                  v-for="(c, i) in r.cells"
                  :key="i"
                  class="cell"
                  :class="[c.state, valueTone(c.value) ? `val-${valueTone(c.value)}` : '']"
                  :title="LOCATION.includes(r.attribute) && c.state === 'changed' ? '換了位置（不影響驗收）' : cellTitle(c, detail.columns[i], r.attribute)"
                >{{ cellText(c, detail.columns[i], r.attribute) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="canWrite && detail.case_id" class="mt-3 flex items-center gap-2">
          <button
            class="btn-quiet"
            :disabled="skipping"
            :data-test="`skip-${openRow.mac_address}`"
            @click.stop="setIgnored(openRow, !detail.ignored)"
          >{{ detail.ignored ? '取消略過' : '略過這個客戶端' }}</button>
          <span class="text-[11px] text-slate-500">
            {{ detail.ignored ? '取消後會重新列入驗收。' : '例如本來就要下線的機台。略過後不列入驗收，之後可以取消。' }}
          </span>
        </div>

        <!-- 備註 -->
        <div v-if="detail.case_id" class="notes">
          <div class="text-xs text-slate-400 mb-1">備註</div>
          <div v-for="n in notes" :key="n.id" class="note" data-test="note">
            <span class="text-slate-500">{{ formatTime(n.created_at) }} {{ n.author }}</span>
            <span class="text-slate-200 whitespace-pre-wrap"> {{ n.content }}</span>
          </div>
          <div class="flex gap-2 mt-1">
            <input
              v-model="newNote"
              class="search flex-1"
              placeholder="寫下處理狀況…"
              data-test="note-input"
              @click.stop
              @keydown.enter="onNoteEnter"
            >
            <button class="btn-quiet" :disabled="!newNote.trim()" data-test="note-add" @click.stop="addNote">加入</button>
          </div>
        </div>
      </div>
      </div>
    </aside>

    <div v-if="pages > 1" class="flex items-center justify-end gap-2 mt-2 text-xs text-slate-400">
      <button class="btn-quiet" :disabled="page <= 1" @click="go(page - 1)">上一頁</button>
      <span>{{ page }} / {{ pages }}（共 {{ total }} 個）</span>
      <button class="btn-quiet" :disabled="page >= pages" @click="go(page + 1)">下一頁</button>
    </div>
  </div>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { midEllipsis } from '@/utils/names'
import api from '@/utils/api'
import AiBadge from '@/components/AiBadge.vue'
import MockPhase from '@/components/MockPhase.vue'
import { formatTime, parseUtc, valueTone } from '@/utils/inventory'
import { canWrite } from '@/utils/auth'

const maintenanceId = inject('maintenanceId', ref(''))

const STATUS = { ping_fail: 'Ping 不通', lost: '最新無資料', unseen: '待確認', changed: '有變化', ok: '正常' }
// 「最新無資料」那一類裡，整個不見的直接寫是哪一種
const statusText = (row) => {
  if (row.status === 'lost' && row.missing) return '消失'
  if (row.status === 'lost' && row.outside) return '不在這批設備底下'
  return STATUS[row.status]
}
const statusTitle = (row) => {
  if (row.outside) return '它接的設備不在這批設備裡：把那台設備的 IP 加進來'
  if (row.unseen) return '這次沒看到，等下一次撈取確認'
  if (row.uncertain) return '同時出現在不只一個介面，認不出接在哪：指標無法核對，先不判'
  if (row.missing) return '連續兩次撈取都沒有設備看到這個 MAC'
  return ''
}
const ipTitle = (row) => {
  if (row.ip_taken_by) return `這個 IP 現在是 ${row.ip_taken_by} 在用（可能換了網卡）`
  if (row.ip_changed) return 'IP 和第一次不一樣（不影響驗收）'
  return row.ip_address ? '' : '沒有 IP，不 Ping'
}
// 清單上每個指標一格，顏色就是狀態；不寫句子
const INDICATORS = [['連線狀態', '連線'], ['速率', '速率'], ['雙工', '雙工'], ['VLAN', 'VLAN'], ['ACL', 'ACL']]
const IND_TITLE = {
  lost: '以前有、最新一次沒有', changed: '和第一次不一樣',
  pending: '這次沒撈到，等下一次撈取', flapped: '中途變過，現在已經和第一次一樣（通過）', ok: '和第一次一樣',
  na: '這次看不到它接在哪裡，無法核對',
}
function indicators(row) {
  // 整個不見、或位置不確定時，這些指標沒有東西可以比：不能畫成「和第一次一樣」
  const blind = row.missing || row.unseen || row.outside || row.uncertain
  return INDICATORS.map(([label, short]) => {
    const state = row.lost?.includes(label) ? 'lost'
      : row.changed?.includes(label) ? 'changed'
        : row.not_collected?.includes(label) ? 'pending'
          : blind ? 'na'
            : row.flapped?.includes(label) ? 'flapped' : 'ok'
    return { label, short, state, title: `${label}：${IND_TITLE[state]}` }
  })
}
// 判定上是正常（不是歲修造成的），但畫面上不能寫「正常」：它明明 Ping 不通
const wasDown = (row) => row.status === 'ok' && row.ping === 'fail' && !!row.ping_was_down
const PING = { ok: 'Ping 通', fail: 'Ping 不通', none: '沒有 Ping 結果', absent: '當時還沒有這個客戶端' }
const PING_WORD = { ok: '通', fail: '不通', none: '沒有結果', absent: '還沒出現' }
const PING_TONE = { ok: 'text-emerald-300', fail: 'text-red-300', none: 'text-slate-500', absent: 'text-slate-600' }
// 基準是第一次「有結果」的 Ping：第一次快照通常還沒 Ping 過
const firstPing = (row) => row.pings.find((p) => p === 'ok' || p === 'fail') || row.pings[0]
const nowPing = (row) => row.ping || row.pings[row.pings.length - 1] || 'none'
const PING_TEXT = { ok: '通', fail: '不通', none: '┄', absent: '' }
const NOT_COLLECTED = { interface: '介面狀態', acl: 'ACL', mac: '部分設備的 MAC 表' }
const LIMIT = 50
const REFRESH_MS = 30000

const data = ref(null)
const error = ref('')
const search = ref('')
const filter = ref('')
const page = ref(1)
const openId = ref(null)
const detail = ref(null)
const snapsWrap = ref(null)
const notes = ref([])
const newNote = ref('')
const skipping = ref(false)
const showLegend = ref(false)
const openRow = computed(() => items.value.find((r) => r.client_id === openId.value) || null)
const close = () => { openId.value = null }
const onKey = (e) => { if (e.key === 'Escape') close() }

// 接在哪台交換器、哪個介面是次要的（歲修時設備常整台換掉）：排在最後、不搶眼
const LOCATION = ['switch_hostname', 'interface_name']
const orderedRows = computed(() => {
  const rows = detail.value?.rows || []
  return [
    ...rows.filter((r) => !LOCATION.includes(r.attribute)),
    ...rows.filter((r) => LOCATION.includes(r.attribute)),
  ]
})

const loaded = computed(() => !!data.value)
const items = computed(() => data.value?.items || [])
const times = computed(() => data.value?.times || [])
const total = computed(() => data.value?.total || 0)
const pages = computed(() => Math.max(1, Math.ceil(total.value / LIMIT)))
const counts = computed(() => data.value?.counts || {})

const filters = computed(() => {
  const c = counts.value
  const all = (c.ping_fail || 0) + (c.lost || 0) + (c.unseen || 0) + (c.changed || 0)
    + (c.ok || 0) + (c.was_down || 0) + (c.ignored || 0)
  const list = [
    { key: '', label: '全部', count: all, tone: '' },
    { key: 'ping_fail', label: 'Ping 不通', count: c.ping_fail || 0, tone: c.ping_fail ? 'bad' : '' },
    { key: 'lost', label: '消失 / 無資料', count: c.lost || 0, tone: c.lost ? 'lost' : '' },
    { key: 'unseen', label: '待確認', count: c.unseen || 0, tone: c.unseen ? 'info' : '' },
    { key: 'changed', label: '有變化', count: c.changed || 0, tone: c.changed ? 'bad' : '' },
    { key: 'ok', label: '正常', count: c.ok || 0, tone: '' },
  ]
  // 沒有的時候不佔位置；正在看那一類時留著，才按得回來
  if (c.was_down || filter.value === 'was_down') list.push({ key: 'was_down', label: '一開始就不通', count: c.was_down || 0, tone: '' })
  if (c.new || filter.value === 'new') list.push({ key: 'new', label: '新出現', count: c.new || 0, tone: '' })
  if (c.ignored || filter.value === 'ignored') list.push({ key: 'ignored', label: '已略過', count: c.ignored || 0, tone: '' })
  return list
})

const snapshotInfo = computed(() => {
  if (!data.value) return ''
  const n = data.value.snapshot_count
  if (!n) return '還沒有快照（每次撈取結束會留一份）'
  return `共 ${n} 次快照 · 最新 ${formatTime(times.value[times.value.length - 1])}`
})

const lastCandidates = computed(() => {
  const cols = detail.value?.columns || []
  return cols.length ? cols[cols.length - 1].candidates : []
})
const aclByAi = computed(() => (detail.value?.columns || []).some((c) => c.ai.includes('acl')))

function shortTime(value) {
  const t = parseUtc(value)
  return t ? t.format('HH:mm') : '—'
}
function dayOf(value) {
  const t = parseUtc(value)
  return t ? t.format('MM/DD') : ''
}
function fullTime(value) {
  return formatTime(value)
}

/** 這一列要使用者注意什麼，最嚴重的寫在最前面。 */
// 一開始就不通的：歲修前就在的寫「歲修前就不通」，後來才出現的寫「出現時就不通」
const downLabel = (row) => (row?.new ? '出現時就不通' : '歲修前就不通')


function cellText(cell, column, attribute) {
  if (cell.state === 'absent') return ''
  if (cell.value !== null && cell.value !== undefined) return String(cell.value)
  if (attribute === 'switch_hostname') {
    if (column.location === 'missing') return '沒看到'
    if (column.location === 'uncertain') return '不確定'
    if (column.location === 'outside') return '不在這批設備底下'
  }
  return cell.state === 'lost' ? '最新無資料' : '┄'
}

function cellTitle(cell, column, attribute) {
  if (cell.state === 'changed') return '和上一次撈到的值不同'
  if (cell.state === 'lost') return '以前撈得到，最新一次沒有'
  if (cell.state === 'none') {
    if (attribute === 'switch_hostname' && column.location === 'uncertain') {
      return `同時出現在：${column.candidates.join('、')}`
    }
    if (attribute === 'switch_hostname' && column.location === 'outside') {
      return `只在往上層的介面看得到：${column.candidates.join('、')}`
    }
    return '這次沒有資料（不算變化）'
  }
  return ''
}

function errorText(e, fallback) {
  return e?.response?.data?.detail || fallback
}

// 只認最後送出的那一次：慢回來的舊回應不能蓋掉新的（換頁、換篩選、換歲修）
let request = 0

async function load() {
  if (!maintenanceId.value) return
  const mine = ++request
  try {
    const { data: body } = await api.get(`/clients/${encodeURIComponent(maintenanceId.value)}`, {
      params: { search: search.value.trim(), status: filter.value, page: page.value, limit: LIMIT },
    })
    if (mine !== request) return
    data.value = body
    error.value = ''
    // 筆數變少了、這一頁已經不存在：退到最後一頁
    const last = Math.max(1, Math.ceil((body.total || 0) / LIMIT))
    if (page.value > last) {
      page.value = last
      await load()
    }
  } catch (e) {
    if (mine === request) error.value = errorText(e, '載入失敗')
  }
}

// 注音、倉頡選字時按的 Enter 不算送出
function onNoteEnter(event) {
  if (event.isComposing || event.keyCode === 229) return
  addNote()
}

async function loadDetail(row) {
  const mid = encodeURIComponent(maintenanceId.value)
  try {
    const { data: body } = await api.get(`/clients/${mid}/${row.client_id}`)
    if (openId.value !== row.client_id) return
    detail.value = body
    // 最新的一欄在最右邊：打開就捲到那裡，不用自己拉
    nextTick(() => { if (snapsWrap.value) snapsWrap.value.scrollLeft = snapsWrap.value.scrollWidth })
    if (body.case_id) {
      const { data: n } = await api.get(`/cases/${mid}/${body.case_id}/notes`)
      if (openId.value === row.client_id) notes.value = n.notes || []
    }
  } catch (e) {
    error.value = errorText(e, '載入失敗')
  }
}

function toggle(row) {
  if (openId.value === row.client_id) {
    openId.value = null
    return
  }
  openId.value = row.client_id
  detail.value = null
  notes.value = []
  newNote.value = ''
  loadDetail(row)
}

async function addNote() {
  const content = newNote.value.trim()
  if (!content || !detail.value?.case_id) return
  const mid = encodeURIComponent(maintenanceId.value)
  try {
    const { data: body } = await api.post(`/cases/${mid}/${detail.value.case_id}/notes`, { content })
    notes.value = [body.note, ...notes.value]
    newNote.value = ''
    const row = items.value.find((r) => r.client_id === openId.value)
    if (row) row.note_count = (row.note_count || 0) + 1
  } catch (e) {
    error.value = errorText(e, '備註沒有存成功')
  }
}

// 勾選的客戶端（跨頁、跨篩選都留著，換歲修才清掉）
const picked = ref(new Set())
function pick(row, on) {
  const next = new Set(picked.value)
  if (on) next.add(row.client_id)
  else next.delete(row.client_id)
  picked.value = next
}
function pickAll(on) {
  const next = new Set(picked.value)
  for (const row of items.value) {
    if (on) next.add(row.client_id)
    else next.delete(row.client_id)
  }
  picked.value = next
}
watch(maintenanceId, () => { picked.value = new Set() })

async function setPickedIgnored(ignored) {
  const ids = [...picked.value]
  if (ignored && !window.confirm(
    `略過所選的 ${ids.length} 個客戶端？略過後不列入驗收（不算通過也不算不通過），之後可以取消。`,
  )) return
  skipping.value = true
  try {
    await api.put(`/clients/${encodeURIComponent(maintenanceId.value)}/ignore`, { client_ids: ids, ignored })
    // 略過後它們會離開這個清單：選取先留著，按錯了旁邊的「取消略過」馬上改得回來
    if (!ignored) picked.value = new Set()
    error.value = ''
    await load()
  } catch (e) {
    error.value = errorText(e, '沒有改成功')
  } finally {
    skipping.value = false
  }
}

/** 略過 / 取消略過：不列入驗收，隨時可以改回來。 */
async function setIgnored(row, ignored) {
  if (ignored && !window.confirm(
    `略過 ${row.mac_address}？略過後它不列入驗收（不算通過也不算不通過），之後可以取消。`,
  )) return
  skipping.value = true
  try {
    await api.put(
      `/clients/${encodeURIComponent(maintenanceId.value)}/${row.client_id}/ignore`,
      { ignored },
    )
    if (detail.value && openId.value === row.client_id) detail.value.ignored = ignored
    await load()
  } catch (e) {
    error.value = errorText(e, '沒有存成功')
  } finally {
    skipping.value = false
  }
}

// ── 匯出 ─────────────────────────────────────────────
const showExport = ref(false)
const exporting = ref(false)
const closeExport = () => { showExport.value = false }

async function exportCsv(history) {
  showExport.value = false
  exporting.value = true
  try {
    const { data: blob } = await api.get(
      `/clients/${encodeURIComponent(maintenanceId.value)}/export-csv`,
      { params: { search: search.value.trim(), status: filter.value, history }, responseType: 'blob' },
    )
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${maintenanceId.value}_${history ? 'client_snapshots' : 'clients'}.csv`
    link.click()
    URL.revokeObjectURL(url)
  } catch (e) {
    error.value = errorText(e, '匯出失敗')
  } finally {
    exporting.value = false
  }
}

function setFilter(key) {
  filter.value = key
  page.value = 1
  openId.value = null
  load()
}

function go(n) {
  page.value = n
  openId.value = null
  load()
}

let searchTimer = null
function onSearch() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    page.value = 1
    load()
  }, 300)
}

let timer = null
onMounted(() => {
  load()
  // Ping 一直在更新；展開的那一列不動，免得看到一半被換掉
  timer = setInterval(load, REFRESH_MS)
  document.addEventListener('click', closeExport)
  document.addEventListener('keydown', onKey)
})
onUnmounted(() => {
  document.removeEventListener('click', closeExport)
  document.removeEventListener('keydown', onKey)
  clearInterval(timer)
  clearTimeout(searchTimer)
})
watch(maintenanceId, () => {
  request += 1 // 還在路上的舊回應作廢
  data.value = null
  error.value = ''
  openId.value = null
  page.value = 1
  load()
})
</script>

<style scoped>
.search {
  @apply px-2.5 py-1.5 text-sm rounded border border-slate-600 bg-slate-800 text-slate-100 placeholder-slate-500 outline-none;
}
.search:focus { @apply border-cyan-500; }
.btn-quiet {
  @apply px-3 py-1.5 text-sm rounded border border-slate-600 text-slate-200 hover:bg-slate-700 disabled:opacity-40 disabled:cursor-not-allowed;
}
.menu {
  @apply absolute right-0 mt-1 w-56 rounded-lg border border-slate-600 bg-slate-800 shadow-xl z-20 overflow-hidden;
}
.menu button { @apply block w-full px-3 py-2 text-left text-sm text-slate-200 hover:bg-slate-700; }
.menu button span { @apply block text-[11px] text-slate-500; }
.menu .hint { @apply px-3 py-1.5 text-[11px] text-slate-500 border-t border-slate-700; }
.chip {
  @apply px-2.5 py-1 text-xs rounded-md border border-slate-700 text-slate-300 hover:bg-slate-800;
}
.chip b { @apply ml-1 font-semibold; }
.chip.on { @apply border-slate-500 bg-slate-800 text-slate-50; }
.chip.bad b { @apply text-red-300; }
.chip.lost b { @apply text-red-300; }
.chip.warn b { @apply text-amber-300; }
.chip.info b { @apply text-sky-300; }

.banner { @apply rounded-lg border border-slate-700 bg-slate-800/60 px-4 py-6 text-sm text-slate-400 text-center; }
.banner.error { @apply border-red-500/30 bg-red-500/10 text-red-200; }

/* 清單自己捲，標題列固定：頁面不會越來越長 */
.table-wrap { @apply rounded-lg border border-slate-700 overflow-auto; max-height: calc(100vh - 13.5rem); min-height: 12rem; }
table.list { @apply w-full text-sm; }
table.list > thead th { @apply sticky top-0 z-10 px-3 py-2 text-left text-xs font-semibold text-slate-400 bg-slate-800 whitespace-nowrap; }
table.list > tbody > tr.row { @apply border-t border-slate-700/70 cursor-pointer; }
table.list > tbody > tr.row:hover { @apply bg-slate-700/30; }
table.list > tbody > tr.row > td { @apply px-3 py-[3px] align-middle whitespace-nowrap; }
table.list > tbody > tr.row.open { @apply bg-cyan-500/10; box-shadow: inset 3px 0 0 #4072f0; }
/* Ping 不通：整列最醒目 */
tr.row.ping_fail { @apply bg-red-500/10; box-shadow: inset 3px 0 0 rgb(239 68 68); }
tr.row.ping_fail:hover { @apply bg-red-500/15; }
tr.row.lost { box-shadow: inset 3px 0 0 rgb(239 68 68); }
tr.row.unseen { box-shadow: inset 3px 0 0 rgb(56 189 248); }
tr.row.changed { box-shadow: inset 3px 0 0 rgb(248 113 113); }
tr.row.ignored { @apply opacity-60; box-shadow: none; background: none; }

.status { @apply inline-block px-2 py-0.5 text-xs rounded font-semibold whitespace-nowrap; }
.status.ping_fail { @apply bg-red-500 text-white; }
.status.lost { @apply bg-red-500/25 text-red-100 border border-red-500/50; }
.status.changed { @apply bg-red-500/10 text-red-200 border border-red-500/35; }
.status.unseen { @apply bg-sky-500/15 text-sky-200 border border-sky-500/30; }
.status.ok { @apply text-slate-500 font-normal; }
/* 沒問題的列整體放淡：一眼看過去只剩有問題的 */
tr.row.ok .strip, tr.row.ok .ping-words { opacity: 0.55; }
.status.was-down { @apply text-slate-400 border border-slate-600 font-normal; }
.status.ignored { @apply text-slate-400 border border-slate-600; }
.tag-new { @apply ml-1 px-1.5 py-px text-[10px] rounded border border-slate-600 text-slate-400 font-sans; }

/* 指標格：沒事的幾乎看不到，有事的才有顏色 */
.ind { @apply inline-block mr-1 px-1.5 py-px text-[11px] leading-4 rounded border border-transparent; }
.ind.ok { @apply text-slate-600; }
.ind.changed { @apply bg-red-500/25 text-red-100 border-red-400/50 font-semibold; }
.ind.lost { @apply bg-red-500/25 text-red-100 border-red-400/50 font-semibold; }
.ind.pending { @apply text-sky-300 border-dashed border-sky-500/50; }
.ind.na { @apply text-slate-600 border-dashed border-slate-700 line-through; }
.picked-bar { @apply flex items-center gap-3 mb-2 px-3 py-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 text-xs text-slate-200; }
.ind.flapped { @apply text-slate-400 border-dotted border-slate-600; }
table.snaps td.cell.val-good { @apply text-emerald-300; }
table.snaps td.cell.val-bad { @apply text-red-300 font-semibold; }
.flag { @apply inline-block px-1 rounded text-[11px] leading-4; }
.flag.warn { @apply bg-amber-500/20 text-amber-100 ring-1 ring-inset ring-amber-400/50; }
.flag.info { @apply text-sky-300 ring-1 ring-inset ring-sky-500/50; }
.flag.quiet { @apply text-slate-400; }

.strip { @apply flex items-center gap-[3px]; }
.dot { @apply inline-block w-2.5 h-2.5 rounded-sm align-middle; }
.dot.ok { @apply bg-emerald-500; }
.dot.fail { @apply bg-red-500; }
.dot.none { @apply bg-slate-600; }
.dot.absent { @apply bg-transparent border border-dashed border-slate-700; }

.drawer {
  @apply fixed right-0 bottom-0 z-[41] flex flex-col border-l border-slate-600 bg-slate-900 shadow-2xl;
  top: 3.5rem; width: min(62vw, 960px);
}
.drawer-head { @apply flex items-center gap-3 px-4 py-2 border-b border-slate-700 bg-slate-800; }
.drawer-body { @apply flex-1 overflow-auto px-4 py-3; }
.note-line { @apply text-xs mb-2 px-2 py-1 rounded; }
.note-line.bad { @apply bg-red-500/10 text-red-200; }
.note-line.warn { @apply bg-amber-500/10 text-amber-200; }
.note-line.info { @apply bg-sky-500/10 text-sky-200; }
.note-line.quiet { @apply bg-slate-700/40 text-slate-300; }

.snaps-wrap { @apply overflow-x-auto rounded border border-slate-700; }
table.snaps thead th.latest { @apply bg-cyan-500/5; }
table.snaps { @apply text-xs border-collapse; }
table.snaps th, table.snaps td { @apply px-2.5 py-1.5 border-b border-r border-slate-700/70 whitespace-nowrap; }
table.snaps thead th { @apply bg-slate-800 text-slate-300 font-semibold text-center; }
table.snaps thead th.latest { @apply text-cyan-200; }
table.snaps thead .sub { @apply text-[10px] font-normal text-slate-500; }
table.snaps thead .miss { @apply text-[10px] font-normal text-slate-400 underline decoration-dotted cursor-help; }
table.snaps .sticky-col { @apply sticky left-0 bg-slate-800 text-left text-slate-300 font-semibold z-10; }
.cell { @apply text-center text-slate-200; }
.cell.changed { @apply bg-red-500/25 text-red-100 font-semibold; }
.cell.lost { @apply bg-red-500/25 text-red-100 font-semibold; }
.cell.none { @apply text-slate-600; }
/* 位置：次要資訊。換了位置不算問題，只用底線標出來 */
tr.secondary .sticky-col, tr.secondary .cell { @apply text-xs text-slate-500 font-normal; }
tr.secondary .cell.changed { @apply bg-transparent text-slate-300 font-normal underline decoration-dotted underline-offset-2; }
.cell.ping-ok { @apply text-emerald-300; }
.cell.ping-fail { @apply bg-red-500/30 text-red-100 font-semibold; }
.cell.ping-none { @apply text-slate-600; }


.notes { @apply mt-3 max-w-3xl; }
.note { @apply text-xs py-0.5; }
</style>
