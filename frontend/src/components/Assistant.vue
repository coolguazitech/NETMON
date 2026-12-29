<!-- 小助手：紅點上的數字是要注意的有幾件（規則算的），還沒看過的比較亮，點開可以看清單、問問題（AI） -->
<template>
  <div class="dock" data-test="assistant">

    <Transition name="float">
    <section v-if="open" class="panel" data-test="assistant-panel">
      <header>
        <Mascot :size="22" :mood="mood" />
        <span class="font-medium text-slate-100" data-test="assistant-name">Ora</span>
        <span class="text-[12px] text-slate-500">{{ alerts.length ? `${alerts.length} 件要注意` : '目前沒有要注意的事' }}</span>
        <button class="ml-auto text-slate-400 hover:text-slate-100" title="關閉" aria-label="關閉 Ora" data-test="assistant-close" @click="open = false">✕</button>
      </header>

      <div ref="body" class="body">
        <p v-if="error" class="px-3 py-2 text-xs text-red-300">{{ error }}</p>
        <!-- 剛建好、還沒有設備的專案：先講怎麼開始 -->
        <div v-if="isNew" class="quick" data-test="quick-start">
          <p class="font-semibold text-slate-50">快速開始</p>
          <ol>
            <li>到「設備」貼上這次專案的設備 IP，Router 另外填在「Router IP 清單」。</li>
            <li>加入後系統會認出設備，並做第一次快照，當成之後拿來比的基準。</li>
            <li>回到這裡照「下一步」做：設定版本標準、核對 UPLINK。</li>
            <li>專案中有狀況，我會亮紅點；點開就知道先看哪個。</li>
          </ol>
          <button class="btn-primary btn-sm mt-2" data-test="quick-start-go" @click="go({ to: '/inventory' })">加入設備 →</button>
        </div>
        <!-- 進度：這個專案照順序要做的事，第一件沒做完的是下一步。全部做完就收起來，不佔位置 -->
        <div v-if="steps.some((s) => !s.done)" class="steps" data-test="assistant-steps">
          <div v-for="(step, index) in steps" :key="step.key" class="step" :class="{ done: step.done, current: step.current }" :data-test="'step-' + step.key">
            <div class="flex items-center gap-2">
              <span v-if="step.done" class="w-4 text-center text-emerald-400"><i class="ico sym-ok"></i></span>
              <span v-else class="num">{{ index + 1 }}</span>
              <span class="name">{{ step.title }}</span>
              <span v-if="step.done" class="text-slate-500">{{ step.summary }}</span>
              <span v-if="step.current" class="ml-auto text-[12px] text-cyan-300" data-test="next-step">下一步</span>
            </div>
            <template v-if="!step.done">
              <button
                v-for="todo in step.todos" :key="todo.key"
                class="todo" :data-test="'todo-' + todo.key" @click="go(todo)"
              >{{ todo.text }} →</button>
              <span v-if="!step.todos.length" class="wait" :data-test="'todo-' + step.key + '-wait'">先完成前面的步驟</span>
            </template>
          </div>
        </div>
        <p v-if="alerts.length" class="section">要注意的事</p>
        <template v-for="a in alerts" :key="a.key">
          <div class="alert-row" :class="a.level">
            <button class="alert-link" :data-test="'alert-' + a.key" @click="go(a)">
              <i class="dot" :class="a.level" />
              <span class="flex-1 text-left">{{ a.title }}</span>
              <span v-if="fresh.has(a.key)" class="new" :data-test="'new-' + a.key">新</span>
              <span class="text-slate-500">→</span>
            </button>
          </div>
        </template>
        <!-- 有客戶端要處理時：提醒處理狀況可以寫在哪裡 -->
        <button
          v-if="alerts.some((a) => a.key.startsWith('clients:'))"
          class="tip" data-test="note-tip" @click="go({ to: '/clients' })"
        >處理狀況可以寫備註：到「客戶端」點那一列，面板最下面的「備註」→</button>
        <p v-if="!alerts.length && !error" class="px-3 py-4 text-xs text-emerald-300/80"><i class="ico ok mr-1"></i>都沒問題</p>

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
          placeholder="問我：哪一台有問題、某個 MAC 接在哪、怎麼用…"
          data-test="assistant-input"
        >
        <button type="submit" :disabled="!question.trim() || asking" data-test="assistant-send">送出</button>
      </form>
      <p v-else class="px-3 py-2 text-[12px] text-slate-500 border-t border-slate-700" data-test="assistant-no-ai">
        還沒設定 AI，所以只有提醒、不能問問題。root 可以在右上選單的「AI 設定」開啟。
      </p>
      <!-- 給開發者的建議 -->
      <div class="suggest" data-test="suggest">
        <button v-if="!suggesting" class="link" data-test="suggest-open" @click="suggesting = true; suggestDone = false">
          {{ suggestDone ? '收到了，謝謝！再寫一則' : '給開發者建議' }}
        </button>
        <form v-else @submit.prevent="sendSuggestion">
          <textarea
            v-model="suggestion" rows="3" maxlength="1000"
            placeholder="哪裡不好用、少了什麼、想要什麼功能…" data-test="suggest-input"
          />
          <div class="flex items-center gap-2">
            <span v-if="suggestError" class="text-red-300">{{ suggestError }}</span>
            <button type="button" class="btn-mini ml-auto" @click="suggesting = false">取消</button>
            <button type="submit" class="btn-mini" :disabled="!suggestion.trim() || sendingSuggestion" data-test="suggest-send">送出</button>
          </div>
        </form>
      </div>
    </section>
    </Transition>

    <button
      class="fab"
      :class="{ on: open }"
      :title="alerts.length ? `${alerts.length} 件要注意` : 'Ora'"
      :aria-label="alerts.length ? `Ora，${alerts.length} 件要注意` : 'Ora'"
      data-test="assistant-toggle"
      @click="toggle"
    >
      <Mascot :size="30" :alert="unseen.length > 0" :mood="mood" />
      <span v-if="alerts.length" class="count-dot" :class="{ fresh: unseen.length }" data-test="assistant-badge">{{ alerts.length > 99 ? '99+' : alerts.length }}</span>
    </button>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import api from '@/utils/api'
import { DATA_CHANGED } from '@/utils/events'
import Mascot from '@/components/Mascot.vue'

const props = defineProps({
  maintenanceId: { type: String, required: true },
})

const REFRESH_MS = 60000
const router = useRouter()

const open = ref(false)
const alerts = ref([])
// 展開看細節的那幾則
const steps = ref([])
const aiEnabled = ref(false)
const error = ref('')
const seen = ref({})          // key → 使用者看過的 sig
const fresh = ref(new Set())  // 這次打開時才第一次看到的（標「新」）
const briefText = ref('')
const briefFor = ref('')
const briefError = ref('')
const body = ref(null)

// 給開發者的建議：存進日誌，root 在「日誌」看得到
const suggesting = ref(false)
const suggestion = ref('')
const suggestDone = ref(false)
const suggestError = ref('')
const sendingSuggestion = ref(false)
async function sendSuggestion() {
  const text = suggestion.value.trim()
  if (!text || sendingSuggestion.value) return
  sendingSuggestion.value = true
  suggestError.value = ''
  try {
    await api.post('/assistant/feedback', {
      text, maintenance_id: props.maintenanceId || null, page: window.location.pathname,
    })
    suggestion.value = ''
    suggesting.value = false
    suggestDone.value = true
  } catch (e) {
    suggestError.value = e.response?.data?.detail || '沒有送出去，等一下再試'
  } finally {
    sendingSuggestion.value = false
  }
}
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
// 還沒有任何設備的專案：顯示快速開始；第一次遇到時自己打開
const isNew = computed(() => steps.value[0]?.todos?.[0]?.key === 'devices')
const quickKey = () => `assistant-quickstart:${props.maintenanceId}`
function offerQuickStart() {
  if (!isNew.value) return
  try {
    if (localStorage.getItem(quickKey())) return
    localStorage.setItem(quickKey(), '1')
  } catch { return }
  open.value = true
  markSeen()
}

const unseen = computed(() => alerts.value.filter((a) => seen.value[a.key] !== a.sig))
// Ora 的表情跟著現在的狀況：在回答 → 在想；有不正常的 → 擔心；什麼事都沒有 → 開心
const mood = computed(() => {
  if (asking.value) return 'thinking'
  if (alerts.value.some((a) => a.level === 'bad')) return 'worried'
  if (!alerts.value.length && steps.value.length && steps.value.every((s) => s.done)) return 'happy'
  return ''
})
const signature = computed(() => alerts.value.map((a) => a.sig).join(','))

// fresh：使用者剛改了東西，要伺服器重算，不要拿快取
async function load(fresh = false) {
  if (!props.maintenanceId) return
  const id = props.maintenanceId
  try {
    const { data } = await (fresh ? api.get(`/assistant/${id}`, { params: { fresh: true } }) : api.get(`/assistant/${id}`))
    if (id !== props.maintenanceId) return
    alerts.value = data.alerts || []
    steps.value = data.steps || []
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
    offerQuickStart()
  } catch (e) {
    error.value = reason(e, 'Ora 連不到伺服器')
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
  // 去看了就算看過這一件（步驟裡的待辦沒有 sig，不用記）
  if (alert.sig) {
    seen.value = { ...seen.value, [alert.key]: alert.sig }
    writeSeen()
  }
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
  steps.value = []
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
  window.addEventListener(DATA_CHANGED, onChanged)
})
// 剛改完設定（設版本標準、核對 UPLINK…）：馬上重算步驟，不等下一次輪詢
let changedTimer = null
function onChanged() {
  clearTimeout(changedTimer)
  changedTimer = setTimeout(() => load(true), 400)
}
const onVisible = () => { if (!document.hidden) load() }
onUnmounted(() => {
  clearTimeout(changedTimer)
  window.removeEventListener(DATA_CHANGED, onChanged)
  clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisible)
})
watch(() => props.maintenanceId, restart)
</script>

<style scoped>
/* 不叫 .assistant：對話裡 AI 的那一則也用這個字，會被一起釘到角落 */
.dock { @apply fixed right-5 bottom-5 z-40 flex flex-col items-end gap-2; }
.fab {
  @apply relative w-12 h-12 rounded-full flex items-center justify-center border border-slate-600
    bg-slate-800 text-slate-200 shadow-lg hover:bg-slate-700 transition-colors;
}
.fab.on { @apply border-cyan-500/60 text-cyan-200; }
/* 要注意的有幾件。還沒看過的是亮紅，看過了顏色退一階，數字還在 */
.count-dot { @apply absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 flex items-center justify-center rounded-full text-[11px] leading-none font-semibold tabular-nums text-white ring-2 ring-slate-950; background: #8f3a3a; }
.count-dot.fresh { @apply bg-red-500; }
.panel { transform-origin: bottom right; @apply w-[22rem] max-h-[70vh] flex flex-col rounded-lg border border-slate-600 bg-slate-900 shadow-2xl overflow-hidden; }
.panel header { @apply flex items-center gap-2 px-3 py-2 border-b border-slate-700 bg-slate-800 text-sm; }
.body { @apply flex-1 overflow-y-auto overflow-x-hidden; }
.quick { @apply px-3 py-3 border-b border-slate-700 bg-cyan-50 text-xs text-slate-200; }
.quick ol { @apply mt-1 pl-4 space-y-1 list-decimal text-slate-300; }
.steps { @apply px-3 py-2 border-b border-slate-700 space-y-1.5 text-xs; }
.step .name { @apply text-slate-200; }
.step.done .name { @apply text-slate-400; }
.step.current .name { @apply font-semibold text-slate-50; }
.step .num { @apply flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-slate-700 text-[12px] font-semibold text-slate-100; }
.step.current .num { @apply bg-cyan-600 text-white; }
.step .todo { @apply block w-full pl-6 text-left whitespace-normal text-amber-200 underline decoration-amber-400/40 underline-offset-2 hover:text-slate-50; }
.step .wait { @apply block pl-6 text-slate-500; }
.section { @apply px-3 pt-2 pb-1 text-[12px] text-slate-500; }
.alert-row { @apply flex items-stretch border-b border-slate-700; }
.alert-row.bad { box-shadow: inset 3px 0 0 var(--bad); }
.alert-row.warn { box-shadow: inset 3px 0 0 var(--warn); }
.alert-row.info { box-shadow: inset 3px 0 0 var(--info); }
/* 不叫 .alert：吉祥物的根元素有同名的狀態 class，會被這條撐寬 */
.alert-link { @apply flex-1 min-w-0 flex items-center gap-2 px-3 py-2 text-xs text-slate-200 whitespace-normal hover:bg-slate-800; }
.mini { @apply px-2 py-0.5 rounded border border-cyan-500/40 text-cyan-200 hover:bg-cyan-500/10; }
.dot { @apply inline-block w-2 h-2 rounded-full flex-shrink-0; }
.dot.bad { @apply bg-red-500; }
.dot.warn { @apply bg-amber-400; }
.dot.info { @apply bg-sky-400; }
.new { @apply px-1 rounded bg-red-500 text-white text-[12px] font-bold; }
.brief { @apply px-3 py-2 text-xs text-slate-300 bg-slate-800/60 border-b border-slate-700 leading-relaxed; }
.turn { @apply mx-3 my-2 px-2.5 py-1.5 rounded-lg text-xs leading-relaxed whitespace-pre-wrap; }
.turn.user { @apply ml-10 bg-cyan-600/25 text-slate-100; }
.turn.assistant { @apply mr-10 bg-slate-800 text-slate-200; }
.turn.failed { @apply opacity-60; }
.tip { @apply block w-full whitespace-normal px-3 py-2 text-left text-xs text-slate-400 border-b border-slate-700 hover:bg-slate-800 hover:text-slate-200; }
.suggest { @apply px-3 py-2 text-xs border-t border-slate-700; }
.suggest .link { @apply text-slate-400 underline decoration-dotted underline-offset-2 hover:text-slate-100; }
.suggest textarea { @apply w-full mb-2 px-2.5 py-1.5 text-xs rounded-md bg-slate-950 border border-slate-700 text-slate-100 placeholder-slate-500 resize-none focus:outline-none focus:border-cyan-500/60; }
.ask { @apply flex gap-2 p-2 border-t border-slate-700; }
.ask input { @apply flex-1 px-2.5 py-1.5 text-xs rounded-md bg-slate-950 border border-slate-700 text-slate-100 placeholder-slate-500 focus:outline-none focus:border-cyan-500/60; }
.ask button { @apply px-3 py-1.5 text-xs rounded-md bg-cyan-600 hover:bg-cyan-500 text-white disabled:opacity-40; }
</style>
