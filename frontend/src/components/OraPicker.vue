<!-- 選一個 Ora 表情：按了把代號交給外面，由外面接到正在寫的文字後面 -->
<template>
  <span class="ora-picker" data-test="ora-picker">
    <button
      v-for="e in ORA_EMOJI" :key="e.code" type="button" :title="e.label" :aria-label="'Ora ' + e.label"
      :data-test="'ora-pick-' + (e.mood || 'calm')" @click.stop="$emit('pick', e.code)"
    ><OraSticker :emoji="e" :size="34" /></button>
  </span>
</template>

<script setup>
import OraSticker from '@/components/OraSticker.vue'
import { ORA_EMOJI } from '@/utils/oraEmoji'

defineEmits(['pick'])
</script>

<style scoped>
.ora-picker { @apply inline-flex flex-wrap items-center gap-1.5; }
.ora-picker button { @apply p-1 pr-1.5 rounded-xl opacity-85 transition; }
.ora-picker button:hover { @apply opacity-100 bg-slate-700; transform: translateY(-1px); }
</style>
