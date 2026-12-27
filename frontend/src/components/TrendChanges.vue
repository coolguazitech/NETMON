<!-- 什麼時候變的：趨勢裡數字有變的那幾次，放在圓環旁邊那一欄 -->
<template>
  <div class="changes" data-test="changes">
    <p class="head">最近變化</p>
    <p v-if="!items.length" class="quiet" data-test="no-changes">這段時間沒有變</p>
    <ul v-else>
      <li v-for="(e, i) in items" :key="i">
        <span class="when">{{ when(e.at) }}</span>
        <!-- 三種狀態都寫：有變的寫「幾個 → 幾個」，沒變的只寫數字並放淡 -->
        <span
          v-for="p in e.parts" :key="p.state" class="part" :class="[p.tone, { same: !p.changed }]"
          :title="p.changed ? `${p.label}：${p.from} 個變成 ${p.to} 個` : `${p.label}：${p.to} 個，沒有變`"
          :data-test="`change-${p.state}`"
        >
          <i class="ico" :class="ICON[p.state]"></i><template v-if="p.changed">{{ p.from }}<span class="arrow">→</span><b>{{ p.to }}</b></template><template v-else>{{ p.to }}</template>
        </span>
      </li>
    </ul>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { trendChanges } from '@/utils/trend'

const props = defineProps({
  points: { type: Array, default: () => [] },
  side: { type: String, required: true },
})
const items = computed(() => trendChanges(props.points, props.side))
// 和全站同一套圖示：叉 = 不通過、三角 = 待確認、勾 = 通過
const ICON = { fail: 'bad', pending: 'warn', pass: 'ok' }

const pad = (n) => String(n).padStart(2, '0')
const date = (iso) => new Date(iso.endsWith('Z') ? iso : `${iso}Z`)
const today = new Date().toDateString()
function when(iso) {
  const d = date(iso), clock = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  return d.toDateString() === today ? clock : `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${clock}`
}
</script>

<style scoped>
.changes { @apply text-[13px]; }
.head { @apply mb-1.5 text-xs text-slate-500; }
.quiet { @apply text-slate-500; }
/* 一次有好幾種狀態在變時會比較長：放不下就折到下一行，不要被卡片切掉 */
li { @apply flex flex-wrap items-baseline gap-x-2.5 py-[3px]; font-variant-numeric: tabular-nums; }
.when, .part { @apply whitespace-nowrap; }
.when { @apply text-slate-500; }
.part { @apply inline-flex items-baseline gap-1; }
.part .ico { align-self: center; }
.part b { @apply font-semibold; }
.part .arrow { @apply opacity-60; }
.part.same { opacity: 0.45; }
.part.bad { color: var(--bad-text); }
.part.ok { color: var(--ok-text); }
.part.warn { color: var(--warn-text); }
</style>
