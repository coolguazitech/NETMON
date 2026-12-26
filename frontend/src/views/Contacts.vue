<template>
  <div class="px-3 py-3">
    <div class="flex justify-between items-center mb-4">
      <h1 class="text-lg font-semibold text-slate-100">通訊錄</h1>
      <div v-if="maintenanceId" class="flex gap-2">
        <button data-test="export" :class="btn.plain" :disabled="!shown.length" @click="exportCsv">匯出 CSV</button>
        <template v-if="canWrite">
          <button v-if="isRoot" data-test="open-copy" :class="btn.plain" @click="openCopy">從其他歲修複製</button>
          <button data-test="open-import" :class="btn.plain" @click="openImport">匯入 CSV</button>
          <button data-test="add-contact" :class="btn.primary" @click="openContact(null)">新增聯絡人</button>
        </template>
      </div>
    </div>

    <div v-if="!maintenanceId" class="bg-slate-800/60 rounded-xl border border-slate-600/40 p-8 text-center">
      <p class="text-slate-400 text-lg">請先在上方選擇歲修</p>
    </div>

    <template v-else>
      <div
        v-if="notice"
        data-test="notice"
        class="mb-3 flex items-center justify-between rounded-lg border px-3 py-2 text-sm"
        :class="notice.bad ? 'border-red-500/40 bg-red-500/10 text-red-200' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'"
      >
        <span>{{ notice.text }}</span>
        <button class="text-slate-400 hover:text-white" @click="notice = null">關閉</button>
      </div>

      <div class="flex gap-4">
        <!-- 分類 -->
        <div class="w-56 flex-shrink-0">
          <div class="bg-slate-800/60 rounded-xl border border-slate-600/40 overflow-hidden">
            <div class="flex justify-between items-center px-3 py-2 border-b border-slate-700">
              <h3 class="text-xs font-semibold text-slate-400">分類</h3>
              <button v-if="canWrite" data-test="add-category" class="text-cyan-400 hover:text-cyan-300 text-xs" @click="openCategory(null, null)">新增分類</button>
            </div>
            <div class="divide-y divide-slate-700/50 text-sm">
              <div data-test="filter-all" :class="rowClass(filter === null)" @click="filter = null">
                <span class="flex-1">全部</span>
                <span class="text-xs text-slate-500">{{ contacts.length }}</span>
              </div>
              <template v-for="category in categories" :key="category.id">
                <div :data-test="`category-${category.name}`" :class="rowClass(filter === category.id)" @click="filter = category.id">
                  <span class="w-2 h-2 rounded-full mr-2 flex-shrink-0" :style="{ backgroundColor: category.color }"></span>
                  <span class="flex-1 truncate" :title="category.name">{{ category.name }}</span>
                  <span class="text-xs text-slate-500">{{ countIn(category) }}</span>
                  <span v-if="canWrite" class="ml-2 flex gap-1.5 text-xs text-slate-500">
                    <button class="hover:text-cyan-400" title="新增子分類" :data-test="`add-sub-${category.name}`" @click.stop="openCategory(null, category)">＋</button>
                    <button class="hover:text-cyan-400" title="改名或換顏色" :data-test="`edit-category-${category.name}`" @click.stop="openCategory(category, null)">改</button>
                    <button class="hover:text-red-400" title="刪除分類" :data-test="`delete-category-${category.name}`" @click.stop="askDeleteCategory(category)">刪</button>
                  </span>
                </div>
                <div
                  v-for="child in category.children"
                  :key="child.id"
                  :data-test="`category-${category.name}/${child.name}`"
                  :class="[rowClass(filter === child.id), 'pl-7 text-xs']"
                  @click="filter = child.id"
                >
                  <span class="w-1.5 h-1.5 rounded-full mr-2 flex-shrink-0" :style="{ backgroundColor: child.color }"></span>
                  <span class="flex-1 truncate" :title="child.name">{{ child.name }}</span>
                  <span class="text-xs text-slate-500">{{ countIn(child) }}</span>
                  <span v-if="canWrite" class="ml-2 flex gap-1.5 text-xs text-slate-500">
                    <button class="hover:text-cyan-400" title="改名或換顏色" @click.stop="openCategory(child, null)">改</button>
                    <button class="hover:text-red-400" title="刪除分類" @click.stop="askDeleteCategory(child)">刪</button>
                  </span>
                </div>
              </template>
              <div data-test="filter-none" :class="rowClass(filter === NONE)" @click="filter = NONE">
                <span class="flex-1">未分類</span>
                <span class="text-xs text-slate-500">{{ contacts.filter(c => !c.category_id).length }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 聯絡人 -->
        <div class="flex-1 min-w-0">
          <input
            v-model="search"
            data-test="search"
            type="text"
            placeholder="搜尋姓名、分類、角色、部門、公司、電話、手機、分機、備註"
            class="mb-3 w-full px-3 py-1.5 bg-slate-900 border border-slate-600/40 rounded-lg text-slate-200 placeholder-slate-500 text-sm focus:outline-none focus:ring-1 focus:ring-cyan-400"
          />

          <div v-if="canWrite && selected.length" data-test="bulk-bar" class="mb-3 flex items-center gap-3 bg-cyan-500/10 border border-cyan-500/30 rounded-xl px-3 py-2 text-sm">
            <span class="text-cyan-300">已選 {{ selected.length }} 位</span>
            <span class="text-xs text-slate-400">移到</span>
            <select v-model="moveTo" data-test="bulk-target" :class="field" class="!w-auto !py-1">
              <option :value="null">未分類</option>
              <option v-for="option in categoryOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
            </select>
            <button data-test="bulk-move" :class="btn.primary" :disabled="busy" @click="askBulkMove">移動</button>
            <span class="flex-1"></span>
            <button data-test="bulk-delete" :class="btn.danger" :disabled="busy" @click="askBulkDelete">刪除</button>
            <button :class="btn.plain" @click="selected = []">取消選取</button>
          </div>

          <div v-if="loading" class="py-8 text-center text-slate-400 text-sm">載入中…</div>
          <div v-else-if="loadError" data-test="load-error" class="bg-slate-800/60 rounded-xl border border-red-500/40 p-6 text-center text-sm text-red-200">
            {{ loadError }}
            <button :class="btn.plain" class="ml-3" @click="load">再試一次</button>
          </div>
          <div v-else-if="!shown.length" data-test="empty" class="bg-slate-800/60 rounded-xl border border-slate-600/40 p-8 text-center text-sm text-slate-400">
            {{ contacts.length ? '沒有符合的聯絡人' : '這場歲修還沒有聯絡人' }}
            <p v-if="!contacts.length && canWrite" class="mt-2 text-xs text-slate-500">
              可以{{ isRoot ? '從其他歲修複製、' : '' }}匯入 CSV，或一位一位新增。
            </p>
          </div>

          <div v-else class="bg-slate-800/60 rounded-xl border border-slate-600/40 overflow-x-auto">
            <table class="w-full text-sm">
              <thead class="bg-slate-900/50 text-xs text-slate-400 text-left">
                <tr>
                  <th v-if="canWrite" class="px-3 py-2 w-8">
                    <input type="checkbox" data-test="select-all" :checked="allSelected" @change="toggleAll" />
                  </th>
                  <th class="px-3 py-2">姓名</th>
                  <th class="px-3 py-2">分類</th>
                  <th class="px-3 py-2">角色</th>
                  <th class="px-3 py-2">公司／部門</th>
                  <th class="px-3 py-2">電話</th>
                  <th class="px-3 py-2">手機</th>
                  <th v-if="canWrite" class="px-3 py-2 w-20"></th>
                </tr>
              </thead>
              <tbody class="divide-y divide-slate-700/50">
                <tr
                  v-for="contact in shown"
                  :key="contact.id"
                  :data-test="`contact-${contact.name}`"
                  class="align-top hover:bg-slate-700/30"
                  :class="{ 'bg-cyan-500/10': selected.includes(contact.id) }"
                >
                  <td v-if="canWrite" class="px-3 py-2">
                    <input type="checkbox" :data-test="`select-${contact.name}`" :checked="selected.includes(contact.id)" @change="toggle(contact.id)" />
                  </td>
                  <td class="px-3 py-2">
                    <div class="text-white font-medium">{{ contact.name }}</div>
                    <div v-if="contact.notes" class="text-xs text-slate-500 whitespace-pre-line">{{ contact.notes }}</div>
                  </td>
                  <td class="px-3 py-2 text-xs text-slate-400">{{ pathOf(contact.category_id) || '—' }}</td>
                  <td class="px-3 py-2 text-slate-300">{{ contact.title || '—' }}</td>
                  <td class="px-3 py-2 text-slate-300">
                    {{ contact.company || (contact.department ? '' : '—') }}
                    <div v-if="contact.department" class="text-xs text-slate-500">{{ contact.department }}</div>
                  </td>
                  <td class="px-3 py-2 text-cyan-300 whitespace-nowrap">
                    {{ contact.phone || (contact.extension ? '' : '—') }}
                    <span v-if="contact.extension" class="text-xs text-slate-400">分機 {{ contact.extension }}</span>
                  </td>
                  <td class="px-3 py-2 text-cyan-300 whitespace-nowrap">{{ contact.mobile || '—' }}</td>
                  <td v-if="canWrite" class="px-3 py-2 text-xs text-right whitespace-nowrap">
                    <button class="text-slate-400 hover:text-cyan-400 mr-2" :data-test="`edit-${contact.name}`" @click="openContact(contact)">編輯</button>
                    <button class="text-slate-400 hover:text-red-400" :data-test="`delete-${contact.name}`" @click="askDeleteContact(contact)">刪除</button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </template>

    <!-- 聯絡人 -->
    <div v-if="contactForm" :class="overlay" @mousedown.self="contactForm = null">
      <form data-test="contact-dialog" :class="dialog" class="w-[520px]" @submit.prevent="saveContact">
        <h3 class="text-lg font-bold text-white mb-4">{{ contactForm.id ? '編輯聯絡人' : '新增聯絡人' }}</h3>
        <div class="grid grid-cols-2 gap-3">
          <label :class="label">姓名 *
            <input v-model="contactForm.name" data-test="contact-name" maxlength="100" :class="field" />
          </label>
          <label :class="label">分類
            <select v-model="contactForm.category_id" data-test="contact-category" :class="field">
              <option :value="null">未分類</option>
              <option v-for="option in categoryOptions" :key="option.id" :value="option.id">{{ option.label }}</option>
            </select>
          </label>
          <label v-for="item in textFields" :key="item.key" :class="label">{{ item.label }}
            <input v-model="contactForm[item.key]" :data-test="`contact-${item.key}`" :maxlength="item.max" :class="field" />
          </label>
          <label :class="label" class="col-span-2">備註
            <textarea v-model="contactForm.notes" data-test="contact-notes" rows="2" maxlength="1000" :class="field" class="resize-none"></textarea>
          </label>
        </div>
        <p v-if="formError" data-test="form-error" class="mt-3 text-sm text-red-300">{{ formError }}</p>
        <div class="flex justify-end gap-2 mt-4">
          <button type="button" :class="btn.plain" @click="contactForm = null">取消</button>
          <button type="submit" data-test="contact-save" :class="btn.primary" :disabled="busy || !contactForm.name.trim()">儲存</button>
        </div>
      </form>
    </div>

    <!-- 分類 -->
    <div v-if="categoryForm" :class="overlay" @mousedown.self="categoryForm = null">
      <form data-test="category-dialog" :class="dialog" class="w-96" @submit.prevent="saveCategory">
        <h3 class="text-lg font-bold text-white mb-4">
          {{ categoryForm.id ? '修改分類' : categoryForm.parent ? `在「${categoryForm.parent.name}」底下新增子分類` : '新增分類' }}
        </h3>
        <label :class="label">名稱 *
          <input v-model="categoryForm.name" data-test="category-name" maxlength="100" :class="field" />
        </label>
        <div class="mt-3 text-xs text-slate-400">顏色</div>
        <div class="mt-1 flex gap-2 flex-wrap">
          <button
            v-for="color in COLORS"
            :key="color"
            type="button"
            class="w-6 h-6 rounded-full ring-2"
            :class="categoryForm.color === color ? 'ring-white' : 'ring-transparent'"
            :style="{ backgroundColor: color }"
            @click="categoryForm.color = color"
          ></button>
        </div>
        <p v-if="formError" data-test="form-error" class="mt-3 text-sm text-red-300">{{ formError }}</p>
        <div class="flex justify-end gap-2 mt-4">
          <button type="button" :class="btn.plain" @click="categoryForm = null">取消</button>
          <button type="submit" data-test="category-save" :class="btn.primary" :disabled="busy || !categoryForm.name.trim()">儲存</button>
        </div>
      </form>
    </div>

    <!-- 確認 -->
    <div v-if="asking" :class="overlay" @mousedown.self="asking = null">
      <div data-test="confirm-dialog" :class="dialog" class="w-[420px]">
        <h3 class="text-lg font-bold text-white mb-3">{{ asking.title }}</h3>
        <p v-for="line in asking.lines" :key="line" class="text-sm text-slate-300 mb-1">{{ line }}</p>
        <p v-if="formError" data-test="form-error" class="mt-3 text-sm text-red-300">{{ formError }}</p>
        <div class="flex justify-end gap-2 mt-4">
          <button data-test="confirm-cancel" :class="btn.plain" @click="asking = null">取消</button>
          <button data-test="confirm-ok" :class="asking.danger ? btn.danger : btn.primary" :disabled="busy" @click="runAsked">{{ asking.action }}</button>
        </div>
      </div>
    </div>

    <!-- 匯入 -->
    <div v-if="importing" :class="overlay" @mousedown.self="importing = null">
      <div data-test="import-dialog" :class="dialog" class="w-[520px]">
        <h3 class="text-lg font-bold text-white mb-3">匯入 CSV</h3>

        <template v-if="!importing.result">
          <ul class="text-xs text-slate-400 list-disc pl-5 space-y-1 mb-4">
            <li>第一列是欄位名稱：{{ CSV_HEADERS.join('、') }}。只有「姓名」必填。</li>
            <li>這一頁匯出的檔案可以直接匯入；Excel 存的 CSV 也可以。</li>
            <li>已經在通訊錄裡的人（姓名相同，而且手機相同；沒有手機就看電話）會更新，不會變成兩筆。</li>
            <li>檔案裡寫到還沒有的分類會自動建立。</li>
          </ul>
          <input type="file" accept=".csv" data-test="import-file" class="w-full text-sm text-slate-300 file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border-0 file:text-sm file:bg-cyan-600 file:text-white" @change="importing.file = $event.target.files[0] || null" />
          <p v-if="formError" data-test="form-error" class="mt-3 text-sm text-red-300">{{ formError }}</p>
          <div class="flex justify-between mt-4">
            <button data-test="download-template" :class="btn.plain" @click="downloadTemplate">下載範本</button>
            <div class="flex gap-2">
              <button :class="btn.plain" @click="importing = null">取消</button>
              <button data-test="import-submit" :class="btn.primary" :disabled="busy || !importing.file" @click="runImport">{{ busy ? '匯入中…' : '匯入' }}</button>
            </div>
          </div>
        </template>

        <template v-else>
          <p data-test="import-result" class="text-sm text-slate-200">{{ mergeText(importing.result) }}</p>
          <div v-if="importing.result.skipped_total" data-test="import-skipped" class="mt-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-100">
            <p class="mb-1">有 {{ importing.result.skipped_total }} 列沒有匯入：</p>
            <ul class="list-disc pl-5 space-y-0.5">
              <li v-for="item in importing.result.skipped" :key="item.row">第 {{ item.row }} 列：{{ item.reason }}</li>
              <li v-if="importing.result.skipped_total > importing.result.skipped.length">
                …還有 {{ importing.result.skipped_total - importing.result.skipped.length }} 列
              </li>
            </ul>
          </div>
          <div class="flex justify-end mt-4">
            <button data-test="import-done" :class="btn.primary" @click="importing = null">好</button>
          </div>
        </template>
      </div>
    </div>

    <!-- 從其他歲修複製 -->
    <div v-if="copying" :class="overlay" @mousedown.self="copying = null">
      <div data-test="copy-dialog" :class="dialog" class="w-[460px]">
        <h3 class="text-lg font-bold text-white mb-3">從其他歲修複製通訊錄</h3>
        <p v-if="copying.sources === null" class="text-sm text-slate-400">載入中…</p>
        <p v-else-if="!copying.sources.length" data-test="copy-none" class="text-sm text-slate-400">其他歲修都還沒有通訊錄。</p>
        <template v-else>
          <label :class="label">要複製哪一場
            <select v-model="copying.source" data-test="copy-source" :class="field">
              <option v-for="source in copying.sources" :key="source.id" :value="source.id">
                {{ source.name ? `${source.id}（${source.name}）` : source.id }} — {{ source.contacts }} 位
              </option>
            </select>
          </label>
          <p class="mt-3 text-xs text-slate-400">
            聯絡人和分類會一起帶過來。這場已經有的人只會更新，不會重複；原本那場不受影響。
          </p>
        </template>
        <p v-if="formError" data-test="form-error" class="mt-3 text-sm text-red-300">{{ formError }}</p>
        <div class="flex justify-end gap-2 mt-4">
          <button :class="btn.plain" @click="copying = null">取消</button>
          <button v-if="copying.sources?.length" data-test="copy-submit" :class="btn.primary" :disabled="busy" @click="runCopy">{{ busy ? '複製中…' : '複製' }}</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, inject, watch } from 'vue'
import api from '@/utils/api'
import { canWrite, isRoot } from '@/utils/auth'

const NONE = 'none'
const COLORS = ['#22d3ee', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899', '#6366f1', '#14b8a6']
const CSV_HEADERS = ['分類', '子分類', '姓名', '角色', '部門', '公司', '電話', '手機', '分機', '備註']
const CSV_KEYS = ['name', 'title', 'department', 'company', 'phone', 'mobile', 'extension', 'notes']
const textFields = [
  { key: 'title', label: '角色', max: 100 },
  { key: 'company', label: '公司', max: 100 },
  { key: 'department', label: '部門', max: 100 },
  { key: 'phone', label: '電話', max: 50 },
  { key: 'extension', label: '分機', max: 20 },
  { key: 'mobile', label: '手機', max: 50 },
]

const btn = {
  plain: 'px-3 py-1.5 bg-slate-600 hover:bg-slate-500 text-white rounded-lg text-sm transition disabled:opacity-50 disabled:cursor-not-allowed',
  primary: 'px-3 py-1.5 bg-cyan-600 hover:bg-cyan-500 text-white rounded-lg text-sm transition disabled:opacity-50 disabled:cursor-not-allowed',
  danger: 'px-3 py-1.5 bg-red-600 hover:bg-red-500 text-white rounded-lg text-sm transition disabled:opacity-50 disabled:cursor-not-allowed',
}
const field = 'mt-1 w-full px-3 py-2 bg-slate-700 border border-slate-600/40 rounded-lg text-white text-sm focus:outline-none focus:ring-1 focus:ring-cyan-400'
const label = 'block text-xs text-slate-400'
const overlay = 'fixed inset-0 bg-black/60 flex items-center justify-center z-50 p-4'
const dialog = 'bg-slate-800 border border-slate-600/40 rounded-2xl shadow-2xl p-5 max-w-full max-h-[90vh] overflow-y-auto'
const rowClass = (active) => [
  'flex items-center px-3 py-2 cursor-pointer border-l-2 transition',
  active ? 'bg-cyan-500/10 text-cyan-300 border-cyan-400' : 'text-slate-300 hover:bg-slate-700/50 border-transparent',
]

const maintenanceId = inject('maintenanceId')

const categories = ref([])
const contacts = ref([])
const loading = ref(false)
const loadError = ref('')
const busy = ref(false)
const notice = ref(null)
const formError = ref('')

const filter = ref(null)
const search = ref('')
const selected = ref([])
const moveTo = ref(null)

const contactForm = ref(null)
const categoryForm = ref(null)
const asking = ref(null)
const importing = ref(null)
const copying = ref(null)

const base = () => `/contacts/${encodeURIComponent(maintenanceId.value)}`
const reason = (error, fallback) => error?.response?.data?.detail || fallback

// 分類 id → { parent, child, label, ids（自己和子分類）}
const paths = computed(() => {
  const map = new Map()
  for (const category of categories.value) {
    const children = category.children || []
    map.set(category.id, { parent: category.name, child: '', label: category.name, ids: [category.id, ...children.map(c => c.id)] })
    for (const child of children) {
      map.set(child.id, { parent: category.name, child: child.name, label: `${category.name} › ${child.name}`, ids: [child.id] })
    }
  }
  return map
})
const pathOf = (id) => paths.value.get(id)?.label || ''
const categoryOptions = computed(() => [...paths.value].map(([id, path]) => ({ id, label: path.child ? `　${path.child}` : path.parent })))
const countIn = (category) => {
  const ids = paths.value.get(category.id)?.ids || []
  return contacts.value.filter(c => ids.includes(c.category_id)).length
}

const shown = computed(() => {
  let list = contacts.value
  if (filter.value === NONE) {
    list = list.filter(c => !c.category_id)
  } else if (filter.value !== null) {
    const ids = paths.value.get(filter.value)?.ids || []
    list = list.filter(c => ids.includes(c.category_id))
  }
  const words = search.value.trim().toLowerCase()
  if (words) {
    list = list.filter(c =>
      [...CSV_KEYS.map(key => c[key]), pathOf(c.category_id)].some(value => value && String(value).toLowerCase().includes(words)),
    )
  }
  return list
})

const allSelected = computed(() => shown.value.length > 0 && shown.value.every(c => selected.value.includes(c.id)))
const toggle = (id) => {
  selected.value = selected.value.includes(id) ? selected.value.filter(x => x !== id) : [...selected.value, id]
}
const toggleAll = () => {
  const ids = shown.value.map(c => c.id)
  selected.value = allSelected.value
    ? selected.value.filter(id => !ids.includes(id))
    : [...new Set([...selected.value, ...ids])]
}

async function load() {
  if (!maintenanceId.value) return
  loading.value = !contacts.value.length
  loadError.value = ''
  const id = maintenanceId.value
  try {
    const { data } = await api.get(base())
    if (id !== maintenanceId.value) return // 中途切換了歲修
    categories.value = data.categories || []
    contacts.value = data.contacts || []
    if (filter.value !== null && filter.value !== NONE && !paths.value.has(filter.value)) filter.value = null
    selected.value = selected.value.filter(id => contacts.value.some(c => c.id === id))
  } catch (error) {
    if (id !== maintenanceId.value) return
    categories.value = []
    contacts.value = []
    loadError.value = reason(error, '通訊錄載入失敗')
  } finally {
    loading.value = false
  }
}

// 送出一個動作：成功就關視窗、重新載入、顯示結果；失敗把原因留在視窗裡
async function submit(action, close, done) {
  busy.value = true
  formError.value = ''
  try {
    const { data } = await action()
    close?.()
    await load()
    const text = done?.(data)
    if (text) notice.value = { text }
    return data
  } catch (error) {
    formError.value = reason(error, '沒有成功，請再試一次')
    return null
  } finally {
    busy.value = false
  }
}

// ── 聯絡人 ──
function openContact(contact) {
  formError.value = ''
  const blank = { id: null, name: '', notes: '', category_id: typeof filter.value === 'number' ? filter.value : null }
  for (const item of textFields) blank[item.key] = ''
  contactForm.value = contact
    ? Object.fromEntries(Object.keys(blank).map(key => [key, contact[key] ?? (key === 'category_id' || key === 'id' ? null : '')]))
    : blank
}

function saveContact() {
  const { id, ...body } = contactForm.value
  return submit(
    () => (id ? api.put(`${base()}/${id}`, body) : api.post(base(), body)),
    () => { contactForm.value = null },
  )
}

function askDeleteContact(contact) {
  ask({
    title: `刪除「${contact.name}」？`,
    lines: ['刪掉以後沒辦法復原。'],
    action: '刪除', danger: true,
    run: () => submit(() => api.delete(`${base()}/${contact.id}`), closeAsk),
  })
}

function askBulkDelete() {
  const ids = [...selected.value]
  ask({
    title: `刪除選取的 ${ids.length} 位聯絡人？`,
    lines: ['刪掉以後沒辦法復原。'],
    action: `刪除 ${ids.length} 位`, danger: true,
    run: () => submit(
      () => api.post(`${base()}/bulk-delete`, { ids }),
      () => { closeAsk(); selected.value = [] },
      (data) => `已刪除 ${data.deleted} 位聯絡人`,
    ),
  })
}

function askBulkMove() {
  const ids = [...selected.value]
  const target = moveTo.value === null ? '未分類' : pathOf(moveTo.value)
  ask({
    title: `把選取的 ${ids.length} 位移到「${target}」？`,
    lines: [],
    action: '移動',
    run: () => submit(
      () => api.post(`${base()}/bulk-move`, { ids, category_id: moveTo.value }),
      () => { closeAsk(); selected.value = [] },
      (data) => `已把 ${data.moved} 位聯絡人移到「${target}」`,
    ),
  })
}

// ── 分類 ──
function openCategory(category, parent) {
  formError.value = ''
  categoryForm.value = category
    ? { id: category.id, name: category.name, color: category.color, parent: null }
    : { id: null, name: '', color: parent?.color || COLORS[0], parent }
}

function saveCategory() {
  const { id, name, color, parent } = categoryForm.value
  return submit(
    () => (id
      ? api.put(`${base()}/categories/${id}`, { name, color })
      : api.post(`${base()}/categories`, { name, color, parent_id: parent?.id ?? null })),
    () => { categoryForm.value = null },
  )
}

function askDeleteCategory(category) {
  const people = countIn(category)
  const subs = (category.children || []).length
  const lines = []
  if (subs) lines.push(`底下的 ${subs} 個子分類會一起刪掉。`)
  lines.push(people ? `裡面的 ${people} 位聯絡人不會被刪，會變成「未分類」。` : '這個分類裡沒有聯絡人。')
  ask({
    title: `刪除分類「${category.name}」？`,
    lines, action: '刪除分類', danger: true,
    run: () => submit(() => api.delete(`${base()}/categories/${category.id}`), closeAsk),
  })
}

// ── 確認 ──
function ask(question) {
  formError.value = ''
  asking.value = question
}
function closeAsk() {
  asking.value = null
}
function runAsked() {
  return asking.value?.run()
}

// ── 匯入、複製、匯出 ──
const mergeText = (result) => {
  const parts = [`新增 ${result.added} 位`, `更新 ${result.updated} 位`]
  if (result.categories_created) parts.push(`新建 ${result.categories_created} 個分類`)
  return parts.join('、')
}

function openImport() {
  formError.value = ''
  importing.value = { file: null, result: null }
}

async function runImport() {
  const form = new FormData()
  form.append('file', importing.value.file)
  const result = await submit(() => api.post(`${base()}/import-csv`, form))
  if (result && importing.value) importing.value.result = result
}

async function openCopy() {
  formError.value = ''
  copying.value = { sources: null, source: null }
  try {
    const { data } = await api.get(`${base()}/copy-sources`)
    if (!copying.value) return
    copying.value.sources = data
    copying.value.source = data[0]?.id ?? null
  } catch (error) {
    if (!copying.value) return
    copying.value.sources = []
    formError.value = reason(error, '讀不到其他歲修的通訊錄')
  }
}

function runCopy() {
  const source = copying.value.source
  return submit(
    () => api.post(`${base()}/copy-from/${encodeURIComponent(source)}`),
    () => { copying.value = null },
    (data) => `已從「${source}」複製：${mergeText(data)}`,
  )
}

const cell = (value) => {
  const text = value == null ? '' : String(value)
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

function saveCsv(lines, filename) {
  const blob = new Blob(['﻿' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = filename
  link.click()
  URL.revokeObjectURL(link.href)
}

// 匯出現在畫面上看到的這些人；欄位和匯入的一樣，可以直接再匯入
function exportCsv() {
  const lines = [CSV_HEADERS.join(',')]
  for (const contact of shown.value) {
    const path = paths.value.get(contact.category_id) || { parent: '', child: '' }
    lines.push([path.parent, path.child, ...CSV_KEYS.map(key => contact[key])].map(cell).join(','))
  }
  saveCsv(lines, `通訊錄_${maintenanceId.value}.csv`)
}

function downloadTemplate() {
  saveCsv([
    CSV_HEADERS.join(','),
    '廠商,網路組,王小明,工程師,網路部,範例公司,02-12345678,0912-345-678,1234,夜班',
    '廠商,,李大華,專案經理,,範例公司,,0923-456-789,,',
    ',,陳小美,,,,02-87654321,,,沒有分類也可以',
  ], '通訊錄範本.csv')
}

watch(maintenanceId, () => {
  categories.value = []
  contacts.value = []
  selected.value = []
  filter.value = null
  search.value = ''
  notice.value = null
  load()
})
watch(filter, () => { selected.value = [] })

onMounted(load)
</script>
