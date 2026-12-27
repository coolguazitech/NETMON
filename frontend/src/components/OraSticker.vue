<!-- 一張 Ora 貼圖：臉部特寫，右上角一朵小對話雲寫牠在說什麼（光看臉分不太出表情） -->
<template>
  <span class="sticker" :title="emoji.label">
    <Mascot face :size="size" :mood="emoji.mood" />
    <span class="say">{{ emoji.say }}</span>
  </span>
</template>

<script setup>
import Mascot from '@/components/Mascot.vue'

defineProps({
  emoji: { type: Object, required: true },
  size: { type: Number, default: 40 },
})
</script>

<style scoped>
/* 雲小小的掛在臉的右上角，壓到一點角；臉還是主角 */
.sticker { @apply inline-flex items-start align-middle; padding-top: 5px; }
.say {
  @apply relative px-1.5 py-px rounded-md text-[10px] leading-[14px] font-semibold whitespace-nowrap;
  color: #1c2637; background: #e6ecf5; margin: -5px 0 0 -9px; box-shadow: 0 1px 2px rgb(0 0 0 / 0.35);
}
/* 小尾巴，朝左下指向臉 */
.say::before {
  content: ''; position: absolute; left: 3px; bottom: -2.500px; width: 6px; height: 6px;
  background: inherit; transform: rotate(45deg); border-radius: 1px;
}
</style>
