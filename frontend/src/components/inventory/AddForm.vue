<template>
  <form class="space-y-3" @submit.prevent="submit">
    <div>
      <label class="form-label">廠區</label>
      <select v-model="tenantGroup" required class="form-select" data-test="fab-select">
        <option value="" disabled>請選擇廠區</option>
        <option v-for="f in FABS" :key="f" :value="f">{{ f }}</option>
      </select>
      <p v-if="fab && tenantGroup !== fab" class="mt-1 text-xs text-amber-300">
        這會把整個歲修的廠區從 {{ fab }} 改成 {{ tenantGroup }}（一次歲修只有一個廠區）。
      </p>
    </div>

    <div>
      <label class="form-label">設備 IP 清單</label>
      <textarea
        v-model="text"
        rows="8"
        class="form-input font-mono"
        placeholder="每行一個 IP，或用空白、逗號分隔&#10;10.1.1.1&#10;10.1.1.2"
        data-test="ip-text"
      ></textarea>
      <p class="mt-1 text-xs text-slate-500">
        歲修前現有的設備和歲修後的設備都放進來（重複的會自動去掉）。只要 IP 就好，不需要填名稱或廠牌。<span v-if="ipCount">目前看起來有 {{ ipCount }} 個。</span>
      </p>
    </div>

    <div>
      <label class="form-label">閘道 IP 清單</label>
      <textarea
        v-model="gatewayText"
        rows="3"
        class="form-input font-mono"
        placeholder="客戶端的閘道設備（通常是核心）&#10;10.1.1.254"
        data-test="gateway-text"
      ></textarea>
      <p class="mt-1 text-xs text-slate-500">
        系統會向這幾台撈 ARP 表，把客戶端的 MAC 配上 IP。這些設備一樣會列入清單和設備驗收，不用在上面再填一次。<span v-if="gatewayCount">目前看起來有 {{ gatewayCount }} 個。</span>
      </p>
    </div>

    <div class="flex justify-end">
      <button
        type="submit"
        class="px-4 py-2 bg-cyan-600/90 hover:bg-cyan-500 text-white text-sm rounded-lg transition font-medium disabled:opacity-50"
        :disabled="busy || !tenantGroup || !(text.trim() || gatewayText.trim())"
        data-test="add-submit"
      >{{ busy ? '處理中…' : submitLabel }}</button>
    </div>
  </form>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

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
