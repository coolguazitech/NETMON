<template>
  <!-- 迷你折線：只看走勢；沒有資料時是一個破折號 -->
  <span v-if="!path" class="text-slate-500" :title="title">—</span>
  <svg v-else :width="stretch ? '100%' : width" :height="height" :viewBox="`0 0 ${width} ${height}`" :preserveAspectRatio="stretch ? 'none' : undefined" role="img" :aria-label="title" :class="stretch ? 'block' : 'inline-block align-middle'">
    <title>{{ title }}</title>
    <path v-if="fill" :d="area" :fill="color" fill-opacity="0.14" stroke="none" />
    <path :d="path" fill="none" :stroke="color" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" />
    <circle v-if="!stretch" :cx="end.x" :cy="end.y" r="2" :fill="color" />
  </svg>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  // 由舊到新的數值；null 是那一次沒有資料
  values: { type: Array, default: () => [] },
  color: { type: String, default: 'var(--action)' },
  title: { type: String, default: '' },
  width: { type: Number, default: 72 },
  height: { type: Number, default: 22 },
  // 線底下鋪一層淡色，放大時比較看得出起伏
  fill: { type: Boolean, default: false },
  // 寬度跟著容器拉滿（線會被橫向拉開，尾端的圓點就不畫）
  stretch: { type: Boolean, default: false },
})

const marks = computed(() => {
  const known = props.values.filter((v) => v !== null && v !== undefined)
  if (known.length < 2) return []
  const low = Math.min(...known), high = Math.max(...known)
  const range = high - low || 1
  const last = props.values.length - 1
  return props.values.map((v, i) => (v === null || v === undefined ? null : {
    x: 2 + (i / last) * (props.width - 4),
    // 全部一樣時畫在中間
    y: high === low ? props.height / 2 : 2 + (1 - (v - low) / range) * (props.height - 4),
  }))
})
const path = computed(() => {
  let d = '', pen = false
  for (const m of marks.value) {
    if (!m) { pen = false; continue }
    d += `${pen ? 'L' : 'M'}${m.x.toFixed(1)} ${m.y.toFixed(1)} `
    pen = true
  }
  return d.trim()
})
const area = computed(() => {
  const known = marks.value.filter(Boolean)
  if (!path.value || !known.length) return ''
  const base = props.height - 1
  return `${path.value} L${known[known.length - 1].x.toFixed(1)} ${base} L${known[0].x.toFixed(1)} ${base} Z`
})
const end = computed(() => [...marks.value].reverse().find(Boolean) || { x: 0, y: 0 })
</script>
