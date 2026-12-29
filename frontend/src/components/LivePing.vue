<!-- Ping 一下：點一次只 Ping 這個位址一次，結果排成一排燈號（舊 → 新）。
     點完要等 10 秒才能再點，不會自己一直打。只是給人看的：不存、不影響驗收判定。 -->
<template>
  <span class="live-ping" data-test="live-ping">
    <button
      class="inline-flex items-center gap-1.5 px-3.5 py-[5px] text-[13px] leading-5 font-medium rounded-lg ring-1 ring-inset transition-colors text-slate-100 ring-slate-500 hover:bg-slate-700/70 disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-transparent"
      :disabled="busy || wait > 0"
      :title="wait > 0 ? `${wait} 秒後可以再 Ping` : '現在 Ping 一次（只是看，不影響驗收）。點完要等 10 秒才能再點'"
      data-test="live-ping-toggle"
      @click.stop="once"
    >
      <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M1.500 8h3l1.500-4 3 8 1.500-4h4" /></svg>
      {{ busy ? 'Ping 中…' : wait > 0 ? `Ping 一下（${wait}）` : 'Ping 一下' }}
    </button>
    <span v-if="lights.length" class="inline-flex items-center gap-1 ml-2 text-xs" data-test="live-ping-lights">
      <i v-for="(p, i) in lights" :key="i" class="dot ping-light" :class="p.ping" :title="p.at" />
      <span :class="TONE[last]">{{ WORD[last] }}</span>
    </span>
  </span>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import api from '@/utils/api'

const props = defineProps({
  // POST 這個網址會 Ping 一次，回 { ping: 'ok' | 'fail' | 'none' }
  url: { type: String, required: true },
})

const COOLDOWN = 10
const KEEP = 18
const WORD = { ok: '通', fail: '不通', none: '沒有結果' }
const TONE = { ok: 'text-emerald-300', fail: 'text-red-300', none: 'text-slate-500' }

const busy = ref(false)
const wait = ref(0)
const lights = ref([])
const last = computed(() => lights.value[lights.value.length - 1]?.ping)
let timer = null
let round = 0

function cool() {
  clearInterval(timer)
  wait.value = COOLDOWN
  timer = setInterval(() => {
    wait.value -= 1
    if (wait.value <= 0) { clearInterval(timer); timer = null }
  }, 1000)
}
async function once() {
  if (busy.value || wait.value > 0) return
  const mine = round
  busy.value = true
  cool()
  let ping = 'none'
  try {
    ping = (await api.post(props.url)).data?.ping || 'none'
  } catch { /* Ping 不了就記成沒有結果 */ }
  if (mine !== round) return  // 已經換了對象
  busy.value = false
  lights.value = [...lights.value, { ping, at: new Date().toLocaleTimeString() }].slice(-KEEP)
}
function reset() {
  round += 1
  clearInterval(timer)
  timer = null
  busy.value = false
  wait.value = 0
}
// 換了一個對象：燈號清掉，可以馬上再點
watch(() => props.url, () => { reset(); lights.value = [] })
onUnmounted(reset)
</script>
