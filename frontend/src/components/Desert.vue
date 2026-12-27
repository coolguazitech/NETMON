<!-- 背景：方塊畫風的沙漠，霧藍色的天（配深色介面）。dim = 墊在資料頁後面，只留底部淡淡的沙丘 -->
<template>
  <div class="desert" :class="{ dim }" aria-hidden="true" data-test="desert"></div>
</template>

<script setup>
defineProps({ dim: { type: Boolean, default: false } })
</script>

<style scoped>
.desert {
  position: fixed; inset: 0; z-index: -1; pointer-events: none;
  background: url('@/assets/desert.svg') center bottom / cover no-repeat;
  image-rendering: pixelated;
}
/* 資料頁：只留最底下一條淡淡的沙丘，沒有太陽、工廠、仙人掌，不搶畫面 */
.desert.dim {
  background-image: url('@/assets/desert-plain.svg');
  opacity: 0.28;
  -webkit-mask-image: linear-gradient(to top, #000 0, #000 8%, transparent 30%);
  mask-image: linear-gradient(to top, #000 0, #000 8%, transparent 30%);
}
</style>
