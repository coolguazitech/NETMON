<template>
  <div
    class="fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4"
    data-test="manager"
    @mousedown.self="$emit('close')"
  >
    <div class="modal-content bg-slate-900 border border-slate-700 rounded-lg w-full max-w-3xl p-5 max-h-[80vh] overflow-auto">
      <div class="flex justify-between items-center mb-4">
        <h3 class="text-lg font-bold text-white">歲修管理</h3>
        <button class="text-slate-400 hover:text-slate-200" data-test="manager-close" @click="$emit('close')">✕</button>
      </div>

      <!-- 新增 -->
      <div class="bg-slate-900/50 rounded-xl p-3 mb-4">
        <h4 class="text-sm font-medium text-slate-300 mb-2">新增歲修</h4>
        <div class="flex gap-2">
          <input
            v-model="draft.id"
            type="text"
            maxlength="50"
            placeholder="歲修 ID（例如 2026Q1）"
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
            class="px-4 py-2 bg-cyan-600 hover:bg-cyan-500 text-white text-sm rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
            :disabled="!draft.id.trim() || !!idProblem || busy"
            data-test="new-submit"
            @click="create"
          >新增</button>
        </div>
        <p v-if="idProblem" class="mt-2 text-xs text-amber-300" data-test="new-id-problem">{{ idProblem }}</p>
        <p v-else class="mt-2 text-xs text-slate-500">ID 只能用英文、數字和 - _ .，建立後不能改。</p>
        <p v-if="created" class="mt-2 text-xs text-emerald-300" data-test="created-hint">
          已建立並選取「{{ created }}」。下一步：到「設備」頁加入設備，再回來把它啟用。
        </p>
      </div>

      <p v-if="error" class="mb-3 text-sm text-red-300" data-test="manager-error">{{ error }}</p>

      <table class="min-w-full text-sm">
        <thead class="bg-slate-900/60">
          <tr>
            <th class="th">歲修 ID</th>
            <th class="th">名稱</th>
            <th class="th">狀態</th>
            <th class="th">已啟用</th>
            <th class="th">建立時間</th>
            <th class="th"></th>
          </tr>
        </thead>
        <tbody class="divide-y divide-slate-700">
          <tr v-for="m in list" :key="m.id" class="hover:bg-slate-700/50 transition" :data-test="`row-${m.id}`">
            <td class="px-3 py-2 font-mono text-cyan-300">
              {{ m.id }}
              <span v-if="m.id === selectedId" class="ml-1 text-xs text-green-400">目前</span>
            </td>
            <td class="px-3 py-2 text-slate-200">{{ m.name || '—' }}</td>
            <td class="px-3 py-2">
              <button
                class="inline-flex items-center gap-2"
                :title="m.is_active ? '按一下暫停：不再自動撈取和 Ping' : '按一下啟用：開始自動撈取和 Ping，並先完整撈一次'"
                :data-test="`toggle-${m.id}`"
                @click="toggle(m)"
              >
                <span class="relative inline-block w-8 h-[18px] rounded-full transition-colors duration-200" :class="m.is_active ? 'bg-green-600' : 'bg-slate-600'">
                  <span class="absolute top-[2px] left-[2px] w-[14px] h-[14px] rounded-full bg-white shadow transition-transform duration-200" :class="m.is_active ? 'translate-x-[14px]' : 'translate-x-0'"></span>
                </span>
                <span class="text-xs" :class="m.is_active ? 'text-green-400' : 'text-slate-400'">{{ m.is_active ? '啟用中' : '已暫停' }}</span>
              </button>
            </td>
            <td class="px-3 py-2 text-xs text-slate-400" :data-test="`active-${m.id}`">{{ duration(m.active_seconds) }}</td>
            <td class="px-3 py-2 text-slate-400 text-xs">{{ formatTime(m.created_at) }}</td>
            <td class="px-3 py-2">
              <button class="text-red-400 hover:text-red-300 text-xs" :data-test="`delete-${m.id}`" @click="askDelete(m)">刪除</button>
            </td>
          </tr>
          <tr v-if="!list.length">
            <td colspan="6" class="px-3 py-6 text-center text-slate-500">還沒有歲修，先在上面新增一個。</td>
          </tr>
        </tbody>
      </table>
      <p class="mt-3 text-xs text-slate-500">
        啟用中才會自動撈取和 Ping；系統不會自己停止，也不會自己刪資料 — 歲修做完請記得暫停。
      </p>
    </div>

    <!-- 刪除確認 -->
    <div v-if="target" class="fixed inset-0 bg-black/60 flex items-center justify-center z-[60] p-4" data-test="delete-dialog">
      <div class="bg-slate-800 border border-red-700/40 rounded-2xl shadow-2xl w-full max-w-md p-5">
        <h3 class="text-lg font-bold text-red-400 mb-3">刪除歲修「{{ target.id }}」</h3>
        <div class="bg-red-900/30 border border-red-700/50 rounded-xl p-3 mb-4 text-sm text-red-200">
          <p class="mb-1">會一起刪掉，而且救不回來：</p>
          <ul class="list-disc pl-5 space-y-0.5" data-test="delete-preview">
            <li>{{ preview ? preview.devices : '…' }} 台設備，和它們撈到的所有資料、驗收結果</li>
            <li>{{ preview ? preview.clients : '…' }} 個客戶端，和每一次的比對紀錄、備註</li>
            <li>{{ preview ? preview.users : '…' }} 個指派給這場歲修的使用者帳號</li>
            <li>{{ preview ? preview.contacts : '…' }} 位通訊錄聯絡人</li>
            <li>版本標準、Uplink 核對紀錄、通訊錄</li>
          </ul>
          <p v-if="target.is_active" class="mt-2 text-amber-300">這場歲修還在啟用中，正在跑的撈取會被中止。</p>
        </div>
        <label class="block text-sm text-slate-400 mb-1">
          輸入「<span class="font-mono text-red-300">{{ target.id }}</span>」確認：
        </label>
        <input v-model="typed" type="text" class="field w-full font-mono !border-red-600" data-test="delete-typed" @keyup.enter="confirmDelete" />
        <div class="flex justify-end gap-2 mt-4">
          <button class="px-4 py-2 bg-slate-700 hover:bg-slate-600 text-white text-sm rounded-lg transition" data-test="delete-cancel" @click="target = null">取消</button>
          <button
            class="px-4 py-2 bg-red-600 hover:bg-red-500 text-white text-sm rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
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
import { formatTime } from '@/utils/inventory'

defineProps({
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

function reason(e, fallback) {
  const detail = e?.response?.data?.detail
  if (Array.isArray(detail)) return detail.map((d) => String(d.msg || '').replace(/^Value error, /, '')).join('；') || fallback
  return detail || fallback
}

/** 1 天 3 小時 / 2 小時 5 分 / 不到 1 分鐘 */
function duration(seconds) {
  const total = Math.floor(seconds || 0)
  if (total < 60) return total > 0 ? '不到 1 分鐘' : '還沒啟用過'
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (days) return hours ? `${days} 天 ${hours} 小時` : `${days} 天`
  if (hours) return minutes ? `${hours} 小時 ${minutes} 分` : `${hours} 小時`
  return `${minutes} 分`
}

async function create() {
  const id = draft.value.id.trim()
  if (!id || idProblem.value || busy.value) return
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

async function toggle(m) {
  error.value = ''
  try {
    await api.patch(`/maintenance/${encodeURIComponent(m.id)}/toggle-active`)
    emit('changed')
  } catch (e) {
    error.value = `${m.is_active ? '暫停' : '啟用'}失敗：${reason(e, '請稍後再試')}`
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
  @apply px-3 py-2 bg-slate-900 border border-slate-600/40 rounded-lg text-white text-sm focus:outline-none focus:ring-1 focus:ring-cyan-400;
}
.th {
  @apply px-3 py-2 text-left text-xs font-medium text-slate-400;
}
</style>
