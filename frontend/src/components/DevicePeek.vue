<!-- 在別頁點了設備名稱：不跳走，直接在右邊開這台的明細（只看，要改到設備頁） -->
<template>
  <teleport to="body">
    <div v-if="name" class="peek-shade" data-test="peek-shade" @click="close"></div>
    <Transition name="drawer">
      <aside v-if="name" class="side-drawer device-peek" data-test="device-peek" @click.stop>
        <header>
          <span v-if="device" class="tag" :class="TONE_TAG[status.tone]">{{ status.label }}</span>
          <span class="font-mono text-slate-100 truncate">{{ device?.hostname || name }}</span>
          <span v-if="device?.hostname" class="text-xs text-slate-400 font-mono">{{ device.ip_address }}</span>
          <span class="actions">
            <router-link
              v-if="device" class="btn-mini" :to="{ path: '/inventory', query: { open: device.hostname || device.ip_address } }"
              data-test="peek-goto" @click="close"
            >到設備頁 →</router-link>
            <button class="btn-mini" title="關閉（Esc）" data-test="peek-close" @click="close">關閉 <kbd>Esc</kbd></button>
          </span>
        </header>
        <div class="body">
          <p v-if="loading" class="text-sm text-slate-500 py-3">載入中…</p>
          <p v-else-if="!device" class="text-sm text-slate-400 py-3" data-test="peek-missing">設備清單裡沒有「{{ name }}」。</p>
          <template v-else>
            <dl class="info-grid" data-test="peek-basics">
              <div v-for="b in basics" :key="b.label" :class="b.tone">
                <dt>{{ b.label }}</dt>
                <dd :class="{ mono: b.mono }" :title="b.value">{{ b.value }}</dd>
                <span v-if="b.note" class="note">{{ b.note }}</span>
              </div>
            </dl>
            <DeviceDetail
              :key="device.id"
              :maintenance-id="maintenanceId"
              :device="device"
              :version-check="summary?.version_check || null"
              :version="summary?.version || ''"
            />
          </template>
        </div>
      </aside>
    </Transition>
  </teleport>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import api from '@/utils/api'
import { OPEN_DEVICE } from '@/utils/events'
import DeviceDetail from '@/components/inventory/DeviceDetail.vue'
import { PROBE_STATUS, TONE_TAG, VERSION_VERDICT, formatTime } from '@/utils/inventory'

const props = defineProps({ maintenanceId: { type: String, required: true } })
const route = useRoute()

const name = ref('')
const device = ref(null)
const summary = ref(null)
const loading = ref(false)
let asked = 0

const short = (value) => String(value || '').trim().toLowerCase().split('.')[0]
const status = computed(() => PROBE_STATUS[device.value?.probe_status] || { label: device.value?.probe_status, tone: 'idle' })
const basics = computed(() => {
  const d = device.value
  const s = summary.value || {}
  const verdict = VERSION_VERDICT[s.version_check?.verdict] || null
  const tone = (t) => (t === 'bad' || t === 'warn' ? t : '')
  return [
    { label: '名稱', value: d.hostname || '還沒辨識', mono: true },
    { label: 'IP', value: d.ip_address, mono: true },
    { label: '角色', value: d.role || '—' },
    { label: '型號', value: d.model || '—' },
    { label: '廠牌', value: d.vendor || '—' },
    { label: '序號', value: d.serial_number || '—', mono: true },
    { label: '連線', value: status.value.label, tone: tone(status.value.tone) },
    { label: 'Router', value: d.is_gateway ? '是' : '否' },
    { label: '驗收', value: d.in_acceptance === false ? '不列入' : '列入' },
    { label: '資料更新', value: formatTime(s.last_collected_at) || '—' },
  ]
})

async function open(wanted) {
  name.value = String(wanted || '').trim()
  device.value = null
  summary.value = null
  if (!name.value) return
  const mine = ++asked
  loading.value = true
  try {
    const id = encodeURIComponent(props.maintenanceId)
    const [{ data: inventory }, { data: summaries }] = await Promise.all([
      api.get(`/inventory/${id}`), api.get(`/inventory/${id}/summary`),
    ])
    if (mine !== asked) return
    const found = (inventory.devices || []).find(
      (d) => short(d.hostname) === short(name.value) || d.ip_address === name.value,
    )
    device.value = found || null
    summary.value = found ? (summaries.devices || summaries)[found.id] || null : null
  } catch {
    if (mine === asked) device.value = null
  } finally {
    if (mine === asked) loading.value = false
  }
}
function close() {
  asked += 1
  name.value = ''
}

// 設備頁自己會開明細，這裡不用再開一個
const onOpen = (e) => { if (route.path !== '/inventory') open(e.detail) }
// 先攔 Esc：只關這一層，不連後面那頁的面板一起關
const onKey = (e) => {
  if (e.key !== 'Escape' || !name.value) return
  e.stopImmediatePropagation()
  close()
}
onMounted(() => {
  window.addEventListener(OPEN_DEVICE, onOpen)
  window.addEventListener('keydown', onKey, true)
})
onUnmounted(() => {
  window.removeEventListener(OPEN_DEVICE, onOpen)
  window.removeEventListener('keydown', onKey, true)
})
watch(() => [route.path, props.maintenanceId], close)
</script>

<style scoped>
.peek-shade { @apply fixed inset-0 z-[44] bg-black/45; }
.device-peek { z-index: 45; }
@media (min-width: 1024px) { .device-peek { width: min(62vw, 980px); } }
</style>
