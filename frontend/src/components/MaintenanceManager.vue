<template>
  <div
    class="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4"
    data-test="manager"
    @mousedown.self="$emit('close')"
  >
    <div class="modal-content bg-slate-900 border border-slate-700 rounded-xl w-full max-w-3xl p-5 max-h-[80vh] overflow-auto">
      <div class="flex justify-between items-center mb-4">
        <h3 class="text-lg font-bold text-slate-50">專案管理<HelpTip class="ml-2.5">每個專案都會一直自動撈取和 Ping，所以最多同時 {{ MAX }} 場；做完的請刪除。</HelpTip></h3>
        <button class="modal-close" title="關閉" aria-label="關閉" data-test="manager-close" @click="$emit('close')">✕</button>
      </div>

      <!-- 新增 -->
      <div class="bg-slate-900/50 rounded-xl p-3 mb-4">
        <h4 class="text-sm font-medium text-slate-300 mb-2">新增專案</h4>
        <div class="flex gap-2">
          <input
            v-model="draft.id"
            type="text"
            maxlength="50"
            placeholder="專案 ID（例如 2026Q1）"
            class="field flex-1"
            data-test="new-id"
            @keydown.enter="$event.isComposing || create()"
          />
          <input
            v-model="draft.name"
            type="text"
            maxlength="200"
            placeholder="名稱（選填）"
            class="field flex-1"
            data-test="new-name"
            @keydown.enter="$event.isComposing || create()"
          />
          <button
            class="btn-primary"
            :disabled="!draft.id.trim() || !!idProblem || busy || full"
            data-test="new-submit"
            @click="create"
          >新增</button>
        </div>
        <p v-if="full" class="mt-2 text-xs text-amber-300" data-test="new-full">已經有 {{ MAX }} 個專案，先刪除一場才能再新增。</p>
        <p v-else-if="idProblem" class="mt-2 text-xs text-amber-300" data-test="new-id-problem">{{ idProblem }}</p>
        <p v-else class="mt-2 text-xs text-slate-500">ID 只能用英文、數字和 - _ .，建立後不能改。</p>
        <p v-if="created" class="mt-2 text-xs text-emerald-300" data-test="created-hint">
          已建立並選取「{{ created }}」。下一步：到「設備」頁加入設備 IP，並做第一次快照（之後拿來比的基準）；之後系統才會自動撈取。
        </p>
      </div>

      <p v-if="error" class="mb-3 text-sm text-red-300" data-test="manager-error">{{ error }}</p>

      <table class="tbl min-w-full text-sm">
        <thead>
          <tr>
            <th class="th">專案 ID</th>
            <th class="th">名稱</th>
            <th class="th">建立時間</th>
            <th class="th"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="m in list" :key="m.id" :data-test="`row-${m.id}`">
            <td class="px-3 py-2 font-mono text-cyan-300">
              {{ m.id }}
              <span v-if="m.id === selectedId" class="ml-1 text-xs text-green-400">目前</span>
            </td>
            <td class="px-3 py-2 text-slate-200">{{ m.name || '—' }}</td>
            <td class="px-3 py-2 text-slate-400 text-xs">{{ formatTime(m.created_at) }}</td>
            <td class="px-3 py-2">
              <button class="btn-mini icon danger" title="刪除專案" aria-label="刪除專案" :data-test="`delete-${m.id}`" @click="askDelete(m)"><i class="ico trash"></i></button>
            </td>
          </tr>
          <tr v-if="!list.length" class="flat">
            <td colspan="4" class="px-3 py-6 text-center text-slate-500">還沒有專案，先在上面新增一個。</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 刪除確認 -->
    <div v-if="target" class="fixed inset-0 bg-black/60 flex items-center justify-center z-[60] p-4" data-test="delete-dialog">
      <div class="bg-slate-900 border border-red-700/40 rounded-xl shadow-2xl w-full max-w-md p-5">
        <h3 class="text-lg font-bold text-red-400 mb-3">刪除專案「{{ target.id }}」</h3>
        <div class="bg-red-500/10 border border-red-700/50 rounded-xl p-3 mb-4 text-sm text-red-200">
          <p class="mb-1">會一起刪掉，而且救不回來：</p>
          <ul class="list-disc pl-5 space-y-0.5" data-test="delete-preview">
            <li>{{ preview ? preview.devices : '…' }} 台設備，和它們撈到的所有資料、驗收結果</li>
            <li>{{ preview ? preview.clients : '…' }} 個客戶端，和每一次的比對紀錄、備註</li>
            <li>{{ preview ? preview.users : '…' }} 個指派給這個專案的使用者帳號</li>
            <li>{{ preview ? preview.contacts : '…' }} 位通訊錄聯絡人</li>
            <li>版本標準、UPLINK 核對紀錄、通訊錄</li>
          </ul>
          <p class="mt-2 text-amber-300">正在跑的撈取會被中止。</p>
        </div>
        <label class="block text-sm text-slate-400 mb-1">
          輸入「<span class="font-mono text-red-300">{{ target.id }}</span>」確認：
        </label>
        <input v-model="typed" type="text" class="field w-full font-mono !border-red-600" data-test="delete-typed" @keyup.enter="confirmDelete" />
        <div class="flex justify-end gap-2 mt-4">
          <button class="btn-secondary" data-test="delete-cancel" @click="target = null">取消</button>
          <button
            class="btn-danger"
            :disabled="typed !== target.id || busy"
            data-test="delete-confirm"
            @click="confirmDelete"
          >{{ busy ? '刪除中…' : '確認刪除' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import api from '@/utils/api'
import HelpTip from '@/components/HelpTip.vue'
import { formatTime } from '@/utils/inventory'

const props = defineProps({
  list: { type: Array, required: true },
  selectedId: { type: String, default: '' },
})
// changed：清單要重新載入；created：新建的那一場要被選起來
const emit = defineEmits(['close', 'changed', 'created'])

const draft = ref({ id: '', name: '' })
const created = ref('')
const error = ref('')
const busy = ref(false)

const idProblem = computed(() => {
  const id = draft.value.id.trim()
  if (!id) return ''
  return /^[A-Za-z0-9][A-Za-z0-9._-]{0,49}$/.test(id)
    ? ''
    : 'ID 只能用英文、數字和 - _ .，而且要以英文或數字開頭'
})

const MAX = 3
const full = computed(() => props.list.length >= MAX)

function reason(e, fallback) {
  const detail = e?.response?.data?.detail
  if (Array.isArray(detail)) return detail.map((d) => String(d.msg || '').replace(/^Value error, /, '')).join('；') || fallback
  return detail || fallback
}

async function create() {
  const id = draft.value.id.trim()
  if (!id || idProblem.value || busy.value || full.value) return
  busy.value = true
  error.value = ''
  created.value = ''
  try {
    await api.post('/maintenance', { id, name: draft.value.name.trim() || null })
    draft.value = { id: '', name: '' }
    created.value = id
    emit('created', id)
  } catch (e) {
    error.value = `建立失敗：${reason(e, '請稍後再試')}`
  } finally {
    busy.value = false
  }
}

// ── 刪除 ──
const target = ref(null)
const typed = ref('')
const preview = ref(null)

async function askDelete(m) {
  target.value = m
  typed.value = ''
  preview.value = null
  try {
    const { data } = await api.get(`/maintenance/${encodeURIComponent(m.id)}/delete-preview`)
    if (target.value === m) preview.value = data
  } catch {
    // 數量看不到不擋刪除，畫面上就維持「…」
  }
}

async function confirmDelete() {
  if (!target.value || typed.value !== target.value.id || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.delete(`/maintenance/${encodeURIComponent(target.value.id)}`)
    if (created.value === target.value.id) created.value = ''
    target.value = null
    emit('changed')
  } catch (e) {
    error.value = `刪除失敗：${reason(e, '請稍後再試')}`
    target.value = null
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.field {
  @apply px-3 py-2 bg-slate-900 border border-slate-600 rounded-lg text-slate-50 text-sm focus:outline-none focus:border-cyan-500;
}
.th {
  @apply px-3 py-2;
}
</style>
