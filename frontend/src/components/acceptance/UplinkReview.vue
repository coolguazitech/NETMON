<template>
  <!-- Uplink 核對：先確認上游對，系統依可疑程度排序每台設備的 Uplink，使用者判定通過或不通過 -->
  <div data-test="uplink-review">
    <p class="text-xs text-slate-400 mb-3 leading-relaxed">
      先確認哪些設備是上游對，系統會把每台設備往上游的連線依可疑程度排好。正常的可以整批通過，被標出來的再看。
      <button class="btn-mini ml-1" data-test="uplink-help" @click="showHelp = !showHelp">{{ showHelp ? '收起說明 ▴' : '說明 ▾' }}</button>
    </p>
    <ul v-if="showHelp" class="mb-3 list-disc pl-5 text-xs text-slate-400 leading-relaxed" data-test="uplink-help-text">
      <li>有問題的那一格會直接上色（紅＝可疑、黃＝留意），滑鼠移到標籤上看完整說明。</li>
      <li><span class="text-red-300">可疑</span>：接到兩個不同的上游對、Port-Channel 裡有成員接到不是上游的設備、對面沒有回報這條連線。</li>
      <li><span class="text-amber-300">留意</span>：上游還沒確認成上游對（含串接）、上游不在設備清單裡、只有一條、成員沒連上、沒綁 Port-Channel、跟同角色的設備不一樣。</li>
      <li><span class="text-emerald-300">正常</span>：兩條以上都接在同一個確認過的上游對上，沒有上面任何一項。</li>
      <li>確認過的上游對會列在「上游對」那一行；確認錯了按它後面的 ✕ 取消，再重新確認或自己選兩台。</li>
      <li>等級是固定規則算的，通過或不通過由你決定；「不通過」會算進 Uplink 驗收的不通過。AI 只寫說明，不影響等級。</li>
      <li>「追蹤」會把設備固定在最上面，直到你取消。</li>
      <li>通過之後，只要撈到的內容和當時不一樣，會退回來請你再看一次；少掉的標紅色刪除線（−N），多出來的標綠色（＋N）。</li>
      <li>最上層的設備沒有上游，不會列在這裡。本來就沒有上游的設備可以按「略過」。</li>
    </ul>

    <p v-if="loading" class="text-xs text-slate-500 py-4">載入中…</p>
    <p v-else-if="error" class="text-xs text-red-300 py-2" data-test="uplinks-error">{{ error }}</p>

    <template v-else>
      <p
        v-if="unmarkedGateways.length"
        class="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        data-test="gateway-pair"
      >
        {{ unmarkedGateways.join('、') }} 和現有的閘道是一對（同一組 Port-Channel 同時接到它們），請到「設備」把它也加進「閘道 IP 清單」。
        客戶端的 IP 要兩台閘道都有才撈得齊。
      </p>

      <div v-if="pairs.length" class="mb-3 rounded-lg border border-slate-700/40 bg-slate-900/40" data-test="pairs">
        <div class="flex flex-wrap items-center gap-2 px-3 py-2">
          <span class="text-xs font-medium text-slate-200">上游對</span>
          <span class="text-xs text-slate-400">已確認 {{ confirmedPairs.length }} 個</span>
          <!-- 確認過的直接列出來，不用展開 -->
          <span
            v-for="p in shownPairs"
            :key="'c' + p.key"
            class="inline-flex items-center gap-1 px-1.5 py-px text-[11px] rounded border border-emerald-500/40 bg-emerald-500/10 text-emerald-100"
            :title="`下游 ${p.downstream} 台`"
            :data-test="'pair-chip-' + p.device_ids.join('-')"
          >
            <template v-for="(m, i) in p.devices" :key="m.device_id">
              <span v-if="i" class="text-emerald-400/70">＋</span>
              <DeviceName :name="m.device" :role="m.role" :max="28" />
            </template>
            <button
              v-if="canWrite"
              class="ml-1 px-1.5 border-l border-emerald-500/30 text-emerald-300/80 hover:bg-red-500/30 hover:text-red-100 disabled:opacity-50"
              :disabled="saving"
              title="確認錯了？取消這一對，再重新選"
              :data-test="'pair-chip-undo-' + p.device_ids.join('-')"
              @click="undoPair(p)"
            >✕</button>
          </span>
          <button
            v-if="confirmedPairs.length > PAIR_CHIPS && !showPairs"
            class="btn-mini"
            data-test="pairs-more"
            @click="showPairs = true"
          >還有 {{ confirmedPairs.length - PAIR_CHIPS }} 個 ▾</button>
          <span v-if="candidatePairs.length" class="text-xs text-amber-300" data-test="pairs-waiting">{{ candidatePairs.length }} 個候選等你確認</span>
          <!-- 做成一眼看得出能按的按鈕，寫明按了會做什麼 -->
          <button
            class="ml-auto px-2.5 py-1 text-xs rounded-md border border-slate-600 text-slate-200 hover:bg-slate-800 hover:border-slate-400 transition-colors"
            :aria-expanded="showPairs"
            data-test="pairs-toggle"
            @click="showPairs = !showPairs"
          >{{ showPairs ? '收起 ▴' : (canWrite ? '查看 / 修改 ▾' : '查看 ▾') }}</button>
          <button
            v-if="canWrite && likelyPairs.length > 1"
            class="px-2.5 py-1 text-xs rounded-lg bg-cyan-600/80 hover:bg-cyan-500 text-white disabled:opacity-50"
            :disabled="saving"
            data-test="pair-confirm-all"
            @click="confirmLikelyPairs"
          >成對的 {{ likelyPairs.length }} 個候選都確認</button>
        </div>
        <div v-if="showPairs" class="border-t border-slate-700/30">
          <p class="px-3 pt-2 text-[11px] text-slate-500 leading-relaxed">
            集結層通常兩台一對，下游的兩條 Uplink 應該接在同一對上。候選是系統依連線推測的，請確認；系統只信確認過的。
          </p>
          <div
            v-for="p in pairs"
            :key="p.key + (p.confirmed ? 'c' : 'n') + p.device_ids.length"
            class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-xs border-t border-slate-700/20 first:border-t-0"
            :data-test="'pair-' + p.device_ids.join('-')"
          >
            <span :class="p.confirmed ? 'text-emerald-300' : 'text-amber-300'">{{ p.confirmed ? '✓ 已確認' : '候選' }}</span>
            <span class="flex flex-wrap items-center gap-x-2">
              <template v-for="(m, i) in p.devices" :key="m.device_id">
                <span v-if="i" class="text-slate-500">＋</span>
                <DeviceName class="text-slate-100" :name="m.device" :role="m.role" :max="34" />
              </template>
              <span v-if="p.devices.length === 1" class="text-slate-500">（單獨一台）</span>
            </span>
            <span class="text-slate-500">
              下游 {{ p.downstream }} 台<template v-if="p.devices.length === 2">，其中 {{ p.shared }} 台的 Port-Channel 同時接到這兩台</template>
            </span>
            <button
              v-if="canWrite"
              class="ml-auto px-2.5 py-1 rounded-lg text-white disabled:opacity-50"
              :class="p.confirmed ? 'bg-slate-700/60 hover:bg-slate-600/70 text-slate-300' : 'bg-emerald-600/80 hover:bg-emerald-500'"
              :disabled="saving"
              :data-test="(p.confirmed ? 'pair-undo-' : 'pair-confirm-') + p.device_ids.join('-')"
              @click="setPair(p.device_ids, !p.confirmed)"
            >{{ p.confirmed ? '取消' : '確認' }}</button>
          </div>
          <div v-if="canWrite && pairChoices.length > 1" class="flex flex-wrap items-center gap-2 px-3 py-2 text-xs border-t border-slate-700/20">
            <span class="text-slate-400">候選不對？自己選兩台：</span>
            <select v-model="pairA" class="px-2 py-1 rounded-lg bg-slate-900/60 border border-slate-700/50 text-slate-200" data-test="pair-a">
              <option :value="null">選一台</option>
              <option v-for="c in pairChoices" :key="c.device_id" :value="c.device_id">{{ c.device }}</option>
            </select>
            <span class="text-slate-500">＋</span>
            <select v-model="pairB" class="px-2 py-1 rounded-lg bg-slate-900/60 border border-slate-700/50 text-slate-200" data-test="pair-b">
              <option :value="null">選一台</option>
              <option v-for="c in pairChoices" :key="c.device_id" :value="c.device_id" :disabled="c.device_id === pairA">{{ c.device }}</option>
            </select>
            <button
              class="px-2.5 py-1 rounded-lg bg-emerald-600/80 hover:bg-emerald-500 text-white disabled:opacity-50"
              :disabled="saving || pairA === null || pairB === null || pairA === pairB"
              data-test="pair-add"
              @click="addPair"
            >設成一對</button>
          </div>
        </div>
      </div>

      <div v-if="levels.some((l) => l.count) || level || (canWrite && aiEnabled && unexplained)" class="flex flex-wrap items-center gap-2 mb-2 text-xs" data-test="levels">
        <span class="text-slate-500">待處理的：</span>
        <button
          v-for="l in levels"
          :key="l.key"
          class="px-2 py-0.5 rounded-full border transition"
          :class="[level === l.key ? 'border-cyan-500/50 bg-cyan-500/10' : 'border-slate-700/40 bg-slate-800/40', l.tone]"
          :data-test="'level-filter-' + l.key"
          @click="level = level === l.key ? '' : l.key"
        >{{ l.label }} <span class="tabular-nums">{{ l.count }}</span></button>
        <button
          v-if="canWrite && aiEnabled && unexplained"
          class="ml-auto px-2.5 py-1 rounded-md border border-slate-600 text-slate-200 hover:bg-slate-800 disabled:opacity-50"
          :disabled="explaining"
          data-test="explain"
          @click="explain"
        >{{ explaining ? 'AI 說明中…' : `請 AI 說明可疑的 ${unexplained} 台` }}</button>
      </div>
      <p v-if="explainNote" class="mb-2 text-xs text-slate-400" data-test="explain-note">{{ explainNote }}</p>

      <div class="flex flex-wrap items-center gap-2 mb-3">
        <button
          v-for="t in tabs"
          :key="t.key"
          class="px-2.5 py-1 text-xs rounded-md border transition-colors"
          :class="tab === t.key
            ? 'bg-slate-800 text-slate-50 border-slate-500'
            : 'text-slate-400 border-slate-700 hover:text-slate-200'"
          :data-test="'tab-' + t.key"
          @click="tab = t.key"
        >{{ t.label }} <span class="tabular-nums opacity-70">{{ t.count }}</span></button>

        <input
          v-model="search"
          type="text"
          placeholder="搜尋設備"
          class="ml-auto w-40 px-2.5 py-1 text-xs rounded-lg bg-slate-900/60 border border-slate-700/50 text-slate-200 placeholder-slate-500 focus:outline-none focus:border-cyan-500/50"
          data-test="uplink-search"
        />
        <button
          v-if="canWrite && passable.length > (level ? 0 : 1)"
          class="px-3 py-1 text-xs rounded-lg bg-cyan-600/80 hover:bg-cyan-500 text-white disabled:opacity-50"
          :disabled="saving"
          data-test="pass-all"
          @click="passAll"
        >列出的 {{ passable.length }} 台{{ passWord }}的都通過</button>
      </div>

      <p v-if="saveError" class="mb-2 text-xs text-red-300" data-test="uplinks-save-error">{{ saveError }}</p>
      <p v-if="!shown.length" class="py-6 text-center text-xs text-slate-500" data-test="uplinks-empty">{{ emptyText }}</p>

      <div class="space-y-3">
        <div
          v-for="d in shown"
          :key="d.device_id"
          class="rounded-lg border border-slate-700/40 bg-slate-900/40"
          :class="d.ignored ? 'opacity-60' : ''"
          :data-test="'device-' + d.device_id"
        >
          <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 border-b border-slate-700/30">
            <span v-if="d.tracked" class="text-amber-300" title="追蹤中，固定在最上面">★</span>
            <span
              v-if="d.collected && d.level"
              class="px-1.5 py-0.5 text-[11px] rounded border"
              :class="levelTone(d.level)"
              :data-test="'level-' + d.device_id"
            >{{ levelLabel(d.level) }}</span>
            <DeviceName class="text-sm font-medium text-slate-100" :name="d.device" :role="d.role" :max="44" />
            <span class="text-xs text-slate-500">{{ d.ip }}</span>
            <span
              class="text-xs"
              :class="countTone(d)"
              :title="countTitle(d)"
              :data-test="'count-' + d.device_id"
            >Uplink {{ d.uplink_count }} 條</span>
            <span
              v-if="d.uplink_count && headFindings(d).length"
              class="flex flex-wrap items-center gap-1"
              :data-test="'findings-' + d.device_id"
            >
              <span
                v-for="f in headFindings(d)"
                :key="f.code"
                class="mark"
                :class="f.level === 'suspect' ? 'bad' : 'warn'"
                :title="f.text"
                :data-test="`finding-${d.device_id}-${f.code}`"
              >{{ FINDING[f.code] || f.text }}</span>
            </span>
            <span v-if="d.changes.length" class="flex items-center gap-1" :data-test="'changes-' + d.device_id">
              <span v-if="d.removed.length" class="mark bad" title="跟你核對時比，少了的連線（下面標紅色刪除線）">−{{ d.removed.length }}</span>
              <span v-if="addedOf(d)" class="mark good" title="跟你核對時比，多出來的連線（下面標綠色）">＋{{ addedOf(d) }}</span>
            </span>
            <span class="text-xs" :class="toneOf(d)" :data-test="'state-' + d.device_id">{{ labelOf(d) }}</span>
            <span class="ml-auto flex items-center gap-2">
              <button
                v-if="canWrite && d.confirmable && d.state !== 'pass' && !d.ignored"
                class="px-3 py-1 text-xs rounded-lg bg-emerald-600/80 hover:bg-emerald-500 text-white disabled:opacity-50"
                :disabled="saving"
                :data-test="'pass-' + d.device_id"
                @click="confirm([d.device_id], true)"
              >{{ d.confirmed && d.state !== 'fail' ? '重新核對，通過' : '通過' }}</button>
              <button
                v-if="canWrite && d.collected && d.state !== 'fail' && !d.ignored"
                class="px-3 py-1 text-xs rounded-lg disabled:opacity-50"
                :class="d.state === 'pass'
                  ? 'bg-slate-700/60 hover:bg-red-600/70 text-slate-300 hover:text-white'
                  : 'bg-red-600/70 hover:bg-red-500 text-white'"
                :disabled="saving"
                :data-test="'reject-' + d.device_id"
                @click="confirm([d.device_id], true, 'fail')"
              >不通過</button>
              <button
                v-if="canWrite && d.confirmed"
                class="px-2 py-1 text-xs rounded-lg bg-slate-700/60 hover:bg-slate-600/70 text-slate-300 disabled:opacity-50"
                :disabled="saving"
                :data-test="'undo-' + d.device_id"
                @click="confirm([d.device_id], false)"
              >{{ d.state === 'fail' ? '取消不通過' : '取消通過' }}</button>
              <button
                v-if="canWrite"
                class="px-2 py-1 text-xs rounded-lg bg-slate-700/60 hover:bg-slate-600/70 disabled:opacity-50"
                :class="d.tracked ? 'text-amber-300' : 'text-slate-300'"
                :disabled="saving"
                :title="d.tracked ? '取消追蹤' : '固定在最上面'"
                :data-test="'track-' + d.device_id"
                @click="track(d)"
              >{{ d.tracked ? '★ 追蹤中' : '☆ 追蹤' }}</button>
              <button
                v-if="canWrite && (d.ignored || d.state !== 'pass')"
                class="px-2 py-1 text-xs rounded-lg bg-slate-700/60 hover:bg-slate-600/70 text-slate-300 disabled:opacity-50"
                :disabled="saving"
                :title="d.ignored ? '重新列入 Uplink 驗收' : '這台的 Uplink 不驗收：算通過，不再提醒'"
                :data-test="'skip-' + d.device_id"
                @click="toggleSkip(d)"
              >{{ d.ignored ? '取消略過' : '略過' }}</button>
            </span>
          </div>

          <p v-if="d.ai" class="px-3 py-1.5 text-xs text-slate-300 bg-slate-800/60 border-b border-slate-800" :data-test="'ai-' + d.device_id">
            AI 說明（僅供參考）：{{ d.ai }}
          </p>

          <table v-if="rowsOf(d).length" class="w-full text-xs table-fixed">
            <colgroup>
              <col class="w-44" /><col class="w-48" /><col class="w-8" /><col /><col class="w-44" />
            </colgroup>
            <tbody>
              <template v-for="g in rowsOf(d)" :key="g.port_channel || 'loose'">
                <tr
                  v-for="(m, i) in g.members"
                  :key="m.local + (m.removed ? '-removed' : '')"
                  class="border-t border-slate-700/20"
                  :class="m.removed ? 'bg-red-500/5' : rowTone(d, m) || (m.added ? 'bg-emerald-500/5' : '')"
                  :data-test="`${m.removed ? 'removed' : 'member'}-${d.device_id}-${m.local}`"
                >
                  <td
                    v-if="i === 0"
                    :rowspan="g.members.length"
                    class="w-44 px-3 py-1.5 align-top border-r border-slate-700/20"
                    :data-test="`group-${d.device_id}-${g.port_channel || 'loose'}`"
                  >
                    <template v-if="g.port_channel">
                      <span class="font-mono text-slate-100">{{ g.port_channel }}</span>
                      <span v-if="g.gone" class="ml-1.5 text-red-300">現在沒有了</span>
                      <span v-else class="ml-1.5" :class="g.status === 'up' ? 'text-emerald-300' : g.status ? 'text-red-300' : 'text-slate-500'">{{ g.status || '狀態不明' }}</span>
                      <div v-if="!g.gone" class="text-slate-500">{{ g.count }} 個成員</div>
                    </template>
                    <span v-else-if="d.channel_data" class="mark warn">沒綁 Port-Channel</span>
                    <span v-else class="text-slate-500">—</span>
                  </td>
                  <td class="px-3 py-1.5 font-mono" :class="m.removed ? 'text-red-300/80 line-through' : 'text-slate-200'">
                    <span :class="spot(d, m, 'local')" :data-test="`spot-${d.device_id}-${m.local}-local`">{{ m.local }}</span>
                  </td>
                  <td class="px-1 py-1.5 text-slate-500">→</td>
                  <td class="px-3 py-1.5" :class="m.removed ? 'line-through decoration-red-400/70' : ''">
                    <template v-if="m.peer">
                      <span :class="spot(d, m, 'peer')" :data-test="`spot-${d.device_id}-${m.local}-peer`">
                        <DeviceName :class="m.removed ? 'text-red-300/80' : spot(d, m, 'peer') ? '' : 'text-slate-100'" :name="m.peer" :role="m.peer_role || null" :max="34" />
                      </span>
                      <span
                        class="ml-2 font-mono"
                        :class="m.removed ? 'text-red-300/80' : spot(d, m, 'remote') || 'text-slate-300'"
                        :data-test="`spot-${d.device_id}-${m.local}-remote`"
                      >{{ m.remote }}</span>
                    </template>
                    <span v-else class="spot warn" :data-test="`spot-${d.device_id}-${m.local}-peer`">沒有鄰居</span>
                  </td>
                  <td class="px-3 py-1.5 text-right whitespace-nowrap">
                    <span v-if="m.removed" class="mark bad">少了</span>
                    <template v-else>
                      <span v-if="m.added" class="mark good">多的</span>
                      <span
                        v-for="f in marksOf(d, m)"
                        :key="f.code"
                        class="mark ml-1"
                        :class="f.level === 'suspect' ? 'bad' : 'warn'"
                        :title="f.text"
                      >{{ FINDING[f.code] || f.text }}</span>
                    </template>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
          <p v-if="d.collected && !d.channel_data" class="px-3 py-1.5 text-[11px] text-slate-500 border-t border-slate-700/20">
            這台沒有撈到 Port-Channel 資料，看不出有沒有綁。
          </p>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import api from '@/utils/api'
import DeviceName from '@/components/DeviceName.vue'

const props = defineProps({
  maintenanceId: { type: String, required: true },
  canWrite: { type: Boolean, default: false },
  // 外面每次更新資料時加一，這裡跟著重新載入
  tick: { type: Number, default: 0 },
})
const emit = defineEmits(['changed'])

const loading = ref(true)
const error = ref('')
const saving = ref(false)
const saveError = ref('')
const devices = ref([])
const unmarkedGateways = ref([])
const pairs = ref([])
const showPairs = ref(false)
const pairA = ref(null)
const pairB = ref(null)
const level = ref('')
const aiEnabled = ref(false)
const explaining = ref(false)
const explainNote = ref('')
const tab = ref('todo')
const recent = ref(new Set())  // 這個分頁裡剛被判定的設備
const showHelp = ref(false)
const search = ref('')

const isTodo = (d) => d.state !== 'pass' && d.state !== 'fail' && !d.ignored
const isFailed = (d) => d.state === 'fail' && !d.ignored

const LEVELS = {
  suspect: { label: '可疑', tone: 'text-red-300', badge: 'text-red-200 border-red-500/40 bg-red-500/10' },
  watch: { label: '留意', tone: 'text-amber-300', badge: 'text-amber-200 border-amber-500/40 bg-amber-500/10' },
  ok: { label: '正常', tone: 'text-emerald-300', badge: 'text-emerald-200 border-emerald-500/40 bg-emerald-500/10' },
}
// 每一項判定的短標籤；完整的句子放在滑鼠提示
const FINDING = {
  split: '接到不同上游對', unconfirmed: '上游未確認', outside: '上游不在清單',
  not_upstream: '不是上游', unseen_back: '對面沒回報', other_port: '對面埠不同',
  single: '只有一條', member_down: '沒連上', no_neighbor: '沒有鄰居',
  no_channel: '沒綁 Port-Channel', unlike_peers: '和同角色不同', no_uplink: '沒有 Uplink',
}
// 這個成員被哪些判定點名
function marksOf(d, m) {
  const found = (d.findings || []).filter((f) => (f.ports || []).includes(m.local))
  // 舊資料沒有帶位置時，照成員本身的狀態補上
  if (!m.up && !found.some((f) => f.code === 'member_down')) {
    found.push({ code: 'member_down', level: 'watch', text: '成員沒有連上', where: 'local' })
  }
  if (m.peer && !m.uplink && !found.some((f) => f.code === 'not_upstream')) {
    found.push({ code: 'not_upstream', level: 'suspect', text: '對端不是上游', where: 'peer' })
  }
  return found
}
const worst = (found) => (found.some((f) => f.level === 'suspect') ? 'bad' : found.length ? 'warn' : '')
// 出問題的那一格（local / peer / remote）
function spot(d, m, where) {
  if (m.removed) return ''
  const tone = worst(marksOf(d, m).filter((f) => f.where === where))
  return tone ? `spot ${tone}` : ''
}
function rowTone(d, m) {
  const tone = worst(marksOf(d, m))
  return tone === 'bad' ? 'row-bad' : tone === 'warn' ? 'row-warn' : ''
}
// 條數本身的問題直接標在條數上
const COUNT_CODES = ['single', 'no_uplink']
// 標不到某一格的判定才放在設備那一行
// （沒綁 Port-Channel 已經標在那一組的格子上）
const headFindings = (d) => (d.findings || []).filter(
  (f) => !(f.ports || []).length && !COUNT_CODES.includes(f.code) && f.code !== 'no_channel',
)
const countFindings = (d) => (d.findings || []).filter((f) => COUNT_CODES.includes(f.code))
const countTone = (d) => (d.collected && countFindings(d).length ? 'spot warn' : 'text-slate-400')
const countTitle = (d) => countFindings(d).map((f) => f.text).join('；')

const levelLabel = (key) => LEVELS[key]?.label || ''
const levelTone = (key) => LEVELS[key]?.badge || ''
const levels = computed(() => Object.entries(LEVELS).map(([key, l]) => ({
  key, label: l.label, tone: l.tone,
  count: devices.value.filter((d) => isTodo(d) && d.collected && d.level === key).length,
})))

const confirmedPairs = computed(() => pairs.value.filter((p) => p.confirmed))
// 上游對很多時那一行只列前幾個，其餘展開看
const PAIR_CHIPS = 6
const shownPairs = computed(() => confirmedPairs.value.slice(0, PAIR_CHIPS))
const candidatePairs = computed(() => pairs.value.filter((p) => !p.confirmed))
const likelyPairs = computed(() => candidatePairs.value.filter((p) => p.device_ids.length === 2))
const pairChoices = computed(() => {
  const seen = new Map()
  for (const p of pairs.value) for (const m of p.devices) seen.set(m.device_id, m)
  return [...seen.values()].sort((a, b) => a.device.localeCompare(b.device))
})
const unexplained = computed(() => devices.value.filter(
  (d) => d.level === 'suspect' && d.state !== 'pass' && !d.ignored && !d.ai,
).length)

const tabs = computed(() => [
  { key: 'todo', label: '待處理', count: devices.value.filter(isTodo).length },
  ...(devices.value.some(isFailed)
    ? [{ key: 'failed', label: '不通過', count: devices.value.filter(isFailed).length }]
    : []),
  { key: 'passed', label: '已通過', count: devices.value.filter((d) => d.state === 'pass' && !d.ignored).length },
  ...(devices.value.some((d) => d.ignored)
    ? [{ key: 'skipped', label: '已略過', count: devices.value.filter((d) => d.ignored).length }]
    : []),
  { key: 'all', label: '全部', count: devices.value.length },
])

const shown = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return devices.value.filter((d) => {
    // 剛按過通過 / 不通過 / 略過的那一台先留在原地：按錯了可以馬上取消
    const kept = recent.value.has(d.device_id)
    if (tab.value === 'todo' && !isTodo(d) && !kept) return false
    if (tab.value === 'failed' && !isFailed(d) && !kept) return false
    // 等級只篩「待處理」，別的分頁不受影響
    if (tab.value === 'todo' && level.value && !kept && !(d.collected && d.level === level.value)) return false
    if (tab.value === 'passed' && (d.state !== 'pass' || d.ignored)) return false
    if (tab.value === 'skipped' && !d.ignored) return false
    return !keyword || d.device.toLowerCase().includes(keyword) || d.ip.includes(keyword)
  })
})
// 整批通過預設只收「正常」的；使用者自己篩了等級（例如只看「留意」）就照篩出來的
const passable = computed(() => shown.value.filter(
  (d) => d.confirmable && isTodo(d) && (level.value ? d.level === level.value : d.level === 'ok'),
))
const passWord = computed(() => levelLabel(level.value || 'ok'))
const emptyText = computed(() => {
  if (!devices.value.length) return '沒有需要核對 Uplink 的設備。'
  if (tab.value !== 'todo' || level.value) return '沒有符合的設備。'
  const failed = devices.value.filter(isFailed).length
  return failed ? `沒有待處理的了；有 ${failed} 台你判定不通過，在「不通過」那一頁。` : '都處理完了。'
})

function when(at) {
  if (!at) return ''
  const moment = new Date(at.endsWith('Z') ? at : `${at}Z`)
  if (Number.isNaN(moment.getTime())) return ''
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(moment.getMonth() + 1)}/${pad(moment.getDate())} ${pad(moment.getHours())}:${pad(moment.getMinutes())}`
}

const addedOf = (d) => d.groups.reduce((n, g) => n + g.members.filter((m) => m.added).length, 0)

// 畫面上的列：現在的成員，加上核對時有、現在沒有的（標成少掉）
function rowsOf(d) {
  const left = [...(d.removed || [])]
  const take = (name) => {
    const mine = left.filter((m) => (m.port_channel || null) === name)
    mine.forEach((m) => left.splice(left.indexOf(m), 1))
    return mine.map((m) => ({ ...m, removed: true, up: true, uplink: true }))
  }
  const rows = d.groups.map((g) => ({
    ...g, count: g.members.length, members: [...g.members, ...take(g.port_channel || null)],
  }))
  // 整組都不見的 Port-Channel
  for (const name of [...new Set(left.map((m) => m.port_channel || null))]) {
    rows.push({ port_channel: name, status: null, gone: true, count: 0, members: take(name) })
  }
  return rows
}

function labelOf(d) {
  if (d.ignored) return '已略過，不驗收'
  if (d.state === 'pass') return `✓ 通過（${d.confirmed?.by || ''} ${when(d.confirmed?.at)}）`.replace('（ ）', '')
  if (d.state === 'fail') return `✗ 不通過（${d.confirmed?.by || ''} ${when(d.confirmed?.at)}）`.replace('（ ）', '')
  if (d.changes.length) return '內容變了，請重新核對'
  if (!d.collected) return d.reason
  if (!d.uplink_count) return '沒有看到 Uplink'
  return '等你核對'
}

function toneOf(d) {
  if (d.ignored) return 'text-slate-400'
  if (d.state === 'pass') return 'text-emerald-300'
  if (d.state === 'fail') return 'text-red-300'
  if (d.changes.length || (d.collected && !d.uplink_count)) return 'text-amber-300'
  return d.collected ? 'text-amber-300' : 'text-slate-400'
}

function apply(data) {
  const first = !devices.value.length && !pairs.value.length
  devices.value = data.devices || []
  unmarkedGateways.value = data.unmarked_gateways || []
  pairs.value = data.pairs || []
  aiEnabled.value = !!data.ai_enabled
  // 還有候選沒確認時，第一次打開就展開讓人看到
  if (first && pairs.value.some((p) => !p.confirmed)) showPairs.value = true
}

async function load() {
  try {
    const { data } = await api.get(`/inventory/${props.maintenanceId}/uplinks`)
    apply(data)
    error.value = ''
  } catch (e) {
    error.value = e.response?.data?.detail || '無法載入 Uplink'
  } finally {
    loading.value = false
  }
}

async function save(path, body) {
  saving.value = true
  try {
    const { data } = await api.put(`/inventory/${props.maintenanceId}/uplinks/${path}`, body)
    apply(data)
    saveError.value = ''
    emit('changed')
    return true
  } catch (e) {
    saveError.value = e.response?.data?.detail || '無法儲存'
    return false
  } finally {
    saving.value = false
  }
}

const remember = (id) => { recent.value = new Set([...recent.value, id]) }
const confirm = (deviceIds, confirmed, verdict = 'pass') => {
  if (deviceIds.length === 1) remember(deviceIds[0])
  return save('confirm', {
    device_ids: deviceIds, confirmed, ...(verdict === 'fail' ? { verdict } : {}),
  })
}
const track = (d) => save('track', { device_ids: [d.device_id], tracked: !d.tracked })
const setPair = (deviceIds, confirmed) => save('pairs', { device_ids: deviceIds, confirmed })

// 確認錯了可以直接取消；取消後把面板打開，方便重新選
async function undoPair(p) {
  const names = p.devices.map((m) => m.device).join(' ＋ ')
  if (!window.confirm(`取消「${names}」這一對？下游設備的等級會重新計算。`)) return
  if (await setPair(p.device_ids, false)) showPairs.value = true
}

async function addPair() {
  if (await setPair([pairA.value, pairB.value], true)) {
    pairA.value = null
    pairB.value = null
  }
}

async function confirmLikelyPairs() {
  const todo = likelyPairs.value.map((p) => p.device_ids)
  if (!window.confirm(`把 ${todo.length} 個成對的候選都確認成上游對？`)) return
  for (const ids of todo) {
    if (!await setPair(ids, true)) break
  }
}

async function explain() {
  explaining.value = true
  explainNote.value = ''
  try {
    const { data } = await api.post(`/inventory/${props.maintenanceId}/uplinks/explain`)
    apply(data)
    explainNote.value = data.explained < data.asked
      ? `問了 ${data.asked} 台，AI 只回了 ${data.explained} 台的說明。`
      : data.left ? `一次最多問 ${data.asked} 台，還有 ${data.left} 台可以再按一次。` : ''
  } catch (e) {
    explainNote.value = e.response?.data?.detail || 'AI 沒有回應；等級和判定不受影響。'
  } finally {
    explaining.value = false
  }
}

async function toggleSkip(d) {
  if (!d.ignored && !window.confirm(
    `略過後，${d.device} 的 Uplink 會算通過，不再提醒。確定要略過嗎？`,
  )) return
  saving.value = true
  remember(d.device_id)
  try {
    await api.put(`/dashboard/maintenance/${props.maintenanceId}/device/${d.device_id}/toggle-ignore/uplink`)
    saveError.value = ''
    await load()
    emit('changed')
  } catch (e) {
    saveError.value = e.response?.data?.detail || '無法變更'
  } finally {
    saving.value = false
  }
}

function passAll() {
  const ids = passable.value.map((d) => d.device_id)
  if (!window.confirm(`把列出的 ${ids.length} 台「${passWord.value}」的設備都標成通過？`)) return
  confirm(ids, true)
}

onMounted(load)
watch(() => props.tick, load)
watch(tab, () => { recent.value = new Set() })
</script>

<style scoped>
/* 短標籤：顏色就是嚴重程度 */
.mark { @apply inline-block px-1.5 py-px text-[11px] leading-4 rounded border whitespace-nowrap; }
.mark.bad { @apply text-red-200 border-red-500/50 bg-red-500/15; }
.mark.warn { @apply text-amber-200 border-amber-500/40 bg-amber-500/10; }
.mark.good { @apply text-emerald-200 border-emerald-500/40 bg-emerald-500/10; }
/* 出問題的那一格 */
.spot { @apply inline-block px-1.5 py-px rounded; }
.spot.bad { @apply bg-red-500/25 text-red-100 ring-1 ring-inset ring-red-400/60 font-semibold; }
.spot.warn { @apply bg-amber-500/15 text-amber-100 ring-1 ring-inset ring-amber-400/50; }
tr.row-bad > td:not([rowspan]) { @apply bg-red-500/10; }
tr.row-warn > td:not([rowspan]) { @apply bg-amber-500/5; }
</style>
