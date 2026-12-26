<template>
  <div class="px-3 py-3">
    <!-- 標題列 -->
    <div class="flex flex-wrap items-center gap-3 mb-3">
      <h1 class="text-lg font-semibold text-slate-100">設備</h1>

      <span
        v-if="inventory.tenant_group"
        class="px-2 py-0.5 text-xs rounded border bg-cyan-500/10 text-cyan-300 border-cyan-500/20"
        data-test="fab-badge"
      >廠區 {{ inventory.tenant_group }}</span>

      <span v-if="lastRunText" class="text-xs text-slate-500" data-test="last-run">{{ lastRunText }}</span>

      <div class="ml-auto flex items-center gap-2" v-if="canWrite && devices.length">
        <label
          class="flex items-center gap-1.5 text-xs text-slate-400"
          title="多久自動撈一次客戶端相關資料（MAC 表、ARP、介面狀態、ACL）；每隔一段時間會連版本、電源、風扇、光模組、介面錯誤、Uplink 一起撈。手動撈取後會重新起算。"
        >
          自動撈取
          <select
            class="freq"
            :value="autoMinutes"
            data-test="auto-collect"
            @change="setAutoCollect(Number($event.target.value))"
          >
            <option v-for="o in autoOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
        </label>
        <button class="btn-quiet" data-test="open-add" @click="showAdd = true">加入 IP</button>
        <button class="btn-quiet" data-test="open-standards" @click="showStandards = true">版本標準</button>
        <button
          class="btn-quiet"
          :disabled="running"
          title="只撈會隨客戶端變動的項目：MAC 表、介面狀態、ACL"
          data-test="collect-client"
          @click="startCollect('client')"
        >只撈客戶端項目</button>
        <!-- 進行中的那次只撈客戶端項目時，仍然可以按：會排在它後面接著跑 -->
        <button
          class="btn-go"
          :disabled="fullBusy"
          :title="running && !fullBusy ? '目前這次只撈客戶端項目；按下後會在它結束時接著撈取全部項目' : ''"
          data-test="collect-full"
          @click="startCollect('full')"
        >{{ fullQueued ? '完整撈取排隊中…' : fullBusy ? '撈取中…' : '撈取全部' }}</button>
      </div>
    </div>

    <!-- 進度 -->
    <div
      v-if="running"
      class="mb-3 rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-4 py-2.5"
      data-test="progress"
    >
      <div class="flex justify-between text-xs text-cyan-200 mb-1.5">
        <span>{{ stageLabel }}</span>
        <span v-if="run.total_devices" class="tabular-nums">
          {{ run.processed_devices }} / {{ run.total_devices }}
        </span>
      </div>
      <div class="h-1.5 rounded-full bg-slate-700/60 overflow-hidden">
        <div
          class="h-full bg-cyan-400 transition-all duration-500"
          :style="{ width: progressPercent + '%' }"
        ></div>
      </div>
    </div>

    <!-- 上次執行的結果 -->
    <div
      v-else-if="runChips.length || run?.error"
      class="mb-3 flex flex-wrap items-center gap-2 text-xs"
      data-test="run-result"
    >
      <span class="text-slate-500">上次撈取：</span>
      <span
        v-for="chip in runChips"
        :key="chip.label"
        class="px-2 py-0.5 rounded border"
        :class="TONE_CLASS[chip.tone]"
      >{{ chip.label }} {{ chip.count }}</span>
      <span v-if="run?.error" class="text-red-300">{{ run.error }}</span>
    </div>

    <div v-if="loadError" class="mb-3 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-2 text-sm text-red-200">
      {{ loadError }}
    </div>

    <!-- 載入中 -->
    <div v-if="loading" class="rounded-xl border border-slate-700/30 p-10 text-center">
      <div class="animate-pulse text-slate-500 text-sm">載入中…</div>
    </div>

    <div v-else-if="!maintenanceId" class="rounded-xl border border-slate-700/30 p-12 text-center">
      <p class="text-slate-500 text-sm">請先在右上角選擇歲修</p>
    </div>

    <!-- 還沒有任何設備：輸入廠區和 IP 清單就能開始 -->
    <div
      v-else-if="!devices.length"
      class="max-w-2xl mx-auto mt-8 bg-slate-800/50 rounded-xl border border-slate-700/30 p-6"
      data-test="empty-state"
    >
      <h2 class="text-white font-semibold mb-1">輸入廠區和 IP 清單就能開始</h2>
      <p class="text-sm text-slate-400 mb-4">
        系統會自己找出每個 IP 是哪一台設備（名稱、廠牌、型號、序號），再把資料撈回來。
      </p>
      <AddForm
        v-if="canWrite"
        :fab="inventory.tenant_group"
        :busy="adding"
        submit-label="開始"
        @submit="addDevices"
      />
      <p v-else class="text-sm text-slate-500">這個歲修還沒有設備，請有寫入權限的人加入。</p>
    </div>

    <template v-else>
      <!-- 篩選 -->
      <div class="flex flex-wrap items-center gap-2 mb-2">
        <button
          v-for="f in filters"
          :key="f.key"
          class="px-2.5 py-1 text-xs rounded-md border transition-colors"
          :class="filter === f.key
            ? 'bg-slate-800 text-slate-50 border-slate-500'
            : 'text-slate-400 border-slate-700 hover:text-slate-200'"
          :data-test="'filter-' + f.key"
          @click="filter = f.key"
        >{{ f.label }} <span class="tabular-nums opacity-70">{{ f.count }}</span></button>

        <div class="ml-auto w-64">
          <input
            v-model="search"
            type="text"
            placeholder="搜尋 IP / 名稱 / 序號 / 型號"
            class="form-input !py-1 !text-xs"
            data-test="search"
          />
        </div>
      </div>

      <!-- 勾選後：要不要列入設備驗收、是不是閘道 -->
      <div
        v-if="picked.size"
        class="flex flex-wrap items-center gap-2 mb-2 rounded-lg border border-cyan-500/25 bg-cyan-500/5 px-3 py-2 text-xs"
        data-test="pick-bar"
      >
        <span class="text-cyan-100">已選 {{ picked.size }} 台</span>
        <button
          class="btn-quiet"
          title="被換掉或下線的設備：照常 Ping、照常撈取，只是不算進設備驗收"
          data-test="mark-out"
          @click="setScope(false)"
        >不列入驗收</button>
        <button class="btn-quiet" data-test="mark-staying" @click="setScope(true)">改回列入驗收</button>
        <span class="text-slate-600">|</span>
        <button
          class="btn-quiet"
          title="客戶端的閘道：系統會向它撈 ARP 表，把客戶端的 MAC 配上 IP"
          data-test="mark-gateway"
          @click="setGateway(true)"
        >設為閘道</button>
        <button class="btn-quiet" data-test="unmark-gateway" @click="setGateway(false)">取消閘道</button>
        <button class="btn-quiet" @click="picked = new Set()">取消選取</button>
      </div>

      <!-- 一列一台，整排比較 -->
      <div class="bg-slate-800/50 rounded-xl border border-slate-700/30 overflow-hidden">
        <div class="overflow-x-auto" style="container-type: inline-size">
          <table class="min-w-full text-xs">
            <thead class="bg-slate-900/60">
              <tr class="text-left text-slate-400">
                <th v-if="canWrite" class="th w-6">
                  <input
                    type="checkbox"
                    :checked="allPicked"
                    title="全選目前列出的設備"
                    data-test="pick-all"
                    @change="pickAll($event.target.checked)"
                  />
                </th>
                <th class="th w-6"></th>
                <th class="th">IP</th>
                <th class="th">名稱</th>
                <th class="th">角色</th>
                <th class="th">型號</th>
                <th class="th">序號</th>
                <th class="th">版本</th>
                <th class="th text-center">風扇</th>
                <th class="th text-center">電源</th>
                <th class="th text-center" title="up / 全部">介面</th>
                <th class="th text-center" title="up / 全部">Port-Ch</th>
                <th class="th text-center" title="沒有告警的 / 全部">光模組</th>
                <th class="th text-center">鄰居</th>
                <th class="th text-center">MAC</th>
                <th class="th text-center" title="有錯誤計數的介面數">錯誤</th>
                <th class="th">狀態</th>
                <th class="th">更新</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-700/30">
              <template v-for="d in visibleDevices" :key="d.id">
                <tr
                  class="cursor-pointer transition-colors"
                  :class="[
                    expandedId === d.id ? 'bg-cyan-500/10' : 'hover:bg-slate-800/60',
                    d.in_acceptance === false ? 'opacity-60' : '',
                  ]"
                  :data-test="'row-' + d.ip_address"
                  @click="toggle(d)"
                >
                  <td v-if="canWrite" class="td" @click.stop>
                    <input
                      type="checkbox"
                      :checked="picked.has(d.id)"
                      :data-test="'pick-' + d.ip_address"
                      @change="pick(d, $event.target.checked)"
                    />
                  </td>
                  <td class="td">
                    <span
                      class="inline-block w-2 h-2 rounded-full"
                      :class="reachDot(d)"
                      :title="reachTitle(d)"
                    ></span>
                  </td>
                  <td class="td font-mono text-slate-200 whitespace-nowrap">
                    <span class="btn-mini mr-1.5 font-sans" :data-test="'expand-' + d.ip_address">{{ expandedId === d.id ? '▴' : '▾' }}</span>{{ d.ip_address }}
                  </td>
                  <td class="td font-mono text-slate-100 whitespace-nowrap">
                    {{ d.hostname || '—' }}
                    <span
                      v-if="d.in_acceptance === false"
                      class="badge ml-1.5 font-sans"
                      :class="TONE_CLASS.idle"
                      title="不列入設備驗收（被換掉或下線的設備）。照常 Ping、照常撈取，它身上的客戶端仍是歲修前的基準。"
                      :data-test="'out-' + d.ip_address"
                    >不列入驗收</span>
                  </td>
                  <td class="td whitespace-nowrap" :class="d.hostname && !d.role ? 'text-red-400 font-semibold' : 'text-slate-300'"
                      :title="d.hostname && !d.role ? '名稱不符合命名規則' : ''" :data-test="'role-' + d.ip_address">{{ d.role || '—' }}</td>
                  <td class="td text-slate-300">
                    <span class="whitespace-nowrap">{{ d.model || '—' }}</span>
                    <span v-if="d.vendor" class="text-slate-500 whitespace-nowrap"> · {{ d.vendor }}</span>
                  </td>
                  <td class="td font-mono text-slate-300 whitespace-nowrap">{{ d.serial_number || '—' }}</td>
                  <td class="td max-w-[13rem]">
                    <!-- 有標準時先講結論（符不符合、標準是什麼），設備回報的原始字串放第二行 -->
                    <!-- 標準可能很長（整串檔名）：結論一定完整顯示，標準放不下就截斷，滑鼠停上去看全文 -->
                    <div
                      v-if="verdictOf(d)"
                      class="flex items-baseline gap-1 min-w-0"
                      :class="VERDICT_TEXT[verdictOf(d).tone]"
                      :data-test="'verdict-text-' + d.ip_address"
                    >
                      <span class="shrink-0 whitespace-nowrap">{{ verdictOf(d).label }}</span>
                      <span
                        class="truncate text-slate-500"
                        :title="'標準 ' + summaryOf(d).version_check.standard"
                        :data-test="'standard-' + d.ip_address"
                      >· 標準 {{ summaryOf(d).version_check.standard }}</span>
                    </div>
                    <div class="flex items-center gap-1.5" :class="verdictOf(d) ? 'text-[11px] opacity-70' : ''">
                      <span
                        class="block truncate"
                        :class="flagClass(d, 'version')"
                        :title="[flagHint(d, 'version'), summaryOf(d)?.version].filter(Boolean).join('\n')"
                        :data-test="'version-' + d.ip_address"
                      >{{ summaryOf(d)?.version || '—' }}</span>
                      <span
                        v-if="verdictOf(d)"
                        class="shrink-0 font-semibold"
                        :class="VERDICT_TEXT[verdictOf(d).tone]"
                        :title="verdictOf(d).label + '（標準 ' + summaryOf(d).version_check.standard + (summaryOf(d).version_check.source === 'ai' ? '，由 AI 判定' : '') + '）'"
                        :data-test="'verdict-' + d.ip_address"
                      >{{ verdictOf(d).mark }}</span>
                    </div>
                  </td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'fan')" :title="flagHint(d, 'fan')">{{ ratio(summaryOf(d)?.fan) }}</span>
                  </td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'power')" :title="flagHint(d, 'power')">{{ ratio(summaryOf(d)?.power) }}</span>
                  </td>
                  <td class="td text-center tabular-nums text-slate-300">{{ ratio(summaryOf(d)?.interfaces) }}</td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'port_channel')" :title="flagHint(d, 'port_channel')">{{ ratio(summaryOf(d)?.port_channel) }}</span>
                  </td>
                  <td
                    class="td text-center tabular-nums whitespace-nowrap"
                    :class="flagClass(d, 'transceivers')"
                    :title="flagHint(d, 'transceivers')"
                    :data-test="'transceivers-' + d.ip_address"
                  >
                    {{ transceiverText(summaryOf(d)) }}
                  </td>
                  <td class="td text-center tabular-nums text-slate-300">{{ count(summaryOf(d)?.neighbors) }}</td>
                  <td class="td text-center tabular-nums text-slate-300">{{ count(summaryOf(d)?.mac_count) }}</td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'error_interfaces')" :title="flagHint(d, 'error_interfaces')">{{ count(summaryOf(d)?.error_interfaces) }}</span>
                  </td>
                  <td class="td whitespace-nowrap">
                    <span
                      v-if="d.is_gateway"
                      class="badge mr-1 text-slate-300 border border-slate-600"
                      title="客戶端的閘道：系統會向它撈 ARP 表，把客戶端的 MAC 配上 IP"
                      :data-test="'gateway-' + d.ip_address"
                    >閘道</span>
                    <span
                      class="badge"
                      :class="TONE_CLASS[statusOf(d).tone]"
                      :title="d.probe_error || statusOf(d).hint || ''"
                    >{{ statusOf(d).label }}</span>
                    <span
                      v-if="flagHint(d, 'failed_items')"
                      class="ml-1 text-red-400 font-bold"
                      :title="flagHint(d, 'failed_items')"
                      :data-test="'failed-' + d.ip_address"
                    >!</span>
                  </td>
                  <td class="td text-slate-500 whitespace-nowrap">{{ formatTime(summaryOf(d)?.last_collected_at) }}</td>
                </tr>

                <!-- 展開：這台設備撈到的所有資料 -->
                <tr v-if="expandedId === d.id">
                  <td :colspan="canWrite ? 18 : 17" class="bg-slate-900/50 p-0" :data-test="'detail-' + d.ip_address">
                    <!-- 表格比畫面寬時，明細固定在可視範圍內，不跟著表格被切掉 -->
                    <div class="sticky left-0 px-4 py-3" style="width: 100cqw">
                      <DeviceDetail
                        :maintenance-id="maintenanceId"
                        :device="d"
                        :can-write="canWrite"
                        :reload-key="detailReloadKey"
                        :version-check="summaryOf(d)?.version_check || null"
                        @version-judged="loadSummary"
                        @scope="setDeviceScope(d, $event)"
                        @remove="removeDevice(d)"
                      />
                    </div>
                  </td>
                </tr>
              </template>
              <tr v-if="!visibleDevices.length">
                <td :colspan="canWrite ? 18 : 17" class="px-4 py-8 text-center text-slate-500">沒有符合條件的設備</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <p class="mt-2 text-[11px] text-slate-500">
        <span class="text-amber-300">黃</span> 需要看一下　<span class="text-red-300">紅</span> 不正常
      </p>
    </template>

    <!-- 版本標準 -->
    <teleport to="body">
      <div
        v-if="showStandards"
        class="fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-20"
        @mousedown.self="showStandards = false"
      >
        <div class="bg-slate-800/95 rounded-2xl border border-slate-600/40 w-full max-w-xl shadow-2xl">
          <div class="flex justify-between items-center px-5 py-4 border-b border-slate-700">
            <h3 class="text-white font-semibold">版本標準</h3>
            <button class="text-slate-400 hover:text-white text-xl leading-none" @click="showStandards = false">&times;</button>
          </div>
          <div class="px-5 py-4">
            <VersionStandards
              :maintenance-id="maintenanceId"
              :can-write="canWrite"
              @close="showStandards = false"
              @saved="standardsSaved"
            />
          </div>
        </div>
      </div>
    </teleport>

    <!-- 加入 IP -->
    <teleport to="body">
      <div
        v-if="showAdd"
        class="fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-20"
        @mousedown.self="showAdd = false"
      >
        <div class="bg-slate-800/95 rounded-2xl border border-slate-600/40 w-full max-w-xl shadow-2xl">
          <div class="flex justify-between items-center px-5 py-4 border-b border-slate-700">
            <h3 class="text-white font-semibold">加入 IP</h3>
            <button class="text-slate-400 hover:text-white text-xl leading-none" @click="showAdd = false">&times;</button>
          </div>
          <div class="px-5 py-4">
            <p class="mb-3 text-xs text-amber-200/90 leading-relaxed" data-test="add-upstream-note">
              清單要包含上游設備，一路到核心／閘道；閘道的 IP 填在下面那一格（是一對時兩台都填；閘道也要汰換時，新舊共四台都填）。
            </p>
            <AddForm
              :fab="inventory.tenant_group"
              :busy="adding"
              submit-label="加入並辨識"
              @submit="addDevices"
            />
          </div>
        </div>
      </div>
    </teleport>
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import api from '@/utils/api'
import { canWrite } from '@/utils/auth'
import { useToast } from '@/composables/useToast'
import AddForm from '@/components/inventory/AddForm.vue'
import DeviceDetail from '@/components/inventory/DeviceDetail.vue'
import VersionStandards from '@/components/inventory/VersionStandards.vue'
import {
  PROBE_STATUS,
  RUN_SUMMARY_LABELS,
  STAGE_LABEL,
  TONE_CLASS,
  TRIGGER_LABEL,
  count,
  deviceFlags,
  formatTime,
  majorityVersions,
  VERSION_VERDICT,
  ratio,
} from '@/utils/inventory'

// 撈取進行中每 2 秒問一次進度；平時每 30 秒更新一次通不通
const POLL_RUNNING_MS = 2000
const POLL_IDLE_MS = 30000

const maintenanceId = inject('maintenanceId', ref(''))
const { showMessage, showConfirm } = useToast()

const inventory = ref({ tenant_group: null, devices: [], run: null })
const summary = ref({})
const loading = ref(false)
const loadError = ref('')
const adding = ref(false)
const showAdd = ref(false)
const showStandards = ref(false)
const filter = ref('all')
const search = ref('')
const expandedId = ref(null)
const picked = ref(new Set())
const detailReloadKey = ref(0)

let timer = null
let alive = true

const devices = computed(() => inventory.value.devices || [])
const run = computed(() => inventory.value.run)
const running = computed(() => run.value?.status === 'running')

const fullQueued = computed(() => !!inventory.value.full_queued)
// 「撈取全部」什麼時候不能按：已經在撈全部，或已經排了一次
const fullBusy = computed(() => fullQueued.value || (running.value && run.value?.scope === 'full'))

const stageLabel = computed(() => STAGE_LABEL[run.value?.stage] || '執行中')
const progressPercent = computed(() => {
  const r = run.value
  if (!r?.total_devices) return 5
  return Math.max(5, Math.round((r.processed_devices / r.total_devices) * 100))
})

const lastRunText = computed(() => {
  const r = run.value
  if (!r || running.value) return ''
  const when = formatTime(r.finished_at || r.started_at)
  const how = TRIGGER_LABEL[r.trigger] || r.trigger
  const state = { done: '', failed: '（失敗）', interrupted: '（中斷）' }[r.status] ?? ''
  const full = inventory.value.last_full_collect
  // 最近一次只撈客戶端項目時，另外寫出其他項目是什麼時候撈的
  const fullText = full && r.scope !== 'full' ? ` · 全部項目 ${formatTime(full)}` : ''
  return `上次撈取 ${when} · ${how}${state}${fullText}`
})

const runChips = computed(() => {
  const s = run.value?.summary
  if (!s || running.value) return []
  return RUN_SUMMARY_LABELS
    .filter(([key]) => s[key] > 0)
    .map(([key, label, tone]) => ({ label, tone, count: s[key] }))
})

const majority = computed(() => majorityVersions(devices.value, summary.value))
const flags = computed(() => {
  const result = {}
  for (const d of devices.value) {
    result[d.id] = deviceFlags(d, summary.value[d.id], majority.value)
  }
  return result
})

function summaryOf(d) {
  return summary.value[d.id]
}
function statusOf(d) {
  return PROBE_STATUS[d.probe_status] || { label: d.probe_status, tone: 'idle' }
}
const VERDICT_TEXT = {
  ok: 'text-emerald-400', bad: 'text-red-400', warn: 'text-amber-300', idle: 'text-slate-500',
}
function verdictOf(d) {
  return VERSION_VERDICT[summaryOf(d)?.version_check?.verdict] || null
}
// 有題目還在等 AI → 幾秒後就會有答案，摘要要跟著更新
const judging = computed(() =>
  Object.values(summary.value).some((e) => e?.version_check?.verdict === 'pending'))

function flagHint(d, key) {
  return flags.value[d.id]?.[key]?.hint || ''
}
function flagClass(d, key) {
  const tone = flags.value[d.id]?.[key]?.tone
  if (tone === 'bad') return 'text-red-300 font-semibold'
  if (tone === 'warn') return 'text-amber-300 font-semibold'
  return 'text-slate-300'
}
function reachDot(d) {
  if (d.is_reachable === true) return 'bg-emerald-400'
  if (d.is_reachable === false) return 'bg-red-400'
  return 'bg-slate-500'
}
function reachTitle(d) {
  if (d.is_reachable === true) return 'Ping 通'
  if (d.is_reachable === false) return 'Ping 不通'
  return 'Ping 狀態未知'
}

function hasProblem(d) {
  if (d.in_acceptance === false) return false // 不列入驗收的設備不用使用者處理
  // Ping 不通不算「需要注意」：歲修後才上線的新設備、已經關機的舊設備都會不通，
  // 照實顯示就好，另外有「不通」的篩選可以看。
  if (d.probe_status === 'unreachable') return false
  return d.probe_status !== 'ok' || Object.keys(flags.value[d.id] || {}).length > 0
}

const filters = computed(() => {
  const list = [
    { key: 'all', label: '全部', count: devices.value.length },
    { key: 'attention', label: '需要注意', count: devices.value.filter(hasProblem).length },
    { key: 'unreachable', label: 'Ping 不通', count: devices.value.filter((d) => d.probe_status === 'unreachable').length },
  ]
  const out = devices.value.filter((d) => d.in_acceptance === false).length
  if (out) list.push({ key: 'out', label: '不列入驗收', count: out })
  const gateways = devices.value.filter((d) => d.is_gateway).length
  if (gateways) list.push({ key: 'gateway', label: '閘道', count: gateways })
  return list
})

const visibleDevices = computed(() => {
  const term = search.value.trim().toLowerCase()
  const matches = devices.value.filter((d) => {
    if (filter.value === 'attention' && !hasProblem(d)) return false
    if (filter.value === 'unreachable' && d.probe_status !== 'unreachable') return false
    if (filter.value === 'out' && d.in_acceptance !== false) return false
    if (filter.value === 'gateway' && !d.is_gateway) return false
    if (!term) return true
    return [d.ip_address, d.hostname, d.serial_number, d.model, d.vendor]
      .some((v) => (v || '').toLowerCase().includes(term))
  })
  // 不列入驗收的排最後，其餘維持後端的 IP 順序
  const out = (d) => Number(d.in_acceptance === false)
  return [...matches].sort((a, b) => out(a) - out(b))
})

// ── 資料載入 ─────────────────────────────────────────

function errorText(e, fallback) {
  return e?.response?.data?.detail || fallback
}

async function loadInventory() {
  const id = maintenanceId.value
  if (!id) return
  const { data } = await api.get(`/inventory/${id}`)
  if (id === maintenanceId.value) inventory.value = data
}

async function loadSummary() {
  const id = maintenanceId.value
  if (!id) return
  const { data } = await api.get(`/inventory/${id}/summary`)
  if (id === maintenanceId.value) summary.value = data
}

async function loadAll() {
  loadError.value = ''
  if (!maintenanceId.value) {
    inventory.value = { tenant_group: null, devices: [], run: null }
    summary.value = {}
    return
  }
  loading.value = true
  try {
    await Promise.all([loadInventory(), loadSummary()])
  } catch (e) {
    loadError.value = errorText(e, '無法載入設備資料')
  } finally {
    loading.value = false
  }
}

function schedulePoll() {
  clearTimeout(timer)
  if (!alive || !maintenanceId.value) return
  const soon = running.value || judging.value
  timer = setTimeout(poll, soon ? POLL_RUNNING_MS : POLL_IDLE_MS)
}

// 上一次看到的是哪一輪撈取：兩次查看之間跑完一整輪也看得出來
const runMark = () => `${run.value?.id ?? ''}|${run.value?.finished_at ?? ''}`

async function poll() {
  const wasRunning = running.value
  const before = runMark()
  try {
    await loadInventory()
    // 撈取剛結束 → 資料變了，摘要和已展開的明細都要重抓
    if (!running.value && (wasRunning || before !== runMark())) {
      await loadSummary()
      detailReloadKey.value += 1
    }
    else if (judging.value) await loadSummary()
    loadError.value = ''
  } catch (e) {
    loadError.value = errorText(e, '無法更新設備資料')
  }
  schedulePoll()
}

// ── 操作 ─────────────────────────────────────────────

async function standardsSaved() {
  // 視窗留著顯示判定結果，這裡只更新後面的清單
  try {
    await loadSummary()
  } catch (e) {
    loadError.value = errorText(e, '無法更新設備資料')
  }
  schedulePoll()
}


async function addDevices({ ips, gatewayIps, tenantGroup }) {
  adding.value = true
  try {
    const { data } = await api.post(`/inventory/${maintenanceId.value}/devices`, {
      ips,
      gateway_ips: gatewayIps || '',
      tenant_group: tenantGroup,
      discover: true,
    })
    showAdd.value = false
    const parts = [`加入 ${data.added.length} 個 IP`]
    if (data.already_present.length) parts.push(`${data.already_present.length} 個原本就在清單中`)
    if (data.invalid.length) parts.push(`${data.invalid.length} 個格式不正確：${data.invalid.slice(0, 5).join('、')}${data.invalid.length > 5 ? '…' : ''}`)
    showMessage(parts.join('，'), data.invalid.length ? 'info' : 'success')
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '加入失敗'), 'error')
  } finally {
    adding.value = false
  }
}

// ── 自動撈取頻率 ─────────────────────────────────────
const AUTO_CHOICES = [5, 10, 20, 30, 60]
const autoMinutes = computed(() => inventory.value.auto_collect_minutes ?? 20)
const autoOptions = computed(() => {
  const values = new Set(AUTO_CHOICES)
  if (autoMinutes.value > 0) values.add(autoMinutes.value) // 用 API 設過別的值也顯示得出來
  return [
    ...[...values].sort((a, b) => a - b).map((m) => ({ value: m, label: `每 ${m} 分鐘` })),
    { value: 0, label: '關閉（只手動）' },
  ]
})

async function setAutoCollect(minutes) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/auto-collect`, { minutes })
    inventory.value = { ...inventory.value, auto_collect_minutes: minutes }
    showMessage(minutes ? `之後每 ${minutes} 分鐘自動撈一次客戶端資料` : '已關閉自動撈取，只會在手動按下時撈', 'success')
  } catch (e) {
    showMessage(errorText(e, '頻率沒有改成功'), 'error')
    await loadInventory()
  }
}

async function startCollect(scope) {
  try {
    const { data } = await api.post(`/inventory/${maintenanceId.value}/collect`, { scope })
    if (data.queued) showMessage('目前這次撈取結束後，會接著撈取全部項目', 'info')
    else if (!data.started) showMessage('已經有一次撈取在進行中', 'info')
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '無法開始撈取'), 'error')
  }
}

async function setDeviceScope(device, inAcceptance) {
  try {
    await api.patch(`/inventory/${maintenanceId.value}/devices/${device.id}`, { in_acceptance: inAcceptance })
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

// ── 勾選多台：要不要列入驗收 ──
const allPicked = computed(() =>
  visibleDevices.value.length > 0 && visibleDevices.value.every((d) => picked.value.has(d.id)),
)

function pick(device, on) {
  const next = new Set(picked.value)
  if (on) next.add(device.id)
  else next.delete(device.id)
  picked.value = next
}

function pickAll(on) {
  picked.value = on ? new Set(visibleDevices.value.map((d) => d.id)) : new Set()
}

async function setScope(inAcceptance) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/acceptance-scope`, {
      device_ids: [...picked.value],
      in_acceptance: inAcceptance,
    })
    picked.value = new Set()
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

async function setGateway(isGateway) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/gateways`, {
      device_ids: [...picked.value],
      is_gateway: isGateway,
    })
    picked.value = new Set()
    await loadInventory()
    schedulePoll() // 後端會跟著重新撈取：馬上開始看進度
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

async function removeDevice(device) {
  const ok = await showConfirm(
    `從清單移除 ${device.ip_address}？這是用來修正輸入錯誤的；設備被換掉或下線請改用「不列入驗收」，資料才會保留。`,
    '移除設備',
  )
  if (!ok) return
  try {
    await api.delete(`/inventory/${maintenanceId.value}/devices/${device.id}`)
    expandedId.value = null
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '移除失敗'), 'error')
  }
}

function toggle(device) {
  expandedId.value = expandedId.value === device.id ? null : device.id
}

watch(maintenanceId, async () => {
  // 換了歲修：上一個歲修的東西先清掉，載入失敗時才不會把它們當成這個歲修的
  inventory.value = { tenant_group: null, devices: [], run: null }
  summary.value = {}
  picked.value = new Set()
  search.value = ''
  expandedId.value = null
  filter.value = 'all'
  await loadAll()
  schedulePoll()
})

onMounted(async () => {
  await loadAll()
  schedulePoll()
})

onBeforeUnmount(() => {
  alive = false
  clearTimeout(timer)
})

// 光模組：跟風扇、電源一樣寫成「沒有告警的 / 全部」
function transceiverText(entry) {
  const total = entry?.transceivers
  if (total === null || total === undefined) return '—'
  const alarms = entry.transceiver_alarms || 0
  return alarms ? `${Math.max(total - alarms, 0)}/${total}` : String(total)
}
</script>

<style scoped>
.th { @apply px-2.5 py-2 font-medium whitespace-nowrap; }
.td { @apply px-2.5 py-1.5; }
.badge { @apply px-1.5 py-0.5 rounded border text-[11px]; }
.btn-go {
  @apply px-3 py-1.5 bg-cyan-600/90 hover:bg-cyan-500 text-white text-xs rounded-lg transition font-medium disabled:opacity-50 disabled:cursor-not-allowed;
}
.freq {
  @apply px-1.5 py-1 text-xs rounded border border-slate-600 bg-slate-800 text-slate-100 outline-none;
}
.btn-quiet {
  @apply px-3 py-1.5 bg-slate-700/60 hover:bg-slate-600/70 text-slate-200 text-xs rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed;
}
</style>
