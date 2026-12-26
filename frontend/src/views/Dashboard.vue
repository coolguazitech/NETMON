<template>
  <div class="px-3 py-3">
    <!-- 標題 + 匯出 -->
    <div class="flex items-center gap-4 mb-4">
      <h1 class="text-lg font-semibold text-slate-100">驗收總覽</h1>
      <div v-if="maintenanceId" class="relative" data-test="export">
        <button class="dash-btn bg-slate-700/60 hover:bg-slate-600/70 text-slate-200" @click.stop="showExportMenu = !showExportMenu">
          匯出報告 <span class="text-[10px]">▼</span>
        </button>
        <div
          v-if="showExportMenu"
          class="absolute left-0 mt-1 bg-slate-800 border border-slate-600 rounded-lg shadow-lg z-20 min-w-32"
        >
          <button class="w-full px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-700 whitespace-nowrap" data-test="export-preview" @click="exportReport(false)">預覽驗收報告</button>
          <button class="w-full px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-700 whitespace-nowrap" data-test="export-html" @click="exportReport(true)">下載驗收報告（HTML）</button>
          <button class="w-full px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-700 whitespace-nowrap" data-test="export-devices-csv" @click="exportDevicesCsv">下載設備驗收（CSV）</button>
        </div>
      </div>
      <span v-if="actionError || fetchError" class="text-xs text-red-300" data-test="fetch-error">{{ actionError || fetchError }}</span>
    </div>

    <p v-if="!maintenanceId" class="text-sm text-slate-500 py-10 text-center" data-test="no-maintenance">
      請先在上方選擇歲修。
    </p>

    <template v-else-if="loaded">
      <!-- 下一步：照順序把一場歲修走完，每一步還差什麼 -->
      <!-- 做完的步驟只留一小格；還沒做完的才展開，寫出還差什麼 -->
      <div class="mb-4 flex flex-wrap items-stretch gap-2" data-test="steps">
        <div
          v-for="(step, index) in steps"
          :key="step.key"
          class="rounded-md border"
          :class="step.done
            ? 'flex items-center gap-1.5 border-transparent px-1 py-1 text-xs text-slate-500'
            : step.key === currentStep
              ? 'min-w-[16rem] flex-1 border-cyan-500/50 bg-cyan-500/10 px-3 py-2'
              : 'min-w-[16rem] flex-1 border-amber-500/30 bg-amber-500/5 px-3 py-2'"
          :data-test="'step-' + step.key"
        >
          <template v-if="step.done">
            <span class="text-emerald-400">✓</span>
            <span class="text-slate-400">{{ step.title }}</span>
            <span>{{ step.summary }}</span>
          </template>
          <template v-else>
            <div class="flex items-center gap-2">
              <span class="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-slate-700 text-[11px] font-semibold text-slate-100">{{ index + 1 }}</span>
              <span class="text-sm font-semibold text-slate-100">{{ step.title }}</span>
              <span v-if="step.key === currentStep" class="ml-auto text-[11px] text-cyan-300" data-test="next-step">下一步</span>
            </div>
            <div class="mt-1 space-y-0.5">
              <template v-for="todo in step.todos" :key="todo.key">
                <button
                  v-if="todo.action"
                  class="block w-full text-left text-xs text-amber-100 hover:text-white underline decoration-amber-400/40 underline-offset-2"
                  :data-test="'todo-' + todo.key"
                  @click="todo.action"
                >{{ todo.text }} →</button>
                <span v-else class="block text-xs text-slate-500" :data-test="'todo-' + todo.key">{{ todo.text }}</span>
              </template>
            </div>
          </template>
        </div>
      </div>

      <!-- 看起來被換掉的舊設備：系統只提示，由使用者確認要不要移出驗收 -->
      <div
        v-if="replaced.length"
        class="mb-4 rounded-xl border border-cyan-500/25 bg-cyan-500/5 px-4 py-3"
        data-test="replaced"
      >
        <p class="text-xs text-cyan-100/90 mb-2">
          這些設備 Ping 不通，而且原本接在上面的客戶端已經出現在別台設備（閘道則是原本接它的設備都改接到別台閘道）— 看起來是被換掉了。要移出設備驗收嗎？（真的是故障就不用理會）
        </p>
        <div class="space-y-1.5">
          <div
            v-for="r in replaced"
            :key="r.device_id"
            class="flex flex-wrap items-center gap-3 text-sm"
            :data-test="'replaced-' + r.ip"
          >
            <span class="text-slate-100 font-medium">{{ r.hostname }}</span>
            <span class="text-slate-500 text-xs">{{ r.ip }}</span>
            <span class="text-slate-400 text-xs">{{ r.reason || `${r.clients} 個客戶端中 ${r.moved} 個已在別台設備` }}</span>
            <button
              v-if="canWrite"
              class="dash-btn bg-cyan-500/15 hover:bg-cyan-500/25 text-cyan-100 border border-cyan-500/30"
              :data-test="'replaced-confirm-' + r.ip"
              @click="moveOut([r.device_id])"
            >移出驗收</button>
          </div>
        </div>
        <button
          v-if="canWrite && replaced.length > 1"
          class="mt-2 dash-btn bg-cyan-500/15 hover:bg-cyan-500/25 text-cyan-100 border border-cyan-500/30"
          data-test="replaced-confirm-all"
          @click="moveOut(replaced.map((r) => r.device_id))"
        >全部移出驗收</button>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-4">
        <!-- 比對（客戶端） -->
        <section class="panel" data-test="clients">
          <div class="flex items-baseline justify-between mb-1">
            <h2 class="panel-title">客戶端比對</h2>
            <router-link to="/clients" class="btn-mini">看全部 →</router-link>
          </div>
          <p class="text-xs text-slate-500 mb-3">以 MAC 為準，比較歲修前後。Ping、連線狀態、速率、雙工、VLAN、ACL 變了不通過；換交換器、換介面不算。</p>
          <template v-if="clients.total">
            <div class="flex items-end gap-4">
              <div class="text-3xl font-semibold tabular-nums" :class="rateColor(clients.fail ? 'error' : clients.pending ? 'waiting' : 'success')" data-test="client-rate">
                {{ clients.pass_rate }}%
              </div>
              <div class="flex flex-wrap gap-x-4 gap-y-1 text-sm pb-1">
                <span :class="clients.fail ? 'text-red-300' : 'text-slate-500'"><b class="tabular-nums">{{ clients.fail }}</b> 不通過</span>
                <span class="text-slate-400"><b class="tabular-nums">{{ clients.ok + clients.moved }}</b> 通過<span v-if="clients.moved" class="text-slate-500" title="換了交換器或介面，不影響驗收">（其中 {{ clients.moved }} 個換了位置）</span></span>
                <span v-if="clients.pending" class="text-sky-300" title="這次沒看到它，或它接的設備這次有項目沒撈到：先不判，通常下一次撈取就有結果；同時出現在好幾個介面的要到「客戶端」確認後略過" data-test="client-pending"><b class="tabular-nums">{{ clients.pending }}</b> 待確認</span>
                <span v-if="clients.missing" class="text-red-300/80" title="以前看得到，連續兩次撈取都沒有任何設備看到它（已算在不通過裡）" data-test="client-missing">其中 <b class="tabular-nums">{{ clients.missing }}</b> 個消失</span>
              </div>
            </div>
            <div class="mt-3 h-2 rounded-full bg-slate-700/60 overflow-hidden flex">
              <div class="bg-emerald-500" :style="{ width: share(clients.ok + clients.moved, clients.total) }"></div>
              <div class="bg-red-500" :style="{ width: share(clients.fail, clients.total) }"></div>
              <div class="bg-sky-500" :style="{ width: share(clients.pending || 0, clients.total) }"></div>
            </div>
            <p v-if="clients.outside || clients.uncertain || clients.no_ip" class="mt-3 text-xs text-slate-400" data-test="client-notes">
              <span v-if="clients.outside" class="mr-3 text-red-300/90" title="只在往上層的介面看得到：它接的設備不在這批設備裡。算不通過"><b class="tabular-nums">{{ clients.outside }}</b> 個不在這批設備底下</span>
              <span v-if="clients.uncertain" class="mr-3 text-sky-300/90" title="同一個 MAC 同時出現在兩個以上不是 Port-Channel 的介面，通常是有交換器互連沒有綁 Port-Channel"><b class="tabular-nums">{{ clients.uncertain }}</b> 個位置不確定</span>
              <span v-if="clients.no_ip" title="閘道的 ARP 表裡查不到；照常比對位置、速率、VLAN、ACL，只是不 Ping"><b class="tabular-nums">{{ clients.no_ip }}</b> 個沒有 IP</span>
            </p>
          </template>
          <p v-else class="text-sm text-slate-500" data-test="clients-empty">還沒有客戶端資料。撈取設備後，系統會從 MAC 表和閘道的 ARP 表自動找出客戶端。</p>
        </section>

        <!-- 設備驗收 -->
        <section class="panel" data-test="devices">
          <div class="flex items-baseline justify-between mb-1">
            <h2 class="panel-title">設備驗收</h2>
            <router-link to="/inventory" class="text-xs text-cyan-300 hover:text-cyan-200">看設備 →</router-link>
          </div>
          <p class="text-xs text-slate-500 mb-3">
            只看列入驗收的 {{ scope.in_scope }} 台設備<template v-if="scope.not_in_scope">（另有 {{ scope.not_in_scope }} 台不列入驗收）</template>。
            <span
              v-if="fullCollect"
              :class="fullCollect.old ? 'text-amber-300' : ''"
              title="版本、電源、風扇、光模組、介面錯誤、Uplink 會定時自動撈；要馬上更新請到「設備」按「撈取全部」"
              data-test="full-collect-age"
            >這些項目的資料是 {{ fullCollect.text }}撈的。</span>
          </p>
          <template v-if="overall.total_count">
            <div class="flex items-end gap-4">
              <div class="text-3xl font-semibold tabular-nums" :class="rateColor(overall.status)" data-test="device-rate">
                {{ overall.pass_rate }}%
              </div>
              <div class="flex flex-wrap gap-x-4 gap-y-1 text-sm pb-1">
                <span :class="overall.fail_count ? 'text-red-300' : 'text-slate-500'"><b class="tabular-nums">{{ overall.fail_count }}</b> 不通過</span>
                <span class="text-slate-400"><b class="tabular-nums">{{ overall.pass_count }}</b> 通過</span>
                <span :class="overall.pending_count ? 'text-amber-300' : 'text-slate-500'" title="還不能判定：等你核對、等 AI、設備連不到，或設備輸出裡沒有可判定的資訊"><b class="tabular-nums">{{ overall.pending_count }}</b> 待處理</span>
              </div>
            </div>
            <div class="mt-3 h-2 rounded-full bg-slate-700/60 overflow-hidden flex">
              <div class="bg-emerald-500" :style="{ width: share(overall.pass_count, overall.total_count) }"></div>
              <div class="bg-amber-500" :style="{ width: share(overall.pending_count, overall.total_count) }"></div>
              <div class="bg-red-500" :style="{ width: share(overall.fail_count, overall.total_count) }"></div>
            </div>
          </template>
          <p v-else class="text-sm text-slate-500" data-test="devices-empty">還沒有驗收項目。先到「設備」頁加入設備並撈取。</p>
        </section>
      </div>

      <!-- 各項目：有問題的做成大卡片，全部通過的縮成一排小標籤 -->
      <div v-if="troubled.length" class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
        <button
          v-for="[key, check] in troubled"
          :key="key"
          class="text-left rounded-lg border px-4 py-3 transition-colors"
          :class="[cardClass(check.status), selected === key ? 'ring-2 ring-cyan-500/70' : '']"
          :data-test="'card-' + key"
          @click="select(key)"
        >
          <div class="text-sm font-medium" :class="problemsOf(check) ? 'text-slate-100' : 'text-slate-400'">{{ check.title }}</div>
          <div class="mt-1 text-lg font-semibold tabular-nums leading-tight" :data-test="'main-' + key">
            <template v-if="!check.total_count"><span class="text-sm font-normal text-slate-500">{{ emptyHint(key) }}</span></template>
            <template v-else>
              <span v-if="check.fail_count" class="text-red-300">{{ check.fail_count }} 台不通過</span>
              <span v-if="check.fail_count && check.pending_count" class="text-slate-500 font-normal"> · </span>
              <span v-if="check.pending_count" class="text-amber-300" :class="check.fail_count ? 'text-sm font-medium' : ''">{{ check.pending_count }} 台待處理</span>
            </template>
          </div>
          <div v-if="check.total_count" class="mt-0.5 text-xs text-slate-500 tabular-nums">
            {{ check.pass_count }}/{{ check.total_count }} 台通過
          </div>
        </button>
      </div>
      <div v-if="fine.length" class="flex flex-wrap items-center gap-2 mb-4 text-xs" data-test="fine-checks">
        <span class="text-slate-500">全部通過</span>
        <button
          v-for="[key, check] in fine"
          :key="key"
          class="rounded-md border px-2.5 py-1 transition-colors"
          :class="selected === key ? 'border-cyan-500/70 text-slate-100' : 'border-slate-800 text-slate-400 hover:border-slate-600'"
          :data-test="'card-' + key"
          @click="select(key)"
        >
          <span class="text-emerald-400">✓</span> {{ check.title }}
          <span class="text-slate-500 tabular-nums" :data-test="'main-' + key">{{ check.pass_count }}/{{ check.total_count }}</span>
        </button>
      </div>

      <!-- 選中項目的明細 -->
      <section v-if="selectedCheck" ref="detailsPanel" class="panel" data-test="details">
        <div class="flex items-center gap-3 mb-3">
          <h2 class="panel-title">{{ selectedCheck.title }}</h2>
          <span class="text-xs text-slate-500">{{ ruleOf(selected) }}</span>
          <button
            v-if="selected === 'version'"
            class="dash-btn bg-slate-700/60 hover:bg-slate-600/70 text-slate-200 ml-auto"
            data-test="open-standards"
            @click="showStandards = true"
          >版本標準</button>
          <button
            v-if="selected === 'error_count' && canWrite"
            class="dash-btn bg-slate-700/60 hover:bg-slate-600/70 text-slate-200 ml-auto"
            title="施工造成的錯誤不再計較：以現在的計數為新基準，之後再增加才算不通過"
            data-test="rebase-all"
            @click="rebaseErrors(null)"
          >全部重新起算</button>
          <button
            v-if="selected === 'version' && canWrite && versionUnsure.length > 1"
            class="dash-btn bg-slate-700/60 hover:bg-slate-600/70 text-slate-200"
            title="「需人工確認」的這幾台都算符合標準（同型號、同版本的一起適用）"
            :disabled="batching"
            data-test="version-match-all"
            @click="judgeVersions(versionUnsure, 'match')"
          >需人工確認的 {{ versionUnsure.length }} 台都算符合</button>
          <button
            v-if="selected !== 'uplink' && canWrite && skippable.length > 1"
            class="dash-btn bg-slate-700/60 hover:bg-slate-600/70 text-slate-200"
            :class="selected === 'version' || selected === 'error_count' ? '' : 'ml-auto'"
            title="列出的這幾台，這個項目都不驗收：算通過，不再提醒"
            :disabled="batching"
            data-test="ignore-all"
            @click="ignoreAll"
          >列出的 {{ skippable.length }} 台都略過</button>
        </div>

        <!-- Uplink：直接在這裡核對，不用另外開視窗 -->
        <UplinkReview
          v-if="selected === 'uplink'"
          :key="maintenanceId"
          :maintenance-id="maintenanceId"
          :can-write="canWrite"
          :tick="tick"
          @changed="fetchSummary"
        />
        <p v-else-if="!details" class="text-xs text-slate-500">載入中…</p>
        <p v-else-if="!details.failures.length" class="text-sm text-emerald-300" data-test="all-pass">
          {{ selectedCheck.total_count ? '全部通過。' : emptyHint(selected) }}
        </p>
        <table v-else class="min-w-full text-xs">
          <thead>
            <tr class="text-left text-slate-400 border-b border-slate-700/50">
              <th class="py-2 pr-3 font-medium w-20">狀態</th>
              <th class="py-2 pr-3 font-medium">設備</th>
              <th class="py-2 pr-3 font-medium">原因</th>
              <th v-if="canWrite" class="py-2 font-medium w-24 text-right" title="這台設備的這個項目不驗收：算通過，不再提醒">略過這項</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-700/30">
            <template v-for="item in details.failures" :key="item.device + item.reason">
            <tr
              :class="[item.ignored ? 'opacity-50' : '', RAW_ITEM[selected] ? 'cursor-pointer hover:bg-slate-800/60' : '']"
              :title="RAW_ITEM[selected] ? '點一下看這台撈到的資料' : ''"
              :data-test="'item-' + item.device"
              @click="toggleRaw(item)"
            >
              <td class="py-2 pr-3 whitespace-nowrap">
                <span v-if="item.ignored" class="text-slate-400">已略過</span>
                <span v-else-if="item.state === 'fail'" class="text-red-300">不通過</span>
                <span v-else class="text-amber-300">待處理</span>
              </td>
              <td class="py-2 pr-3 text-slate-100 whitespace-nowrap">
                <DeviceName :name="item.device" :max="40" />
                <span v-if="item.ip && item.ip !== item.device" class="text-slate-500 ml-1">{{ item.ip }}</span>
                <span v-if="RAW_ITEM[selected]" class="btn-mini ml-2" :data-test="'raw-toggle-' + item.device">資料 {{ openItem === item.device_id ? '▴' : '▾' }}</span>
              </td>
              <td class="py-2 pr-3 text-slate-300" :data-test="'reason-' + item.device">
                <span v-if="why(item).lead" class="mr-1 text-[11px] text-slate-500">{{ why(item).lead }}</span>
                <span
                  v-for="(part, i) in why(item).pieces"
                  :key="i"
                  class="why"
                  :class="item.ignored ? 'quiet' : item.state === 'fail' ? 'bad' : 'warn'"
                  :title="part.note"
                ><b v-if="part.port">{{ part.port }}</b>{{ part.body }}<small v-if="part.note">{{ part.note }}</small></span>
                <span v-if="why(item).tail" class="text-[11px] text-slate-500">{{ why(item).tail }}</span>
                <button
                  v-if="selected === 'error_count' && canWrite && item.state === 'fail'"
                  class="btn-mini ml-2"
                  title="以這台現在的計數為新基準，之後再增加才算不通過"
                  :data-test="'rebase-' + item.device"
                  @click.stop="rebaseErrors([item.device_id])"
                >重新起算</button>
                <template v-if="selected === 'version' && canWrite && !item.ignored && isVersionVerdict(item)">
                  <button
                    class="btn-mini ml-2"
                    title="同型號、同版本的設備一起適用"
                    :data-test="'version-match-' + item.device"
                    @click.stop="judgeVersions([item], 'match')"
                  >算符合</button>
                  <button
                    v-if="item.state !== 'fail'"
                    class="btn-mini ml-1"
                    :data-test="'version-mismatch-' + item.device"
                    @click.stop="judgeVersions([item], 'mismatch')"
                  >算不符合</button>
                </template>
                <AiBadge
                  v-if="item.ai"
                  :kind="item.ai === 'AI 判定' ? 'judged' : 'parsed'"
                  class="ml-1"
                  :data-test="'item-ai-' + item.device"
                />
              </td>
              <td v-if="canWrite" class="py-2 text-right" @click.stop>
                <input
                  type="checkbox"
                  :checked="item.ignored"
                  :data-test="'ignore-' + item.device"
                  @change="toggleIgnore(item, $event)"
                />
              </td>
            </tr>
            <!-- 展開：這台設備這個項目撈到的原始資料 -->
            <tr v-if="openItem === item.device_id && RAW_ITEM[selected]" :data-test="'raw-' + item.device">
              <td :colspan="canWrite ? 4 : 3" class="px-3 py-2 bg-slate-900/50">
                <p v-if="!raw" class="text-slate-500">載入中…</p>
                <p v-else-if="raw.error" class="text-red-300">{{ raw.error }}</p>
                <template v-else>
                  <p class="mb-1 text-slate-500">
                    {{ raw.collected_at ? `撈取時間 ${formatWhen(raw.collected_at)}` : '還沒撈到資料' }}
                    <span v-if="raw.failure" class="ml-2 text-red-300">這次撈取失敗：{{ raw.failure }}</span>
                  </p>
                  <table v-if="raw.rows.length" class="text-xs">
                    <thead>
                      <tr class="text-left text-slate-500">
                        <th v-for="c in raw.columns" :key="c" class="pr-5 py-1 font-medium">{{ RAW_LABEL[c] || c }}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(r, i) in raw.rows" :key="i" class="border-t border-slate-700/20">
                        <td v-for="c in raw.columns" :key="c" class="pr-5 py-1 font-mono" :class="isBadCheck(c, r[c]) ? TONE_TEXT.bad : TONE_TEXT[valueTone(r[c])] || 'text-slate-300'">{{ formatCell(r[c]) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </template>
              </td>
            </tr>
            </template>
          </tbody>
        </table>
      </section>
    </template>

    <p v-else-if="!fetchError" class="text-sm text-slate-500 py-10 text-center" data-test="loading">載入中…</p>

    <!-- 版本標準 -->
    <teleport to="body">
      <div v-if="showStandards" class="dash-overlay" @mousedown.self="closeDialogs">
        <div class="dash-dialog max-w-xl">
          <div class="dash-dialog-head">
            <h3 class="text-white font-semibold">版本標準</h3>
            <button class="text-slate-400 hover:text-white text-xl leading-none" @click="closeDialogs">&times;</button>
          </div>
          <div class="px-5 py-4">
            <VersionStandards :maintenance-id="maintenanceId" :can-write="canWrite" @close="closeDialogs" @saved="fetchSummary" />
          </div>
        </div>
      </div>
    </teleport>

  </div>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import api from '@/utils/api'
import { canWrite } from '@/utils/auth'
import AiBadge from '@/components/AiBadge.vue'
import DeviceName from '@/components/DeviceName.vue'
import UplinkReview from '@/components/acceptance/UplinkReview.vue'
import VersionStandards from '@/components/inventory/VersionStandards.vue'
import { TONE_TEXT, formatCell, isBadCheck, valueTone } from '@/utils/inventory'

const router = useRouter()
const route = useRoute()

const maintenanceId = inject('maintenanceId', ref(''))

const summary = ref(null)

/** 設備驗收的資料多舊：超過一個半小時就提醒。 */
const fullCollect = computed(() => {
  const at = summary.value?.setup?.last_full_collect
  if (!at) return null
  const minutes = Math.max(0, Math.round((Date.now() - new Date(at).getTime()) / 60000))
  const text = minutes < 1 ? '剛剛' : minutes < 60 ? `${minutes} 分鐘前` : `${Math.floor(minutes / 60)} 小時 ${minutes % 60} 分鐘前`
  return { text, old: minutes > 90 }
})
const details = ref(null)
const selected = ref('')
const batching = ref(false)
const fetchError = ref('')
// 動作失敗的原因另外放：重新載入成功時不會把它洗掉
const actionError = ref('')
let alive = true
const showExportMenu = ref(false)
const showStandards = ref(false)
const detailsPanel = ref(null)
const tick = ref(0)

const loaded = computed(() => !!summary.value)
const checks = computed(() => Object.entries(summary.value?.indicators || {}))
const selectedCheck = computed(() => summary.value?.indicators?.[selected.value] || null)
const overall = computed(() => summary.value?.overall || {})
const clients = computed(() => summary.value?.clients || { total: 0 })
const scope = computed(() => summary.value?.devices || { in_scope: 0, not_in_scope: 0 })

// 每個項目怎麼判，一句話（讓使用者知道不需要自己設期望）
const RULES = {
  ping: '現在 Ping 得到就通過。',
  version: '每個型號設一條標準版本（含修補版號），由 AI 判定，完全吻合才通過。',
  uplink: '',  // 核對清單自己有說明，不重複
  transceiver: '用每顆模組自己的告警門檻判定；有模組沒有門檻就列為待處理。介面沒有連上的模組不判收發光。',
  power: '設備回報的電源全部正常、而且正常的數量沒有比第一次撈到時少就通過。空槽不算。',
  fan: '設備回報的風扇全部正常、而且正常的數量沒有比第一次撈到時少就通過。',
  error_count: '和基準比，錯誤計數有增加就不通過。基準是這台設備第一次撈到時的計數，按「重新起算」後改成當下的計數。',
}
const ruleOf = (key) => RULES[key] || ''
const emptyHint = (key) => ({
  version: '還沒設定版本標準',
  uplink: '沒有需要核對 Uplink 的設備',
}[key] || '沒有驗收項目')

// 還沒完成的設定：點了直接開對應的畫面
const replaced = computed(() => summary.value?.setup?.replaced || [])

async function moveOut(deviceIds) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/acceptance-scope`, {
      device_ids: deviceIds, in_acceptance: false,
    })
    actionError.value = ''
  } catch (e) {
    actionError.value = e?.response?.data?.detail || '沒有移出成功'
  }
  await fetchSummary()
}

const problemsOf = (check) => check.fail_count + check.pending_count

// 點了就捲到下面的明細
function open(key) {
  select(key)
  detailsPanel.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
}

// 一場歲修照順序要做的事；每一步列出還差什麼，點了直接到該做的地方
const steps = computed(() => {
  const setup = summary.value?.setup
  if (!setup) return []
  const inScope = scope.value.in_scope
  const toInventory = () => { router?.push('/inventory') }

  const devices = []
  if (!inScope) {
    devices.push({ key: 'devices', text: '到「設備」加入 IP 並撈取', action: toInventory })
  } else if (setup.gateways === 0) {
    devices.push({
      key: 'gateways',
      text: '還沒有閘道：到「設備」把閘道的 IP 填進「閘道 IP 清單」，不然客戶端會沒有 IP',
      action: toInventory,
    })
  } else if (setup.links.unmarked_gateways?.length) {
    devices.push({
      key: 'gateway-pair',
      text: `${setup.links.unmarked_gateways.join('、')} 和現有的閘道是一對，請把它也加進「閘道 IP 清單」`,
      action: toInventory,
    })
  } else if (setup.gateways === 1 && inScope > 1) {
    devices.push({
      key: 'gateway-pair',
      text: '閘道只有 1 台：是一對時兩台都要填（閘道也汰換時，新舊四台都要）',
      action: toInventory,
    })
  }

  const version = []
  const missing = setup.version.models_without_standard
  if (missing.length) {
    version.push({
      key: 'version',
      text: `${missing.length} 個型號還沒設定`,
      action: () => { showStandards.value = true },
    })
  }

  const uplink = []
  if (setup.links.changed) {
    uplink.push({
      key: 'uplink-changed',
      text: `${setup.links.changed} 台跟你核對時不一樣，請重新核對`,
      action: () => open('uplink'),
    })
  }
  if (setup.links.rejected) {
    uplink.push({
      key: 'uplink-rejected',
      text: `${setup.links.rejected} 台的 Uplink 你判定不通過`,
      action: () => open('uplink'),
    })
  }
  // 可疑的也在等你核對的那幾台裡：寫成一句，不要像是兩批
  if (setup.links.to_confirm) {
    uplink.push({
      key: 'links',
      text: `${setup.links.to_confirm} 台等你核對`
        + (setup.links.suspect ? `（其中 ${setup.links.suspect} 台可疑）` : ''),
      action: () => open('uplink'),
    })
  } else if (setup.links.suspect) {
    uplink.push({
      key: 'uplink-suspect',
      text: `${setup.links.suspect} 台的 Uplink 被標成可疑`,
      action: () => open('uplink'),
    })
  }
  if (setup.gateways !== 0 && setup.links.no_upstream) {
    uplink.push({
      key: 'upstream',
      text: `${setup.links.no_upstream} 台設備沒有看到 Uplink`,
      action: () => open('uplink'),
    })
  }

  // Uplink 的待處理已經列在上一步，這裡不重複算
  const results = []
  const others = checks.value.filter(([key]) => key !== 'uplink')
  const failed = others.reduce((n, [, c]) => n + c.fail_count, 0)
  const pending = others.reduce((n, [, c]) => n + c.pending_count, 0)
  if (failed || pending) {
    const first = others.find(([, c]) => c.fail_count) || others.find(([, c]) => c.pending_count)
    const parts = [failed ? `${failed} 項不通過` : '', pending ? `${pending} 項待處理` : ''].filter(Boolean)
    results.push({ key: 'results', text: `Uplink 以外：${parts.join('、')}`, action: () => open(first[0]) })
  }
  if (clients.value.fail || clients.value.pending) {
    const parts = [
      clients.value.fail ? `${clients.value.fail} 個不通過` : '',
      clients.value.pending ? `${clients.value.pending} 個待確認` : '',
    ].filter(Boolean)
    results.push({
      key: 'client-results',
      text: `客戶端：${parts.join('、')}`,
      action: () => { router?.push('/clients') },
    })
  }

  const step = (key, title, todos, summaryText) => ({
    key, title, todos, summary: summaryText,
    // 還沒有設備時，後面的步驟都還不能做
    done: !todos.length && (key === 'devices' || inScope > 0),
  })
  const list = [
    step('devices', '加入設備並撈取', devices, `${inScope} 台列入驗收`),
    step('version', '設定版本標準', version, '每個型號都設定了'),
    step('uplink', '核對 Uplink', uplink, '都核對過了'),
    step('results', '處理不通過的項目', results, '沒有不通過的項目'),
  ]
  for (const item of list) {
    if (!item.done && !item.todos.length) {
      item.todos = [{ key: `${item.key}-wait`, text: '先完成前面的步驟', action: null }]
    }
  }
  return list
})
const currentStep = computed(() => steps.value.find((s) => !s.done)?.key || '')

const RATE_COLORS = {
  success: 'text-emerald-400', error: 'text-red-400',
  pending: 'text-amber-300', waiting: 'text-sky-300', 'no-data': 'text-slate-500',
}
const CARD_CLASSES = {
  success: 'bg-emerald-500/5 border-emerald-500/25 hover:border-emerald-400/50',
  error: 'bg-red-500/10 border-red-500/35 hover:border-red-400/60',
  pending: 'bg-amber-500/5 border-amber-500/25 hover:border-amber-400/50',
  'no-data': 'bg-slate-800/50 border-slate-700/40 hover:border-slate-500/50',
}
const rateColor = (status) => RATE_COLORS[status] || RATE_COLORS['no-data']
// 有問題或還沒有資料的項目 / 全部通過的項目
const troubled = computed(() => checks.value.filter(([, c]) => problemsOf(c) || !c.total_count))
const fine = computed(() => checks.value.filter(([, c]) => !problemsOf(c) && c.total_count))
const cardClass = (status) => CARD_CLASSES[status] || CARD_CLASSES['no-data']
const share = (part, total) => (total ? `${(part / total) * 100}%` : '0%')

async function fetchDetails() {
  if (!maintenanceId.value || !selected.value) return
  const key = selected.value
  try {
    const { data } = await api.get(
      `/dashboard/maintenance/${maintenanceId.value}/indicator/${key}/details`,
    )
    if (key === selected.value) details.value = data.failures ? data : null
  } catch (e) {
    if (key === selected.value) actionError.value = e?.response?.data?.detail || '明細沒有載入成功'
  }
}

async function fetchSummary() {
  if (!maintenanceId.value) return
  const id = maintenanceId.value
  try {
    const { data } = await api.get(`/dashboard/maintenance/${id}/summary`)
    if (id !== maintenanceId.value) return // 中途切換了歲修
    summary.value = data
    tick.value += 1
    fetchError.value = ''
    // 第一次載入：先選有問題的項目，都沒問題就選第一個
    const asked = route?.query?.check
    if (asked && data.indicators[asked]) {
      // 從小助手的提醒點過來：直接開那一項；用過就從網址拿掉，下次再點同一則才會再動
      selected.value = asked
      details.value = null
      openItem.value = null
      router?.replace?.({ query: {} })
      // 明細那一塊要等選好項目才畫出來
      nextTick(() => detailsPanel.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }))
    } else if (!selected.value || !data.indicators[selected.value]) {
      const entries = Object.entries(data.indicators || {})
      const troubled = entries.find(([, c]) => c.fail_count) || entries.find(([, c]) => c.pending_count)
      selected.value = (troubled || entries[0] || [''])[0]
    }
    await fetchDetails()
  } catch (e) {
    fetchError.value = e.response?.data?.detail || '無法連線伺服器'
  }
}

// ── 明細展開：這台設備這個項目撈到的原始資料 ──
const RAW_ITEM = {
  version: 'get_version', transceiver: 'get_gbic_details', power: 'get_power',
  fan: 'get_fan', error_count: 'get_error_count',
}
const RAW_LABEL = {
  interface_name: '介面', status: '狀態', ps_id: '電源', fan_id: '風扇', packages: '設備回報的版本',
  crc_errors: 'CRC', input_errors: '輸入錯誤', output_errors: '輸出錯誤',
  collisions: '碰撞', giants: '過大封包', runts: '過小封包',
  tx_power: 'Tx (dBm)', rx_power: 'Rx (dBm)', temperature: '溫度', voltage: '電壓', check: '判定',
}
const openItem = ref(null)
const raw = ref(null)

function formatWhen(value) {
  const moment = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`)
  if (Number.isNaN(moment.getTime())) return value
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(moment.getMonth() + 1)}/${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}`
}

async function toggleRaw(item) {
  const apiName = RAW_ITEM[selected.value]
  if (!apiName) return
  if (openItem.value === item.device_id) {
    openItem.value = null
    return
  }
  openItem.value = item.device_id
  raw.value = null
  const check = selected.value
  try {
    const { data } = await api.get(`/inventory/${maintenanceId.value}/devices/${item.device_id}/data`)
    if (openItem.value !== item.device_id || selected.value !== check) return
    const entry = data.data?.[apiName] || {}
    const rows = entry.rows || []
    raw.value = {
      collected_at: entry.collected_at || null,
      failure: entry.error || '',
      rows,
      columns: [...new Set(rows.flatMap((r) => Object.keys(r)))],
    }
  } catch (e) {
    raw.value = { error: e.response?.data?.detail || '無法載入這台的資料' }
  }
}

// 已經在總覽時，從小助手點另一項
watch(() => route?.query?.check, (key) => {
  if (!key || !summary.value?.indicators?.[key]) return
  open(key)
  router?.replace?.({ query: {} })
})

function select(key) {
  if (batching.value) return  // 批次進行中換項目，剩下的會送到別的項目去
  selected.value = key
  details.value = null
  openItem.value = null
  fetchDetails()
}

// 介面錯誤「重新起算」：deviceIds = null 表示全部列入驗收的設備
async function rebaseErrors(deviceIds) {
  const scopeText = deviceIds ? '這台設備' : '所有設備'
  if (!window.confirm(`${scopeText}的介面錯誤要從現在重新起算嗎？目前累積的錯誤不再算不通過。`)) return
  try {
    await api.put(`/inventory/${maintenanceId.value}/error-baseline`, { device_ids: deviceIds })
    actionError.value = ''
  } catch (e) {
    actionError.value = e?.response?.data?.detail || '沒有重新起算成功'
  }
  await fetchSummary()
}

// 原因不整句照寫：拆成一項一個標籤，出問題的介面放最前面，補充的數字縮小
const PORT = /^(\d*[A-Za-z][A-Za-z-]*\d+(?:[/:.]\d+)*)[：\s]\s*(.+)$/
function why(item) {
  let text = item.reason || ''
  let lead = ''
  let tail = ''
  const since = text.match(/^(.*增加)：(.*)$/)
  if (since) [, lead, text] = since
  const more = text.match(/^(.*?)(…等 \d+ 項)$/)
  if (more) [, text, tail] = more
  // 版本的原因是一句話，括號裡還有分號：不拆
  const parts = selected.value === 'version' ? [text] : text.split('；')
  let lastPort = ''
  const pieces = parts.filter(Boolean).map((piece) => {
    const port = piece.match(PORT)
    let body = port ? port[2] : piece
    let note = ''
    const extra = body.match(/^(.*?)（(.*)）$/)
    if (extra) [, body, note] = extra
    // 同一個介面的好幾項只有第一項帶介面名稱：後面幾項沿用
    if (port) lastPort = port[1]
    const carried = !port && selected.value === 'transceiver' ? lastPort : ''
    return { port: port ? port[1] : carried, body, note }
  })
  return { lead, pieces, tail }
}

// 版本這一項裡，原因是「和標準比對的結果」的列（不是沒撈到資料的）
const isVersionVerdict = (item) => /標準 /.test(item.reason || '')
const versionUnsure = computed(() => (details.value?.failures || []).filter(
  (item) => !item.ignored && (item.reason || '').startsWith('需人工確認'),
))
const skippable = computed(() => (details.value?.failures || []).filter((item) => !item.ignored))

/** 人工判定版本：同型號、同版本的設備一起適用，所以一題只送一次也可以，逐台送最單純。 */
async function judgeVersions(items, verdict) {
  if (batching.value) return
  if (items.length > 1 && !window.confirm(`這 ${items.length} 台的版本都算符合標準？`)) return
  batching.value = true
  try {
    for (const item of items) {
      await api.put(`/inventory/${maintenanceId.value}/version-override`, {
        device_id: item.device_id, verdict,
      })
    }
    actionError.value = ''
  } catch (e) {
    actionError.value = e.response?.data?.detail || '沒有存成功'
  } finally {
    batching.value = false
  }
  await fetchSummary()
}


async function ignoreAll() {
  if (batching.value) return
  batching.value = true  // 先擋住：連點兩下會送兩輪，第二輪把剛略過的又切回來
  const key = selected.value
  try {
    // 用最新的清單：別人剛略過的那幾台不要被這次切回來
    await fetchDetails()
    const items = skippable.value
    if (!items.length) return
    const title = selectedCheck.value?.title || ''
    if (!window.confirm(
      `列出的 ${items.length} 台設備的「${title}」都略過？略過後算通過，不再提醒。`,
    )) return
    for (const item of items) {
      await api.put(
        `/dashboard/maintenance/${maintenanceId.value}/device/${item.device_id}/toggle-ignore/${key}`,
      )
    }
    actionError.value = ''
  } catch (e) {
    actionError.value = e.response?.data?.detail || '無法變更'
  } finally {
    batching.value = false
  }
  await fetchSummary()
}

async function toggleIgnore(item, event) {
  const title = selectedCheck.value?.title || ''
  if (!item.ignored && !window.confirm(
    `略過後，${item.device} 的「${title}」會算通過，不再提醒。確定要略過嗎？`,
  )) {
    if (event?.target) event.target.checked = item.ignored // 取消了：勾選框還原
    return
  }
  try {
    await api.put(
      `/dashboard/maintenance/${maintenanceId.value}/device/${item.device_id}/toggle-ignore/${selected.value}`,
    )
    actionError.value = ''
  } catch (e) {
    actionError.value = e.response?.data?.detail || '無法變更'
    if (event?.target) event.target.checked = item.ignored // 沒改成：勾選框還原
  }
  await fetchSummary()
}

function closeDialogs() {
  showStandards.value = false
  fetchSummary()
}

async function exportReport(download) {
  showExportMenu.value = false
  // 預覽的分頁要在點下去的當下開：等資料回來才開會被瀏覽器擋掉
  const tab = download ? null : window.open('', '_blank')
  try {
    const response = await api.get(
      `/reports/maintenance/${encodeURIComponent(maintenanceId.value)}/export`,
      { responseType: 'blob' },
    )
    const url = URL.createObjectURL(new Blob([response.data], { type: 'text/html;charset=utf-8' }))
    actionError.value = ''
    if (download) saveAs(url, `acceptance_report_${maintenanceId.value}.html`)
    else if (tab) tab.location.href = url
    else actionError.value = '瀏覽器擋掉了新分頁，請允許這個網站開新分頁'
  } catch {
    tab?.close()
    actionError.value = '報告匯出失敗'
  }
}

async function exportDevicesCsv() {
  showExportMenu.value = false
  try {
    const response = await api.get(
      `/reports/maintenance/${encodeURIComponent(maintenanceId.value)}/devices-csv`,
      { responseType: 'blob' },
    )
    saveAs(URL.createObjectURL(response.data), `device_acceptance_${maintenanceId.value}.csv`)
  } catch {
    actionError.value = '設備驗收匯出失敗'
  }
}

function saveAs(url, name) {
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

// ── 自動更新 ──
let pollTimer = null
let pollMs = 30000

function startPolling() {
  clearInterval(pollTimer)
  if (alive && maintenanceId.value) pollTimer = setInterval(fetchSummary, pollMs)
}

const closeExportMenu = () => { showExportMenu.value = false }

watch(maintenanceId, () => {
  actionError.value = ''
  summary.value = null
  details.value = null
  selected.value = ''
  fetchSummary()
  startPolling()
})

onMounted(async () => {
  document.addEventListener('click', closeExportMenu)
  try {
    const { data } = await api.get('/dashboard/config/frontend')
    if (data.polling_interval_seconds > 0) pollMs = data.polling_interval_seconds * 1000
  } catch {
    // 用預設的 30 秒
  }
  await fetchSummary()
  startPolling()
})

onUnmounted(() => {
  alive = false
  clearInterval(pollTimer)
  document.removeEventListener('click', closeExportMenu)
})
</script>

<style scoped>
.panel {
  @apply bg-slate-900 rounded-lg border border-slate-800 px-5 py-4;
}
.panel-title {
  @apply text-[15px] font-semibold text-slate-100;
}
.dash-btn {
  @apply px-3 py-1.5 text-xs rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed;
}
.dash-overlay {
  @apply fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-16;
}
.dash-dialog {
  @apply bg-slate-800/95 rounded-2xl border border-slate-600/40 w-full shadow-2xl;
}
.dash-dialog-head {
  @apply flex justify-between items-center px-5 py-4 border-b border-slate-700;
}
/* 原因標籤：紅＝不通過、黃＝待處理；介面名稱最醒目，補充數字最小 */
.why { @apply inline-block mr-1.5 my-0.5 px-1.5 py-px rounded border text-xs; }
.why.bad { @apply text-red-200 border-red-500/40 bg-red-500/10; }
.why.warn { @apply text-amber-200 border-amber-500/30 bg-amber-500/5; }
.why.quiet { @apply text-slate-400 border-slate-700; }
.why b { @apply mr-1.5 font-mono font-semibold text-slate-50; }
.why small { @apply ml-1.5 text-[11px] text-slate-400; }
</style>
