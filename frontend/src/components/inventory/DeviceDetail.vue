<template>
  <div>
    <div v-if="loading" class="text-slate-500 text-xs animate-pulse py-2">載入中…</div>
    <div v-else-if="error" class="text-red-300 text-xs py-2">{{ error }}</div>

    <template v-else-if="detail">
      <!-- 這個 IP 上出現過的設備 -->
      <div class="flex flex-wrap items-center gap-2 mb-3">
        <LivePing :url="`/inventory/${encodeURIComponent(maintenanceId)}/devices/${device.id}/ping`" />
        <template v-if="detail.identities.length > 1">
          <span class="text-xs text-slate-400">這個 IP 換過機：</span>
          <button
            v-for="identity in detail.identities"
            :key="identity.id"
            class="px-2 py-1 text-xs rounded border font-mono transition"
            :class="identity.id === detail.identity_id
              ? 'bg-cyan-500/20 text-cyan-200 border-cyan-500/40'
              : 'bg-slate-800 text-slate-400 border-slate-700 hover:text-slate-200'"
            :data-test="'identity-' + identity.serial_number"
            @click="load(identity.id)"
          >
            {{ identity.is_current ? '現在' : '換機前' }} · {{ identity.serial_number || '序號未知' }}
          </button>
          <label v-if="previousIdentity" class="ml-2 flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
            <input v-model="compare" type="checkbox" class="accent-cyan-500" data-test="compare-toggle" />
            標出與換機前的差異
          </label>
        </template>

        <span v-if="renamedText" class="text-xs text-slate-500">{{ renamedText }}</span>

        <div v-if="canWrite" class="ml-auto flex items-center gap-3 text-xs">
          <button
            class="btn-mini"
            title="被換掉或下線的設備：照常 Ping、照常撈取，只是不算進設備驗收"
            data-test="scope"
            @click="$emit('scope', device.in_acceptance === false)"
          >{{ device.in_acceptance === false ? '改回列入驗收' : '不列入驗收' }}</button>
          <button class="btn-mini icon danger" title="從清單移除" aria-label="從清單移除" data-test="remove" @click="$emit('remove')"><i class="ico trash"></i></button>
        </div>
      </div>

      <p v-if="device.probe_error" class="mb-3 text-xs text-amber-300">{{ device.probe_error }}</p>

      <p v-if="!sections.length" class="text-xs text-slate-500 py-2" data-test="no-data">
        {{ detail.identity_id ? '這台設備還沒有撈到任何資料。' : '還沒辨識出這個 IP 上的設備，所以沒有資料。' }}
      </p>

      <!-- 版本是否符合標準 -->
      <!-- 版本通常很長：只放這裡，整串看得到 -->
      <div
        v-if="!checked && version"
        class="mb-3 rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-300"
        data-test="version-plain"
      >
        <span class="mr-3 font-semibold text-slate-200">版本</span><span class="font-mono break-all">{{ version }}</span>
      </div>
      <div
        v-if="checked"
        class="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-3 py-2 text-xs"
        :class="TONE_CLASS[verdict.tone]"
        data-test="version-check"
      >
        <span class="font-semibold">版本{{ verdict.label }}</span>
        <span v-if="version" class="basis-full order-last text-slate-300" data-test="version-current">目前：<span class="font-mono break-all">{{ version }}</span></span>
        <span class="text-slate-300">標準：<span class="font-mono break-all">{{ versionCheck.standard }}</span></span>
        <span v-if="versionCheck.reason" class="text-slate-300">{{ versionCheck.reason }}</span>
        <span v-if="versionCheck.source" class="text-slate-500">（{{ VERDICT_SOURCE[versionCheck.source] }}）</span>
        <span v-if="canWrite && isCurrent" class="ml-auto flex items-center gap-2">
          <span v-if="judgeError" class="text-red-300">{{ judgeError }}</span>
          <button
            v-if="versionCheck.source === 'human'"
            class="btn-mini"
            data-test="judge-clear"
            @click="judge(null)"
          >取消人工判定</button>
          <template v-else>
            <button
              v-if="versionCheck.verdict !== 'match'"
              class="btn-mini"
              data-test="judge-match"
              @click="judge('match')"
            >算符合</button>
            <button
              v-if="versionCheck.verdict !== 'mismatch'"
              class="btn-mini"
              data-test="judge-mismatch"
              @click="judge('mismatch')"
            >算不符合</button>
          </template>
        </span>
      </div>

      <!-- 每個項目一塊，全部攤開 -->
      <div class="grid gap-3 lg:grid-cols-2">
        <section
          v-for="s in sections"
          :key="s.key"
          class="rounded-lg border border-slate-600 bg-slate-950/25 overflow-hidden"
          :class="s.large ? 'lg:col-span-2' : ''"
          :data-test="'section-' + s.key"
        >
          <header
            class="flex items-center gap-2 px-3 py-1.5 bg-slate-800 border-b border-slate-700 text-xs"
            :class="s.large ? 'cursor-pointer hover:bg-slate-800' : ''"
            @click="s.large && toggleSection(s.key)"
          >
            <span class="font-medium text-slate-200">{{ s.label }}</span>
            <span class="text-slate-500 tabular-nums">{{ s.total }} 筆</span>
            <span v-if="compare && (s.added || s.removed)" :data-test="'diff-' + s.key">
              <span v-if="s.added" class="text-emerald-300">+{{ s.added }}</span>
              <span v-if="s.removed" class="text-red-300"> −{{ s.removed }}</span>
            </span>
            <span v-if="s.error" class="text-red-300 truncate" :title="s.error">
              {{ s.collected_at ? '上次撈取失敗（顯示的是之前的資料）' : '撈取失敗，還沒有資料' }}
            </span>
            <AiBadge v-if="s.parsedByAi" kind="parsed" :data-test="'ai-parsed-' + s.key" />
            <span v-else-if="s.aiStatus === 'pending'" class="text-slate-400" :data-test="'ai-pending-' + s.key">
              解析器讀不出來，等待 AI 解析…
            </span>
            <span v-else-if="s.aiStatus === 'failed'" class="text-amber-300" :title="s.aiError || ''">
              AI 解析失敗
            </span>
            <span class="ml-auto text-slate-500">{{ formatTime(s.collected_at) }}</span>
            <span v-if="s.large" class="btn-mini">{{ isOpen(s) ? '收合 ▴' : '展開 ▾' }}</span>
          </header>

          <div v-if="isOpen(s)" class="overflow-x-auto max-h-80 overflow-y-auto">
            <p v-if="s.error" class="px-3 py-2 text-xs text-red-300/90 break-all" data-test="item-error">{{ s.error }}</p>
            <p v-if="!s.rows.length && s.collected_at" class="px-3 py-2 text-xs text-slate-500">撈到 0 筆</p>
            <table v-if="s.rows.length" class="min-w-full text-xs">
              <thead class="text-slate-500 text-left sticky top-0 bg-slate-900/90">
                <tr>
                  <th v-if="compare" class="px-2 py-1 w-4"></th>
                  <th v-for="c in s.columns" :key="c" class="px-3 py-1 font-medium whitespace-nowrap">
                    {{ COLUMN_LABEL[c] || c }}
                  </th>
                  <th v-if="s.isNeighbor" class="px-3 py-1 font-medium">清單</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-700/20">
                <tr
                  v-for="(entry, index) in s.rows.slice(0, rowLimit(s))"
                  :key="index"
                  :class="{
                    'bg-emerald-500/10': compare && entry.change === 'added',
                    'bg-red-500/10 line-through decoration-red-400/40': compare && entry.change === 'removed',
                  }"
                >
                  <td v-if="compare" class="px-2 py-1 text-center font-bold">
                    <span v-if="entry.change === 'added'" class="text-emerald-300">+</span>
                    <span v-else-if="entry.change === 'removed'" class="text-red-300">−</span>
                  </td>
                  <td
                    v-for="c in s.columns"
                    :key="c"
                    class="px-3 py-1 font-mono"
                    :class="[
                      isBadCheck(c, entry.row[c]) ? 'text-red-300 font-semibold' : TONE_TEXT[valueTone(entry.row[c])] || 'text-slate-200',
                      String(formatCell(entry.row[c])).length > 48 ? 'break-all min-w-[16rem]' : 'whitespace-nowrap',
                    ]"
                  >
                    <DeviceName
                      v-if="s.isNeighbor && c === 'remote_hostname' && entry.row.remote_device_id"
                      :name="String(entry.row[c])" :max="48" link
                    />
                    <template v-else>{{ formatCell(entry.row[c]) }}</template>
                  </td>
                  <td v-if="s.isNeighbor" class="px-3 py-1 whitespace-nowrap">
                    <span v-if="entry.row.remote_device_id" class="text-emerald-300">清單內</span>
                    <span v-else class="text-slate-500">清單外</span>
                  </td>
                </tr>
              </tbody>
            </table>
            <button
              v-if="s.rows.length > rowLimit(s)"
              class="w-full py-1.5 text-xs text-cyan-300 hover:bg-cyan-500/10"
              @click="showAll[s.key] = true"
            >顯示全部 {{ s.rows.length }} 筆</button>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import api from '@/utils/api'
import AiBadge from '@/components/AiBadge.vue'
import DeviceName from '@/components/DeviceName.vue'
import LivePing from '@/components/LivePing.vue'
import {
  COLUMN_LABEL,
  ITEMS,
  TONE_CLASS,
  VERDICT_SOURCE,
  VERSION_VERDICT,
  columnsOf,
  diffRows,
  formatCell,
  valueTone,
  TONE_TEXT,
  formatTime,
  isBadCheck,
} from '@/utils/inventory'

const ROW_LIMIT = 200
const NEIGHBOR_ITEMS = new Set(['get_uplink_lldp', 'get_uplink_cdp'])

const props = defineProps({
  maintenanceId: { type: String, required: true },
  device: { type: Object, required: true },
  canWrite: { type: Boolean, default: false },
  // 父層在撈取結束後遞增，通知這裡重新載入
  reloadKey: { type: Number, default: 0 },
  // 總覽摘要裡這台的版本檢查結果（沒設標準時為 null）
  versionCheck: { type: Object, default: null },
  // 這台目前的版本（整串）
  version: { type: String, default: '' },
})
const emit = defineEmits(['scope', 'remove', 'version-judged'])

const verdict = computed(() => VERSION_VERDICT[props.versionCheck?.verdict] || null)
const judgeError = ref('')

/** 人工判定：同型號、同版本的設備一起適用。 */
async function judge(value) {
  judgeError.value = ''
  try {
    await api.put(`/inventory/${props.maintenanceId}/version-override`, {
      device_id: props.device.id, verdict: value,
    })
    emit('version-judged')
  } catch (e) {
    judgeError.value = e.response?.data?.detail || '儲存失敗'
  }
}

const detail = ref(null)
const before = ref(null)      // 換機前那台的資料（需要對照時才載入）
const loading = ref(false)
const error = ref('')
const compare = ref(false)
const open = reactive({})
const showAll = reactive({})

const previousIdentity = computed(
  () => detail.value?.identities.find((i) => !i.is_current) || null,
)

// 版本檢查只針對現在這台；切到換機前的資料時不顯示
const isCurrent = computed(() => {
  const shown = detail.value?.identities.find((i) => i.id === detail.value.identity_id)
  return !shown || shown.is_current
})
const checked = computed(() => !!verdict.value && isCurrent.value)

const renamedText = computed(() => {
  const current = detail.value?.identities.find((i) => i.id === detail.value.identity_id)
  if (!current?.previous_hostname) return ''
  return `改過名：${current.previous_hostname} → ${current.hostname}（${formatTime(current.hostname_changed_at)}）`
})

function url() {
  return `/inventory/${props.maintenanceId}/devices/${props.device.id}/data`
}

// 正在看的是哪一台實體設備（換機前的那台也算）；重新整理時留在同一台
let chosen = null
let request = 0

async function load(identityId = null) {
  chosen = identityId
  const mine = ++request
  loading.value = true
  error.value = ''
  try {
    const { data } = await api.get(url(), {
      params: identityId ? { identity_id: identityId } : {},
    })
    if (mine !== request) return // 已經改看別的了
    detail.value = data
    before.value = null
    if (compare.value) await loadBefore()
  } catch (e) {
    if (mine === request) error.value = e?.response?.data?.detail || '無法載入這台設備的資料'
  } finally {
    if (mine === request) loading.value = false
  }
}

async function loadBefore() {
  const previous = previousIdentity.value
  if (!previous || previous.id === detail.value.identity_id) {
    before.value = null
    return
  }
  try {
    const { data } = await api.get(url(), { params: { identity_id: previous.id } })
    before.value = data.data
  } catch {
    before.value = null
  }
}

watch(compare, async (on) => {
  if (on) await loadBefore()
  else before.value = null
})
watch(() => props.reloadKey, () => load(chosen))
watch(() => props.device.id, () => load(), { immediate: true })

// 鄰居可能來自 LLDP 也可能來自 CDP：畫面上只有一塊「鄰居」，兩邊都有就併在一起（一樣的列只留一筆）
function mergeNeighbors(data) {
  const [main, other] = ['get_uplink_lldp', 'get_uplink_cdp']
  if (!data?.[other]) return data || {}
  const merged = { ...data }
  delete merged[other]
  if (!data[main]) return { ...merged, [main]: data[other] }
  const seen = new Set()
  const rows = [...data[main].rows, ...data[other].rows].filter((row) => {
    const key = JSON.stringify(row)
    return seen.has(key) ? false : (seen.add(key), true)
  })
  const latest = [data[main].collected_at, data[other].collected_at].filter(Boolean).sort().pop() || null
  merged[main] = { ...data[other], ...data[main], rows, collected_at: latest, error: data[main].error || data[other].error }
  return merged
}

const sections = computed(() => {
  const data = mergeNeighbors(detail.value?.data)
  const past = before.value ? mergeNeighbors(before.value) : null
  const diffing = compare.value && past
  return ITEMS
    .filter((item) => data[item.key] || (diffing && past[item.key]))
    .map((item) => {
      const entry = data[item.key] || { rows: [], collected_at: null, error: null }
      let rows = entry.rows.map((row) => ({ row, change: 'same' }))
      let added = 0
      let removed = 0
      if (diffing) {
        const diff = diffRows(past[item.key]?.rows, entry.rows)
        rows = diff.rows
        added = diff.added
        removed = diff.removed
      }
      return {
        ...item,
        rows,
        added,
        removed,
        total: entry.rows.length,
        columns: columnsOf(rows.map((r) => r.row)),
        collected_at: entry.collected_at,
        error: entry.error,
        parsedByAi: !!entry.parsed_by_ai,
        aiStatus: entry.ai_status || null,
        aiError: entry.ai_error || null,
        isNeighbor: NEIGHBOR_ITEMS.has(item.key),
      }
    })
})

// 大表（MAC、介面…）預設收合，其餘直接攤開；對照時有差異的自動打開
function isOpen(section) {
  if (section.key in open) return open[section.key]
  if (compare.value && (section.added || section.removed)) return true
  return !section.large
}
function toggleSection(key) {
  const current = sections.value.find((s) => s.key === key)
  open[key] = !isOpen(current)
}
function rowLimit(section) {
  return showAll[section.key] ? Infinity : ROW_LIMIT
}
</script>
