<!-- 一段文字，裡面的 Ora 表情代號畫成貼圖 -->
<template>
  <span class="ora-text"><template v-for="(part, i) in parts" :key="i"><OraSticker
    v-if="part.emoji" :emoji="part.emoji" :size="size" class="ora-emoji" :data-test="'ora-emoji-' + (part.emoji.mood || 'calm')" :data-mood="part.emoji.mood || null"
  /><template v-else>{{ part.text }}</template></template></span>
</template>

<script setup>
import { computed } from 'vue'
import OraSticker from '@/components/OraSticker.vue'
import { splitOra } from '@/utils/oraEmoji'

const props = defineProps({ text: { type: String, default: '' }, size: { type: Number, default: 44 } })
const parts = computed(() => splitOra(props.text))
</script>

<style scoped>
.ora-emoji { margin: 2px 6px 2px 2px; }
</style>
