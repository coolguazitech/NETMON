<template>
  <div
    class="fixed inset-0 bg-black/70 flex items-center justify-center z-[70] p-4"
    data-test="ai-settings"
    @mousedown.self="$emit('close')"
  >
    <form
      class="bg-slate-800 border border-slate-600/40 rounded-2xl shadow-2xl w-full max-w-lg p-5 max-h-[90vh] overflow-y-auto"
      @submit.prevent="save"
    >
      <div class="flex items-center justify-between mb-1">
        <h3 class="text-lg font-bold text-white">AI 設定</h3>
        <span
          v-if="loaded"
          class="px-2 py-0.5 text-xs rounded"
          :class="form.base_url.trim() ? 'bg-emerald-600/30 text-emerald-300' : 'bg-slate-600/40 text-slate-300'"
          data-test="ai-state"
        >{{ form.base_url.trim() ? '使用 AI' : '不使用 AI' }}</span>
      </div>
      <p class="mb-3 text-xs text-slate-400">
        系統會向這個網址發問（OpenAI 格式），用來判定版本、解析讀不懂的設備輸出。
        網址留空就是不使用 AI，系統照常運作，只是這些地方要人工確認。
      </p>

      <p v-if="loadError" class="text-sm text-red-300" data-test="ai-load-error">
        {{ loadError }}
        <button type="button" class="underline ml-2" @click="load">再試一次</button>
      </p>

      <template v-if="loaded">
        <p v-if="source === 'env'" class="mb-2 text-xs text-amber-300" data-test="ai-from-env">
          目前用的是部署時設定檔（.env）裡的值。在這裡儲存之後，就以這裡的為準。
        </p>

        <label class="label">網址</label>
        <input
          v-model="form.base_url" type="text" class="field" placeholder="http://<ai-host>/v1"
          autocomplete="off" spellcheck="false" data-test="ai-url"
        />
        <p class="hint">可以填到 /v1，也可以直接填完整的 /chat/completions。</p>

        <label class="label">模型名稱</label>
        <input v-model="form.model" type="text" class="field" autocomplete="off" spellcheck="false" data-test="ai-model" />

        <label class="label">金鑰（不需要就留空）</label>
        <input
          v-model="apiKey" type="password" class="field" autocomplete="new-password" data-test="ai-key"
          :placeholder="hasKey && !clearKey ? '已設定，不修改就留空' : '未設定'"
        />
        <label v-if="hasKey" class="mt-1 flex items-center gap-2 text-xs text-slate-400">
          <input v-model="clearKey" type="checkbox" data-test="ai-clear-key" /> 清掉已設定的金鑰
        </label>

        <div class="mt-4 pt-3 border-t border-slate-700">
          <div class="text-sm text-slate-300">發問的頻率與大小</div>
          <p class="hint">對方限制「一次不能發太多」時，把間隔調大、同時數量調成 1。</p>
          <div class="grid grid-cols-2 gap-x-3">
            <div>
              <label class="label">兩次請求至少隔幾秒</label>
              <input v-model.number="form.min_interval_seconds" type="number" step="0.5" min="0" class="field" data-test="ai-interval" />
            </div>
            <div>
              <label class="label">同時最多幾個請求</label>
              <input v-model.number="form.max_concurrency" type="number" step="1" min="1" class="field" data-test="ai-concurrency" />
            </div>
            <div>
              <label class="label">一次請求最多打包幾份</label>
              <input v-model.number="form.parse_batch_size" type="number" step="1" min="1" class="field" data-test="ai-batch-size" />
            </div>
            <div>
              <label class="label">一次請求最多幾個字</label>
              <input v-model.number="form.parse_batch_chars" type="number" step="1000" min="1000" class="field" data-test="ai-batch-chars" />
            </div>
          </div>
          <p class="hint">同一種設備輸出會合併成一次請求；填 1 份就是一份一份問。</p>
        </div>

        <p v-if="problem" class="mt-3 text-xs text-amber-300" data-test="ai-problem">{{ problem }}</p>
        <p v-if="error" class="mt-3 text-sm text-red-300" data-test="ai-error">{{ error }}</p>
        <p v-if="saved" class="mt-3 text-sm text-emerald-300" data-test="ai-saved">已儲存，馬上生效。</p>

        <div v-if="testing || tested" class="mt-3 p-3 rounded-lg bg-slate-900 border border-slate-700 text-sm" data-test="ai-test-result">
          <template v-if="testing">正在問 AI 一句話…</template>
          <template v-else-if="tested.ok">
            <div class="text-emerald-300">連得上，{{ tested.seconds }} 秒回覆。</div>
            <div class="text-slate-400 text-xs mt-1">回應格式：{{ tested.format }}</div>
            <div class="text-slate-400 text-xs mt-1 break-all">AI 回的內容：{{ tested.reply }}</div>
          </template>
          <template v-else>
            <div class="text-red-300">沒有成功：{{ tested.error }}</div>
            <div class="text-slate-400 text-xs mt-1">花了 {{ tested.seconds }} 秒。請確認網址、金鑰和模型名稱。</div>
          </template>
        </div>

        <div class="flex items-center gap-2 mt-4">
          <button
            type="button"
            class="px-3 py-2 bg-slate-700 hover:bg-slate-600 text-white text-sm rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
            :disabled="!!problem || !form.base_url.trim() || testing"
            data-test="ai-test"
            @click="test"
          >測試連線</button>
          <button
            v-if="source === 'ui'"
            type="button"
            class="px-3 py-2 text-slate-400 hover:text-white text-xs transition"
            data-test="ai-reset"
            @click="reset"
          >改回設定檔的值</button>
          <span class="flex-1"></span>
          <button
            type="button"
            class="px-4 py-2 bg-slate-700 hover:bg-slate-600 text-white text-sm rounded-lg transition"
            data-test="ai-close"
            @click="$emit('close')"
          >關閉</button>
          <button
            type="submit"
            class="px-4 py-2 bg-cyan-600 hover:bg-cyan-500 text-white text-sm rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
            :disabled="!!problem || saving"
            data-test="ai-save"
          >{{ saving ? '儲存中…' : '儲存' }}</button>
        </div>
      </template>
    </form>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import api from '@/utils/api'

defineEmits(['close'])

const FIELDS = ['base_url', 'model', 'min_interval_seconds', 'max_concurrency', 'parse_batch_size', 'parse_batch_chars']
const LABELS = {
  min_interval_seconds: '間隔秒數',
  max_concurrency: '同時請求數',
  parse_batch_size: '打包份數',
  parse_batch_chars: '一次請求的字數',
}

const form = reactive({
  base_url: '', model: '', min_interval_seconds: 1, max_concurrency: 2, parse_batch_size: 8, parse_batch_chars: 24000,
})
const limits = ref({})
const source = ref('env')
const hasKey = ref(false)
const apiKey = ref('')
const clearKey = ref(false)
const loaded = ref(false)
const loadError = ref('')
const saving = ref(false)
const saved = ref(false)
const error = ref('')
const testing = ref(false)
const tested = ref(null)

const problem = computed(() => {
  const url = form.base_url.trim()
  if (url && !/^https?:\/\/[^/\s]+/i.test(url)) return '網址要以 http:// 或 https:// 開頭'
  for (const [field, label] of Object.entries(LABELS)) {
    const [low, high] = limits.value[field] || []
    const value = form[field]
    if (typeof value !== 'number' || Number.isNaN(value)) return `${label}要填數字`
    if (low !== undefined && (value < low || value > high)) return `${label}要在 ${low} 到 ${high} 之間`
  }
  for (const field of ['max_concurrency', 'parse_batch_size', 'parse_batch_chars']) {
    if (!Number.isInteger(form[field])) return `${LABELS[field]}要填整數`
  }
  return ''
})

function apply(data) {
  for (const field of FIELDS) form[field] = data[field]
  limits.value = data.limits || {}
  source.value = data.source
  hasKey.value = data.has_api_key
  apiKey.value = ''
  clearKey.value = false
  loaded.value = true
}

function message(e, fallback) {
  const detail = e?.response?.data?.detail
  return typeof detail === 'string' ? detail : fallback
}

// 金鑰：有打字才送；勾了清除就送空字串；都沒有就不送（維持原樣）
function payload() {
  const body = { ...form, base_url: form.base_url.trim(), model: form.model.trim() }
  if (clearKey.value) body.api_key = ''
  else if (apiKey.value) body.api_key = apiKey.value
  return body
}

async function load() {
  loadError.value = ''
  try {
    apply((await api.get('/settings/ai')).data)
  } catch (e) {
    loadError.value = message(e, '讀不到 AI 設定。')
  }
}

async function save() {
  if (problem.value || saving.value) return
  saving.value = true
  saved.value = false
  error.value = ''
  try {
    apply((await api.put('/settings/ai', payload())).data)
    saved.value = true
  } catch (e) {
    error.value = message(e, '儲存失敗，請再試一次。')
  } finally {
    saving.value = false
  }
}

async function test() {
  testing.value = true
  tested.value = null
  error.value = ''
  try {
    tested.value = (await api.post('/settings/ai/test', payload(), { timeout: 120000 })).data
  } catch (e) {
    tested.value = { ok: false, seconds: '?', error: message(e, '測試沒有完成（系統沒有回應）') }
  } finally {
    testing.value = false
  }
}

async function reset() {
  error.value = ''
  saved.value = false
  try {
    apply((await api.delete('/settings/ai')).data)
  } catch (e) {
    error.value = message(e, '沒有改成功，請再試一次。')
  }
}

onMounted(load)
</script>

<style scoped>
.label {
  @apply block text-sm text-slate-400 mb-1 mt-3;
}
.hint {
  @apply mt-1 text-xs text-slate-500;
}
.field {
  @apply w-full px-3 py-2 bg-slate-900 border border-slate-600/40 rounded-lg text-white text-sm focus:outline-none focus:ring-1 focus:ring-cyan-400;
}
</style>
