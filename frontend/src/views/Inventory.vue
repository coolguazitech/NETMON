<template>
  <div class="px-3 py-3">
    <!-- 標題列 -->
    <div class="flex flex-wrap items-center gap-3 mb-3">
      <h1 class="text-lg font-semibold text-slate-100">設備</h1>

      <span
        v-if="inventory.tenant_group"
        class="px-2 py-0.5 text-xs rounded border bg-cyan-500/10 text-cyan-300 border-cyan-500/20"
        data-test="fab-badge"
      >廠區 {{ inventory.tenant_group }}</span>

      <span v-if="lastRunText" class="text-xs text-slate-500" data-test="last-run">{{ lastRunText }}</span>
      <span
        v-if="inventory.first_full_collect" class="text-xs text-slate-500"
        title="第一次完整撈取的結果，之後都和它比" data-test="baseline-at"
      >· 維修前快照 {{ formatTime(inventory.first_full_collect) }}</span>

      <!-- 工具列：主要動作只有「撈取全部」；其他的收進選單 -->
      <div class="ml-auto flex flex-wrap items-center gap-2" v-if="devices.length">
        <button v-if="canWrite" class="btn-quiet" data-test="open-add" @click="showAdd = true">加入 IP</button>
        <div v-if="canWrite" class="relative">
          <span class="split">
            <!-- 進行中的那次只撈客戶端項目時，仍然可以按：會排在它後面接著跑 -->
            <button
              class="btn-go"
              :disabled="fullBusy"
              :title="running && !fullBusy ? '目前這次只撈客戶端項目；按下後會在它結束時接著撈取全部項目' : ''"
              data-test="collect-full"
              @click="startCollect('full')"
            >{{ fullQueued ? '完整撈取排隊中…' : fullBusy ? '撈取中…' : '撈取全部' }}</button>
            <button
              class="btn-go caret" title="其他撈取方式" aria-label="其他撈取方式" data-test="collect-more"
              @click.stop="menu = menu === 'collect' ? '' : 'collect'"
            >▾</button>
          </span>
          <div v-show="menu === 'collect'" class="tool-menu" data-test="collect-menu">
            <button
              :disabled="running"
              data-test="collect-client"
              @click="menu = ''; startCollect('client')"
            >只撈客戶端項目<span>MAC 表、介面狀態、ACL，比較快</span></button>
          </div>
        </div>
        <div class="relative">
          <button
            class="btn-quiet" title="匯出、版本標準、自動撈取" aria-label="更多" data-test="more"
            @click.stop="menu = menu === 'more' ? '' : 'more'"
          >⋯</button>
          <div v-show="menu === 'more'" class="tool-menu" data-test="more-menu" @click.stop>
            <button :disabled="exporting" data-test="export-devices" @click="menu = ''; exportDevices()">
              {{ exporting ? '匯出中…' : '匯出 CSV' }}<span>每台設備每個項目一列</span>
            </button>
            <button v-if="canWrite" data-test="open-standards" @click="menu = ''; showStandards = true">
              版本標準<span>每個型號應該是什麼版本</span>
            </button>
            <label
              v-if="canWrite"
              title="多久自動撈一次客戶端相關資料（MAC 表、ARP、介面狀態、ACL）；每隔一段時間會連版本、電源、風扇、光模組、介面錯誤、UPLINK 一起撈。手動撈取後會重新起算。"
            >
              自動撈取
              <select
                class="freq"
                :value="autoMinutes"
                data-test="auto-collect"
                @change="setAutoCollect(Number($event.target.value))"
              >
                <option v-for="o in autoOptions" :key="o.value" :value="o.value">{{ o.label }}</option>
              </select>
            </label>
          </div>
        </div>
      </div>
    </div>

    <!-- 清單動過不馬上重撈（連續調整會一直全撈）：提醒使用者調整完再按一次 -->
    <div
      v-if="inventory.list_changed && !fullBusy && !fullQueued"
      class="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-sm text-amber-100"
      data-test="list-changed-banner"
    >
      <span title="清單動過不會馬上重撈，免得連續調整時一直全部重撈。調整完再按一次；不按的話，下一次自動撈取全部項目時也會更新。"><i class="ico warn mr-1.5"></i>設備清單改過，資料還是改之前的</span>
      <button v-if="canWrite" class="btn-go" data-test="list-changed-collect" @click="startCollect('full')">撈取全部</button>
    </div>

    <!-- 還沒有維修前的基準：要讓人一眼看到，做了才會開始自動撈 -->
    <div
      v-if="devices.length && !inventory.first_full_collect && !running"
      class="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-red-500/40 bg-red-500/10 px-4 py-2.5 text-sm text-red-100"
      data-test="baseline-banner"
    >
      <span>還沒做第一次快照。它會當成維修前的基準；做過之後，系統才會照設定的頻率自動撈取。</span>
      <button v-if="canWrite" class="btn-go" data-test="baseline-start" @click="startCollect('full')">做第一次快照</button>
    </div>

    <!-- 進度 -->
    <div
      v-if="running"
      class="mb-3 rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-4 py-2.5"
      data-test="progress"
    >
      <div class="flex justify-between text-xs text-cyan-200 mb-1.5">
        <span>{{ stageLabel }}</span>
        <span v-if="run.total_devices" class="tabular-nums">
          {{ run.processed_devices }} / {{ run.total_devices }}
        </span>
      </div>
      <div class="h-1.5 rounded-full bg-slate-700/60 overflow-hidden">
        <div
          class="progress-fill h-full bg-cyan-400"
          :style="{ width: progressPercent + '%' }"
          data-test="progress-fill"
        ></div>
      </div>
    </div>

    <!-- 上次執行的結果 -->
    <div
      v-else-if="runChips.length || run?.error"
      class="mb-3 flex flex-wrap items-center gap-2 text-xs"
      data-test="run-result"
    >
      <span class="text-slate-500">上次撈取：</span>
      <span
        v-for="chip in runChips"
        :key="chip.label"
        class="tag"
        :class="TONE_TAG[chip.tone]"
      >{{ chip.label }} {{ chip.count }}</span>
      <span v-if="run?.error" class="text-red-300">{{ run.error }}</span>
    </div>

    <div v-if="loadError" class="mb-3 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-2 text-sm text-red-200">
      {{ loadError }}
    </div>

    <!-- 載入中 -->
    <div v-if="loading" class="rounded-xl border border-slate-600 p-10 text-center">
      <div class="animate-pulse text-slate-500 text-sm">載入中…</div>
    </div>

    <div v-else-if="!maintenanceId" class="rounded-xl border border-slate-600 p-12 text-center">
      <p class="text-slate-500 text-sm">請先在右上角選擇專案</p>
    </div>

    <!-- 還沒有任何設備：輸入廠區和 IP 清單就能開始 -->
    <div
      v-else-if="!devices.length"
      class="max-w-2xl mx-auto mt-8 bg-slate-900 rounded-xl border border-slate-700 p-6"
      data-test="empty-state"
    >
      <h2 class="text-slate-50 font-semibold mb-1">輸入廠區和 IP 清單就能開始</h2>
      <p class="text-sm text-slate-400 mb-4">
        系統會自己找出每個 IP 是哪一台設備（名稱、廠牌、型號、序號），再把資料撈回來。
      </p>
      <AddForm
        v-if="canWrite"
        :fab="inventory.tenant_group"
        :busy="adding"
        submit-label="開始"
        @submit="addDevices"
      />
      <p v-else class="text-sm text-slate-500">這個專案還沒有設備，請有寫入權限的人加入。</p>
    </div>

    <template v-else>
      <!-- 篩選 -->
      <div class="flex flex-wrap items-center gap-2 mb-2">
        <button
          v-for="f in filters"
          :key="f.key"
          class="filter-chip"
          :class="{ on: filter === f.key, zero: !f.count }"
          :data-test="'filter-' + f.key"
          @click="filter = f.key"
        >{{ f.label }} <b>{{ f.count }}</b></button>

        <div class="ml-auto w-64">
          <input
            v-model="search"
            type="text"
            placeholder="搜尋 IP / 名稱 / 序號 / 型號"
            class="form-input !py-1 !text-xs"
            data-test="search"
          />
        </div>
      </div>

      <!-- 勾選後：要不要列入設備驗收、是不是閘道 -->
      <div
        v-if="picked.size"
        class="flex flex-wrap items-center gap-2 mb-2 rounded-lg border border-cyan-500/25 bg-cyan-500/5 px-3 py-2 text-xs"
        data-test="pick-bar"
      >
        <span class="text-cyan-100">已選 {{ picked.size }} 台</span>
        <button
          class="btn-quiet"
          title="被換掉或下線的設備：照常 Ping、照常撈取，只是不算進設備驗收"
          data-test="mark-out"
          @click="setScope(false)"
        >不列入驗收</button>
        <button class="btn-quiet" data-test="mark-staying" @click="setScope(true)">改回列入驗收</button>
        <span class="text-slate-500">|</span>
        <button
          class="btn-quiet"
          title="客戶端的閘道：系統會向它撈 ARP 表，把客戶端的 MAC 配上 IP"
          data-test="mark-gateway"
          @click="setGateway(true)"
        >設為閘道</button>
        <button class="btn-quiet" data-test="unmark-gateway" @click="setGateway(false)">取消閘道</button>
        <span class="text-slate-500">|</span>
        <button
          class="btn-quiet"
          title="這幾台要有四條 UPLINK 才算通過（沒標的只要兩條）"
          data-test="mark-four"
          @click="setFourUplinks(true)"
        >UPLINK 四條</button>
        <button class="btn-quiet" title="改回只要兩條 UPLINK" data-test="unmark-four" @click="setFourUplinks(false)">UPLINK 兩條</button>
        <span class="text-slate-500">|</span>
        <button
          class="btn-quiet hover:!text-red-300"
          title="從清單移除：撈到的資料和接在它們底下的客戶端一起刪掉"
          data-test="remove-picked"
          @click="removePicked"
        >移除</button>
        <button class="btn-quiet ml-auto" @click="picked = new Set()">取消選取</button>
      </div>

      <!-- 一列一台，整排比較 -->
      <div class="bg-slate-900 rounded-xl border border-slate-700 overflow-hidden">
        <div class="overflow-x-auto" style="container-type: inline-size">
          <table class="tbl min-w-full text-xs">
            <thead>
              <tr>
                <th v-if="canWrite" class="th w-6">
                  <input
                    type="checkbox"
                    :checked="allPicked"
                    title="全選目前列出的設備"
                    data-test="pick-all"
                    @change="pickAll($event.target.checked)"
                  />
                </th>
                <th class="th w-6"></th>
                <th class="th">IP</th>
                <th class="th">名稱</th>
                <th class="th">角色</th>
                <th class="th">型號</th>
                <th class="th">版本</th>
                <th class="th text-center" title="風扇、電源：都正常是一顆綠點，有問題才寫是哪一個">硬體</th>
                <th class="th text-center" title="up / 全部">介面</th>
                <th class="th text-center" title="up / 全部">Port-Ch</th>
                <th class="th text-center" title="沒有告警的 / 全部">光模組</th>
                <th class="th text-center">鄰居</th>
                <th class="th text-center">MAC</th>
                <th class="th text-center" title="有錯誤計數的介面數">錯誤</th>
                <th class="th">更新</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="d in pagedDevices" :key="d.id">
                <tr
                  class="cursor-pointer transition-colors"
                  :class="[
                    expandedId === d.id ? '!bg-cyan-500/10' : '',
                    d.in_acceptance === false ? 'opacity-60' : '',
                  ]"
                  :data-test="'row-' + d.ip_address"
                  @click="toggle(d)"
                >
                  <td v-if="canWrite" class="td" @click.stop>
                    <input
                      type="checkbox"
                      :checked="picked.has(d.id)"
                      :data-test="'pick-' + d.ip_address"
                      @change="pick(d, $event.target.checked)"
                    />
                  </td>
                  <td class="td">
                    <span
                      class="ping-light"
                      :class="reachDot(d)"
                      data-test="ping-light"
                      :title="reachTitle(d)"
                    ></span>
                  </td>
                  <td class="td font-mono text-slate-200 whitespace-nowrap">
                    {{ d.ip_address }}<span class="ml-2 text-slate-600 font-sans" aria-hidden="true" :data-test="'expand-' + d.ip_address">›</span>
                  </td>
                  <td class="td font-mono text-slate-100 whitespace-nowrap">
                    {{ d.hostname || '—' }}
                    <span
                      v-if="d.in_acceptance === false"
                      class="tag ml-1.5 font-sans"
                      title="不列入設備驗收（被換掉或下線的設備）。照常 Ping、照常撈取，它身上的客戶端仍是維修前的基準。"
                      :data-test="'out-' + d.ip_address"
                    >不列入驗收</span>
                    <span
                      v-if="d.is_gateway"
                      class="tag ml-1.5 font-sans"
                      :class="{ bad: d.gateway_role_wrong }"
                      :title="d.gateway_role_wrong ? '閘道的角色必須是 RT：請取消這台的閘道' : '客戶端的閘道：系統會向它撈 ARP 表，把客戶端的 MAC 配上 IP'"
                      :data-test="'gateway-' + d.ip_address"
                    >閘道</span>
                    <span
                      v-if="d.four_uplinks"
                      class="tag ml-1.5 font-sans"
                      title="要有四條 UPLINK 才算通過"
                      :data-test="'four-' + d.ip_address"
                    >4 UPLINK</span>
                    <span
                      v-if="d.probe_status !== 'ok'"
                      class="tag ml-1.5 font-sans"
                      :class="TONE_TAG[statusOf(d).tone]"
                      :data-test="'status-' + d.ip_address"
                      :title="d.probe_error || statusOf(d).hint || ''"
                    >{{ statusOf(d).label }}</span>
                    <span
                      v-if="flagHint(d, 'failed_items')"
                      class="ml-1 text-red-400 font-bold"
                      :title="flagHint(d, 'failed_items')"
                      :data-test="'failed-' + d.ip_address"
                    >!</span>
                  </td>
                  <td class="td whitespace-nowrap" :class="d.gateway_role_wrong ? 'text-red-400 font-semibold' : d.role ? 'text-slate-300' : 'text-slate-600'"
                      :title="d.gateway_role_wrong ? '被列為閘道，但角色不是 RT' : d.hostname && !d.role ? '名稱不符合命名規則' : ''" :data-test="'role-' + d.ip_address">{{ d.role || '—' }}</td>
                  <td class="td text-slate-300">
                    <span class="whitespace-nowrap">{{ d.model || '—' }}</span>
                    <span v-if="d.vendor" class="text-slate-500 whitespace-nowrap"> · {{ d.vendor }}</span>
                  </td>
                  <td class="td max-w-[11rem]">
                    <!-- 有標準時先講結論（符不符合、標準是什麼），設備回報的原始字串放第二行 -->
                    <!-- 標準可能很長（整串檔名）：結論一定完整顯示，標準放不下就截斷，滑鼠停上去看全文 -->
                    <div
                      v-if="verdictOf(d)"
                      class="flex items-baseline gap-1 min-w-0"
                      :class="VERDICT_TEXT[verdictOf(d).tone]"
                      :data-test="'verdict-text-' + d.ip_address"
                    >
                      <span
                        class="shrink-0 font-semibold"
                        :class="VERDICT_TEXT[verdictOf(d).tone]"
                        :title="verdictOf(d).label + '（標準 ' + summaryOf(d).version_check.standard + (summaryOf(d).version_check.source === 'ai' ? '，由 AI 判定' : '') + '）'"
                        :data-test="'verdict-' + d.ip_address"
                      ><i v-if="VERDICT_ICON[verdictOf(d).tone]" class="ico" :class="VERDICT_ICON[verdictOf(d).tone]"></i><template v-else>{{ verdictOf(d).mark }}</template></span>
                      <span class="shrink-0 whitespace-nowrap">{{ verdictOf(d).label }}</span>
                      <span
                        class="truncate text-slate-500"
                        :title="'標準 ' + summaryOf(d).version_check.standard"
                        :data-test="'standard-' + d.ip_address"
                      >· 標準 {{ summaryOf(d).version_check.standard }}</span>
                    </div>
                    <div class="flex items-center gap-1.5" :class="verdictOf(d) ? 'text-[12px] opacity-70' : ''">
                      <span
                        class="block truncate"
                        :class="flagClass(d, 'version')"
                        :title="[flagHint(d, 'version'), summaryOf(d)?.version].filter(Boolean).join('\n')"
                        :data-test="'version-' + d.ip_address"
                      >{{ summaryOf(d)?.version || '—' }}</span>
                    </div>
                  </td>
                  <td class="td text-center tabular-nums whitespace-nowrap" :data-test="'hardware-' + d.ip_address">
                    <template v-if="flagHint(d, 'fan') || flagHint(d, 'power')">
                      <span v-if="flagHint(d, 'fan')" :class="flagClass(d, 'fan')" :title="flagHint(d, 'fan')">風扇 {{ ratio(summaryOf(d)?.fan) }}</span>
                      <span v-if="flagHint(d, 'power')" class="ml-2" :class="flagClass(d, 'power')" :title="flagHint(d, 'power')">電源 {{ ratio(summaryOf(d)?.power) }}</span>
                    </template>
                    <span
                      v-else-if="summaryOf(d)?.fan || summaryOf(d)?.power" class="text-emerald-400"
                      :title="`風扇 ${ratio(summaryOf(d)?.fan)}、電源 ${ratio(summaryOf(d)?.power)}`"
                    ><i class="ico ok"></i></span>
                    <span v-else class="text-slate-600">—</span>
                  </td>
                  <td class="td text-center tabular-nums text-slate-300">{{ ratio(summaryOf(d)?.interfaces) }}</td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'port_channel')" :title="flagHint(d, 'port_channel')">{{ ratio(summaryOf(d)?.port_channel) }}</span>
                  </td>
                  <td
                    class="td text-center tabular-nums whitespace-nowrap"
                    :class="flagClass(d, 'transceivers')"
                    :title="flagHint(d, 'transceivers')"
                    :data-test="'transceivers-' + d.ip_address"
                  >
                    {{ transceiverText(summaryOf(d)) }}
                  </td>
                  <td class="td text-center tabular-nums"><span :class="flagClass(d, 'neighbors')" :title="flagHint(d, 'neighbors')">{{ count(summaryOf(d)?.neighbors) }}</span></td>
                  <td class="td text-center tabular-nums text-slate-300">{{ count(summaryOf(d)?.mac_count) }}</td>
                  <td class="td text-center tabular-nums">
                    <span :class="flagClass(d, 'error_interfaces')" :title="flagHint(d, 'error_interfaces')">{{ count(summaryOf(d)?.error_interfaces) }}</span>
                  </td>
                  <td class="td text-slate-500 whitespace-nowrap">{{ formatTime(summaryOf(d)?.last_collected_at) }}</td>
                </tr>
              </template>
              <tr v-if="!visibleDevices.length" class="flat">
                <td :colspan="canWrite ? 15 : 14" class="px-4 py-8 text-center text-slate-500">沒有符合條件的設備</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="visibleDevices.length" class="flex items-center justify-end gap-2 mt-2 pr-20 text-xs text-slate-400" data-test="pager">
        <span>共 {{ visibleDevices.length }} 台</span>
        <select :value="limit" class="pager-field" title="一頁顯示幾台" aria-label="一頁顯示幾台" data-test="page-size" @change="resize($event.target.value)">
          <option v-for="n in PAGE_SIZES" :key="n" :value="n">每頁 {{ n }}</option>
        </select>
        <button class="btn-quiet" :disabled="page <= 1" title="第一頁" aria-label="第一頁" data-test="page-first" @click="go(1)">«</button>
        <button class="btn-quiet" :disabled="page <= 1" data-test="page-prev" @click="go(page - 1)">上一頁</button>
        <input
          :value="page"
          type="number" min="1" :max="pages"
          class="pager-field w-14 text-center tabular-nums"
          title="輸入頁數後按 Enter" aria-label="跳到第幾頁"
          data-test="page-jump"
          @change="jump($event.target)"
          @keyup.enter="$event.target.blur()"
        />
        <span>/ {{ pages }}</span>
        <button class="btn-quiet" :disabled="page >= pages" data-test="page-next" @click="go(page + 1)">下一頁</button>
        <button class="btn-quiet" :disabled="page >= pages" title="最後一頁" aria-label="最後一頁" data-test="page-last" @click="go(pages)">»</button>
      </div>

      <p class="mt-2 text-[12px] text-slate-500">
        <span class="text-amber-300"><i class="ico warn"></i> 待確認</span>　<span class="text-red-300"><i class="ico x"></i> 不通過</span>
      </p>
    </template>

    <!-- 版本標準 -->
    <teleport to="body">
      <!-- 明細開在右邊：清單留在原地，不把列往下推 -->
      <Transition name="drawer">
        <aside v-if="opened" class="side-drawer device-drawer" :data-test="'detail-' + opened.ip_address" @click.stop>
          <header>
            <span class="tag" :class="TONE_TAG[statusOf(opened).tone]">{{ statusOf(opened).label }}</span>
            <span class="font-mono text-slate-100 truncate">{{ opened.hostname || opened.ip_address }}</span>
            <span v-if="opened.hostname" class="text-xs text-slate-400 font-mono">{{ opened.ip_address }}</span>
            <span class="actions">
              <button class="btn-mini" title="上一台（↑）" data-test="device-prev" @click="stepDevice(-1)">↑</button>
              <button class="btn-mini" title="下一台（↓）" data-test="device-next" @click="stepDevice(1)">↓</button>
              <button class="btn-mini" title="關閉（Esc）" data-test="device-close" @click="expandedId = null">關閉 <kbd>Esc</kbd></button>
            </span>
          </header>
          <div class="body">
            <dl class="info-grid" data-test="device-basics">
              <div v-for="b in basics" :key="b.label" :class="b.tone">
                <dt>{{ b.label }}</dt>
                <dd :class="{ mono: b.mono }" :title="b.value">{{ b.value }}</dd>
                <span v-if="b.note" class="note">{{ b.note }}</span>
              </div>
            </dl>
            <DeviceDetail
              :key="opened.id"
              :maintenance-id="maintenanceId"
              :device="opened"
              :can-write="canWrite"
              :reload-key="detailReloadKey"
              :version-check="summaryOf(opened)?.version_check || null"
              :version="summaryOf(opened)?.version || ''"
              @version-judged="loadSummary"
              @scope="setDeviceScope(opened, $event)"
              @remove="removeDevice(opened)"
            />
          </div>
        </aside>
      </Transition>

      <div
        v-if="showStandards"
        class="fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-20"
        @mousedown.self="showStandards = false"
      >
        <div class="bg-slate-900 rounded-xl border border-slate-700 w-full max-w-xl shadow-2xl">
          <div class="flex justify-between items-center px-5 py-4 border-b border-slate-700">
            <h3 class="text-slate-50 font-semibold">版本標準</h3>
            <button class="modal-close" title="關閉" aria-label="關閉" @click="showStandards = false">✕</button>
          </div>
          <div class="px-5 py-4">
            <VersionStandards
              :maintenance-id="maintenanceId"
              :can-write="canWrite"
              @close="showStandards = false"
              @saved="standardsSaved"
            />
          </div>
        </div>
      </div>
    </teleport>

    <!-- 加入 IP -->
    <teleport to="body">
      <div
        v-if="showAdd"
        class="fixed inset-0 bg-black/60 flex items-start justify-center z-50 p-4 pt-20"
        @mousedown.self="showAdd = false"
      >
        <div class="bg-slate-900 rounded-xl border border-slate-700 w-full max-w-xl shadow-2xl">
          <div class="flex justify-between items-center px-5 py-4 border-b border-slate-700">
            <h3 class="text-slate-50 font-semibold">加入 IP</h3>
            <button class="modal-close" title="關閉" aria-label="關閉" @click="showAdd = false">✕</button>
          </div>
          <div class="px-5 py-4">
            <p class="mb-3 text-xs text-amber-200/90 leading-relaxed" data-test="add-upstream-note">
              清單要包含上游設備，一路到核心／閘道；閘道的 IP 填在下面那一格（是一對時兩台都填；閘道也要汰換時，新舊共四台都填）。
            </p>
            <AddForm
              :fab="inventory.tenant_group"
              :busy="adding"
              submit-label="加入並辨識"
              @submit="addDevices"
            />
          </div>
        </div>
      </div>
    </teleport>
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import api from '@/utils/api'
import { canWrite } from '@/utils/auth'
import { OPEN_DEVICE } from '@/utils/events'
import { useToast } from '@/composables/useToast'
import AddForm from '@/components/inventory/AddForm.vue'
import DeviceDetail from '@/components/inventory/DeviceDetail.vue'
import VersionStandards from '@/components/inventory/VersionStandards.vue'
import {
  PROBE_STATUS,
  RUN_SUMMARY_LABELS,
  STAGE_LABEL,
  TONE_TAG,
  VERDICT_ICON,
  TRIGGER_LABEL,
  count,
  deviceFlags,
  formatTime,
  majorityVersions,
  VERSION_VERDICT,
  ratio,
} from '@/utils/inventory'

// 撈取進行中每 2 秒問一次進度；平時每 30 秒更新一次通不通
const POLL_RUNNING_MS = 2000
const POLL_IDLE_MS = 30000

const maintenanceId = inject('maintenanceId', ref(''))
const { showMessage, showConfirm } = useToast()

const inventory = ref({ tenant_group: null, devices: [], run: null })
const summary = ref({})
const loading = ref(false)
const loadError = ref('')
const adding = ref(false)
const showAdd = ref(false)
const showStandards = ref(false)
const filter = ref('all')
const search = ref('')
const expandedId = ref(null)
const picked = ref(new Set())
const detailReloadKey = ref(0)

let timer = null
let alive = true

const devices = computed(() => inventory.value.devices || [])
const run = computed(() => inventory.value.run)
const running = computed(() => run.value?.status === 'running')

const fullQueued = computed(() => !!inventory.value.full_queued)
// 「撈取全部」什麼時候不能按：已經在撈全部，或已經排了一次
const fullBusy = computed(() => fullQueued.value || (running.value && run.value?.scope === 'full'))

const stageLabel = computed(() => STAGE_LABEL[run.value?.stage] || '執行中')
const progressPercent = computed(() => {
  const r = run.value
  // 撈資料時照「撈完幾個項目」走：設備是同時撈的，照台數會很久不動、最後一起跳滿
  if (typeof r?.progress === 'number') return Math.max(5, Math.round(r.progress * 100))
  if (!r?.total_devices) return 5
  return Math.max(5, Math.round((r.processed_devices / r.total_devices) * 100))
})

const lastRunText = computed(() => {
  const r = run.value
  if (!r || running.value) return ''
  const when = formatTime(r.finished_at || r.started_at)
  const how = TRIGGER_LABEL[r.trigger] || r.trigger
  const state = { done: '', failed: '（失敗）', interrupted: '（中斷）' }[r.status] ?? ''
  const full = inventory.value.last_full_collect
  // 最近一次只撈客戶端項目時，另外寫出其他項目是什麼時候撈的
  const fullText = full && r.scope !== 'full' ? ` · 全部項目 ${formatTime(full)}` : ''
  return `上次撈取 ${when} · ${how}${state}${fullText}`
})

const runChips = computed(() => {
  const s = run.value?.summary
  if (!s || running.value) return []
  return RUN_SUMMARY_LABELS
    .filter(([key]) => s[key] > 0)
    .map(([key, label, tone]) => ({ label, tone, count: s[key] }))
})

const majority = computed(() => majorityVersions(devices.value, summary.value))
const flags = computed(() => {
  const result = {}
  for (const d of devices.value) {
    result[d.id] = deviceFlags(d, summary.value[d.id], majority.value)
  }
  return result
})

function summaryOf(d) {
  return summary.value[d.id]
}
function statusOf(d) {
  return PROBE_STATUS[d.probe_status] || { label: d.probe_status, tone: 'idle' }
}
const VERDICT_TEXT = {
  ok: 'text-emerald-400', bad: 'text-red-400', warn: 'text-amber-300', idle: 'text-slate-500',
}
function verdictOf(d) {
  return VERSION_VERDICT[summaryOf(d)?.version_check?.verdict] || null
}
// 有題目還在等 AI → 幾秒後就會有答案，摘要要跟著更新
const judging = computed(() =>
  Object.values(summary.value).some((e) => e?.version_check?.verdict === 'pending'))

function flagHint(d, key) {
  return flags.value[d.id]?.[key]?.hint || ''
}
function flagClass(d, key) {
  const tone = flags.value[d.id]?.[key]?.tone
  if (tone === 'bad') return 'text-red-300 font-semibold'
  if (tone === 'warn') return 'text-amber-300 font-semibold'
  return 'text-slate-300'
}
function reachDot(d) {
  if (d.is_reachable === true) return 'ok'
  if (d.is_reachable === false) return 'fail'
  return 'none'
}
function reachTitle(d) {
  if (d.is_reachable === true) return 'Ping 通'
  if (d.is_reachable === false) return 'Ping 不通'
  return 'Ping 狀態未知'
}

function hasProblem(d) {
  if (d.in_acceptance === false) return false // 不列入驗收的設備不用使用者處理
  // Ping 不通不算「需要注意」：維修後才上線的新設備、已經關機的舊設備都會不通，
  // 照實顯示就好，另外有「不通」的篩選可以看。
  if (d.probe_status === 'unreachable') return false
  return d.probe_status !== 'ok' || Object.values(flags.value[d.id] || {}).some((f) => f.tone)
}

const filters = computed(() => {
  const list = [
    { key: 'all', label: '全部', count: devices.value.length },
    { key: 'attention', label: '有問題', count: devices.value.filter(hasProblem).length },
    { key: 'unreachable', label: 'Ping 不通', count: devices.value.filter((d) => d.probe_status === 'unreachable').length },
  ]
  const out = devices.value.filter((d) => d.in_acceptance === false).length
  if (out) list.push({ key: 'out', label: '不列入驗收', count: out })
  const gateways = devices.value.filter((d) => d.is_gateway).length
  if (gateways) list.push({ key: 'gateway', label: '閘道', count: gateways })
  const four = devices.value.filter((d) => d.four_uplinks).length
  if (four) list.push({ key: 'four', label: '4 UPLINK', count: four })
  return list
})

const visibleDevices = computed(() => {
  const term = search.value.trim().toLowerCase()
  const matches = devices.value.filter((d) => {
    if (filter.value === 'attention' && !hasProblem(d)) return false
    if (filter.value === 'unreachable' && d.probe_status !== 'unreachable') return false
    if (filter.value === 'out' && d.in_acceptance !== false) return false
    if (filter.value === 'gateway' && !d.is_gateway) return false
    if (filter.value === 'four' && !d.four_uplinks) return false
    if (!term) return true
    return [d.ip_address, d.hostname, d.serial_number, d.model, d.vendor]
      .some((v) => (v || '').toLowerCase().includes(term))
  })
  // 不列入驗收的排最後，其餘維持後端的 IP 順序
  const out = (d) => Number(d.in_acceptance === false)
  return [...matches].sort((a, b) => out(a) - out(b))
})

// ── 資料載入 ─────────────────────────────────────────

function errorText(e, fallback) {
  return e?.response?.data?.detail || fallback
}

async function loadInventory() {
  const id = maintenanceId.value
  if (!id) return
  const { data } = await api.get(`/inventory/${id}`)
  if (id === maintenanceId.value) inventory.value = data
}

async function loadSummary() {
  const id = maintenanceId.value
  if (!id) return
  const { data } = await api.get(`/inventory/${id}/summary`)
  if (id === maintenanceId.value) summary.value = data
}

async function loadAll() {
  loadError.value = ''
  if (!maintenanceId.value) {
    inventory.value = { tenant_group: null, devices: [], run: null }
    summary.value = {}
    return
  }
  loading.value = true
  try {
    await Promise.all([loadInventory(), loadSummary()])
    openFromUrl()
  } catch (e) {
    loadError.value = errorText(e, '無法載入設備資料')
  } finally {
    loading.value = false
  }
}

function schedulePoll() {
  clearTimeout(timer)
  if (!alive || !maintenanceId.value) return
  const soon = running.value || judging.value
  timer = setTimeout(poll, soon ? POLL_RUNNING_MS : POLL_IDLE_MS)
}

// 上一次看到的是哪一輪撈取：兩次查看之間跑完一整輪也看得出來
const runMark = () => `${run.value?.id ?? ''}|${run.value?.finished_at ?? ''}`

async function poll() {
  const wasRunning = running.value
  const before = runMark()
  try {
    await loadInventory()
    // 撈取剛結束 → 資料變了，摘要和已展開的明細都要重抓
    if (!running.value && (wasRunning || before !== runMark())) {
      await loadSummary()
      detailReloadKey.value += 1
    }
    else if (judging.value) await loadSummary()
    loadError.value = ''
  } catch (e) {
    loadError.value = errorText(e, '無法更新設備資料')
  }
  schedulePoll()
}

// ── 操作 ─────────────────────────────────────────────

async function standardsSaved() {
  // 視窗留著顯示判定結果，這裡只更新後面的清單
  try {
    await loadSummary()
  } catch (e) {
    loadError.value = errorText(e, '無法更新設備資料')
  }
  schedulePoll()
}


async function addDevices({ ips, gatewayIps, fourUplinkIps, tenantGroup }) {
  adding.value = true
  try {
    const { data } = await api.post(`/inventory/${maintenanceId.value}/devices`, {
      ips,
      gateway_ips: gatewayIps || '',
      four_uplink_ips: fourUplinkIps || '',
      tenant_group: tenantGroup,
      discover: true,
    })
    showAdd.value = false
    const parts = [`加入 ${data.added.length} 個 IP`]
    if (data.already_present.length) parts.push(`${data.already_present.length} 個原本就在清單中`)
    if (data.invalid.length) parts.push(`${data.invalid.length} 個格式不正確：${data.invalid.slice(0, 5).join('、')}${data.invalid.length > 5 ? '…' : ''}`)
    showMessage(parts.join('，'), data.invalid.length ? 'info' : 'success')
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '加入失敗'), 'error')
  } finally {
    adding.value = false
  }
}

// ── 自動撈取頻率 ─────────────────────────────────────
const AUTO_CHOICES = [5, 10, 20, 30, 60]
const autoMinutes = computed(() => inventory.value.auto_collect_minutes ?? 20)
const autoOptions = computed(() => {
  const values = new Set(AUTO_CHOICES)
  if (autoMinutes.value > 0) values.add(autoMinutes.value) // 用 API 設過別的值也顯示得出來
  return [
    ...[...values].sort((a, b) => a - b).map((m) => ({ value: m, label: `每 ${m} 分鐘` })),
    { value: 0, label: '關閉（只手動）' },
  ]
})

async function setAutoCollect(minutes) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/auto-collect`, { minutes })
    inventory.value = { ...inventory.value, auto_collect_minutes: minutes }
    showMessage(minutes ? `之後每 ${minutes} 分鐘自動撈一次客戶端資料` : '已關閉自動撈取，只會在手動按下時撈', 'success')
  } catch (e) {
    showMessage(errorText(e, '頻率沒有改成功'), 'error')
    await loadInventory()
  }
}

async function startCollect(scope) {
  try {
    const { data } = await api.post(`/inventory/${maintenanceId.value}/collect`, { scope })
    if (data.queued) showMessage('目前這次撈取結束後，會接著撈取全部項目', 'info')
    else if (!data.started) showMessage('已經有一次撈取在進行中', 'info')
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '無法開始撈取'), 'error')
  }
}

async function setDeviceScope(device, inAcceptance) {
  try {
    await api.patch(`/inventory/${maintenanceId.value}/devices/${device.id}`, { in_acceptance: inAcceptance })
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

// ── 分頁：幾百台設備不要一次全部攤開 ──
const PAGE_SIZES = [20, 50, 100, 200]
const DEFAULT_PAGE_SIZE = 50
const PAGE_SIZE_KEY = 'devices.pageSize'
function savedPageSize() {
  try {
    const n = Number(localStorage.getItem(PAGE_SIZE_KEY))
    return PAGE_SIZES.includes(n) ? n : DEFAULT_PAGE_SIZE
  } catch { return DEFAULT_PAGE_SIZE }
}
const limit = ref(savedPageSize())
const wantedPage = ref(1)
const pages = computed(() => Math.max(1, Math.ceil(visibleDevices.value.length / limit.value)))
// 清單變短（移除、換篩選）時頁數跟著縮，不會停在不存在的那一頁
const page = computed(() => Math.min(wantedPage.value, pages.value))
const pagedDevices = computed(() =>
  visibleDevices.value.slice((page.value - 1) * limit.value, page.value * limit.value),
)

function go(n) {
  wantedPage.value = Math.min(Math.max(1, n), pages.value)
  // 換頁就清掉選取：看不到的設備不能被整批改掉或移除
  picked.value = new Set()
}

function jump(input) {
  const n = Math.round(Number(input.value))
  if (Number.isFinite(n) && n >= 1) go(n)
  input.value = page.value
}

function resize(value) {
  const n = Number(value)
  limit.value = PAGE_SIZES.includes(n) ? n : DEFAULT_PAGE_SIZE
  try { localStorage.setItem(PAGE_SIZE_KEY, String(limit.value)) } catch { /* 記不住就算了 */ }
  go(1)
}

// ── 勾選多台：要不要列入驗收 ──
const allPicked = computed(() =>
  pagedDevices.value.length > 0 && pagedDevices.value.every((d) => picked.value.has(d.id)),
)

function pick(device, on) {
  const next = new Set(picked.value)
  if (on) next.add(device.id)
  else next.delete(device.id)
  picked.value = next
}

// 換了篩選或搜尋就清掉選取：看不到的設備不能被整批改掉或移除
watch([filter, search], () => { picked.value = new Set(); wantedPage.value = 1 })

function pickAll(on) {
  picked.value = on ? new Set(pagedDevices.value.map((d) => d.id)) : new Set()
}

async function setScope(inAcceptance) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/acceptance-scope`, {
      device_ids: [...picked.value],
      in_acceptance: inAcceptance,
    })
    picked.value = new Set()
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

async function setGateway(isGateway) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/gateways`, {
      device_ids: [...picked.value],
      is_gateway: isGateway,
    })
    picked.value = new Set()
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

async function setFourUplinks(fourUplinks) {
  try {
    await api.put(`/inventory/${maintenanceId.value}/four-uplinks`, {
      device_ids: [...picked.value],
      four_uplinks: fourUplinks,
    })
    picked.value = new Set()
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '操作失敗'), 'error')
  }
}

/** 移除前的提醒：這台撈到的資料會一起刪掉，以及會連帶變動的判定。 */
function removalWarning(device, impact) {
  const lines = [`從清單移除 ${device.hostname || device.ip_address}？這台撈到的資料會一起刪掉。`]
  if (impact?.clients) lines.push(`・${impact.clients} 個客戶端現在接在這台上，會一起從客戶端清單移除`)
  if (impact?.is_gateway) {
    lines.push(impact.other_gateways
      ? '・它是閘道：之後只靠其他閘道查客戶端的 IP'
      : '・它是唯一的閘道：移除後查不到客戶端的 IP')
  }
  if (impact?.downstream) lines.push(`・${impact.downstream} 台設備的上游是它：它們的上游會變成不在清單裡，要再看一次 UPLINK`)
  if (impact?.pair_with?.length) lines.push(`・它和 ${impact.pair_with.join('、')} 是確認過的上游對，這一對會解散`)
  lines.push('設備被換掉或下線請改用「不列入驗收」，資料才會保留。')
  return lines.join('\n')
}

async function removePicked() {
  const ids = [...picked.value]
  const ok = await showConfirm(
    `從清單移除所選的 ${ids.length} 台設備？\n撈到的資料、接在它們底下的客戶端會一起刪掉，不能復原。\n設備被換掉或下線請改用「不列入驗收」，資料才會保留。`,
    '移除設備',
  )
  if (!ok) return
  try {
    const { data } = await api.post(`/inventory/${maintenanceId.value}/devices/remove`, { device_ids: ids })
    picked.value = new Set()
    showMessage(`移除 ${data.removed} 台設備${data.clients ? `，連同 ${data.clients} 個客戶端` : ''}`, 'success')
    await loadInventory()
  } catch (e) {
    showMessage(errorText(e, '移除失敗'), 'error')
  }
}

async function removeDevice(device) {
  // 移除會牽動別的判定：先問後端這台牽到什麼，列給使用者看
  let impact = null
  try {
    impact = (await api.get(`/inventory/${maintenanceId.value}/devices/${device.id}/removal-impact`)).data
  } catch { /* 問不到就只給一般的提醒 */ }
  const ok = await showConfirm(removalWarning(device, impact), '移除設備')
  if (!ok) return
  try {
    await api.delete(`/inventory/${maintenanceId.value}/devices/${device.id}`)
    expandedId.value = null
    await loadInventory()
    schedulePoll()
  } catch (e) {
    showMessage(errorText(e, '移除失敗'), 'error')
  }
}

function toggle(device) {
  expandedId.value = expandedId.value === device.id ? null : device.id
}
// 明細開在右邊的面板：Esc 關、↑ ↓ 換上一台 / 下一台
const opened = computed(() => visibleDevices.value.find((d) => d.id === expandedId.value) || null)
function stepDevice(by) {
  const list = visibleDevices.value
  const next = list[list.findIndex((d) => d.id === expandedId.value) + by]
  if (next) expandedId.value = next.id
}
function onDrawerKey(e) {
  if (!opened.value || showAdd.value || showStandards.value) return
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target?.tagName)) return
  if (e.key === 'Escape') expandedId.value = null
  else if (e.key === 'ArrowDown') { e.preventDefault(); stepDevice(1) }
  else if (e.key === 'ArrowUp') { e.preventDefault(); stepDevice(-1) }
}
// 別的地方點了某台設備的名稱（網址帶 ?open=名稱，或已經在這一頁時發事件）：打開它的明細
const shortName = (name) => String(name || '').trim().toLowerCase().split('.')[0]
function openByName(name) {
  if (!name) return
  const wanted = shortName(name)
  const found = inventory.value.devices.find(
    (d) => shortName(d.hostname) === wanted || d.ip_address === String(name).trim(),
  )
  filter.value = 'all'
  // 找不到就當成搜尋字，至少看得到相近的
  search.value = found ? '' : String(name)
  expandedId.value = found ? found.id : null
}
function openFromUrl() {
  const url = new URL(window.location.href)
  const name = url.searchParams.get('open')
  if (!name) return
  openByName(name)
  url.searchParams.delete('open')
  window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash)
}
const onOpenDevice = (e) => openByName(e.detail)
onMounted(() => {
  window.addEventListener('keydown', onDrawerKey)
  window.addEventListener(OPEN_DEVICE, onOpenDevice)
  window.addEventListener('click', closeMenu)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onDrawerKey)
  window.removeEventListener(OPEN_DEVICE, onOpenDevice)
  window.removeEventListener('click', closeMenu)
})
// 工具列目前打開的選單：'' | 'collect' | 'more'；點別的地方就關
const menu = ref('')
const closeMenu = () => { menu.value = '' }
const exporting = ref(false)
async function exportDevices() {
  exporting.value = true
  try {
    const response = await api.get(
      `/reports/maintenance/${encodeURIComponent(maintenanceId.value)}/devices-csv`,
      { responseType: 'blob' },
    )
    const link = document.createElement('a')
    link.href = URL.createObjectURL(response.data)
    link.download = `device_acceptance_${maintenanceId.value}.csv`
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  } catch {
    showMessage('設備匯出失敗', 'error')
  } finally {
    exporting.value = false
  }
}

// 面板最上面那一排基本資訊
const basics = computed(() => {
  const d = opened.value
  if (!d) return []
  const s = summaryOf(d) || {}
  const verdict = verdictOf(d)
  const status = statusOf(d)
  return [
    { label: '名稱', value: d.hostname || '還沒辨識', mono: true, wide: true },
    { label: 'IP', value: d.ip_address, mono: true },
    { label: '角色', value: d.role || '—', tone: d.gateway_role_wrong ? 'bad' : '' },
    { label: '型號', value: d.model || '—', wide: true },
    { label: '廠牌', value: d.vendor || '—' },
    { label: '序號', value: d.serial_number || '—', mono: true },
    { label: '連線', value: status.label, tone: status.tone === 'bad' ? 'bad' : status.tone === 'warn' ? 'warn' : '' },
    { label: '閘道', value: d.is_gateway ? (d.gateway_role_wrong ? '是（角色不是 RT）' : '是') : '否', tone: d.gateway_role_wrong ? 'bad' : '' },
    { label: '驗收', value: d.in_acceptance === false ? '不列入' : '列入' },
    { label: '資料更新', value: formatTime(s.last_collected_at) || '—' },
  ]
})

watch(maintenanceId, async () => {
  // 換了專案：上一個專案的東西先清掉，載入失敗時才不會把它們當成這個專案的
  inventory.value = { tenant_group: null, devices: [], run: null }
  summary.value = {}
  picked.value = new Set()
  search.value = ''
  expandedId.value = null
  filter.value = 'all'
  await loadAll()
  schedulePoll()
})

onMounted(async () => {
  await loadAll()
  schedulePoll()
})

onBeforeUnmount(() => {
  alive = false
  clearTimeout(timer)
})

// 光模組：跟風扇、電源一樣寫成「沒有告警的 / 全部」
function transceiverText(entry) {
  const total = entry?.transceivers
  if (total === null || total === undefined) return '—'
  const alarms = entry.transceiver_alarms || 0
  return alarms ? `${Math.max(total - alarms, 0)}/${total}` : String(total)
}
</script>

<style scoped>
/* 設備明細裡有很多寬表格：面板開寬一點，蓋在清單右邊 */
@media (min-width: 1024px) { .device-drawer { width: min(62vw, 980px); } }
.th { @apply px-2 py-2 font-medium whitespace-nowrap; }
.td { @apply px-2 py-1.5; }
.badge { @apply px-1.5 py-0.5 rounded border text-[12px]; }
.btn-go {
  @apply px-3 py-1.5 bg-cyan-600 hover:bg-cyan-500 text-white text-xs rounded-lg font-medium border border-transparent disabled:opacity-50 disabled:cursor-not-allowed;
}
.split { @apply inline-flex; }
.split .btn-go:first-child { border-top-right-radius: 0; border-bottom-right-radius: 0; }
.split .caret { @apply px-2; border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: 1px solid rgb(255 255 255 / 0.25); }
.tool-menu { @apply absolute right-0 mt-1 w-60 rounded-lg border border-slate-600 bg-slate-800 shadow-xl z-20 overflow-hidden; }
.tool-menu > button { @apply block w-full px-3 py-2 text-left text-sm text-slate-100 hover:bg-slate-700 disabled:opacity-50; }
.tool-menu > button span { @apply block text-[12px] text-slate-400; }
.tool-menu > label { @apply flex items-center justify-between gap-2 px-3 py-2 text-sm text-slate-100 border-t border-slate-700; }
.freq {
  @apply px-2 py-1.5 text-xs rounded-lg border border-slate-600 bg-slate-900 text-slate-100 outline-none;
}
</style>
