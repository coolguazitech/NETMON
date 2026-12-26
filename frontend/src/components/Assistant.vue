<!-- 小助手：有還沒看過的狀況時亮紅點（規則算的），點開可以看清單、問問題（AI） -->
<template>
  <div class="assistant" data-test="assistant">

    <section v-if="open" class="panel" data-test="assistant-panel">
      <header>
        <span class="font-medium text-slate-100">小助手</span>
        <span class="text-[11px] text-slate-500">{{ alerts.length ? `${alerts.length} 件要注意` : '目前沒有要注意的事' }}</span>
        <button class="ml-auto text-slate-400 hover:text-slate-100" title="關閉" aria-label="關閉小助手" data-test="assistant-close" @click="open = false">✕</button>
      </header>

      <div ref="body" class="body">
        <p v-if="error" class="px-3 py-2 text-xs text-red-300">{{ error }}</p>
        <button
          v-for="a in alerts"
          :key="a.key"
          class="alert"
          :class="a.level"
          :data-test="'alert-' + a.key"
          @click="go(a)"
        >
          <i class="dot" :class="a.level" />
          <span class="flex-1 text-left">{{ a.title }}</span>
          <span v-if="fresh.has(a.key)" class="new" :data-test="'new-' + a.key">新</span>
          <span class="text-slate-500">→</span>
        </button>
        <p v-if="!alerts.length && !error" class="px-3 py-4 text-xs text-emerald-300/80">✓ 都沒問題</p>

        <div v-if="aiEnabled && alerts.length" class="brief" data-test="assistant-brief">
          <span v-if="briefing" class="text-slate-500">AI 整理重點中…</span>
          <template v-else-if="briefText">
            <span class="text-slate-500">AI 重點（僅供參考）：</span>{{ briefText }}
          </template>
          <template v-else-if="briefError">
            <span class="text-amber-300">{{ briefError }}</span>
            <button class="mini ml-2" data-test="assistant-brief-retry" @click="loadBrief">再試一次</button>
          </template>
          <button v-else class="mini" data-test="assistant-brief-ask" @click="loadBrief">請 AI 說現在先看哪個</button>
        </div>

        <div v-for="(t, i) in turns" :key="i" class="turn" :class="[t.role, { failed: t.failed }]" :data-test="'turn-' + t.role">{{ t.text }}</div>
        <div v-if="asking" class="turn assistant text-slate-500">想一下…</div>
      </div>

      <form v-if="aiEnabled" class="ask" @submit.prevent="ask">
        <input
          v-model="question"
          maxlength="500"
          placeholder="問我：這個系統怎麼用、現在先看哪個…"
          data-test="assistant-input"
        >
        <button type="submit" :disabled="!question.trim() || asking" data-test="assistant-send">送出</button>
      </form>
      <p v-else class="px-3 py-2 text-[11px] text-slate-500 border-t border-slate-700/60" data-test="assistant-no-ai">
        還沒設定 AI，所以只有提醒、不能問問題。管理員可以在右上選單的「AI 設定」開啟。
      </p>
    </section>

    <button
      class="fab"
      :class="{ on: open }"
      :title="unseen.length ? `${unseen.length} 件新的事要注意` : '小助手'"
      :aria-label="unseen.length ? `小助手，${unseen.length} 件新的事要注意` : '小助手'"
      data-test="assistant-toggle"
      @click="toggle"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" class="w-5 h-5">
        <path stroke-linecap="round" stroke-linejoin="round" d="M8 10h8M8 14h5m-9 6 1.5-4A8 8 0 1 1 9 19.3L4 20Z" />
      </svg>
      <span v-if="unseen.length" class="unseen-dot" data-test="assistant-badge" />
    </button>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import api from '@/utils/api'

const props = defineProps({
  maintenanceId: { type: String, required: true },
})

const REFRESH_MS = 60000
const router = useRouter()

const open = ref(false)
const alerts = ref([])
const aiEnabled = ref(false)
const error = ref('')
const seen = ref({})          // key → 使用者看過的 sig
const fresh = ref(new Set())  // 這次打開時才第一次看到的（標「新」）
const briefText = ref('')
const briefFor = ref('')
const briefError = ref('')
const body = ref(null)
// 錯誤訊息一律轉成字串（表單驗證錯誤回來的是陣列）
const reason = (e, fallback) => (typeof e.response?.data?.detail === 'string' ? e.response.data.detail : fallback)
const toBottom = () => nextTick(() => { if (body.value) body.value.scrollTop = body.value.scrollHeight })
const briefing = ref(false)
const turns = ref([])
const question = ref('')
const asking = ref(false)
const loaded = ref(false)
let timer = null

const storeKey = () => `assistant-seen:${props.maintenanceId}`
function readSeen() {
  try { seen.value = JSON.parse(localStorage.getItem(storeKey()) || '{}') } catch { seen.value = {} }
}
function writeSeen() {
  try { localStorage.setItem(storeKey(), JSON.stringify(seen.value)) } catch { /* 存不了就只記在這一頁 */ }
}

// 還沒看過的：新冒出來的，或是內容變了的（例如又多一台）
const unseen = computed(() => alerts.value.filter((a) => seen.value[a.key] !== a.sig))
const signature = computed(() => alerts.value.map((a) => a.sig).join(','))

async function load() {
  if (!props.maintenanceId) return
  const id = props.maintenanceId
  try {
    const { data } = await api.get(`/assistant/${id}`)
    if (id !== props.maintenanceId) return
    alerts.value = data.alerts || []
    aiEnabled.value = !!data.ai_enabled
    error.value = ''
    loaded.value = true
    // 已經好了的事從「看過」裡拿掉：同一件事之後再發生要再亮一次
    const now = new Set(alerts.value.map((a) => a.key))
    const kept = Object.fromEntries(Object.entries(seen.value).filter(([key]) => now.has(key)))
    if (Object.keys(kept).length !== Object.keys(seen.value).length) {
      seen.value = kept
      writeSeen()
    }
    if (open.value) markSeen(true)
  } catch (e) {
    error.value = reason(e, '小助手連不到伺服器')
  }
}

// keep = 面板開著時又冒出新的：原本標「新」的不要因為重新整理就不見
function markSeen(keep = false) {
  if (!loaded.value) return  // 還沒拿到清單就寫回去，會把「看過」整個清掉
  const now = unseen.value.map((a) => a.key)
  fresh.value = new Set(keep ? [...fresh.value, ...now] : now)
  seen.value = Object.fromEntries(alerts.value.map((a) => [a.key, a.sig]))
  writeSeen()
}

function toggle() {
  open.value = !open.value
  if (open.value) markSeen()
}

function go(alert) {
  open.value = false
  // 去看了就算看過這一件
  seen.value = { ...seen.value, [alert.key]: alert.sig }
  writeSeen()
  router.push(alert.to)
}

async function loadBrief() {
  const id = props.maintenanceId
  briefing.value = true
  briefError.value = ''
  try {
    const { data } = await api.post(`/assistant/${id}/brief`)
    if (id !== props.maintenanceId) return
    briefText.value = data.text
    briefFor.value = signature.value
  } catch (e) {
    if (id === props.maintenanceId) briefError.value = reason(e, 'AI 沒有回應')
  } finally {
    briefing.value = false
  }
}
// 狀況變了，舊的重點就不算數
watch(signature, (now) => { if (now !== briefFor.value) briefText.value = '' })

async function ask() {
  const text = question.value.trim()
  if (!text || asking.value) return
  const id = props.maintenanceId
  // 沒成功的那幾輪不當成對話內容送回去
  const history = turns.value.filter((t) => !t.failed).slice(-6).map(({ role, text: said }) => ({ role, text: said }))
  const mine = { role: 'user', text }
  turns.value.push(mine)
  question.value = ''
  asking.value = true
  toBottom()
  try {
    const { data } = await api.post(`/assistant/${id}/ask`, { question: text, history })
    if (id !== props.maintenanceId) return
    turns.value.push({ role: 'assistant', text: data.text })
  } catch (e) {
    if (id !== props.maintenanceId) return
    turns.value[turns.value.indexOf(mine)] = { ...mine, failed: true }
    turns.value.push({ role: 'assistant', text: reason(e, 'AI 沒有回應，請再試一次。'), failed: true })
  } finally {
    asking.value = false
    toBottom()
  }
}

function restart() {
  loaded.value = false
  alerts.value = []
  turns.value = []
  briefText.value = ''
  briefError.value = ''
  readSeen()
  load()
}

onMounted(() => {
  restart()
  // 分頁沒在看的時候不問伺服器；切回來馬上問一次
  timer = setInterval(() => { if (!document.hidden) load() }, REFRESH_MS)
  document.addEventListener('visibilitychange', onVisible)
})
const onVisible = () => { if (!document.hidden) load() }
onUnmounted(() => {
  clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisible)
})
watch(() => props.maintenanceId, restart)
</script>

<style scoped>
.assistant { @apply fixed right-5 bottom-5 z-40 flex flex-col items-end gap-2; }
.fab {
  @apply relative w-11 h-11 rounded-full flex items-center justify-center border border-slate-600
    bg-slate-800 text-slate-200 shadow-lg hover:bg-slate-700 transition-colors;
}
.fab.on { @apply border-cyan-500/60 text-cyan-200; }
.unseen-dot { @apply absolute top-0 right-0 w-3 h-3 rounded-full bg-red-500 ring-2 ring-slate-950; }
.panel { @apply w-[22rem] max-h-[70vh] flex flex-col rounded-lg border border-slate-600 bg-slate-900 shadow-2xl overflow-hidden; }
.panel header { @apply flex items-center gap-2 px-3 py-2 border-b border-slate-700 bg-slate-800 text-sm; }
.body { @apply flex-1 overflow-y-auto; }
.alert { @apply w-full flex items-center gap-2 px-3 py-2 text-xs text-slate-200 border-b border-slate-800 hover:bg-slate-800; }
.alert.bad { box-shadow: inset 3px 0 0 rgb(239 68 68); }
.alert.warn { box-shadow: inset 3px 0 0 rgb(245 158 11); }
.alert.info { box-shadow: inset 3px 0 0 rgb(56 189 248); }
.mini { @apply px-2 py-0.5 rounded border border-cyan-500/40 text-cyan-200 hover:bg-cyan-500/10; }
.dot { @apply inline-block w-2 h-2 rounded-full flex-shrink-0; }
.dot.bad { @apply bg-red-500; }
.dot.warn { @apply bg-amber-400; }
.dot.info { @apply bg-sky-400; }
.new { @apply px-1 rounded bg-red-500 text-white text-[10px] font-bold; }
.brief { @apply px-3 py-2 text-xs text-slate-300 bg-slate-800/60 border-b border-slate-800 leading-relaxed; }
.turn { @apply mx-3 my-2 px-2.5 py-1.5 rounded-lg text-xs leading-relaxed whitespace-pre-wrap; }
.turn.user { @apply ml-10 bg-cyan-600/25 text-slate-100; }
.turn.assistant { @apply mr-10 bg-slate-800 text-slate-200; }
.turn.failed { @apply opacity-60; }
.ask { @apply flex gap-2 p-2 border-t border-slate-700; }
.ask input { @apply flex-1 px-2.5 py-1.5 text-xs rounded-md bg-slate-950 border border-slate-700 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-cyan-500/60; }
.ask button { @apply px-3 py-1.5 text-xs rounded-md bg-cyan-600/80 hover:bg-cyan-500 text-white disabled:opacity-40; }
</style>
