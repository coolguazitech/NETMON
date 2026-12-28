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
      <label class="form-label">閘道 IP 清單<HelpTip class="ml-2">系統會向這幾台撈 ARP 表，把客戶端的 MAC 配上 IP。這些設備一樣會列入清單和設備驗收，不用在上面再填一次。</HelpTip></label>
      <textarea
        v-model="gatewayText"
        rows="3"
        class="form-input font-mono"
        placeholder="客戶端的閘道設備（通常是核心）&#10;10.1.1.254"
        data-test="gateway-text"
      ></textarea>
      <p v-if="gatewayCount" class="mt-1 text-xs text-slate-500">目前看起來有 {{ gatewayCount }} 個。</p>
    </div>

    <div>
      <label class="form-label">UPLINK 四條的設備<span class="ml-1.5 text-slate-500 font-normal">選填</span><HelpTip class="ml-2">填在這裡的設備要有四條 UPLINK 才算通過；其他設備只要兩條。這些設備一樣會列入清單，不要在最上面那格再填一次。</HelpTip></label>
      <textarea
        v-model="fourText"
        rows="2"
        class="form-input font-mono"
        :class="{ 'border-red-500/70': clash.length }"
        placeholder="Port-Channel 要四條都接上的設備"
        data-test="four-text"
      ></textarea>
      <p v-if="clash.length" class="mt-1 text-xs text-red-300" data-test="four-clash">
        同時填在「設備 IP 清單」：<span class="font-mono">{{ clash.slice(0, 5).join('、') }}{{ clash.length > 5 ? '…' : '' }}</span>
      </p>
      <p v-else-if="fourCount" class="mt-1 text-xs text-slate-500">目前看起來有 {{ fourCount }} 個。</p>
    </div>

    <div class="flex justify-end">
      <button
        type="submit"
        class="btn-primary"
        :disabled="busy || !tenantGroup || clash.length > 0 || !(text.trim() || gatewayText.trim() || fourText.trim())"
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
const fourText = ref('')

watch(() => props.fab, (value) => {
  if (value && !tenantGroup.value) tenantGroup.value = value
})

const tokens = (value) => value.split(/[\s,;，；、]+/).filter(Boolean)
const countOf = (value) => tokens(value).length
const ipCount = computed(() => countOf(text.value))
const gatewayCount = computed(() => countOf(gatewayText.value))
const fourCount = computed(() => countOf(fourText.value))
// 兩條和四條只能是其中一種：同一個 IP 填在兩格就不讓送出
const clash = computed(() => {
  const plain = new Set(tokens(text.value))
  return [...new Set(tokens(fourText.value))].filter((ip) => plain.has(ip))
})

function submit() {
  emit('submit', {
    ips: text.value,
    gatewayIps: gatewayText.value,
    fourUplinkIps: fourText.value,
    tenantGroup: tenantGroup.value,
  })
}
</script>
