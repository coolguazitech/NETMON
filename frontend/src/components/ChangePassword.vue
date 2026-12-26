<template>
  <div
    class="fixed inset-0 bg-black/70 flex items-center justify-center z-[70] p-4"
    data-test="change-password"
    @mousedown.self="!forced && $emit('close')"
  >
    <form
      class="bg-slate-800 border border-slate-600/40 rounded-2xl shadow-2xl w-full max-w-sm p-5"
      @submit.prevent="submit"
    >
      <h3 class="text-lg font-bold text-white mb-1">變更密碼</h3>
      <p v-if="forced" class="mb-3 text-sm text-amber-300" data-test="forced-note">
        你還在用出廠的預設密碼。請先換成自己的密碼才能繼續使用。
      </p>
      <p v-else class="mb-3 text-xs text-slate-400">改完後，其他裝置上的登入會失效，要用新密碼重新登入。</p>

      <label class="label">目前的密碼</label>
      <input v-model="current" type="password" autocomplete="current-password" class="field" data-test="current-password" />
      <label class="label">新密碼（至少 8 個字元）</label>
      <input v-model="next" type="password" autocomplete="new-password" class="field" data-test="new-password" />
      <label class="label">再輸入一次新密碼</label>
      <input v-model="again" type="password" autocomplete="new-password" class="field" data-test="new-password-again" />

      <p v-if="problem" class="mt-2 text-xs text-amber-300" data-test="password-problem">{{ problem }}</p>
      <p v-if="error" class="mt-2 text-sm text-red-300" data-test="password-error">{{ error }}</p>
      <p v-if="done" class="mt-2 text-sm text-emerald-300" data-test="password-done">密碼已變更。</p>

      <div class="flex justify-end gap-2 mt-4">
        <button
          v-if="!forced"
          type="button"
          class="px-4 py-2 bg-slate-700 hover:bg-slate-600 text-white text-sm rounded-lg transition"
          data-test="password-cancel"
          @click="$emit('close')"
        >{{ done ? '關閉' : '取消' }}</button>
        <button
          v-if="!done"
          type="submit"
          class="px-4 py-2 bg-cyan-600 hover:bg-cyan-500 text-white text-sm rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
          :disabled="!ready || saving"
          data-test="password-submit"
        >{{ saving ? '變更中…' : '變更密碼' }}</button>
      </div>
    </form>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { changePassword } from '@/utils/auth'

defineProps({
  // 不能關掉也不能取消：改完才放行
  forced: { type: Boolean, default: false },
})
defineEmits(['close'])

const current = ref('')
const next = ref('')
const again = ref('')
const error = ref('')
const saving = ref(false)
const done = ref(false)

const problem = computed(() => {
  if (!next.value) return ''
  if (next.value.length < 8) return '新密碼至少要 8 個字元'
  if (next.value === current.value) return '新密碼不能和目前的一樣'
  if (again.value && again.value !== next.value) return '兩次輸入的新密碼不一樣'
  return ''
})
const ready = computed(
  () => !!current.value && !!next.value && again.value === next.value && !problem.value,
)

async function submit() {
  if (!ready.value || saving.value) return
  saving.value = true
  error.value = ''
  const result = await changePassword(current.value, next.value)
  saving.value = false
  if (!result.ok) {
    error.value = result.error || '變更失敗'
    return
  }
  // 被要求改密碼的人：改完這個視窗會自己消失（must_change_password 變成 false）
  done.value = true
  current.value = next.value = again.value = ''
}
</script>

<style scoped>
.label {
  @apply block text-sm text-slate-400 mb-1 mt-3;
}
.field {
  @apply w-full px-3 py-2 bg-slate-900 border border-slate-600/40 rounded-lg text-white text-sm focus:outline-none focus:ring-1 focus:ring-cyan-400;
}
</style>
