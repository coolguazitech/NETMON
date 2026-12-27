<template>
  <div class="px-3 py-3">
    <!-- 標題 + 匯出 -->
    <div class="flex items-center gap-4 mb-4">
      <h1 class="text-lg font-semibold text-slate-100">驗收總覽</h1>
      <div v-if="maintenanceId" class="relative" data-test="export">
        <button class="dash-btn bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-200" @click.stop="showExportMenu = !showExportMenu">
          匯出報告 <span class="text-[12px]">▼</span>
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
      請先在上方選擇專案。
    </p>

    <template v-else-if="loaded">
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

      <!-- 上：趨勢一整條（矮矮的時間軸）；下：兩個驗收的圓環並排（手機改單欄） -->
      <div class="grid grid-cols-1 gap-[14px] mb-[14px]">
        <TrendChart v-model:hours="rangeHours" :points="history" :interval-seconds="historyInterval" />
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-[14px] items-stretch">
        <!-- 比對（客戶端） -->
        <section class="panel" data-test="clients">
          <div class="flex items-center justify-between mb-4">
            <h2 class="panel-title">客戶端<HelpTip class="ml-2.5" data-test="client-help">以 MAC 為準。Ping 得到：連線狀態、速率、雙工、VLAN、ACL 和第一次 Ping 通時一樣是通過，不一樣是待確認。Ping 不到：以前通過是不通過，從來沒通是待確認。位置只標示，不算。</HelpTip></h2>
            <router-link to="/clients" class="btn-mini">看全部 →</router-link>
          </div>
          <template v-if="clients.total">
            <div class="flex items-center gap-6">
              <StatusRing
                :segments="[
                  { key: 'ok', value: clients.ok + clients.moved, color: RING.ok },
                  { key: 'fail', value: clients.fail, color: RING.bad },
                  { key: 'pending', value: clients.pending || 0, color: RING.warn },
                ]"
                :text="clients.pass_rate + '%'"
                :text-color="RING_TEXT[clients.fail ? 'error' : clients.pending ? 'pending' : 'success']"
                :size="136"
                label="客戶端通過率"
                data-test="client-rate"
              />
              <div class="legend">
                <span :class="clients.fail ? 'text-red-300' : 'text-slate-500'"><i class="ico bad"></i><b>{{ clients.fail }}</b> 不通過</span>
                <span v-if="clients.pending" class="text-amber-300" title="Ping 得到但指標和基準不一樣，或從來沒有 Ping 通過：到「客戶端」看過後按通過" data-test="client-pending"><i class="ico warn"></i><b>{{ clients.pending }}</b> 待確認</span>
                <span class="text-emerald-300"><i class="ico ok"></i><b>{{ clients.ok + clients.moved }}</b> 通過<span v-if="clients.moved" class="text-slate-500" title="換了交換器或介面，不影響驗收">（其中 {{ clients.moved }} 個換了位置）</span></span>
              </div>
              <div class="side">
                <p class="side-head">通過率走勢</p>
                <Sparkline :values="history.map((p) => p.client_rate)" :width="320" :height="60" fill stretch title="這段時間的客戶端通過率" data-test="client-spark" />
                <TrendChanges class="mt-3" :points="liveHistory" side="client" data-test="client-changes" />
              </div>
            </div>
            <p v-if="clients.outside || clients.uncertain || clients.no_ip" class="mt-3 text-xs text-slate-400" data-test="client-notes">
              <span v-if="clients.outside" class="mr-3" title="只在往上層的介面看得到：它接的設備不在這批設備裡。位置不影響驗收"><b class="tabular-nums">{{ clients.outside }}</b> 個不在這批設備底下</span>
              <span v-if="clients.uncertain" class="mr-3 text-amber-300/90" title="同一個 MAC 同時出現在兩個以上不是 Port-Channel 的介面，通常是有交換器互連沒有綁 Port-Channel"><b class="tabular-nums">{{ clients.uncertain }}</b> 個位置不確定</span>
              <span v-if="clients.no_ip" title="閘道的 ARP 表裡查不到，沒辦法 Ping，所以算待確認"><b class="tabular-nums">{{ clients.no_ip }}</b> 個沒有 IP</span>
            </p>
          </template>
          <p v-else class="text-sm text-slate-500" data-test="clients-empty">還沒有客戶端資料。撈取設備後，系統會從 MAC 表和閘道的 ARP 表自動找出客戶端。</p>
        </section>

        <!-- 設備驗收 -->
        <section class="panel" data-test="devices">
          <div class="flex items-center justify-between mb-4">
            <h2 class="panel-title">設備驗收<HelpTip class="ml-2.5" data-test="device-help">只看列入驗收的 {{ scope.in_scope }} 台設備<template v-if="scope.not_in_scope">（另有 {{ scope.not_in_scope }} 台不列入驗收）</template>。版本、電源、風扇、光模組、介面錯誤、UPLINK 會定時自動撈；要馬上更新請到「設備」按「撈取全部」。</HelpTip><span
              v-if="fullCollect" class="age" :class="fullCollect.old ? 'text-amber-300' : ''"
              data-test="full-collect-age"
            >{{ fullCollect.text }}撈的</span></h2>
            <router-link to="/inventory" class="btn-mini">看設備 →</router-link>
          </div>
          <template v-if="overall.total_count">
            <div class="flex items-center gap-6">
              <StatusRing
                :segments="[
                  { key: 'ok', value: overall.pass_count, color: RING.ok },
                  { key: 'fail', value: overall.fail_count, color: RING.bad },
                  { key: 'pending', value: overall.pending_count, color: RING.warn },
                ]"
                :text="overall.pass_rate + '%'"
                :text-color="RING_TEXT[overall.status] || RING_TEXT.none"
                :size="136"
                label="設備驗收通過率"
                data-test="device-rate"
              />
              <div class="legend">
                <span :class="overall.fail_count ? 'text-red-300' : 'text-slate-500'"><i class="ico bad"></i><b>{{ overall.fail_count }}</b> 不通過</span>
                <span :class="overall.pending_count ? 'text-amber-300' : 'text-slate-500'" title="還不能判定：等你核對、等 AI、設備連不到，或設備輸出裡沒有可判定的資訊"><i class="ico warn"></i><b>{{ overall.pending_count }}</b> 待確認</span>
                <span class="text-emerald-300"><i class="ico ok"></i><b>{{ overall.pass_count }}</b> 通過</span>
              </div>
              <div class="side">
                <p class="side-head">通過率走勢</p>
                <Sparkline :values="history.map((p) => p.device_rate)" :width="320" :height="60" fill stretch title="這段時間的設備通過率" data-test="device-spark" />
                <TrendChanges class="mt-3" :points="liveHistory" side="device" data-test="device-changes" />
              </div>
            </div>
          </template>
          <p v-else class="text-sm text-slate-500" data-test="devices-empty">還沒有驗收項目。先到「設備」頁加入設備並撈取。</p>
        </section>
        </div>
      </div>

      <!-- 各項目：同一排、同樣大小、固定順序；顏色只用在數字上，選中的那一格用操作色框起來 -->
      <div class="checks mb-4" data-test="checks">
        <button
          v-for="[key, check] in checks"
          :key="key"
          class="check"
          :class="[{ on: selected === key }, !check.total_count ? 'tone-none' : check.fail_count ? 'tone-bad' : check.pending_count ? 'tone-warn' : 'tone-ok']"
          :data-test="'card-' + key"
          @click="select(key)"
        >
          <div class="name">{{ check.title }}</div>
          <div class="main" :data-test="'main-' + key">
            <span v-if="!check.total_count" class="none">{{ emptyHint(key) }}</span>
            <template v-else>
              <!-- 和上面兩張卡同一種畫法：圓環寫通過率，旁邊寫幾台過、幾台不過 -->
              <StatusRing
                :segments="[
                  { key: 'ok', value: check.pass_count, color: RING.ok },
                  { key: 'fail', value: check.fail_count, color: RING.bad },
                  { key: 'pending', value: check.pending_count, color: RING.warn },
                ]"
                :text="rateOf(check) + '%'"
                :text-color="RING_TEXT[check.fail_count ? 'error' : check.pending_count ? 'pending' : 'success']"
                :size="68" big-text
                :label="check.title + '通過率'"
              />
              <span class="counts">
                <span class="ok"><b>{{ check.pass_count }}</b> 通過</span>
                <span :class="check.fail_count ? 'bad' : 'zero'"><b>{{ check.fail_count }}</b> 不通過</span>
                <span v-if="check.pending_count" class="warn"><b>{{ check.pending_count }}</b> 待確認</span>
              </span>
            </template>
          </div>
        </button>
      </div>

      <!-- 選中項目的明細 -->
      <section v-if="selectedCheck" ref="detailsPanel" :key="selected" class="panel overflow-x-auto" :style="holdHeight ? { minHeight: holdHeight + 'px' } : null" data-test="details">
        <div class="flex flex-wrap items-center gap-x-3 gap-y-2 mb-3">
          <h2 class="panel-title">{{ selectedCheck.title }}<HelpTip v-if="ruleOf(selected)" class="ml-2.5" data-test="rule-help">{{ ruleOf(selected) }}</HelpTip></h2>
          <button
            v-if="selected === 'version'"
            class="dash-btn bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-200 ml-auto"
            data-test="open-standards"
            @click="showStandards = true"
          >版本標準</button>
          <button
            v-if="selected === 'error_count' && canWrite"
            class="dash-btn bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-200 ml-auto"
            title="施工造成的錯誤不再計較：以現在的計數為新基準，之後再增加才算不通過"
            data-test="rebase-all"
            @click="rebaseErrors(null)"
          >全部重新起算</button>
          <button
            v-if="selected === 'version' && canWrite && versionUnsure.length > 1"
            class="dash-btn bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-200"
            title="「待確認」的這幾台都算符合標準（同型號、同版本的一起適用）"
            :disabled="batching"
            data-test="version-match-all"
            @click="judgeVersions(versionUnsure, 'match')"
          >待確認的 {{ versionUnsure.length }} 台都算符合</button>
        </div>

        <!-- UPLINK：直接在這裡核對，不用另外開視窗 -->
        <UplinkReview
          v-if="selected === 'uplink'"
          :key="maintenanceId"
          :maintenance-id="maintenanceId"
          :can-write="canWrite"
          :tick="tick"
          :show="uplinkShow"
          @changed="fetchSummary"
          @loaded="holdHeight = 0"
        />
        <p v-else-if="!details" class="text-xs text-slate-500">載入中…</p>
        <p v-else-if="!allItems.length" class="text-sm text-emerald-300" data-test="all-pass">
          {{ selectedCheck.total_count ? '全部通過。' : emptyHint(selected) }}
        </p>
        <template v-else>
        <!-- 通過的也列得出來：不同意系統的判定時才有地方改 -->
        <div class="flex flex-wrap items-center gap-2 mb-3">
          <button
            v-for="t in detailTabs"
            :key="t.key"
            class="px-2.5 py-1 text-xs rounded-md border transition-colors"
            :class="shownTab === t.key
              ? 'bg-slate-800 text-slate-50 border-slate-500'
              : 'text-slate-400 border-slate-700 hover:text-slate-200'"
            :data-test="'tab-' + t.key"
            @click="detailTab = t.key"
          >{{ t.label }} <span class="tabular-nums opacity-70">{{ t.count }}</span></button>
          <input
            v-model="detailSearch"
            type="text"
            placeholder="搜尋設備"
            class="ml-auto w-40 px-2.5 py-1 text-xs rounded-lg bg-slate-900/60 border border-slate-600 text-slate-200 placeholder-slate-500 focus:outline-none focus:border-cyan-500/50"
            data-test="detail-search"
          />
        </div>
        <div v-if="pickedItems.length" class="picked-bar" data-test="picked-bar">
          <span>已選 {{ pickedItems.length }} 台</span>
          <button v-if="pickedItems.some((i) => !i.ignored)" class="btn-quiet" title="這個項目不驗收：算通過，不再提醒" :disabled="batching" data-test="skip-picked" @click="setPickedIgnored(true)">略過所選</button>
          <button v-if="pickedItems.some((i) => i.ignored)" class="btn-quiet" title="重新列入這個項目的驗收" :disabled="batching" data-test="unskip-picked" @click="setPickedIgnored(false)">取消略過</button>
          <button class="btn-quiet ml-auto" data-test="clear-picked" @click="picked = new Set()">取消選取</button>
        </div>
        <table class="tbl min-w-full text-xs">
          <thead>
            <tr>
              <th v-if="showPick" class="py-2 pl-3 pr-0 w-8">
                <input
                  type="checkbox"
                  title="選取全部"
                  :checked="pickable.length > 0 && pickable.every((i) => picked.has(i.device_id))"
                  data-test="pick-all"
                  @change="pickAll($event.target.checked)"
                />
              </th>
              <th class="py-2 px-3 w-24">狀態</th>
              <th class="py-2 px-3">設備</th>
              <th class="py-2 px-3">原因</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!rows.length" class="flat"><td :colspan="showPick ? 4 : 3" class="py-3 px-3 text-slate-500" data-test="tab-empty">這一頁沒有設備。</td></tr>
            <template v-for="item in rows" :key="item.device + item.reason">
            <tr
              :class="[item.ignored ? 'opacity-50' : '', RAW_ITEM[selected] ? 'cursor-pointer' : 'flat']"
              :title="RAW_ITEM[selected] ? '點一下看這台撈到的資料' : ''"
              :data-test="'item-' + item.device"
              @click="toggleRaw(item)"
            >
              <td v-if="showPick" class="py-2 pl-3 pr-0" @click.stop>
                <input
                  v-if="item.state !== 'pass'"
                  type="checkbox"
                  :checked="picked.has(item.device_id)"
                  :data-test="'pick-' + item.device"
                  @change="pick(item, $event.target.checked)"
                />
              </td>
              <td class="py-2 px-3 whitespace-nowrap">
                <span v-if="item.ignored" class="tag">已略過</span>
                <span v-else-if="item.state === 'pass'" class="tag fine" data-test="state-pass">通過</span>
                <span v-else-if="item.state === 'fail'" class="tag plain bad" data-test="state-fail"><i class="ico bad mr-1"></i>不通過</span>
                <span v-else class="tag plain warn"><i class="ico warn mr-1"></i>待確認</span>
              </td>
              <td class="py-2 px-3 text-slate-100 whitespace-nowrap">
                <DeviceName :name="item.device" :max="40" link />
                <span v-if="item.ip && item.ip !== item.device" class="text-slate-500 ml-1">{{ item.ip }}</span>
                <span v-if="RAW_ITEM[selected]" class="btn-mini ml-2" :data-test="'raw-toggle-' + item.device">資料 {{ openItem === item.device_id ? '▴' : '▾' }}</span>
              </td>
              <td class="py-2 px-3 text-slate-300" :data-test="'reason-' + item.device">
                <span v-if="why(item).lead" class="mr-1 text-[12px] text-slate-500">{{ why(item).lead }}</span>
                <span
                  v-for="(part, i) in why(item).pieces"
                  :key="i"
                  class="why"
                  :class="item.ignored || item.state === 'pass' ? 'quiet' : item.state === 'fail' ? 'bad' : 'warn'"
                  :title="part.note"
                ><b v-if="part.port">{{ part.port }}</b>{{ part.body }}<small v-if="part.note">{{ part.note }}</small></span>
                <span v-if="why(item).tail" class="text-[12px] text-slate-500">{{ why(item).tail }}</span>
                <button
                  v-if="selected === 'error_count' && canWrite && item.state === 'fail'"
                  class="btn-mini ml-2"
                  title="以這台現在的計數為新基準，之後再增加才算不通過"
                  :data-test="'rebase-' + item.device"
                  @click.stop="rebaseErrors([item.device_id])"
                >重新起算</button>
                <template v-if="selected === 'version' && canWrite && !item.ignored && isVersionVerdict(item)">
                  <button
                    v-if="item.state !== 'pass'"
                    class="btn-mini ml-2"
                    title="同型號、同版本的設備一起適用"
                    :data-test="'version-match-' + item.device"
                    @click.stop="judgeVersions([item], 'match')"
                  >算符合</button>
                  <!-- 字面一模一樣的通過不用人判；AI 判的、人改過的才給改 -->
                  <button
                    v-if="item.state !== 'fail' && (item.state !== 'pass' || item.ai || item.manual)"
                    class="btn-mini ml-1"
                    :data-test="'version-mismatch-' + item.device"
                    @click.stop="judgeVersions([item], 'mismatch')"
                  >算不符合</button>
                  <button
                    v-if="item.manual"
                    class="btn-mini ml-1"
                    title="取消人工判定，回到系統的判定"
                    :data-test="'version-clear-' + item.device"
                    @click.stop="judgeVersions([item], null)"
                  >取消判定</button>
                </template>
                <AiBadge
                  v-if="item.ai"
                  :kind="item.ai === 'AI 判定' ? 'judged' : 'parsed'"
                  class="ml-1"
                  :data-test="'item-ai-' + item.device"
                />
              </td>
            </tr>
            <!-- 展開：這台設備這個項目撈到的原始資料 -->
            <tr v-if="openItem === item.device_id && RAW_ITEM[selected]" class="flat" :data-test="'raw-' + item.device">
              <td :colspan="showPick ? 4 : 3" class="px-3 py-2 bg-slate-900/50">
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
                      <tr v-for="(r, i) in raw.rows" :key="i" class="border-t border-slate-700">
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
        </template>
      </section>
    </template>

    <p v-else-if="!fetchError" class="text-sm text-slate-500 py-10 text-center" data-test="loading">載入中…</p>

    <!-- 版本標準 -->
    <teleport to="body">
      <div v-if="showStandards" class="dash-overlay" @mousedown.self="closeDialogs">
        <div class="dash-dialog max-w-xl">
          <div class="dash-dialog-head">
            <h3 class="text-slate-50 font-semibold">版本標準</h3>
            <button class="modal-close" title="關閉" aria-label="關閉" @click="closeDialogs">✕</button>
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
import StatusRing from '@/components/StatusRing.vue'
import Sparkline from '@/components/Sparkline.vue'
import TrendChart from '@/components/TrendChart.vue'
import TrendChanges from '@/components/TrendChanges.vue'
import HelpTip from '@/components/HelpTip.vue'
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
// 趨勢圖：這段時間每一次紀錄的驗收統計
const history = ref([])
const historyInterval = ref(600)
const rangeHours = ref(6)

const loaded = computed(() => !!summary.value)
const checks = computed(() => Object.entries(summary.value?.indicators || {}))
const selectedCheck = computed(() => summary.value?.indicators?.[selected.value] || null)
const overall = computed(() => summary.value?.overall || {})
const clients = computed(() => summary.value?.clients || { total: 0 })
// 趨勢每 10 分鐘才記一筆；「最近變化」後面接上現在的數字，
// 左邊的數字一變這裡就跟著有一筆，不用等下一次記錄
const liveHistory = computed(() => {
  if (!summary.value || !history.value.length) return history.value
  const c = clients.value, o = overall.value
  return [...history.value, {
    at: new Date().toISOString(),
    client_total: c.total || 0, client_fail: c.fail || 0, client_pending: c.pending || 0,
    device_total: o.total_count || 0, device_fail: o.fail_count || 0, device_pending: o.pending_count || 0,
  }]
})
const scope = computed(() => summary.value?.devices || { in_scope: 0, not_in_scope: 0 })

// 每個項目怎麼判，一句話（讓使用者知道不需要自己設期望）
const RULES = {
  ping: '現在 Ping 得到就通過。',
  version: '每個型號設一條標準版本（含補丁），由 AI 判定，完全吻合才通過。',
  uplink: '',  // 核對清單自己有說明，不重複
  transceiver: '用每顆模組自己的告警門檻判定；有模組沒有門檻就列為待確認。介面沒有連上的模組不判收發光。',
  power: '設備回報的電源全部正常、而且正常的數量沒有比第一次撈到時少就通過。空槽不算。',
  fan: '設備回報的風扇全部正常、而且正常的數量沒有比第一次撈到時少就通過。',
  error_count: '和基準比，錯誤計數有增加就不通過。基準是這台設備第一次撈到時的計數，按「重新起算」後改成當下的計數。',
}
const ruleOf = (key) => RULES[key] || ''
const emptyHint = (key) => ({
  version: '還沒設定版本標準',
  uplink: '沒有需要核對 UPLINK 的設備',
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

const rateOf = (check) => Math.floor((check.pass_count / check.total_count) * 100)

// 點了就捲到下面的明細


// 從提醒點到 UPLINK 時要停在哪一頁
const uplinkShow = ref(null)
function open(key) {
  select(key)
  detailsPanel.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
}

// 一個專案照順序要做的事；每一步列出還差什麼，點了直接到該做的地方
// 圓環的顏色：通過青綠、待確認琥珀、不通過紅
const RING = { ok: 'var(--ok)', warn: 'var(--warn)', bad: 'var(--bad)' }
const RING_TEXT = { success: 'var(--ok-text)', pending: 'var(--warn-text)', waiting: 'var(--warn-text)', error: 'var(--bad-text)', none: 'var(--ink)' }

const holdHeight = ref(0)
const seenDetails = new Map()

async function fetchDetails() {
  if (!maintenanceId.value || !selected.value) return
  const key = selected.value
  const id = maintenanceId.value
  // 中途換了項目或換了專案：這個回應不要了
  const current = () => key === selected.value && id === maintenanceId.value
  try {
    const { data } = await api.get(
      `/dashboard/maintenance/${id}/indicator/${key}/details`,
    )
    if (current()) {
      details.value = data.failures ? data : null
      if (details.value) seenDetails.set(`${id}/${key}`, details.value)
      // UPLINK 的內容是它自己載的：等它載完才放開高度
      if (key !== 'uplink') holdHeight.value = 0
    }
  } catch (e) {
    if (current()) { actionError.value = e?.response?.data?.detail || '明細沒有載入成功'; holdHeight.value = 0 }
  }
}

async function fetchHistory() {
  if (!maintenanceId.value) return
  const id = maintenanceId.value
  const hours = rangeHours.value
  try {
    const { data } = await api.get(`/dashboard/maintenance/${id}/history`, { params: { hours } })
    if (id !== maintenanceId.value || hours !== rangeHours.value) return
    history.value = data?.points || []
    historyInterval.value = data?.interval_seconds || 600
  } catch {
    // 趨勢圖只是輔助：載不到就維持原樣，不擋其他內容
  }
}

async function fetchSummary() {
  if (!maintenanceId.value) return
  const id = maintenanceId.value
  fetchHistory()
  try {
    const { data } = await api.get(`/dashboard/maintenance/${id}/summary`)
    if (id !== maintenanceId.value) return // 中途切換了專案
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
      uplinkShow.value = route.query.show ? { tab: route.query.show } : null
      detailTab.value = route.query.show || ''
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
  uplinkShow.value = route.query.show ? { tab: route.query.show } : null
  detailTab.value = route.query.show || ''
  router?.replace?.({ query: {} })
})

function select(key) {
  if (batching.value) return  // 批次進行中換項目，剩下的會送到別的項目去
  // 換項目時明細區先維持原本的高度、看過的先顯示上次的內容：
  // 不然它會先縮成一行「載入中」再撐開，整頁跟著跳一下
  holdHeight.value = detailsPanel.value?.offsetHeight || 0
  selected.value = key
  details.value = seenDetails.get(`${maintenanceId.value}/${key}`) || null
  openItem.value = null
  uplinkShow.value = null
  detailTab.value = ''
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
  let text = item.reason || item.detail || ''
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
const isVersionVerdict = (item) => /標準 /.test(item.reason || item.detail || '')
const versionUnsure = computed(() => (details.value?.failures || []).filter(
  (item) => !item.ignored && (item.reason || '').startsWith('待確認'),
))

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


const picked = ref(new Set())
const pickedItems = computed(
  () => (details.value?.failures || []).filter((item) => picked.value.has(item.device_id)),
)
// 明細的分頁：不通過 / 待確認 / 已通過 / 已略過 / 全部
const detailTab = ref('')
const allItems = computed(() => [...(details.value?.failures || []), ...(details.value?.passed || [])])
const inTab = {
  pending: (i) => !i.ignored && i.state !== 'fail' && i.state !== 'pass',
  fail: (i) => !i.ignored && i.state === 'fail',
  passed: (i) => i.state === 'pass',
  skipped: (i) => !!i.ignored,
  all: () => true,
}
const detailTabs = computed(() => {
  const count = (key) => allItems.value.filter(inTab[key]).length
  return [
    { key: 'pending', label: '待確認', count: count('pending') },
    // 沒有的時候不佔位置；正在看那一頁時留著
    ...(count('fail') || detailTab.value === 'fail' ? [{ key: 'fail', label: '不通過', count: count('fail') }] : []),
    { key: 'passed', label: '已通過', count: count('passed') },
    ...(count('skipped') || detailTab.value === 'skipped' ? [{ key: 'skipped', label: '已略過', count: count('skipped') }] : []),
    { key: 'all', label: '全部', count: allItems.value.length },
  ]
})
// 沒有特別選：先看不通過，沒有就看待確認，都沒有才是已通過
const shownTab = computed(() => {
  const has = (key) => detailTabs.value.some((t) => t.key === key && t.count)
  if (detailTab.value && detailTabs.value.some((t) => t.key === detailTab.value)) return detailTab.value
  return has('fail') ? 'fail' : has('pending') ? 'pending' : 'passed'
})
// 每個項目的明細都能搜設備（名稱或 IP），和 UPLINK 那一頁一樣
const detailSearch = ref('')
const rows = computed(() => {
  const term = detailSearch.value.trim().toLowerCase()
  return allItems.value.filter(inTab[shownTab.value]).filter((item) => !term
    || [item.device, item.ip].some((text) => (text || '').toLowerCase().includes(term)))
})
// 略過只對沒通過的有意義
const pickable = computed(() => rows.value.filter((i) => i.state !== 'pass'))
// 這一頁沒有可以略過的（例如都是通過的）：整欄勾選框不出現
const showPick = computed(() => canWrite.value && pickable.value.length > 0)
function pick(item, on) {
  const next = new Set(picked.value)
  if (on) next.add(item.device_id)
  else next.delete(item.device_id)
  picked.value = next
}
function pickAll(on) {
  picked.value = new Set(on ? pickable.value.map((item) => item.device_id) : [])
}
watch([selected, maintenanceId, detailTab], () => { picked.value = new Set() })
watch([selected, maintenanceId], () => { detailSearch.value = '' })

/** 勾選的設備一起略過 / 取消略過：只問一次。 */
async function setPickedIgnored(ignored) {
  if (batching.value) return
  batching.value = true  // 先擋住：連點兩下會送兩輪，第二輪把剛改的又切回來
  const key = selected.value
  // 留在這一頁：這一頁清空了也不自動跳走，選取才留得住
  const keep = new Set(picked.value)
  if (!detailTab.value) {
    detailTab.value = shownTab.value
    await nextTick()
  }
  try {
    picked.value = keep
    // 用最新的清單：別人剛改過的那幾台不要被這次切回去
    await fetchDetails()
    const items = pickedItems.value.filter((item) => !!item.ignored !== ignored)
    if (!items.length) return
    const title = selectedCheck.value?.title || ''
    if (ignored && !window.confirm(
      `所選 ${items.length} 台設備的「${title}」都略過？略過後算通過，不再提醒。`,
    )) return
    for (const item of items) {
      await api.put(
        `/dashboard/maintenance/${maintenanceId.value}/device/${item.device_id}/toggle-ignore/${key}`,
      )
    }
    // 略過後選取先留著：按錯了旁邊的「取消略過」馬上改得回來
    if (!ignored) picked.value = new Set()
    actionError.value = ''
  } catch (e) {
    actionError.value = e.response?.data?.detail || '無法變更'
  } finally {
    batching.value = false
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

watch(rangeHours, fetchHistory)
watch(maintenanceId, () => {
  history.value = []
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
/* 每個項目一張小卡：名稱 → 圓環（通過率）和幾台過、幾台不過。選中的用操作色框起來 */
.checks { @apply grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-7; gap: 12px; }
.check {
  @apply relative grid items-center text-left px-4 pt-3 pb-3.5 rounded-xl border border-slate-700 bg-slate-900 whitespace-normal;
  grid-template-columns: auto 1fr; column-gap: 12px; row-gap: 10px;
  transition: border-color 0.15s, background-color 0.15s, transform 0.15s;
}
.check:hover { @apply bg-slate-800 border-slate-600; transform: translateY(-1px); }
.check.on { @apply border-cyan-500; background: color-mix(in srgb, var(--action) 14%, var(--panel)); }
/* 選中的那張往下指著它的明細 */
/* 選中的那一刻：一個圓從中間擴散開來再淡掉（畫在卡片裡面，不超出圓角） */
.check.on::before {
  content: ''; position: absolute; inset: 0; border-radius: inherit; pointer-events: none;
  background: radial-gradient(circle closest-side, color-mix(in srgb, var(--action) 55%, transparent) 97%, transparent) center / 0 0 no-repeat;
  animation: check-ripple 0.55s cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes check-ripple {
  from { background-size: 0% 0%; opacity: 0.9; }
  to { background-size: 320% 320%; opacity: 0; }
}
@media (prefers-reduced-motion: reduce) { .check.on::before { animation: none; opacity: 0; } }
.check.on::after {
  content: ''; position: absolute; left: 50%; bottom: -6px; width: 10px; height: 10px;
  transform: translateX(-50%) rotate(45deg); border-bottom-right-radius: 3px;
  @apply border-r border-b border-cyan-500;
  background: color-mix(in srgb, var(--action) 14%, var(--panel));
}
/* 字：項目名稱是小標，通過數是主角（大、緊），分母和「通過」退到後面 */
.check .name { @apply text-[15px] font-semibold text-slate-100 truncate; letter-spacing: 0.02em; grid-column: 1 / -1; }
.check .main { display: contents; }
.check .counts { @apply flex flex-col justify-center gap-0.5 text-[13px] leading-[18px] tabular-nums whitespace-nowrap min-w-0; }
.check .counts b { @apply mr-1 font-semibold text-[15px]; }
.check .counts .ok { color: var(--ok-text); }
.check .counts .bad { color: var(--bad-text); }
.check .counts .warn { color: var(--warn-text); }
.check .counts .zero { @apply text-slate-500; }
.check .none { @apply text-xs text-slate-500; grid-column: 1 / -1; }
.panel-title :deep(svg) { vertical-align: middle; }
.panel {
  @apply bg-slate-900 rounded-2xl border border-slate-700;
  padding: 18px;
}
/* 圓環右邊那一欄：走勢線在上、變化紀錄在下 */
.side { @apply flex-1 min-w-0 self-stretch pl-6 border-l border-slate-700; }
.side-head { @apply mb-1 text-xs text-slate-500; }
/* 兩欄並排但還不夠寬時（和手機）：先讓出位置給圓環和數字 */
@media (max-width: 640px), (min-width: 1024px) and (max-width: 1379px) { .side { display: none; } }
.panel-title .age { @apply ml-3 text-xs font-normal text-slate-500; }
.legend { @apply shrink-0 flex flex-col gap-2.5 text-[15px]; }
.legend > span { @apply flex flex-wrap items-baseline; }
.legend .ico { @apply mr-1.5 self-center; }
.legend b { @apply mr-2 tabular-nums font-semibold text-xl leading-6; }
.panel-title {
  @apply text-base font-semibold text-slate-100;
}
.dash-btn {
  @apply px-3.5 py-[5px] text-[13px] leading-5 rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed;
}
.dash-overlay {
  @apply fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-16;
}
.dash-dialog {
  @apply bg-slate-900 rounded-2xl border border-slate-700 w-full shadow-lg;
}
.dash-dialog-head {
  @apply flex justify-between items-center px-5 py-4 border-b border-slate-700;
}
/* 原因標籤：紅＝不通過、黃＝待確認；介面名稱最醒目，補充數字最小 */
.why { @apply inline-block mr-1.5 my-0.5 px-1.5 py-px rounded border text-xs; }
.why.bad { @apply text-red-200 border-red-500/40 bg-red-500/10; }
.why.warn { @apply text-amber-200 border-amber-500/30 bg-amber-500/5; }
.why.quiet { @apply text-slate-400 border-slate-700; }
.why b { @apply mr-1.5 font-mono font-semibold text-slate-50; }
.why small { @apply ml-1.5 text-[12px] text-slate-400; }
</style>
