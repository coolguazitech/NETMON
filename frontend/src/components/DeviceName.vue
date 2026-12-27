<template>
  <!-- 設備名稱：前面標角色；太長就省略中間，滑鼠移上去看全名。
       link：這台在設備清單裡，點名稱在右邊開它的明細（不換頁）；
       用滑鼠選取文字（要複製）不會開 -->
  <span class="dn inline-flex items-center gap-1.5 align-middle" :title="link ? `${name}（點一下看這台設備）` : name">
    <span
      v-if="role"
      class="shrink-0 px-1.5 py-0.5 text-[12px] leading-none rounded-full bg-slate-700/60 text-slate-300"
      data-test="role"
    >{{ role }}</span>
    <a
      v-if="link"
      class="dn-link whitespace-nowrap"
      :href="href"
      data-test="name-link"
      @click.stop.prevent="jump"
    >{{ short }}</a>
    <span v-else class="whitespace-nowrap">{{ short }}</span>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { midEllipsis } from '@/utils/names'
import { OPEN_DEVICE } from '@/utils/events'

const props = defineProps({
  name: { type: String, default: '' },
  role: { type: String, default: null },
  max: { type: Number, default: 30 },
  // 這台在設備清單裡：名稱可以點
  link: { type: Boolean, default: false },
})
const short = computed(() => midEllipsis(props.name, props.max))
const href = computed(() => `/inventory?open=${encodeURIComponent(props.name)}`)

function jump() {
  // 正在選取文字（要複製其中一段）：不要開
  if (String(window.getSelection?.() || '').trim()) return
  window.dispatchEvent(new CustomEvent(OPEN_DEVICE, { detail: props.name }))
}
</script>

<style scoped>
.dn-link { color: inherit; text-decoration: underline dotted; text-decoration-color: var(--action); text-underline-offset: 3px; cursor: pointer; }
.dn-link:hover { color: var(--action); text-decoration-style: solid; }
</style>
