<template>
  <form class="space-y-3" @submit.prevent="submit">
    <div>
      <label class="form-label">廠區</label>
      <select v-model="tenantGroup" required class="form-select" data-test="fab-select">
        <option value="" disabled>請選擇廠區</option>
        <option v-for="f in FABS" :key="f" :value="f">{{ f }}</option>
      </select>
      <p v-if="fab && tenantGroup !== fab" class="mt-1 text-xs text-amber-300">
        這會把整個專案的廠區從 {{ fab }} 改成 {{ tenantGroup }}（一次專案只有一個廠區）。
      </p>
    </div>

    <div>
      <label class="form-label">設備 IP 清單<HelpTip class="ml-2">維修前現有的設備和維修後的設備都放進來（重複的會自動去掉）。只要 IP 就好，不需要填名稱或廠牌。</HelpTip></label>
      <textarea
        v-model="text"
        rows="8"
        class="form-input font-mono"
        placeholder="每行一個 IP，或用空白、逗號分隔&#10;10.1.1.1&#10;10.1.1.2"
        data-test="ip-text"
      ></textarea>
      <p v-if="ipCount" class="mt-1 text-xs text-slate-500">目前看起來有 {{ ipCount }} 個。</p>
    </div>

    <div>
      <label class="form-label">Router IP 清單<HelpTip class="ml-2">系統會向這幾台撈 ARP 表，把客戶端的 MAC 配上 IP。這些設備一樣會列入清單和設備驗收，不用在上面再填一次。</HelpTip></label>
      <textarea
        v-model="gatewayText"
        rows="3"
        class="form-input font-mono"
        placeholder="客戶端的 Router 設備（通常是核心）&#10;10.1.1.254"
        data-test="gateway-text"
      ></textarea>
      <p v-if="gatewayCount" class="mt-1 text-xs text-slate-500">目前看起來有 {{ gatewayCount }} 個。</p>
    </div>

    <div class="flex justify-end">
      <button
        type="submit"
        class="btn-primary"
        :disabled="busy || !tenantGroup || !(text.trim() || gatewayText.trim())"
        data-test="add-submit"
      >{{ busy ? '處理中…' : submitLabel }}</button>
    </div>
  </form>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import HelpTip from '@/components/HelpTip.vue'

// 與後端 TenantGroup 一致
const FABS = ['F6', 'F12', 'F14', 'F15', 'F16', 'F18', 'F20', 'F21', 'F22', 'Fab200mm', 'AP', 'Infra']

const props = defineProps({
  fab: { type: String, default: null },
  busy: { type: Boolean, default: false },
  submitLabel: { type: String, default: '加入' },
})
const emit = defineEmits(['submit'])

const tenantGroup = ref(props.fab || '')
const text = ref('')
const gatewayText = ref('')

watch(() => props.fab, (value) => {
  if (value && !tenantGroup.value) tenantGroup.value = value
})

const countOf = (value) => value.split(/[\s,;，；、]+/).filter(Boolean).length
const ipCount = computed(() => countOf(text.value))
const gatewayCount = computed(() => countOf(gatewayText.value))

function submit() {
  emit('submit', {
    ips: text.value,
    gatewayIps: gatewayText.value,
    tenantGroup: tenantGroup.value,
  })
}
</script>
