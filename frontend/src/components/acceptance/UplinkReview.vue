<template>
  <!-- UPLINK 核對：系統推測上游對、依可疑程度排序每台設備的 UPLINK，使用者判定通過或不通過 -->
  <div data-test="uplink-review">
    <p class="flex items-center gap-2 mb-3 text-xs text-slate-400">
      兩條在用、沒被標成可疑的自動通過；其餘等你核對
      <button type="button" class="btn-mini" :aria-expanded="showHelp" data-test="uplink-help" @click="showHelp = !showHelp">{{ showHelp ? '收起說明 ▴' : '說明 ▾' }}</button>
    </p>
    <ul v-if="showHelp" class="mb-3 list-disc pl-5 text-xs text-slate-400 leading-relaxed" data-test="uplink-help-text">
      <li>系統把每台設備往上游的連線照實列出來，依可疑程度排好。有兩條在用、也沒被標成可疑的自動通過（Port-Channel 綁了四條、只有兩條在用也算）；在用的不到兩條、或被標成可疑的才等你核對。</li>
      <li>系統怎麼判的都可以改：自動通過的可以按「不通過」，判了不通過的可以按「通過」。</li>
      <li>有問題的那一格會直接上色（紅＝可疑、黃＝留意），滑鼠移到標籤上看完整說明。</li>
      <li><span class="text-red-300">可疑</span>：接到兩個不同的上游對、Port-Channel 裡有成員接到不是上游的設備、對面沒有回報這條連線。</li>
      <li><span class="text-amber-300">留意</span>：上游不在任何上游對裡（含串接）、上游不在設備清單裡、只有一條、成員的埠是 Down、沒綁 Port-Channel、跟同角色的設備不一樣。</li>
      <li><span class="text-emerald-300">正常</span>：沒有上面任何一項。「留意」只是提醒，不擋自動通過。</li>
      <li>哪兩台是一對上游由系統依連線推測，不用先確認；推測得不對，在「上游對」那一行按「查看 / 修改」自己選兩台。你確認過的優先。</li>
      <li>按「不通過」時要選每一組應該接到哪一台；還沒看到正確的那一台就選「目前都沒看到正確的鄰居」。之後它出現了，這台會回到待確認。</li>
      <li>等級是固定規則算的，通過或不通過由你決定；「不通過」會算進 UPLINK 驗收的不通過。AI 只寫說明，不影響等級。</li>
      <li>按星號「關注」會把設備固定在最上面，直到你取消。</li>
      <li>你按通過之後線路變了：還有兩條在用、也沒被標成可疑就照樣通過；否則退回來請你再看一次，少掉的標紅色刪除線（−N），多出來的標綠色（＋N）。</li>
      <li>最上層的設備沒有上游，不會列在這裡。本來就沒有上游的設備可以勾選後按「略過所選」。</li>
    </ul>

    <p v-if="loading" class="text-xs text-slate-500 py-4">載入中…</p>
    <p v-else-if="error" class="text-xs text-red-300 py-2" data-test="uplinks-error">{{ error }}</p>

    <template v-else>
      <p
        v-if="unmarkedGateways.length"
        class="mb-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        data-test="gateway-pair"
      >
        {{ unmarkedGateways.join('、') }} 和現有的 Router 是一對（同一組 Port-Channel 同時接到它們），請到「設備」把它也加進「Router IP 清單」。
        客戶端的 IP 要兩台 Router 都有才撈得齊。
      </p>

      <div v-if="pairs.length" class="mb-3 rounded-lg border border-slate-600 bg-slate-900/40" data-test="pairs">
        <div class="flex flex-wrap items-center gap-2 px-3 py-2">
          <span class="inline-flex items-center gap-1.5 text-xs font-medium text-slate-200">上游對<HelpTip>集結層通常兩台一對，下游的兩條 UPLINK 應該接在同一對上。系統依連線推測並直接採用；不對的話自己選兩台設成一對，你設的優先。</HelpTip></span>
          <span v-if="confirmedPairs.length" class="text-xs text-slate-400">你確認的 {{ confirmedPairs.length }} 個</span>
          <!-- 確認過的直接列出來，不用展開 -->
          <span
            v-for="p in shownPairs"
            :key="'c' + p.key"
            class="inline-flex items-center gap-1 px-1.5 py-px text-[12px] rounded border border-emerald-500/40 bg-emerald-500/10 text-emerald-100"
            :title="`下游 ${p.downstream} 台`"
            :data-test="'pair-chip-' + p.device_ids.join('-')"
          >
            <template v-for="(m, i) in p.devices" :key="m.device_id">
              <span v-if="i" class="text-emerald-400/70">＋</span>
              <DeviceName :name="m.device" :role="m.role" :max="28" link />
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
          <span v-if="candidatePairs.length" class="text-xs text-slate-400" data-test="pairs-guessed">系統推測 {{ candidatePairs.length }} 個</span>
          <!-- 做成一眼看得出能按的按鈕，寫明按了會做什麼 -->
          <button
            class="ml-auto px-2.5 py-1 text-xs rounded-md border border-slate-600 text-slate-200 hover:bg-slate-800 hover:border-slate-400 transition-colors"
            :aria-expanded="showPairs"
            data-test="pairs-toggle"
            @click="showPairs = !showPairs"
          >{{ showPairs ? '收起 ▴' : (canWrite ? '查看 / 修改 ▾' : '查看 ▾') }}</button>
        </div>
        <div v-if="showPairs" class="border-t border-slate-700">
          <div
            v-for="p in pairs"
            :key="p.key + (p.confirmed ? 'c' : 'n') + p.device_ids.length"
            class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-xs border-t border-slate-700 first:border-t-0"
            :data-test="'pair-' + p.device_ids.join('-')"
          >
            <span :class="p.confirmed ? 'text-emerald-300' : 'text-slate-400'"><i v-if="p.confirmed" class="ico ok mr-1"></i>{{ p.confirmed ? '你確認的' : '系統推測' }}</span>
            <span class="flex flex-wrap items-center gap-x-2">
              <template v-for="(m, i) in p.devices" :key="m.device_id">
                <span v-if="i" class="text-slate-500">＋</span>
                <DeviceName class="text-slate-100" :name="m.device" :role="m.role" :max="34" link />
              </template>
              <span v-if="p.devices.length === 1" class="text-slate-500">（單獨一台）</span>
            </span>
            <span class="text-slate-500">
              下游 {{ p.downstream }} 台<template v-if="p.devices.length === 2">，其中 {{ p.shared }} 台的 Port-Channel 同時接到這兩台</template>
            </span>
            <button
              v-if="canWrite"
              class="ml-auto px-2.5 py-1 rounded-lg text-slate-50 disabled:opacity-50"
              :class="p.confirmed ? 'bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-300' : 'bg-cyan-600 hover:bg-cyan-500'"
              :disabled="saving"
              :data-test="(p.confirmed ? 'pair-undo-' : 'pair-confirm-') + p.device_ids.join('-')"
              @click="setPair(p.device_ids, !p.confirmed)"
            >{{ p.confirmed ? '取消' : '確認這一對' }}</button>
          </div>
          <div v-if="canWrite && pairChoices.length > 1" class="flex flex-wrap items-center gap-2 px-3 py-2 text-xs border-t border-slate-700">
            <span class="text-slate-400">推測得不對？自己選兩台：</span>
            <select v-model="pairA" class="px-2 py-1 rounded-lg bg-slate-900/60 border border-slate-600 text-slate-200" data-test="pair-a">
              <option :value="null">選一台</option>
              <option v-for="c in pairChoices" :key="c.device_id" :value="c.device_id">{{ c.device }}</option>
            </select>
            <span class="text-slate-500">＋</span>
            <select v-model="pairB" class="px-2 py-1 rounded-lg bg-slate-900/60 border border-slate-600 text-slate-200" data-test="pair-b">
              <option :value="null">選一台</option>
              <option v-for="c in pairChoices" :key="c.device_id" :value="c.device_id" :disabled="c.device_id === pairA">{{ c.device }}</option>
            </select>
            <button
              class="px-2.5 py-1 rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white disabled:opacity-50"
              :disabled="saving || pairA === null || pairB === null || pairA === pairB"
              data-test="pair-add"
              @click="addPair"
            >設成一對</button>
          </div>
        </div>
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
          class="ml-auto w-40 px-2.5 py-1 text-xs rounded-lg bg-slate-900/60 border border-slate-600 text-slate-200 placeholder-slate-500 focus:outline-none focus:border-cyan-500/50"
          data-test="uplink-search"
        />
        <button
          v-if="canWrite && passable.length > (level ? 0 : 1)"
          class="px-3 py-1 text-xs rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white disabled:opacity-50"
          :disabled="saving"
          data-test="pass-all"
          @click="passAll"
        >列出的 {{ passable.length }} 台{{ passWord }}的都通過</button>
      </div>

      <div v-if="levels.some((l) => l.count) || level || (canWrite && aiEnabled && unexplained)" class="flex flex-wrap items-center gap-2 mb-3 text-xs" data-test="levels">
        <span class="text-slate-500" title="這一頁的設備照系統判斷的可疑程度分；點一個只看那一種，再點一次取消">可疑程度：</span>
        <button
          v-for="l in levels"
          :key="l.key"
          class="px-2 py-0.5 rounded-full border transition"
          :class="[level === l.key ? 'border-cyan-500/50 bg-cyan-500/10' : 'border-slate-600 bg-slate-800/40', l.tone]"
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

      <p v-if="saveError" class="mb-2 text-xs text-red-300" data-test="uplinks-save-error">{{ saveError }}</p>
      <p v-if="!shown.length" class="py-6 text-center text-xs text-slate-500" data-test="uplinks-empty">{{ emptyText }}</p>

      <div v-if="canWrite && shown.length" class="picked-bar" :class="pickedDevices.length ? '' : 'idle'" data-test="picked-bar">
        <label class="flex items-center gap-2 cursor-pointer">
          <input
            type="checkbox"
            :checked="shown.every((d) => picked.has(d.device_id))"
            data-test="pick-all"
            @change="pickAll($event.target.checked)"
          />
          <span :title="`列出的 ${shown.length} 台全部選起來（不只這一頁）`">{{ pickedDevices.length ? `已選 ${pickedDevices.length} 台` : `全選 ${shown.length} 台` }}</span>
        </label>
        <template v-if="pickedDevices.length">
          <button v-if="pickedDevices.some((d) => !d.ignored)" class="btn-quiet" title="本來就沒有上游的設備：UPLINK 不驗收，算通過，不再提醒" :disabled="saving" data-test="skip-picked" @click="setPickedSkipped(true)">略過所選</button>
          <button v-if="pickedDevices.some((d) => d.ignored)" class="btn-quiet" title="重新列入 UPLINK 驗收" :disabled="saving" data-test="unskip-picked" @click="setPickedSkipped(false)">取消略過</button>
          <button class="btn-quiet ml-auto" data-test="clear-picked" @click="picked = new Set()">取消選取</button>
        </template>
      </div>

      <div class="space-y-3">
        <div
          v-for="d in paged"
          :key="d.device_id"
          class="rounded-lg border border-slate-600 bg-slate-900/40"
          :class="d.ignored ? 'opacity-60' : ''"
          :data-test="'device-' + d.device_id"
        >
          <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 border-b border-slate-700 bg-slate-800/70 rounded-t-lg">
            <input
              v-if="canWrite"
              type="checkbox"
              :checked="picked.has(d.device_id)"
              :data-test="'pick-' + d.device_id"
              @change="pick(d, $event.target.checked)"
            />
            <span
              v-if="d.collected && d.level"
              class="px-1.5 py-0.5 text-[12px] rounded border"
              :class="levelTone(d.level)"
              :data-test="'level-' + d.device_id"
            >{{ levelLabel(d.level) }}</span>
            <DeviceName class="text-sm font-medium text-slate-100" :name="d.device" :role="d.role" :max="44" link />
            <span class="text-xs text-slate-500">{{ d.ip }}</span>
            <span
              class="text-xs"
              :class="countTone(d)"
              :title="countTitle(d)"
              :data-test="'count-' + d.device_id"
            >UPLINK {{ workingOf(d) === d.uplink_count ? d.uplink_count : `${workingOf(d)} / ${d.uplink_count}` }} 條</span>
            <span
              v-if="d.uplink_count && headFindings(d).length"
              class="flex flex-wrap items-center gap-1"
              :data-test="'findings-' + d.device_id"
            >
              <span
                v-for="f in headFindings(d)"
                :key="f.code"
                class="tag"
                :class="f.level === 'suspect' ? 'bad' : 'warn'"
                :title="f.text"
                :data-test="`finding-${d.device_id}-${f.code}`"
              >{{ FINDING[f.code] || f.text }}</span>
            </span>
            <span v-if="d.changes.length" class="flex items-center gap-1" :data-test="'changes-' + d.device_id">
              <span v-if="d.removed.length" class="tag bad" title="跟你核對時比，少了的連線（下面標紅色刪除線）">−{{ d.removed.length }}</span>
              <span v-if="addedOf(d)" class="tag ok" title="跟你核對時比，多出來的連線（下面標綠色）">＋{{ addedOf(d) }}</span>
            </span>
            <span class="text-xs" :class="toneOf(d)" :data-test="'state-' + d.device_id"><i v-if="!d.ignored && (d.state === 'pass' || d.state === 'fail')" class="ico mr-1" :class="d.state === 'pass' ? 'ok' : 'bad'"></i>{{ labelOf(d) }}</span>
            <span class="ml-auto flex items-center gap-2">
              <button
                v-if="canWrite && d.confirmable && d.state !== 'pass' && !d.ignored"
                class="px-3 py-1 text-xs rounded-lg bg-cyan-600 hover:bg-cyan-500 text-white disabled:opacity-50"
                :disabled="saving"
                :data-test="'pass-' + d.device_id"
                @click="confirm([d.device_id], true)"
              >{{ d.confirmed && d.state !== 'fail' ? '重新核對，通過' : '通過' }}</button>
              <button
                v-if="canWrite && d.collected && d.state !== 'fail' && !d.ignored"
                class="px-3 py-1 text-xs rounded-lg disabled:opacity-50"
                :class="d.state === 'pass'
                  ? 'bg-slate-700/60 hover:bg-red-600/70 text-slate-300 hover:text-slate-50'
                  : 'bg-red-600 hover:bg-red-500 text-white'"
                :disabled="saving"
                title="就是不通過，不用選正確的設備（例如埠 down）。之後系統看不出問題時會自己通過"
                :data-test="'reject-plain-' + d.device_id"
                @click="submitReject(d, true)"
              >不通過</button>
              <button
                v-if="canWrite && d.collected && d.state !== 'fail' && !d.ignored"
                class="px-2 py-1 text-xs rounded-lg bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-300 disabled:opacity-50"
                :disabled="saving"
                title="不通過，而且指定哪個埠應該接到哪一台：那一台接上時系統會請你重新核對"
                :data-test="'reject-' + d.device_id"
                @click="startReject(d)"
              >接錯了…</button>
              <button
                v-if="canWrite && d.confirmed"
                class="px-2 py-1 text-xs rounded-lg bg-slate-900 border border-slate-600 hover:bg-slate-800 text-slate-300 disabled:opacity-50"
                :disabled="saving"
                :data-test="'undo-' + d.device_id"
                @click="confirm([d.device_id], false)"
              >{{ d.state === 'fail' ? '取消不通過' : '取消通過' }}</button>
              <button
                v-if="canWrite"
                class="px-2 py-1 text-xs rounded-lg bg-slate-700/60 hover:bg-slate-600/70 disabled:opacity-50"
                :class="d.tracked ? 'text-amber-300' : 'text-slate-300'"
                :disabled="saving"
                :title="d.tracked ? '關注中，固定在最上面；點一下取消' : '關注：固定在最上面'"
                :aria-label="d.tracked ? '取消關注' : '關注'"
                :data-test="'track-' + d.device_id"
                @click="track(d)"
              >{{ d.tracked ? '★' : '☆' }}</button>
            </span>
          </div>

          <!-- 判不通過：每一組應該接到哪一台 -->
          <div
            v-if="rejecting === d.device_id"
            class="px-3 py-2 border-b border-slate-700 bg-red-500/5 text-xs"
            :data-test="'reject-form-' + d.device_id"
          >
            <p class="mb-1.5 text-slate-300">
              哪一個埠接錯了？把那一個埠<b class="text-slate-100">「應該接到」</b>的設備改成正確的那一台，沒接錯的不用動。之後正確的那台接上這個埠時，系統會請你重新核對。
            </p>
            <div
              v-for="(w, i) in wanted"
              :key="(w.port_channel || 'loose') + (w.local || '')"
              class="want-row"
              :class="{ changed: w.local && w.choice !== w.current }"
            >
              <span class="font-mono text-slate-100">{{ w.local || w.port_channel || 'UPLINK' }}</span>
              <span v-if="w.local && w.port_channel" class="text-slate-500">{{ w.port_channel }}</span>
              <template v-if="w.local">
                <span class="text-slate-400">現在接</span>
                <span class="font-mono text-slate-300">{{ w.current || '沒看到鄰居' }}</span>
              </template>
              <span class="text-slate-400">→ 應該接到</span>
              <select
                v-model="w.choice"
                class="px-2 py-1 rounded-lg bg-slate-900 border border-slate-600 text-slate-200"
                :data-test="`want-${d.device_id}-${i}`"
              >
                <option v-if="!w.current" value="">選正確的上游設備</option>
                <option v-if="w.current" :value="w.current">{{ w.current }}（現在接的，沒接錯）</option>
                <option :value="NONE_SEEN">目前都沒看到正確的鄰居</option>
                <optgroup v-if="d.neighbors?.length" label="這台看到的鄰居">
                  <option v-for="n in d.neighbors.filter((n) => n !== w.current)" :key="'n' + n" :value="n">{{ n }}</option>
                </optgroup>
                <optgroup v-if="othersFor(d).length" label="清單裡的其他設備">
                  <option v-for="n in othersFor(d).filter((n) => n !== w.current)" :key="'i' + n" :value="n">{{ n }}</option>
                </optgroup>
              </select>
            </div>
            <div class="mt-1 flex items-center gap-2">
              <button
                class="px-3 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white disabled:opacity-50"
                :disabled="saving || wanted.some((w) => !w.choice)"
                :data-test="'reject-confirm-' + d.device_id"
                @click="submitReject(d)"
              >確定不通過</button>
              <button class="btn-mini" :data-test="'reject-cancel-' + d.device_id" @click="rejecting = null">取消</button>
            </div>
          </div>

          <p v-if="d.ai" class="px-3 py-1.5 text-xs text-slate-300 bg-slate-800/60 border-b border-slate-700" :data-test="'ai-' + d.device_id">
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
                  class="border-t border-slate-700"
                  :class="m.removed ? 'bg-red-500/5' : rowTone(d, m) || (m.added ? 'bg-emerald-500/5' : '')"
                  :data-test="`${m.removed ? 'removed' : 'member'}-${d.device_id}-${m.local}`"
                >
                  <td
                    v-if="i === 0"
                    :rowspan="g.members.length"
                    class="w-44 px-3 py-1.5 align-top border-r border-slate-700"
                    :data-test="`group-${d.device_id}-${g.port_channel || 'loose'}`"
                  >
                    <template v-if="g.port_channel">
                      <span class="font-mono text-slate-100">{{ g.port_channel }}</span>
                      <span v-if="g.gone" class="ml-1.5 text-red-300">現在沒有了</span>
                      <span v-else class="ml-1.5" :class="g.status === 'up' ? 'text-emerald-300' : g.status ? 'text-red-300' : 'text-slate-500'">{{ g.status || '狀態不明' }}</span>
                      <div v-if="!g.gone" class="text-slate-500">{{ g.count }} 個成員</div>
                    </template>
                    <span v-else-if="d.channel_data" class="tag warn">沒綁 Port-Channel</span>
                    <span v-else class="text-slate-500">—</span>
                    <div
                      v-if="wantOf(d, g)"
                      class="tag bad mt-1 max-w-full truncate"
                      :title="wantOf(d, g).peer ? `你指定：應該接到 ${wantOf(d, g).peer}` : '你指定：目前都沒看到正確的鄰居'"
                      :data-test="`expected-${d.device_id}-${g.port_channel || 'loose'}`"
                    >{{ wantOf(d, g).peer ? `應接 ${wantOf(d, g).peer}` : '正確的鄰居還沒出現' }}</div>
                  </td>
                  <td class="px-3 py-1.5 font-mono" :class="m.removed ? 'text-red-300/80 line-through' : 'text-slate-200'">
                    <span :class="spot(d, m, 'local')" :title="spotTitle(d, m, 'local')" :data-test="`spot-${d.device_id}-${m.local}-local`">{{ m.local }}</span>
                    <span v-if="isDown(d, m)" class="ml-1.5 font-sans text-amber-300" :data-test="`down-${d.device_id}-${m.local}`">down</span>
                  </td>
                  <td class="px-1 py-1.5 text-slate-500">→</td>
                  <td class="px-3 py-1.5" :class="m.removed ? 'line-through decoration-red-400/70' : ''">
                    <template v-if="m.peer">
                      <span :class="spot(d, m, 'peer')" :title="spotTitle(d, m, 'peer')" :data-test="`spot-${d.device_id}-${m.local}-peer`">
                        <DeviceName :class="m.removed ? 'text-red-300/80' : spot(d, m, 'peer') ? '' : 'text-slate-100'" :name="m.peer" :role="m.peer_role || null" :max="34" :link="inList(m.peer)" />
                      </span>
                      <span
                        class="ml-2 font-mono"
                        :class="m.removed ? 'text-red-300/80' : spot(d, m, 'remote') || 'text-slate-300'"
                        :data-test="`spot-${d.device_id}-${m.local}-remote`"
                      >{{ m.remote }}</span>
                    </template>
                    <span v-else-if="workingOf(d) >= (d.required || 2)" class="text-slate-500" title="這個埠沒有收到對面設備的 LLDP / CDP；UPLINK 條數已經夠了，不算問題" :data-test="`spare-${d.device_id}-${m.local}`">沒在用</span>
                    <span v-else class="spot warn" title="這個埠沒有收到對面設備的 LLDP / CDP" :data-test="`spot-${d.device_id}-${m.local}-peer`">沒看到鄰居</span>
                  </td>
                  <td class="px-3 py-1 text-right leading-6">
                    <span v-if="m.removed" class="tag bad" title="上次核對時有這一條，這次沒看到">這次不見了</span>
                    <template v-else>
                      <span
                        v-if="wantPort(d, m)"
                        class="tag bad"
                        :title="wantPort(d, m).peer ? `你指定：這個埠應該接到 ${wantPort(d, m).peer}` : '你指定：這個埠目前沒看到正確的鄰居'"
                        :data-test="`expected-${d.device_id}-${m.local}`"
                      >{{ wantPort(d, m).peer ? `應接 ${wantPort(d, m).peer}` : '正確的鄰居還沒出現' }}</span>
                      <span v-if="m.added" class="tag ok ml-1" title="上次核對時沒有這一條，這次才出現">這次新增</span>
                      <span
                        v-for="f in sideMarks(d, m)"
                        :key="f.code"
                        class="ml-2"
                        :class="f.level === 'suspect' ? 'text-red-300' : 'text-amber-300'"
                        :title="f.text"
                      >{{ FINDING[f.code] || f.text }}</span>
                    </template>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
          <p
            v-if="!rowsOf(d).length && d.expected?.length"
            class="px-3 py-1.5 text-xs border-t border-slate-700"
            :data-test="'expected-' + d.device_id"
          >
            <span class="tag bad">{{ d.expected[0].peer ? `應接 ${d.expected[0].peer}` : '正確的鄰居還沒出現' }}</span>
          </p>
          <p v-if="d.collected && !d.channel_data" class="px-3 py-1.5 text-[12px] text-slate-500 border-t border-slate-700">
            這台沒有撈到 Port-Channel 資料，看不出有沒有綁。
          </p>
        </div>
      </div>

      <div v-if="shown.length > 0" class="flex items-center justify-end gap-2 mt-3 text-xs text-slate-400" data-test="uplink-pager">
        <span>共 {{ shown.length }} 台</span>
        <select :value="limit" class="pager-field" title="一頁顯示幾台" aria-label="一頁顯示幾台" data-test="uplink-page-size" @change="limit = Number($event.target.value); page = 1">
          <option v-for="n in PAGE_SIZES" :key="n" :value="n">每頁 {{ n }}</option>
        </select>
        <button class="btn-quiet" :disabled="page <= 1" title="第一頁" aria-label="第一頁" data-test="uplink-page-first" @click="page = 1">«</button>
        <button class="btn-quiet" :disabled="page <= 1" data-test="uplink-page-prev" @click="page -= 1">上一頁</button>
        <input
          :value="page"
          type="number" min="1" :max="pages"
          class="pager-field w-14 text-center tabular-nums"
          title="輸入頁數後按 Enter" aria-label="跳到第幾頁"
          data-test="uplink-page-jump"
          @change="page = Math.min(Math.max(1, Math.round(Number($event.target.value)) || 1), pages); $event.target.value = page"
          @keyup.enter="$event.target.blur()"
        />
        <span class="tabular-nums" data-test="uplink-page">/ {{ pages }}</span>
        <button class="btn-quiet" :disabled="page >= pages" data-test="uplink-page-next" @click="page += 1">下一頁</button>
        <button class="btn-quiet" :disabled="page >= pages" title="最後一頁" aria-label="最後一頁" data-test="uplink-page-last" @click="page = pages">»</button>
      </div>
    </template>
  </div>
</template>

<script>
// 所有 UplinkReview 共用：每個專案上次載到的內容
const seen = new Map()
</script>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import api from '@/utils/api'
import DeviceName from '@/components/DeviceName.vue'
import HelpTip from '@/components/HelpTip.vue'

const props = defineProps({
  maintenanceId: { type: String, required: true },
  canWrite: { type: Boolean, default: false },
  // 外面每次更新資料時加一，這裡跟著重新載入
  tick: { type: Number, default: 0 },
  // 從提醒點過來時要停在哪一頁：{ tab: 'pending' | 'fail' }
  show: { type: Object, default: null },
})
const emit = defineEmits(['changed', 'loaded'])

const loading = ref(true)
const error = ref('')
const saving = ref(false)
const saveError = ref('')
const devices = ref([])
const unmarkedGateways = ref([])
// 說明很長：在原地展開，不用浮窗（會被面板裁掉），所以按鈕是展開符號不是問號
const showHelp = ref(false)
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
const search = ref('')
const inventory = ref([])
// 正在判不通過的那一台，以及每一組選了什麼
const rejecting = ref(null)
const wanted = ref([])
const NONE_SEEN = '__none__'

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
  single: '只有一條', member_down: '埠 Down', no_neighbor: '沒看到鄰居',
  no_channel: '沒綁 Port-Channel', unlike_peers: '和同角色不同', no_uplink: '沒有 UPLINK',
}
// 這個成員被哪些判定點名
function marksOf(d, m) {
  const found = (d.findings || []).filter((f) => (f.ports || []).includes(m.local))
  // 舊資料沒有帶位置時，照成員本身的狀態補上
  // 條數夠了：多綁、沒在用的成員不是問題
  const spare = workingOf(d) >= (d.required || 2)
  if (!m.up && !spare && !found.some((f) => f.code === 'member_down')) {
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
const spotTitle = (d, m, where) => marksOf(d, m).filter((f) => f.where === where).map((f) => f.text).join('；') || undefined
const isDown = (d, m) => !m.removed && marksOf(d, m).some((f) => f.code === 'member_down')
// 右邊只補那一格自己沒寫出來的：「down」「沒看到鄰居」格子上已經有了，不重複
const IN_CELL = ['member_down', 'no_neighbor']
const sideMarks = (d, m) => marksOf(d, m).filter((f) => !IN_CELL.includes(f.code))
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
// 在用的不到兩條：條數那一格標起來
// 真的在用的條數（有連上、也看得到上游）；Port-Channel 多綁、沒在用的不算
const workingOf = (d) => d.working ?? d.uplink_count
const tooFew = (d) => d.collected && d.uplink_count > 0 && workingOf(d) < (d.required || 2)
const countTone = (d) => (
  d.collected && (countFindings(d).length || tooFew(d))
    ? (countFindings(d).some((f) => f.level === 'suspect') ? 'spot bad' : 'spot warn')
    : 'text-slate-400'
)
const countTitle = (d) => [
  ...countFindings(d).map((f) => f.text),
  ...(tooFew(d) || workingOf(d) !== d.uplink_count ? [`在用的 ${workingOf(d)} 條，要有 ${d.required || 2} 條`] : []),
].join('；')

const levelLabel = (key) => LEVELS[key]?.label || ''
const levelTone = (key) => LEVELS[key]?.badge || ''
function inTab(d) {
  if (tab.value === 'todo') return isTodo(d)
  if (tab.value === 'failed') return isFailed(d)
  if (tab.value === 'passed') return d.state === 'pass' && !d.ignored
  if (tab.value === 'skipped') return !!d.ignored
  return true
}
const levels = computed(() => Object.entries(LEVELS).map(([key, l]) => ({
  key, label: l.label, tone: l.tone,
  // 數的是現在這一頁（分頁）裡的，和下面列出來的對得上
  count: devices.value.filter((d) => inTab(d) && d.collected && d.level === key).length,
})))

const confirmedPairs = computed(() => pairs.value.filter((p) => p.confirmed))
// 上游對很多時那一行只列前幾個，其餘展開看
const PAIR_CHIPS = 6
const shownPairs = computed(() => confirmedPairs.value.slice(0, PAIR_CHIPS))
const candidatePairs = computed(() => pairs.value.filter((p) => !p.confirmed))
const pairChoices = computed(() => {
  const seen = new Map()
  for (const p of pairs.value) for (const m of p.devices) seen.set(m.device_id, m)
  return [...seen.values()].sort((a, b) => a.device.localeCompare(b.device))
})
const unexplained = computed(() => devices.value.filter(
  (d) => d.level === 'suspect' && d.state !== 'pass' && !d.ignored && !d.ai,
).length)

const tabs = computed(() => [
  { key: 'todo', label: '待確認', count: devices.value.filter(isTodo).length },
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
    if (!inTab(d) && !kept) return false
    // 可疑程度：哪一頁都可以篩
    if (level.value && !kept && !(d.collected && d.level === level.value)) return false
    return !keyword || d.device.toLowerCase().includes(keyword) || d.ip.includes(keyword)
  })
})
// 一頁一頁看：幾百台不會一次全畫出來
const PAGE_SIZES = [20, 50, 100]
const limit = ref(PAGE_SIZES[0])
const page = ref(1)
const pages = computed(() => Math.max(1, Math.ceil(shown.value.length / limit.value)))
const paged = computed(() => shown.value.slice((page.value - 1) * limit.value, page.value * limit.value))
watch(pages, (n) => { if (page.value > n) page.value = n })
watch([tab, level, search], () => { page.value = 1 })
// 整批通過預設只收「正常」的；使用者自己篩了等級（例如只看「留意」）就照篩出來的
const passable = computed(() => shown.value.filter(
  (d) => d.confirmable && isTodo(d) && (level.value ? d.level === level.value : d.level === 'ok'),
))
const passWord = computed(() => levelLabel(level.value || 'ok'))
const emptyText = computed(() => {
  if (!devices.value.length) return '沒有需要核對 UPLINK 的設備。'
  if (tab.value !== 'todo' || level.value) return '沒有符合的設備。'
  const failed = devices.value.filter(isFailed).length
  return failed ? `沒有待確認的了；有 ${failed} 台你判定不通過，在「不通過」那一頁。` : '都處理完了。'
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
  if (d.state === 'pass' && d.auto) return '通過（系統自動）'
  if (d.state === 'pass') return `通過（${d.confirmed?.by || ''} ${when(d.confirmed?.at)}）`.replace('（ ）', '')
  if (d.state === 'fail') return `不通過（${d.confirmed?.by || ''} ${when(d.confirmed?.at)}）`.replace('（ ）', '')
  if (d.changes.length) return '內容變了，請重新核對'
  if (!d.collected) return d.reason
  if (!d.uplink_count) return '沒有看到 UPLINK'
  return d.reason || '等你核對'
}

function toneOf(d) {
  if (d.ignored) return 'text-slate-400'
  if (d.state === 'pass') return 'text-emerald-300'
  if (d.state === 'fail') return 'text-red-300'
  if (d.changes.length || (d.collected && !d.uplink_count)) return 'text-amber-300'
  return d.collected ? 'text-amber-300' : 'text-slate-400'
}

function apply(data) {
  devices.value = data.devices || []
  unmarkedGateways.value = data.unmarked_gateways || []
  pairs.value = data.pairs || []
  inventory.value = data.inventory || []
  aiEnabled.value = !!data.ai_enabled
}

// 上次載到的內容留著：再點回 UPLINK 時先顯示，不用從一行「載入中」重新撐開
async function load() {
  const cached = seen.get(props.maintenanceId)
  if (cached && loading.value) {
    apply(cached)
    loading.value = false
    nextTick(() => emit('loaded'))
  }
  try {
    const { data } = await api.get(`/inventory/${props.maintenanceId}/uplinks`)
    apply(data)
    seen.set(props.maintenanceId, data)
    error.value = ''
  } catch (e) {
    error.value = e.response?.data?.detail || '無法載入 UPLINK'
  } finally {
    loading.value = false
    nextTick(() => emit('loaded'))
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

// 鄰居在不在設備清單裡（在的話名稱可以點過去看）
const shortName = (name) => String(name || '').trim().toLowerCase().split('.')[0]
const listed = computed(() => new Set(inventory.value.map(shortName)))
const inList = (name) => listed.value.has(shortName(name))

// 判不通過：先選每一組應該接到哪一台
const othersFor = (d) => inventory.value.filter(
  (name) => name !== d.device && !(d.neighbors || []).includes(name),
)
// 舊資料只指定到組（沒有 local）的才標在組上
const wantOf = (d, g) => (d.expected || []).find(
  (w) => !w.local && (w.port_channel || null) === (g.port_channel || null),
)
// 一個埠一列，預設是它現在接的那一台：使用者只要改接錯的那幾個
function startReject(d) {
  const rows = d.groups.flatMap((g) => g.members.map((m) => ({
    port_channel: g.port_channel || null, local: m.local, current: m.peer || '', choice: m.peer || '',
  })))
  wanted.value = rows.length ? rows : [{ port_channel: null, local: null, current: '', choice: '' }]
  rejecting.value = d.device_id
}
// 你指定這個埠應該接到哪一台（和現在接的不一樣才會有）
const wantPort = (d, m) => (d.expected || []).find((w) => w.local && w.local === m.local)
// plain = 不指定正確的設備，就是不通過
async function submitReject(d, plain = false) {
  remember(d.device_id)
  const ok = await save('confirm', {
    device_ids: [d.device_id], confirmed: true, verdict: 'fail',
    expected: plain ? [] : wanted.value.map((w) => ({
      port_channel: w.port_channel, ...(w.local ? { local: w.local } : {}),
      peer: w.choice === NONE_SEEN ? null : w.choice,
    })),
  })
  if (ok) rejecting.value = null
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

const picked = ref(new Set())
const pickedDevices = computed(() => devices.value.filter((d) => picked.value.has(d.device_id)))
function pick(d, on) {
  const next = new Set(picked.value)
  if (on) next.add(d.device_id)
  else next.delete(d.device_id)
  picked.value = next
}
function pickAll(on) {
  picked.value = new Set(on ? shown.value.map((d) => d.device_id) : [])
}
watch(() => props.maintenanceId, () => { picked.value = new Set() })

/** 勾選的設備一起略過 / 取消略過：只問一次。 */
async function setPickedSkipped(skipped) {
  if (saving.value) return
  saving.value = true  // 先擋住：連點兩下會送兩輪，第二輪把剛改的又切回來
  try {
    // 用最新的清單：別人剛改過的那幾台不要被這次切回去
    await load()
    const targets = pickedDevices.value.filter((d) => !!d.ignored !== skipped)
    if (!targets.length) return
    if (skipped && !window.confirm(
      `所選 ${targets.length} 台設備的 UPLINK 都略過？略過後算通過，不再提醒。`,
    )) return
    targets.forEach((d) => remember(d.device_id))
    // 一次送出：幾百台也只有一個請求
    await api.put(`/dashboard/maintenance/${props.maintenanceId}/indicator/uplink/ignore`, {
      ignored: skipped, units: targets.map((d) => ({ device_id: d.device_id, part: '' })),
    })
    // 略過後選取先留著：按錯了旁邊的「取消略過」馬上改得回來
    if (!skipped) picked.value = new Set()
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
watch(() => props.show, (show) => {
  const wanted = { pending: 'todo', fail: 'failed' }[show?.tab]
  if (!wanted) return
  tab.value = wanted
  level.value = ''
  search.value = ''
}, { immediate: true })
</script>

<style scoped>
/* 短標籤：顏色就是嚴重程度 */
/* 判不通過：一個埠一列，改過的那一列標起來 */
.want-row { @apply flex flex-wrap items-center gap-2 px-2 py-1 rounded-lg border border-transparent; }
.want-row.changed { @apply border-red-500/40 bg-red-500/10; }
/* 出問題的那一格 */
/* 只換字的顏色，不加框：一列裡框太多反而看不出哪裡有事 */
.spot.bad { @apply text-red-300 font-semibold; }
.spot.warn { @apply text-amber-300; }
.spot.bad :deep(.dn-link), .spot.warn :deep(.dn-link) { color: inherit; }
tr.row-bad > td:not([rowspan]) { @apply bg-red-500/10; }
</style>
