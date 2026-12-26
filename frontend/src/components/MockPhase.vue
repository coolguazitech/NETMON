<!-- 只在模擬模式出現：讓模擬資料演「歲修前」或「歲修後」。 -->
<template>
  <div v-if="state?.enabled" class="flex items-center gap-1.5 text-xs" data-test="mock-phase">
    <span class="px-1.5 py-0.5 rounded bg-amber-600/25 text-amber-300" title="現在的設備與客戶端都是模擬出來的">模擬資料</span>
    <div class="flex rounded-lg overflow-hidden border border-slate-600/50">
      <button
        v-for="option in OPTIONS"
        :key="option.phase"
        type="button"
        class="px-2 py-1 transition disabled:cursor-not-allowed"
        :class="state.phase === option.phase ? 'bg-cyan-600 text-white' : 'bg-slate-800 text-slate-400 hover:text-white'"
        :disabled="!state.can_switch || busy"
        :title="state.can_switch ? option.hint : '只有管理員可以切換'"
        :data-test="'mock-' + option.phase"
        @click="choose(option.phase)"
      >{{ option.label }}</button>
    </div>
    <span v-if="note" class="text-amber-300" data-test="mock-note">{{ note }}</span>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import api from '@/utils/api'

const OPTIONS = [
  { phase: 'before', label: '歲修前', hint: '所有客戶端都在原本的位置' },
  { phase: 'after', label: '歲修後', hint: '每台設備：一個客戶端消失，兩個換了位置（不影響驗收）' },
]

const COOLDOWN_MS = 1500

const state = ref(null)
const busy = ref(false)
const note = ref('')

async function choose(phase) {
  if (busy.value || !state.value?.can_switch || state.value.phase === phase) return
  busy.value = true
  note.value = ''
  try {
    state.value = (await api.put('/settings/mock', { phase })).data
    note.value = '已切換。到「設備」頁按「撈取全部」後，這裡才會看到變化。'
  } catch (e) {
    const detail = e?.response?.data?.detail
    note.value = typeof detail === 'string' ? detail : '沒有切換成功，請再試一次。'
  } finally {
    // 切完稍等一下才能再切，免得連點來回切
    setTimeout(() => { busy.value = false }, COOLDOWN_MS)
  }
}

onMounted(async () => {
  try {
    state.value = (await api.get('/settings/mock'))?.data ?? null
  } catch {
    state.value = null  // 讀不到就當成不是模擬模式，不顯示
  }
})
</script>
