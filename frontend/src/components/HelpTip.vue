<!-- 說明收在一個問號裡：滑過去或點一下才出現，平常不佔版面 -->
<template>
  <span ref="root" class="help" @mouseenter="show" @mouseleave="open = false" @click.stop="show">
    <button
      type="button" class="help-mark" :class="{ on: open }" aria-label="說明" :aria-expanded="open"
      data-test="help" @blur="open = false" @keydown.esc="open = false"
    >?</button>
    <!-- 掛到 body：留在原地會被會捲動的面板裁掉 -->
    <teleport to="body">
      <span v-if="open" class="pop" role="tooltip" data-test="help-text" :style="place"><slot /></span>
    </teleport>
  </span>
</template>

<script setup>
import { onUnmounted, ref } from 'vue'

const WIDTH = 320
const open = ref(false)
const root = ref(null)
const place = ref({})

function show() {
  const box = root.value?.getBoundingClientRect?.()
  if (box) {
    const width = Math.min(WIDTH, window.innerWidth - 16)
    const left = Math.max(8, Math.min(box.left, window.innerWidth - width - 8))
    // 下面放不下就往上開
    const below = window.innerHeight - box.bottom
    place.value = below < 180 && box.top > below
      ? { left: `${left}px`, bottom: `${window.innerHeight - box.top + 8}px`, width: `${width}px` }
      : { left: `${left}px`, top: `${box.bottom + 8}px`, width: `${width}px` }
  }
  open.value = true
}
// 頁面一捲動，說明就不在問號旁邊了：收起來
const close = () => { open.value = false }
window.addEventListener('scroll', close, true)
onUnmounted(() => window.removeEventListener('scroll', close, true))
</script>

<style scoped>
.help { @apply relative inline-flex items-center align-middle; }
.pop {
  @apply fixed z-[80] px-3.5 py-2.5 rounded-lg border border-slate-600 bg-slate-900 text-[13px] leading-5 font-normal text-slate-300 shadow-xl;
}
</style>
