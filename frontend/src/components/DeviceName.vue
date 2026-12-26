<template>
  <!-- 設備名稱：前面標角色；太長就省略中間，滑鼠移上去看全名 -->
  <span class="inline-flex items-center gap-1.5 align-middle" :title="name">
    <span
      v-if="role"
      class="shrink-0 px-1.5 py-0.5 text-[10px] leading-none rounded bg-slate-700/60 text-slate-300"
      data-test="role"
    >{{ role }}</span>
    <span class="whitespace-nowrap">{{ short }}</span>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { midEllipsis } from '@/utils/names'

const props = defineProps({
  name: { type: String, default: '' },
  role: { type: String, default: null },
  max: { type: Number, default: 30 },
})
const short = computed(() => midEllipsis(props.name, props.max))
</script>
