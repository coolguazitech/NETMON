<!-- 只在模擬模式出現：提醒現在看到的是模擬資料。 -->
<template>
  <span
    v-if="state?.enabled"
    class="px-1.5 py-0.5 rounded text-xs bg-amber-500/15 text-amber-300 border border-amber-500/30"
    title="現在的設備與客戶端都是模擬出來的"
    data-test="mock-phase"
  >模擬資料</span>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import api from '@/utils/api'

const state = ref(null)

onMounted(async () => {
  try {
    state.value = (await api.get('/settings/mock'))?.data ?? null
  } catch {
    state.value = null  // 讀不到就當成不是模擬模式，不顯示
  }
})
</script>
