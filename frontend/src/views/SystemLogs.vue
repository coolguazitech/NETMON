<template>
  <div class="px-3 py-3 space-y-4">
    <div class="flex justify-between items-center">
      <h1 class="text-lg font-semibold text-slate-100">日誌</h1>
      <div class="flex gap-2">
        <button
          data-test="diag-open"
          title="把目前的狀況和最近的錯誤整理成一段文字，已換掉設備名稱、IP 等資訊，可以複製帶走"
          :class="btn"
          @click="openDiag"
        >診斷報告</button>
        <button data-test="reload" :class="btn" @click="load">重新整理</button>
      </div>
    </div>

    <!-- 分頁 -->
    <div class="flex gap-1 border-b border-slate-700/60">
      <button
        v-for="tab in TABS"
        :key="tab.kind"
        :data-test="`tab-${tab.kind}`"
        class="px-4 py-2 text-sm border-b-2 -mb-px transition"
        :class="kind === tab.kind ? 'border-cyan-400 text-cyan-300' : 'border-transparent text-slate-400 hover:text-slate-200'"
        @click="switchKind(tab.kind)"
      >{{ tab.label }}</button>
      <span class="ml-auto self-center text-xs text-slate-500" data-test="kept">{{ currentTab.hint }}<template v-if="keptDays">保留 {{ keptDays }} 天。</template></span>
    </div>

    <!-- 篩選：一改就生效 -->
    <div class="flex flex-wrap gap-3 items-end">
      <div class="flex-1 min-w-[220px]">
        <label class="block text-xs text-slate-400 mb-1">搜尋</label>
        <input
          v-model="filters.search"
          data-test="search"
          type="text"
          :placeholder="kind === 'operations' ? '搜尋做了什麼、是誰' : '搜尋訊息或技術細節'"
          :class="field"
          class="w-full"
        />
      </div>
      <div v-if="kind === 'operations'">
        <label class="block text-xs text-slate-400 mb-1">誰</label>
        <select v-model="filters.username" data-test="filter-user" :class="field">
          <option value="">所有人</option>
          <option v-for="name in users" :key="name" :value="name">{{ name }}</option>
        </select>
      </div>
      <div>
        <label class="block text-xs text-slate-400 mb-1">歲修</label>
        <select v-model="filters.maintenance_id" data-test="filter-maintenance" :class="field">
          <option value="">全部</option>
          <option v-for="m in maintenances" :key="m.id" :value="m.id">{{ m.name && m.name !== m.id ? `${m.id}（${m.name}）` : m.id }}</option>
        </select>
      </div>
      <label v-if="kind === 'operations'" class="flex items-center gap-1.5 pb-2 text-sm text-slate-300 cursor-pointer select-none" title="成功的登入不列出來；登入失敗在「系統訊息」">
        <input v-model="filters.hideLogins" type="checkbox" data-test="hide-logins" class="accent-cyan-500" />
        隱藏登入
      </label>
      <div>
        <label class="block text-xs text-slate-400 mb-1">時間</label>
        <div class="flex rounded-lg overflow-hidden border border-slate-600/40">
          <button
            v-for="option in DAYS"
            :key="option.value"
            :data-test="`days-${option.value}`"
            class="px-3 py-1.5 text-sm transition"
            :class="filters.days === option.value ? 'bg-cyan-600 text-white' : 'bg-slate-900 text-slate-300 hover:bg-slate-700'"
            @click="filters.days = option.value"
          >{{ option.label }}</button>
        </div>
      </div>
    </div>

    <!-- 系統訊息：等級，數字跟著上面的篩選走 -->
    <div v-if="kind === 'system'" class="flex gap-2" data-test="levels">
      <button
        v-for="option in LEVELS"
        :key="option.value"
        :data-test="`level-${option.value || 'all'}`"
        class="px-3 py-1.5 rounded-lg border text-sm transition"
        :class="filters.level === option.value ? option.on : 'border-slate-600/40 text-slate-400 hover:text-slate-200'"
        @click="filters.level = option.value"
      >{{ option.label }} {{ option.value ? counts[option.value] ?? 0 : countAll }}</button>
    </div>

    <div class="bg-slate-800/50 border border-slate-700/40 rounded-xl overflow-hidden">
      <div v-if="error" data-test="load-error" class="p-6 text-center text-sm text-red-200">
        {{ error }}
        <button :class="btn" class="ml-3" @click="load">再試一次</button>
      </div>
      <div v-else-if="loading && !logs.length" class="p-8 text-center text-slate-400 text-sm">載入中…</div>
      <div v-else-if="!logs.length" data-test="empty" class="p-8 text-center text-slate-500 text-sm">
        {{ filtered ? '沒有符合條件的紀錄' : kind === 'operations' ? '還沒有操作紀錄' : '沒有系統訊息' }}
      </div>

      <!-- 操作紀錄 -->
      <table v-else-if="kind === 'operations'" class="min-w-full text-sm">
        <thead class="bg-slate-900/60 text-xs text-slate-400 text-left">
          <tr>
            <th class="px-3 py-2 w-40">時間</th>
            <th class="px-3 py-2 w-32">誰</th>
            <th class="px-3 py-2">做了什麼</th>
            <th class="px-3 py-2 w-40">歲修</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-700/50">
          <tr v-for="log in logs" :key="log.id" data-test="row" class="hover:bg-slate-700/30">
            <td class="px-3 py-2 text-slate-400 text-xs whitespace-nowrap">{{ time(log.created_at) }}</td>
            <td class="px-3 py-2 text-slate-200">{{ log.username || '—' }}</td>
            <td class="px-3 py-2" :class="log.level === 'WARNING' ? 'text-amber-200' : 'text-slate-200'">{{ log.summary }}</td>
            <td class="px-3 py-2 text-slate-400 text-xs">{{ log.maintenance_id || '—' }}</td>
          </tr>
        </tbody>
      </table>

      <!-- 系統訊息 -->
      <table v-else class="min-w-full text-sm">
        <thead class="bg-slate-900/60 text-xs text-slate-400 text-left">
          <tr>
            <th class="px-3 py-2 w-40">時間</th>
            <th class="px-3 py-2 w-16">等級</th>
            <th class="px-3 py-2 w-20">來源</th>
            <th class="px-3 py-2">訊息</th>
            <th class="px-3 py-2 w-32">歲修</th>
            <th class="px-3 py-2 w-16"></th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-700/50">
          <template v-for="log in logs" :key="log.id">
            <tr data-test="row" class="hover:bg-slate-700/30" :class="{ 'cursor-pointer': hasMore(log) }" @click="hasMore(log) && toggle(log.id)">
              <td class="px-3 py-2 text-slate-400 text-xs whitespace-nowrap">{{ time(log.created_at) }}</td>
              <td class="px-3 py-2">
                <span class="px-1.5 py-0.5 rounded text-xs" :class="levelClass(log.level)">{{ LEVEL_LABELS[log.level] || log.level }}</span>
              </td>
              <td class="px-3 py-2 text-slate-400 text-xs">{{ SOURCE_LABELS[log.source] || log.source }}</td>
              <td class="px-3 py-2 text-slate-200 break-words">{{ log.summary }}</td>
              <td class="px-3 py-2 text-slate-400 text-xs">{{ log.maintenance_id || '—' }}</td>
              <td class="px-3 py-2 text-xs text-cyan-400 whitespace-nowrap">
                <span v-if="hasMore(log)" :data-test="`more-${log.id}`">{{ open.has(log.id) ? '收起' : '細節' }}</span>
              </td>
            </tr>
            <tr v-if="open.has(log.id)" :data-test="`detail-${log.id}`">
              <td colspan="6" class="px-4 py-3 bg-slate-900/50 text-xs text-slate-300">
                <p v-if="log.username">當時登入的人：{{ log.username }}</p>
                <p v-if="log.request_method">請求：{{ log.request_method }} {{ log.request_path }}<template v-if="log.status_code">（{{ log.status_code }}）</template></p>
                <pre v-if="log.detail" class="mt-2 bg-slate-950 border border-slate-700 rounded-lg p-2 overflow-x-auto max-h-60 whitespace-pre-wrap break-all">{{ log.detail }}</pre>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div v-if="total" class="flex justify-between items-center text-sm" data-test="pager">
      <div class="text-slate-400">共 {{ total }} 筆<template v-if="totalPages > 1">，第 {{ page }} / {{ totalPages }} 頁</template></div>
      <div v-if="totalPages > 1" class="flex gap-1">
        <button data-test="prev" :class="btn" :disabled="page <= 1" @click="go(page - 1)">上一頁</button>
        <button data-test="next" :class="btn" :disabled="page >= totalPages" @click="go(page + 1)">下一頁</button>
      </div>
    </div>

    <!-- 診斷報告：只能複製文字帶走，所以是一段純文字加一顆複製鈕 -->
    <div
      v-if="showDiag"
      class="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4"
      data-test="diag"
      @mousedown.self="showDiag = false"
    >
      <div class="bg-slate-900 border border-slate-700 rounded-lg shadow-2xl w-full max-w-4xl p-5 flex flex-col" style="max-height: 90vh">
        <div class="flex items-center gap-3 mb-2">
          <h3 class="text-lg font-bold text-white">診斷報告</h3>
          <select
            v-model.number="diagHours"
            class="px-2 py-1 bg-slate-900 border border-slate-600/40 rounded text-sm text-white"
            data-test="diag-hours"
            @change="loadDiag"
          >
            <option :value="6">最近 6 小時</option>
            <option :value="24">最近 1 天</option>
            <option :value="72">最近 3 天</option>
            <option :value="168">最近 7 天</option>
          </select>
          <span class="text-xs text-slate-400" data-test="diag-size">{{ diagText ? `${diagText.length} 字` : '' }}</span>
          <button
            class="ml-auto px-4 py-1.5 bg-cyan-600 hover:bg-cyan-500 text-white text-sm rounded-lg transition disabled:opacity-40"
            :disabled="!diagText"
            data-test="diag-copy"
            @click="copyDiag"
          >{{ diagCopied ? '已複製' : '複製全部' }}</button>
          <button
            class="px-3 py-1.5 bg-slate-700 hover:bg-slate-600 text-white text-sm rounded-lg transition"
            data-test="diag-close"
            @click="showDiag = false"
          >關閉</button>
        </div>
        <p class="text-xs text-slate-400 mb-2">
          設備名稱、IP、MAC、帳號、歲修名稱、網址和密碼都已換成代號（同一個東西代號相同）。帶走之前請自己再看一遍；發現還有不該出現的字，可以直接在下面改掉再複製。
        </p>
        <div v-if="diagError" class="text-sm text-red-300 mb-2" data-test="diag-error">{{ diagError }}</div>
        <textarea
          ref="diagBox"
          v-model="diagText"
          class="flex-1 w-full min-h-[50vh] px-3 py-2 bg-slate-950 border border-slate-600/40 rounded-lg text-xs text-slate-200 font-mono leading-relaxed focus:outline-none focus:ring-1 focus:ring-cyan-400"
          :placeholder="diagLoading ? '整理中…' : ''"
          spellcheck="false"
          data-test="diag-text"
        />
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import dayjs from 'dayjs'
import utc from 'dayjs/plugin/utc'
import api from '@/utils/api'

dayjs.extend(utc)

const TABS = [
  { kind: 'operations', label: '操作紀錄', hint: '誰在什麼時候做了什麼。' },
  { kind: 'system', label: '系統訊息', hint: '程式或撈取出狀況時的訊息。' },
]
const DAYS = [
  { value: 1, label: '今天' },
  { value: 3, label: '3 天' },
  { value: 0, label: '全部' },
]
const LEVELS = [
  { value: '', label: '全部', on: 'border-slate-300/60 text-white bg-slate-700/60' },
  { value: 'ERROR', label: '錯誤', on: 'border-red-500/60 text-red-200 bg-red-500/10' },
  { value: 'WARNING', label: '警告', on: 'border-amber-500/60 text-amber-200 bg-amber-500/10' },
  { value: 'INFO', label: '一般', on: 'border-blue-500/60 text-blue-200 bg-blue-500/10' },
]
const LEVEL_LABELS = { ERROR: '錯誤', WARNING: '警告', INFO: '一般' }
const SOURCE_LABELS = { api: '程式', scheduler: '排程', frontend: '瀏覽器', service: '撈取', auth: '登入', system: '系統' }
const PAGE_SIZE = 50
const SEARCH_DELAY_MS = 300

const btn = 'px-3 py-1.5 text-sm bg-slate-700/60 text-slate-200 border border-slate-600/40 rounded-lg hover:bg-slate-700 transition disabled:opacity-40 disabled:cursor-not-allowed'
const field = 'px-3 py-1.5 text-sm bg-slate-900 border border-slate-600/40 rounded-lg text-slate-200 placeholder-slate-500 focus:outline-none focus:ring-1 focus:ring-cyan-400'

const kind = ref('operations')
const filters = reactive({ search: '', username: '', maintenance_id: '', days: 0, level: '', hideLogins: true })
const logs = ref([])
const counts = ref({})
const users = ref([])
const keptDays = ref(0)
const maintenances = ref([])
const total = ref(0)
const totalPages = ref(0)
const page = ref(1)
const loading = ref(false)
const error = ref('')
const open = ref(new Set())

const currentTab = computed(() => TABS.find(tab => tab.kind === kind.value))
const countAll = computed(() => Object.values(counts.value).reduce((sum, n) => sum + n, 0))
const filtered = computed(() => !!(filters.search.trim() || filters.username || filters.maintenance_id || filters.days || filters.level))

const time = (iso) => (iso ? dayjs.utc(iso).local().format('YYYY-MM-DD HH:mm:ss') : '—')
const levelClass = (level) => ({
  ERROR: 'bg-red-900/50 text-red-300',
  WARNING: 'bg-amber-900/50 text-amber-300',
  INFO: 'bg-blue-900/50 text-blue-300',
}[level] || 'bg-slate-700 text-slate-300')
const hasMore = (log) => !!(log.detail || log.request_method || log.username)

function toggle(id) {
  const next = new Set(open.value)
  next.has(id) ? next.delete(id) : next.add(id)
  open.value = next
}

let latest = 0
async function load() {
  const mine = ++latest
  loading.value = true
  error.value = ''
  const params = { kind: kind.value, page: page.value, page_size: PAGE_SIZE }
  if (filters.search.trim()) params.search = filters.search.trim()
  if (filters.maintenance_id) params.maintenance_id = filters.maintenance_id
  if (filters.days) params.days = filters.days
  if (kind.value === 'operations' && filters.username) params.username = filters.username
  if (kind.value === 'operations' && filters.hideLogins) params.hide_logins = true
  if (kind.value === 'system' && filters.level) params.level = filters.level
  try {
    const { data } = await api.get('/system-logs', { params })
    if (mine !== latest) return // 已經有更新的查詢
    logs.value = data.items
    counts.value = data.counts || {}
    total.value = data.total
    totalPages.value = data.total_pages
    page.value = data.page
    if (data.users) users.value = data.users
    keptDays.value = data.kept_days || 0
    open.value = new Set()
  } catch (e) {
    if (mine !== latest) return
    logs.value = []
    total.value = 0
    totalPages.value = 0
    error.value = e?.response?.data?.detail || '日誌載入失敗'
  } finally {
    if (mine === latest) loading.value = false
  }
}

function fromFirstPage() {
  page.value = 1
  return load()
}

function go(target) {
  if (target < 1 || target > totalPages.value) return
  page.value = target
  load()
}

function switchKind(next) {
  if (kind.value === next) return
  kind.value = next
  logs.value = []
  filters.level = ''
  filters.username = ''
  fromFirstPage()
}

// 下拉和按鈕一改就查；打字停一下再查
watch(() => [filters.username, filters.maintenance_id, filters.days, filters.level, filters.hideLogins], fromFirstPage)
let typing = null
watch(() => filters.search, () => {
  clearTimeout(typing)
  typing = setTimeout(fromFirstPage, SEARCH_DELAY_MS)
})
onBeforeUnmount(() => clearTimeout(typing))

async function loadMaintenances() {
  try {
    maintenances.value = (await api.get('/maintenance')).data
  } catch {
    maintenances.value = [] // 篩選少一個選項而已，不擋整頁
  }
}

// ── 診斷報告 ─────────────────────────────────────────
const showDiag = ref(false)
const diagHours = ref(72)
const diagText = ref('')
const diagError = ref('')
const diagLoading = ref(false)
const diagCopied = ref(false)
const diagBox = ref(null)

async function loadDiag() {
  diagLoading.value = true
  diagError.value = ''
  diagText.value = ''
  diagCopied.value = false
  try {
    const { data } = await api.get('/system-logs/diagnostics', { params: { hours: diagHours.value } })
    diagText.value = data.text
  } catch (e) {
    diagError.value = e?.response?.data?.detail || '報告整理失敗'
  } finally {
    diagLoading.value = false
  }
}

function openDiag() {
  showDiag.value = true
  loadDiag()
}

/** 沒有 HTTPS 時瀏覽器不給用剪貼簿 API，退回「全選再複製」。 */
async function copyDiag() {
  try {
    await navigator.clipboard.writeText(diagText.value)
    diagCopied.value = true
    return
  } catch {
    // 往下用舊方法
  }
  const box = diagBox.value
  if (!box) return
  box.focus()
  box.select()
  try {
    diagCopied.value = document.execCommand('copy')
  } catch {
    diagCopied.value = false
  }
  if (!diagCopied.value) diagError.value = '瀏覽器不讓程式複製：文字已全選，請按 Ctrl+C'
}

onMounted(() => {
  load()
  loadMaintenances()
})
</script>
