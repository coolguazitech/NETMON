<template>
  <!-- 版本標準：每個型號寫一條，系統自動判斷每台符不符合 -->
  <div data-test="version-standards">
    <p class="flex items-center gap-2 mb-3 text-xs text-slate-400">
      每個型號一條標準版本
      <HelpTip data-test="standards-help">不用逐台填；直接點「目前」的版本就能採用。和設備回報的一模一樣時直接算符合，{{ aiEnabled
        ? '寫法不同時由 AI 判斷是不是同一版。'
        : '寫法不同的會列為「待確認」（AI 尚未設定）。' }}</HelpTip>
    </p>

    <div v-if="canWrite && adoptable.length" class="mb-3 text-xs">
      <button
        type="button"
        class="px-2 py-1 rounded-md border border-slate-600 text-slate-200 hover:border-cyan-500/60"
        title="還沒寫標準的型號，填入目前最多台在跑的版本；已經寫的不動。填完按「儲存」才生效"
        data-test="adopt-all"
        @click="adoptAll"
      >還沒寫的 {{ adoptable.length }} 個型號，都採用目前最多台的版本</button>
    </div>

    <div v-if="canWrite && others.length" class="flex items-center gap-2 mb-3 text-xs">
      <span class="text-slate-400 shrink-0">沿用其他專案的設定</span>
      <select
        v-model="copyFrom"
        class="form-input !py-1 !text-xs !w-auto"
        data-test="copy-from"
        @change="copyStandards"
      >
        <option value="">選擇專案…</option>
        <option v-for="m in others" :key="m.id" :value="m.id">{{ m.name || m.id }}</option>
      </select>
      <span v-if="copyNote" class="text-slate-500" data-test="copy-note">{{ copyNote }}</span>
    </div>

    <p v-if="loading" class="text-xs text-slate-500 py-4">載入中…</p>
    <p v-else-if="error" class="text-xs text-red-300 py-2" data-test="standards-error">{{ error }}</p>

    <div v-else class="space-y-3 max-h-[60vh] overflow-y-auto pr-1">
      <div
        v-for="row in rows"
        :key="row.model"
        class="rounded-lg border border-slate-600 bg-slate-900/40 px-3 py-2"
        :data-test="'standard-row-' + row.model"
      >
        <div class="flex items-baseline gap-2 text-xs">
          <span class="text-slate-100 font-medium">{{ row.label }}</span>
          <span v-if="row.devices !== null" class="text-slate-500">{{ row.devices }} 台</span>
          <span
            v-if="resultText(row.model)"
            class="ml-auto"
            :class="resultClass(row.model)"
            :data-test="'result-' + row.model"
          >{{ resultText(row.model) }}</span>
        </div>
        <input
          v-model="draft[row.model]"
          type="text"
          class="form-input !py-1 !text-xs mt-1.5 font-mono"
          :placeholder="row.model === ANY ? '沒有專屬標準的型號都用這條（可留空）' : '標準版本，含補丁，例如 R6723P01H02；留空 = 不檢查'"
          :disabled="!canWrite"
          :data-test="'standard-input-' + row.model"
        />
        <div v-if="row.versions.length" class="mt-1.5 flex flex-wrap items-center gap-1.5 text-[12px]">
          <span class="text-slate-500" title="這個型號的設備現在各是什麼版本。標準一個型號只有一個：點其中一個填進上面當標準">目前：</span>
          <button
            v-for="v in row.versions"
            :key="v.version"
            type="button"
            class="max-w-full px-1.5 py-0.5 rounded border font-mono text-left break-all hover:border-cyan-500/50 hover:text-cyan-200 transition disabled:pointer-events-none"
            :class="(draft[row.model] || '').trim() === v.version ? 'border-cyan-500/60 text-cyan-200' : 'border-slate-600 text-slate-300'"
            :disabled="!canWrite"
            title="點一下把這個版本填成標準（一個型號只有一個標準，再點別的就換掉）"
            :data-test="'adopt-' + row.model"
            @click="draft[row.model] = v.version"
          >{{ v.version }} <span class="text-slate-500 whitespace-nowrap">× {{ v.devices }} 台</span></button>
        </div>
      </div>
      <p v-if="!rows.length" class="text-xs text-slate-500">還沒有辨識出任何設備型號。</p>
    </div>

    <div v-if="canWrite && !loading && !error" class="mt-4 flex items-center justify-end gap-2">
      <span v-if="saveError" class="text-xs text-red-300 mr-auto">{{ saveError }}</span>
      <span v-else-if="savedNote" class="text-xs text-emerald-300 mr-auto" data-test="saved-note">{{ savedNote }}</span>
      <button class="btn-secondary btn-sm" @click="$emit('close')">關閉</button>
      <button class="btn-primary btn-sm" :disabled="saving" data-test="save-standards" @click="save">
        {{ saving ? '儲存中…' : '儲存' }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import api from '@/utils/api'
import HelpTip from '@/components/HelpTip.vue'

const ANY = '*'

const props = defineProps({
  maintenanceId: { type: String, required: true },
  canWrite: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'saved'])

const loading = ref(true)
const error = ref('')
const saving = ref(false)
const saveError = ref('')
const aiEnabled = ref(false)
const models = ref([])
const results = ref({})
const draft = reactive({})
const savedNote = ref('')
const others = ref([])
const copyFrom = ref('')
const copyNote = ref('')
let pollTimer = null

// 照「已儲存」的標準判定的結果；輸入框改了但還沒存時不顯示，避免誤會
const saved = ref({})
function resultText(model) {
  const r = results.value[model]
  if (!r || (draft[model] || '') !== (saved.value[model] || '')) return ''
  const parts = []
  if (r.match) parts.push(`${r.match} 台符合`)
  if (r.mismatch) parts.push(`${r.mismatch} 台不符合`)
  if (r.pending) parts.push(`${r.pending} 台 AI 判定中`)
  if (r.uncertain) parts.push(`${r.uncertain} 台待確認`)
  return parts.join(' · ')
}
function resultClass(model) {
  const r = results.value[model] || {}
  if (r.mismatch) return 'text-red-300'
  if (r.pending || r.uncertain) return 'text-amber-300'
  return 'text-emerald-300'
}

// 清單上有的型號，加上已設過標準但清單上已經沒有的型號，最後是「其他型號」
// 還沒寫標準、而且知道目前跑什麼版本的型號
const adoptable = computed(() => rows.value.filter(
  (row) => row.model !== ANY && row.versions.length && !(draft[row.model] || '').trim(),
))

function adoptAll() {
  for (const row of adoptable.value) {
    const most = [...row.versions].sort((a, b) => b.devices - a.devices)[0]
    draft[row.model] = most.version
  }
}

const rows = computed(() => {
  const known = new Set(models.value.map((m) => m.model))
  const orphans = Object.keys(draft).filter((m) => m !== ANY && !known.has(m) && draft[m])
  return [
    ...models.value.map((m) => ({ ...m, label: m.model })),
    ...orphans.map((m) => ({ model: m, label: m, devices: 0, versions: [] })),
    ...(models.value.length || draft[ANY]
      ? [{ model: ANY, label: '其他型號', devices: null, versions: [] }]
      : []),
  ]
})

async function load({ keepDraft = false } = {}) {
  const { data } = await api.get(`/inventory/${props.maintenanceId}/version-standards`)
  models.value = data.models
  results.value = data.results || {}
  aiEnabled.value = data.ai_enabled
  saved.value = data.standards
  if (!keepDraft) Object.assign(draft, data.standards)
  // AI 還在判定時，過幾秒再問一次結果
  clearTimeout(pollTimer)
  if (Object.values(results.value).some((r) => r.pending)) {
    pollTimer = setTimeout(() => load({ keepDraft: true }).catch(() => {}), 3000)
  }
}

onMounted(async () => {
  try {
    await load()
  } catch (e) {
    error.value = e.response?.data?.detail || '無法載入版本標準'
  } finally {
    loading.value = false
  }
  if (!props.canWrite) return
  try {
    const { data } = await api.get('/maintenance')
    others.value = (data || []).filter((m) => m.id !== props.maintenanceId)
  } catch {
    others.value = [] // 沿用只是捷徑，拿不到清單不影響設定
  }
})

onUnmounted(() => clearTimeout(pollTimer))

// 把另一個專案的標準帶進輸入框（只帶這個專案有的型號和「其他型號」），還沒儲存
async function copyStandards() {
  copyNote.value = ''
  if (!copyFrom.value) return
  try {
    const { data } = await api.get(`/inventory/${copyFrom.value}/version-standards`)
    const here = new Set([...models.value.map((m) => m.model), ANY])
    const taken = Object.entries(data.standards || {}).filter(([model]) => here.has(model))
    for (const [model, standard] of taken) draft[model] = standard
    copyNote.value = taken.length
      ? `已帶入 ${taken.length} 個型號，確認後按儲存`
      : '那個專案沒有這裡用得到的標準'
  } catch (e) {
    copyNote.value = e.response?.data?.detail || '讀不到那個專案的設定'
  }
}

async function save() {
  saving.value = true
  saveError.value = ''
  try {
    const standards = Object.fromEntries(
      Object.entries(draft).filter(([, value]) => value && value.trim()),
    )
    await api.put(`/inventory/${props.maintenanceId}/version-standards`, { standards })
    // 不關視窗：留在原地顯示每個型號的判定結果
    await load()
    savedNote.value = '已儲存'
    emit('saved')
  } catch (e) {
    saveError.value = e.response?.data?.detail || '儲存失敗'
  } finally {
    saving.value = false
  }
}
</script>

