<template>
  <!-- 驗收趨勢：客戶端、設備各一排，每一格是一次紀錄，格子裡紅 / 黃 / 綠的高度就是不通過 / 待確認 / 通過的比例 -->
  <section class="trend" data-test="trend">
    <div class="flex flex-wrap items-center gap-x-3 gap-y-2 mb-3">
      <h2 class="title">驗收趨勢</h2>
      <span class="key text-emerald-300"><i class="chip ok"></i>通過</span>
      <span class="key text-amber-300"><i class="chip warn"></i>待確認</span>
      <span class="key text-red-300"><i class="chip bad"></i>不通過</span>
      <span class="key text-slate-500"><i class="chip none"></i>沒有資料</span>
      <button v-if="zoom" class="btn-mini ml-auto" title="回到整段時間" data-test="trend-reset" @click="zoom = null">
        {{ full(shown[0].at) }} – {{ full(shown[shown.length - 1].at) }}　✕ 取消放大
      </button>
      <div class="seg" :class="{ 'ml-auto': !zoom }" role="group" aria-label="時間範圍" data-test="trend-range">
        <button
          v-for="r in RANGES"
          :key="r.hours"
          :class="{ on: r.hours === hours }"
          :aria-pressed="r.hours === hours"
          :data-test="'range-' + r.hours"
          @click="$emit('update:hours', r.hours)"
        >{{ r.label }}</button>
      </div>
    </div>

    <p v-if="!shown.length" class="empty" data-test="trend-empty">
      <span class="dash">—</span>
      這段時間還沒有紀錄。系統每 {{ Math.round(intervalSeconds / 60) }} 分鐘記一次。
    </p>

    <template v-else>
      <div class="grid">
        <div class="heads">
          <div v-for="lane in lanes" :key="lane.key" class="head" :data-test="'trend-now-' + lane.key">
            <div class="name">{{ lane.label }}</div>
          </div>
        </div>
        <div
          ref="area" class="area" :style="{ '--grow': grow, '--reach': reach + 'px' }"
          @mousedown.prevent="press" @mousemove="move" @mouseup="release" @mouseleave="leave" @dblclick="zoom = null"
          @touchstart.passive="move" @touchmove.passive="move"
        >
          <div v-for="lane in lanes" :key="lane.key" class="cols" :data-test="'trend-lane-' + lane.key">
            <i v-for="(c, i) in lane.cols" :key="i" class="col" :class="[c.state, { on: at === i }]">
              <b v-if="c.bad" class="bad" :style="{ height: c.bad + '%' }"></b>
              <b v-if="c.warn" class="warn" :style="{ height: c.warn + '%' }"></b>
              <b v-if="c.ok" class="ok" :style="{ height: c.ok + '%' }"></b>
            </i>
          </div>
          <div v-if="band" class="band" :style="{ left: band.left + '%', width: band.width + '%' }" data-test="trend-band"></div>
          <div
            v-if="picked && !band"
            class="tip"
            :style="{ left: picked.side === 'left' ? `${picked.percent}%` : 'auto', right: picked.side === 'right' ? `${100 - picked.percent}%` : 'auto' }"
            data-test="trend-tip"
          >
            <div class="when">{{ full(picked.point.at) }}</div>
            <div>客戶端 <b>{{ count(picked.point, 'client') }}</b>
              <span v-if="picked.point.client_total" class="counts"><span class="text-red-300"><i class="ico bad"></i> {{ picked.point.client_fail }}</span><span class="text-amber-300"><i class="ico warn"></i> {{ picked.point.client_pending }}</span></span></div>
            <div>設備 <b>{{ count(picked.point, 'device') }}</b>
              <span v-if="picked.point.device_total" class="counts"><span class="text-red-300"><i class="ico bad"></i> {{ picked.point.device_fail }}</span><span class="text-amber-300"><i class="ico warn"></i> {{ picked.point.device_pending }}</span></span></div>
          </div>
        </div>
        <div></div>
        <div class="times">
          <span v-for="(l, i) in labels" :key="i">{{ l }}</span>
        </div>
      </div>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  // [{ at, client_rate, client_fail, client_pending, client_total, device_rate, ... }]，由舊到新
  points: { type: Array, default: () => [] },
  hours: { type: Number, default: 6 },
  intervalSeconds: { type: Number, default: 600 },
})
defineEmits(['update:hours'])

const RANGES = [
  { hours: 1, label: '1 小時' }, { hours: 6, label: '6 小時' },
  { hours: 24, label: '24 小時' }, { hours: 0, label: '全部' },
]
// 有不通過或待確認時，那一段再少也要看得到
const MIN_SHARE = 8

const at = ref(null)
const area = ref(null)
// 拖曳選出來的時間區間（毫秒）；null 是整段
const zoom = ref(null)
// 正在拖：起點和目前位置（第幾格）
const drag = ref(null)

const time = (p) => new Date(p.at.endsWith('Z') ? p.at : `${p.at}Z`).getTime()
const pad = (n) => String(n).padStart(2, '0')
const clock = (ms) => { const d = new Date(ms); return `${pad(d.getHours())}:${pad(d.getMinutes())}` }
const day = (ms) => { const d = new Date(ms); return `${pad(d.getMonth() + 1)}/${pad(d.getDate())}` }
const full = (iso) => { const ms = time({ at: iso }); return `${day(ms)} ${clock(ms)}` }

const shown = computed(() => {
  if (!zoom.value) return props.points
  return props.points.filter((p) => time(p) >= zoom.value.start && time(p) <= zoom.value.end)
})
// 換了時間範圍就回到整段；選的那一段已經滾出範圍時也是
watch(() => props.hours, () => { zoom.value = null })
watch(shown, (list) => { if (zoom.value && list.length < 2) zoom.value = null })

const passed = (p, side) => p[`${side}_total`] - p[`${side}_fail`] - p[`${side}_pending`]
const count = (p, side) => (p[`${side}_total`] ? `${passed(p, side)} / ${p[`${side}_total`]} 通過` : '—')

function column(p, side) {
  const total = p[`${side}_total`]
  if (!total) return { state: 'none', bad: 0, warn: 0, ok: 0 }
  const share = (n) => (n ? Math.max(MIN_SHARE, (n / total) * 100) : 0)
  const bad = share(p[`${side}_fail`]), warn = share(p[`${side}_pending`])
  return {
    state: p[`${side}_fail`] ? 'has-bad' : p[`${side}_pending`] ? 'has-warn' : 'all-ok',
    bad, warn, ok: Math.max(0, 100 - bad - warn),
  }
}
const lane = (key, label) => ({ key, label, cols: shown.value.map((p) => column(p, key)) })
const lanes = computed(() => (shown.value.length ? [lane('client', '客戶端'), lane('device', '設備')] : []))

const labels = computed(() => {
  const list = shown.value
  if (!list.length) return []
  const long = time(list[list.length - 1]) - time(list[0]) > 24 * 3600 * 1000
  const text = (p) => (long ? full(p.at) : clock(time(p)))
  if (list.length < 3) return [...new Set(list.map(text))]
  return [text(list[0]), text(list[Math.floor((list.length - 1) / 2)]), text(list[list.length - 1])]
})

// 滑到的那一格放大：格子再窄，放大後也要有這麼寬才看得清顏色怎麼分
const LENS_WIDTH = 34
const grow = ref(1.4)
const reach = ref(0)   // 放大後往旁邊多佔的寬度，提示框要讓開
function measure(box) {
  const width = box.width / Math.max(1, shown.value.length)
  grow.value = Math.max(1.4, Math.min(16, LENS_WIDTH / Math.max(1, width)))
  reach.value = Math.round((width * (grow.value - 1)) / 2)
}

// 指標在第幾格
function indexAt(event) {
  const box = area.value?.getBoundingClientRect()
  const pointer = event.touches?.[0] || event
  if (!box?.width) return null
  measure(box)
  const share = (pointer.clientX - box.left) / box.width
  return Math.max(0, Math.min(shown.value.length - 1, Math.floor(share * shown.value.length)))
}
function press(event) {
  const i = indexAt(event)
  if (i !== null && shown.value.length > 2) drag.value = { from: i, to: i }
}
function move(event) {
  const i = indexAt(event)
  if (i === null) return
  if (drag.value) drag.value = { ...drag.value, to: i }
  at.value = i
}
function release() {
  const d = drag.value
  drag.value = null
  if (!d || d.from === d.to) return
  const low = Math.min(d.from, d.to), high = Math.max(d.from, d.to)
  zoom.value = { start: time(shown.value[low]), end: time(shown.value[high]) }
  at.value = null
}
function leave() {
  at.value = null
  drag.value = null
}
const band = computed(() => {
  const d = drag.value
  if (!d || d.from === d.to) return null
  const n = shown.value.length, low = Math.min(d.from, d.to), high = Math.max(d.from, d.to)
  return { left: (low / n) * 100, width: ((high - low + 1) / n) * 100 }
})
const picked = computed(() => {
  const point = shown.value[at.value]
  if (at.value === null || !point) return null
  const percent = ((at.value + 0.5) / shown.value.length) * 100
  return { point, percent, side: percent > 55 ? 'right' : 'left' }
})
</script>

<style scoped>
/* 一整條橫的時間軸：高度就是內容的高度，不撐、不留白 */
.trend { @apply bg-slate-900 rounded-2xl border border-slate-700 flex flex-col; padding: 18px; }
.title { @apply text-base font-semibold text-slate-100; }
.key { @apply inline-flex items-center gap-1.5 text-xs; }
.chip { @apply inline-block w-2.5 h-2.5 rounded-sm; }
.chip.ok, .col .ok { background: var(--ok); }
.chip.warn, .col .warn { background: var(--warn); }
.chip.bad, .col .bad { background: var(--bad); }
.chip.none { background: var(--line); }
.empty { @apply py-10 text-center text-sm text-slate-500; }
.dash { @apply block text-2xl text-slate-400 mb-1; }

.grid { display: grid; grid-template-columns: 3.5rem 1fr; grid-template-rows: auto auto; column-gap: 12px; }
/* 每一排矮一點，兩排一起放在中間 */
.heads, .area { display: flex; flex-direction: column; gap: 12px; }
.head { flex: none; height: 60px; display: grid; grid-template-columns: auto 1fr; align-content: center; align-items: baseline; column-gap: 8px; row-gap: 2px; }
.head .name { @apply text-sm text-slate-300; }
.area { position: relative; cursor: crosshair; user-select: none; -webkit-user-select: none; }
.cols { @apply flex; gap: 2px; flex: none; height: 60px; }
.col { @apply flex-1 flex flex-col rounded-sm overflow-hidden; min-width: 1px; }
.col.none { background: var(--line); opacity: 0.5; }
.col b { display: block; width: 100%; flex: none; transition: height 0.3s cubic-bezier(0.22, 1, 0.36, 1); }
/* 整排從下面長出來 */
.cols { animation: cols-in 0.35s cubic-bezier(0.22, 1, 0.36, 1) both; transform-origin: bottom; }
@keyframes cols-in { from { transform: scaleY(0.2); opacity: 0; } }
/* 通過的部分淡一點：整片綠太滿，有問題的那一段才要搶眼 */
.col .ok { opacity: 0.38; }
.chip.ok { opacity: 0.6; }
/* 滑到的那一格浮起來放大：底色補實，才不會透出後面的格子 */
.col { transition: transform 0.18s cubic-bezier(0.22, 1, 0.36, 1), box-shadow 0.18s; }
.col.on {
  position: relative; z-index: 5; background: #0f172a;
  transform: scale(var(--grow, 1.4), 1.16);  /* 再高就會疊到另一排 */
  box-shadow: 0 0 0 1px var(--ink), 0 6px 18px rgb(0 0 0 / 0.55);
}
.col.on.none { opacity: 1; background: var(--line); }
/* 放大的那一格用原色：平常通過的部分是淡的，放大了要看得清楚 */
.col.on .ok { opacity: 1; }
.col.on { filter: brightness(1.15) saturate(1.15); }
@media (prefers-reduced-motion: reduce) { .col { transition: none; } }
.band {
  position: absolute; top: 0; bottom: 0; pointer-events: none;
  background: color-mix(in srgb, var(--action) 22%, transparent);
  outline: 1px solid var(--action);
}
.tip {
  @apply absolute top-1 z-10 px-2.5 py-1.5 rounded-lg border border-slate-600 bg-slate-900 text-xs text-slate-300 shadow-md whitespace-nowrap pointer-events-none;
  margin: 0 calc(var(--reach, 0px) + 10px);
  font-variant-numeric: tabular-nums;
}
.tip .counts { @apply inline-flex gap-2.5 ml-3; }
.tip .when { @apply text-slate-500 mb-0.5; }
.tip b { @apply text-slate-100; }
.times { @apply flex justify-between mt-1 text-[12px] text-slate-500; font-variant-numeric: tabular-nums; }
</style>
