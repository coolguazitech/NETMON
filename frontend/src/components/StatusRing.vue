<template>
  <!-- 分段圓環：每一段是一種狀態的數量；沒有資料時只畫底環，中間是破折號 -->
  <svg :width="size" :height="size" viewBox="0 0 100 100" role="img" :aria-label="label" class="status-ring shrink-0">
    <circle cx="50" cy="50" :r="R" fill="none" stroke="var(--grid)" :stroke-width="WIDTH" />
    <circle
      v-for="arc in arcs"
      :key="arc.key"
      cx="50" cy="50" :r="R" fill="none"
      :stroke="arc.color" :stroke-width="WIDTH"
      :stroke-dasharray="arc.dash" :stroke-dashoffset="arc.offset"
      transform="rotate(-90 50 50)" class="arc"
    />
    <text x="50" y="50" text-anchor="middle" dominant-baseline="central" class="ring-text" :class="{ big: bigText }" :fill="textColor">{{ text }}</text>
  </svg>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  // [{ key, value, color }]
  segments: { type: Array, default: () => [] },
  text: { type: String, default: '—' },
  textColor: { type: String, default: 'var(--ink)' },
  label: { type: String, default: '' },
  size: { type: Number, default: 104 },
  // 小顆的圓環：字放大、環變細一點，縮小後才看得清楚
  bigText: { type: Boolean, default: false },
})

const R = 40
const WIDTH = 11
const LENGTH = 2 * Math.PI * R
const GAP = 2

const arcs = computed(() => {
  const shown = props.segments.filter((s) => s.value > 0)
  const total = shown.reduce((sum, s) => sum + s.value, 0)
  if (!total) return []
  const gap = shown.length > 1 ? GAP : 0
  let start = 0
  return shown.map((s) => {
    const span = (s.value / total) * LENGTH
    const arc = {
      key: s.key, color: s.color,
      dash: `${Math.max(span - gap, 0.5)} ${LENGTH}`,
      offset: -start,
    }
    start += span
    return arc
  })
})
</script>

<style scoped>
/* 數量變了，弧線滑到新的長度；第一次出現時從 0 畫出來 */
.arc { transition: stroke-dasharray 0.5s cubic-bezier(0.22, 1, 0.36, 1), stroke-dashoffset 0.5s cubic-bezier(0.22, 1, 0.36, 1); animation: arc-in 0.6s cubic-bezier(0.22, 1, 0.36, 1) both; }
@keyframes arc-in { from { stroke-dasharray: 0 252; } }
/* 滑過去整顆彈出來一點、環變粗、帶一圈光 */
.status-ring { overflow: visible; transition: transform 0.28s cubic-bezier(0.34, 1.56, 0.64, 1), filter 0.28s; }
.status-ring:hover { transform: scale(1.09); filter: drop-shadow(0 0 10px rgb(45 212 191 / 0.35)) brightness(1.12); }
.status-ring .arc { transition: stroke-dasharray 0.5s cubic-bezier(0.22, 1, 0.36, 1), stroke-dashoffset 0.5s cubic-bezier(0.22, 1, 0.36, 1), stroke-width 0.28s cubic-bezier(0.34, 1.56, 0.64, 1); }
.status-ring:hover .arc { stroke-width: 13.5; }
@media (prefers-reduced-motion: reduce) { .status-ring, .status-ring .arc { transition: none; } }
.ring-text {
  font-size: 19px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.ring-text.big { font-size: 21px; letter-spacing: -0.03em; }
</style>
