<!-- 客戶端快照：每次撈取是一欄，最需要注意的客戶端排最前。
     比的是「第一次 Ping 通那時」和「現在」。Ping 得到：指標一樣是通過、不一樣是待確認；
     Ping 不到：以前通過是不通過、從來沒通是待確認。位置只標示，不參與判定。
     排序：略過的永遠排最後（照常監控）；其餘有人關注 > 有備註 > 其他。 -->
<template>
  <div class="px-3 py-3 page" :class="{ 'with-drawer': openRow }">
    <div class="flex flex-wrap items-center gap-3 mb-3">
      <h1 class="text-lg font-semibold text-slate-100">客戶端</h1>
      <span class="text-xs text-slate-500" data-test="snapshot-info">{{ snapshotInfo }}</span>
      <MockPhase />
      <div class="ml-auto flex items-center gap-2">
        <input
          v-model="search"
          class="search"
          placeholder="搜尋任何欄位，空白隔開可以多個字"
          title="每一欄都搜得到：MAC、IP、說明、交換器、介面、狀態、Ping、不一樣的指標。空白隔開的每個字都要有，例如「agg vlan」"
          data-test="search"
          @input="onSearch"
        >
        <button class="btn-quiet" data-test="reload" @click="load">重新整理</button>
        <div class="relative" data-test="export">
          <button class="btn-quiet" :disabled="!total || exporting" data-test="export-open" @click.stop="showExport = !showExport">
            {{ exporting ? '匯出中…' : '匯出 CSV' }}
          </button>
          <div v-if="showExport" class="menu">
            <button data-test="export-latest" @click="exportCsv(false)">
              目前狀況<span>每個客戶端一列</span>
            </button>
            <button data-test="export-history" @click="exportCsv(true)">
              所有快照<span>每次快照各一列</span>
            </button>
            <div class="hint">依照目前的搜尋與篩選匯出</div>
          </div>
        </div>
      </div>
    </div>

    <!-- 篩選：數字就是各種狀況的客戶端數 -->
    <div class="flex flex-wrap items-center gap-2 mb-2">
      <button
        v-for="f in filters"
        :key="f.key"
        class="filter-chip"
        :class="[{ on: filter === f.key, zero: !f.count }, f.tone]"
        :data-test="`filter-${f.key || 'all'}`"
        @click="setFilter(f.key)"
      >{{ f.label }} <b>{{ f.count }}</b></button>
      <!-- 另外可以勾的條件：有這種客戶端才出現，可以和上面的狀態、搜尋一起用 -->
      <span v-if="conditionChips.length" class="text-slate-600">|</span>
      <button
        v-for="c in conditionChips"
        :key="c.name"
        class="filter-chip small"
        :class="{ on: cols[c.key] === c.value }"
        :title="c.title"
        :data-test="`cond-${c.key}-${c.value}`"
        @click="toggleCondition(c)"
      >{{ c.label }} <b>{{ c.count }}</b></button>
      <button v-if="filtering" class="btn-mini" title="清掉勾選的條件" data-test="clear-filters" @click="clearFilters">清除條件</button>
      <button class="btn-mini ml-auto" data-test="legend-toggle" @click="showLegend = !showLegend">
        {{ showLegend ? '收起圖例 ▴' : '圖例 ▾' }}
      </button>
    </div>

    <!-- 圖例 -->
    <div v-if="showLegend" class="flex flex-wrap items-center gap-x-4 gap-y-1 mb-2 text-[12px] text-slate-400" data-test="legend">
      <span><i class="dot ping-light ok" /> Ping 通</span>
      <span><i class="dot ping-light fail" /> Ping 不通</span>
      <span><i class="dot ping-light none" /> 沒有 Ping 結果</span>
      <span>沒列出來的指標＝和第一次一樣</span>
      <span><span class="ind changed">指標</span> 和第一次不一樣</span>
      <span><span class="ind lost">指標</span> 以前有、最新一次沒有</span>
      <span><span class="ind pending">指標</span> 這次沒撈到，等下一次</span>
      <span><span class="ind flapped">指標</span> 中途變過、已恢復（通過）</span>
      <span><span class="flag warn">IP</span> 這個 IP 被別的 MAC 拿去用</span>
      <span><span class="flag unsure">?</span> 位置不確定</span>
      <span><span class="flag quiet">⇄</span> 換了交換器或介面（不影響驗收）</span>
    </div>

    <div v-if="error" class="banner error" data-test="error">{{ error }}</div>
    <div v-if="picked.size" class="picked-bar" data-test="picked-bar">
      <span>已選 {{ picked.size }} 個</span>
      <!-- 基準快照：選一張，之後拿它和現在比。選最新的那張 = 現在這個樣子是對的 -->
      <select
        class="pager-field" :disabled="skipping" aria-label="所選的客戶端改用哪一張快照當基準"
        title="所選的客戶端改用哪一張快照當基準：之後拿它和現在比。選最新的那張就是「現在這個樣子是對的」"
        data-test="baseline-picked" @change="setPickedBaseline($event)"
      >
        <option value="">設為基準…</option>
        <option value="latest">最新的快照</option>
        <option v-for="t in olderTimes" :key="t" :value="t">{{ dayOf(t) }} {{ shortTime(t) }} 的快照</option>
        <option v-if="pickedHas('accepted')" value="auto">改回系統抓的基準</option>
      </select>
      <button class="btn-quiet" :disabled="skipping" title="先不管它：排到最後面，照常監控、不計入通過率。你略過的系統不會自己取消" data-test="skip-picked" @click="setPickedIgnored(true)">略過</button>
      <button v-if="pickedHas('ignored')" class="btn-quiet" :disabled="skipping" title="重新算進通過率，照狀態排序。系統自動略過的取消後不會再被自動略過" data-test="unskip-picked" @click="setPickedIgnored(false)">取消略過</button>
      <!-- 這一頁都勾了、後面還有：一次選到全部符合條件的，幾千個不用一頁一頁勾 -->
      <button
        v-if="pageAllPicked && total > items.length && picked.size < total"
        class="btn-mini" :disabled="skipping" data-test="pick-everything" @click="pickEverything"
      >選取符合條件的全部 {{ total }} 個</button>
      <button class="btn-quiet ml-auto" data-test="clear-picked" @click="picked = new Set()">取消選取</button>
    </div>
    <div v-if="!maintenanceId" class="banner">請先選擇專案。</div>
    <div v-else-if="loaded && !total && !search && !filter && !filtering" class="banner" data-test="empty">
      還沒有客戶端。加入設備並撈取後，MAC 表裡看到的客戶端會自動出現在這裡。
    </div>

    <div v-else-if="loaded" class="table-wrap">
      <table class="tbl list">
        <thead>
          <tr>
            <th v-if="canWrite" class="w-8">
              <input
                type="checkbox"
                title="選取這一頁全部"
                :checked="items.length > 0 && items.every((r) => picked.has(r.client_id))"
                data-test="pick-all"
                @change="pickAll($event.target.checked)"
              />
            </th>
            <th class="w-28">狀態</th>
            <th>MAC</th>
            <th>IP</th>
            <th class="hide-open">交換器</th>
            <th class="hide-open">介面</th>
            <th class="hide-open w-20">Ping</th>
            <th title="只列出和第一次不一樣的指標；空白就是都一樣">不一樣的指標</th>
            <th class="w-12 text-center hide-open" title="幾個人在關注（越多人關注、備註越多的排越前面）" aria-label="關注">
              <svg class="inline" viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M1.500 8S4 3.500 8 3.500 14.500 8 14.500 8 12 12.500 8 12.500 1.500 8 1.500 8Z"/><circle cx="8" cy="8" r="2"/></svg>
            </th>
            <th class="w-12 text-center hide-open" title="幾則備註" aria-label="備註">
              <svg class="inline" viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M2.500 3.500h11v7.500H7l-3 2.500v-2.500H2.500Z"/></svg>
            </th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in items" :key="row.client_id">
            <tr
              class="row"
              :class="[row.status, { open: openId === row.client_id, ignored: row.ignored }]"
              :data-test="`row-${row.mac_address}`"
              :data-row="row.client_id"
              @click="toggle(row)"
            >
              <td v-if="canWrite" @click.stop>
                <input
                  type="checkbox"
                  :checked="picked.has(row.client_id)"
                  :data-test="`pick-${row.mac_address}`"
                  @change="pick(row, $event.target.checked)"
                />
              </td>
              <td>
                <span class="tag status" :class="row.status" :title="statusTitle(row)" :data-test="`status-${row.mac_address}`">{{ STATUS[row.status] }}<small v-if="statusNote(row)">{{ statusNote(row) }}</small></span>
                <span v-if="row.ignored" class="tag ml-1.5" :title="row.ignored_by === 'system' ? autoSkipped(row) : '已略過：排到最後面，照常監控、不計入通過率。你略過的系統不會自己取消'" :data-test="`skipped-${row.mac_address}`">{{ row.ignored_by === 'system' ? (row.ignored_reason === 'no_ip' ? '自動略過：沒有 IP' : row.ignored_reason === 'port_channel' ? '自動略過：Port-Channel' : '自動略過') : '略過' }}</span>
              </td>
              <td>
                <span class="font-mono text-slate-100">{{ row.mac_address }}</span>
                <span v-if="row.description" class="ml-2 text-xs text-slate-500">{{ row.description }}</span>
              </td>
              <td class="font-mono text-xs" :class="row.ip_address ? 'text-slate-300' : 'text-slate-500'">
                <span
                  :class="row.ip_taken_by ? 'flag warn' : ''"
                  :title="ipTitle(row)"
                  :data-test="`ip-${row.mac_address}`"
                >{{ row.ip_address || '沒有 IP' }}</span>
              </td>
              <!-- 交換器名稱寫全名，不省略 -->
              <td class="text-xs text-slate-300 hide-open" :data-test="`place-${row.mac_address}`">
                <span
                  v-if="row.switch_hostname"
                  :class="{ 'spot warn': row.suspect }"
                  :title="row.suspect
                    ? `只在 Port-Channel 上看到它，位置可疑：${row.switch_hostname} ${row.interface_name || ''}。確認它就是接在這裡的話按「通過」，之後以那時的樣子為基準`
                    : ''"
                  :data-test="`where-${row.mac_address}`"
                >{{ row.switch_hostname }}</span>
                <template v-else>—</template>
              </td>
              <td class="font-mono text-xs text-slate-300 hide-open" :data-test="`port-${row.mac_address}`">
                <span :class="{ 'spot warn': row.suspect }">{{ row.interface_name || '—' }}</span>
                <span v-if="row.uncertain" class="flag unsure ml-1 font-sans" title="同時出現在不只一個介面，位置不確定（速率、雙工、ACL 無法核對）" :data-test="`uncertain-${row.mac_address}`">?</span>
                <span v-if="row.moved" class="flag quiet ml-1 font-sans" title="換了交換器或介面（不影響驗收）" :data-test="`moved-${row.mac_address}`">⇄</span>
              </td>
              <td class="hide-open">
                <!-- 最近幾次快照的燈號（舊 → 新），一眼看得出變化；最後寫現在的結果 -->
                <span class="ping-words inline-flex items-center gap-1 text-xs whitespace-nowrap" :title="pingTitle(row)" :data-test="`ping-${row.mac_address}`">
                  <i v-for="(p, i) in recentPings(row)" :key="i" class="dot ping-light" :class="p" />
                  <span class="ml-0.5" :class="PING_TONE[nowPing(row)]">{{ PING_WORD[nowPing(row)] }}</span>
                </span>
              </td>
              <td class="whitespace-nowrap" :data-test="`attention-${row.mac_address}`">
                <span
                  v-for="k in indicators(row)"
                  :key="k.label"
                  class="ind"
                  :class="k.state"
                  :title="k.title"
                  :data-test="`ind-${row.mac_address}-${k.label}`"
                >{{ k.short }}</span>
              </td>
              <td class="heat hide-open" :class="{ mine: row.watching }" :title="row.watching ? '你在關注' : ''" :data-test="`heat-${row.mac_address}`">{{ row.watchers || '' }}</td>
              <td class="heat hide-open" :data-test="`notes-${row.mac_address}`">{{ row.note_count || '' }}</td>
            </tr>

          </template>
          <tr v-if="!items.length" class="flat">
            <td :colspan="canWrite ? 10 : 9" class="text-center text-slate-500 py-6">沒有符合條件的客戶端</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 詳細資料開在右邊：清單縮到左邊繼續看得到，↑ ↓ 可以直接換上一個 / 下一個 -->
    <Transition name="drawer">
    <aside v-if="openRow" class="side-drawer client-drawer" data-test="drawer" @click.stop>
      <header>
        <span class="tag status" :class="openRow.status">{{ STATUS[openRow.status] }}<small v-if="statusNote(openRow)">{{ statusNote(openRow) }}</small></span>
        <span v-if="openRow.ignored" class="tag">略過</span>
        <span class="font-mono text-slate-100">{{ openRow.mac_address }}</span>
        <span class="actions">
          <button class="btn-mini" title="上一個（↑）" :disabled="!neighbour(-1)" data-test="detail-prev" @click="step(-1)">↑</button>
          <button class="btn-mini" title="下一個（↓）" :disabled="!neighbour(1)" data-test="detail-next" @click="step(1)">↓</button>
          <button class="btn-mini" title="關閉（Esc）" data-test="detail-close" @click="close">關閉 <kbd>Esc</kbd></button>
        </span>
      </header>
      <div class="body">
        <!-- 清單被蓋住的兩欄（位置、需要注意）在這裡再寫一次 -->
        <!-- 先看基本資訊：是誰、接在哪、現在通不通 -->
        <dl class="info-grid" data-test="client-basics">
          <div><dt>MAC</dt><dd class="mono">{{ openRow.mac_address }}</dd></div>
          <div><dt>IP</dt><dd class="mono">{{ openRow.ip_address || '沒有 IP' }}</dd></div>
          <div :class="{ bad: nowPing(openRow) === 'fail' }"><dt>Ping</dt><dd>{{ PING_WORD[nowPing(openRow)] || '—' }}</dd></div>
          <div>
            <dt>交換器</dt>
            <dd><DeviceName v-if="openRow.switch_hostname" :name="openRow.switch_hostname" :max="200" link /><template v-else>—</template></dd>
          </div>
          <div><dt>介面</dt><dd class="mono">{{ openRow.interface_name || '—' }}</dd></div>
          <div><dt>快照</dt><dd>{{ detail?.columns?.length ?? '—' }} 次</dd></div>
        </dl>
        <!-- 這個客戶端能做的事放同一排：略過（負責人）、關注和即時 Ping（每個人） -->
        <div v-if="detail?.case_id" class="drawer-actions">
          <!-- 略過是開關，和關注一樣常駐：按一下略過，再按一下取消 -->
          <button
            v-if="canWrite"
            class="watch-btn" :class="{ on: detail.ignored }" :disabled="skipping"
            :aria-pressed="detail.ignored"
            :title="detail.ignored ? '已略過：排到最後面、不計入通過率。點一下取消略過' : '略過：排到最後面，照常監控、不計入通過率。你略過的系統不會自己取消'"
            :data-test="`skip-toggle-${openRow.mac_address}`" @click.stop="setIgnored(openRow, !detail.ignored)"
          ><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3.500l5.500 4.500L3 12.500ZM12.500 3.500v9" /></svg>{{ detail.ignored ? '取消略過' : '略過' }}</button>
          <button
            class="watch-btn" :class="{ on: detail.watching }" :disabled="following" data-test="watch"
            :title="detail.watching ? '你正在關注這個客戶端，點一下取消' : '關注：表示這個由你來看，其他人看得到'"
            :aria-pressed="detail.watching"
            @click.stop="setWatching(!detail.watching)"
          >
            <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M1.5 8S4 3.5 8 3.500 14.500 8 14.500 8 12 12.500 8 12.500 1.500 8 1.500 8Z" /><circle cx="8" cy="8" r="2" :fill="detail.watching ? 'currentColor' : 'none'" /></svg>
            {{ detail.watching ? '關注中' : '關注' }}
          </button>
          <LivePing v-if="openRow.ip_address" :url="`/clients/${encodeURIComponent(maintenanceId)}/${openRow.client_id}/ping`" />

        </div>
      <div v-if="!detail" class="text-sm text-slate-500 py-3">載入中…</div>
      <div v-else data-test="detail" :class="{ 'opacity-50': loadingDetail }">
        <div v-if="detail.ignored" class="note-line quiet" data-test="ignored-note">
          {{ detail.ignored_by === 'system' ? autoSkipped(openRow) : '已略過：排到最後面，照常監控、不計入通過率。你略過的系統不會自己取消，要按「取消略過」。' }}
        </div>
        <!-- 基準快照：拿哪一張和現在比。負責人可以換一張 -->
        <div class="note-line quiet flex flex-wrap items-center gap-2" data-test="baseline-note">
          <span>基準快照</span>
          <span class="text-slate-200" data-test="baseline-time">{{ baselineTime ? `${dayOf(baselineTime)} ${shortTime(baselineTime)}` : '還沒有' }}</span>
          <span v-if="detail.accepted?.snapshot" class="text-slate-500" data-test="accepted-note">{{ detail.accepted.by || '負責人' }} 選的</span>
          <span v-else-if="baselineTime" class="text-slate-500">系統抓的</span>
          <span v-if="canWrite && detail.columns?.length" class="text-slate-500">· 要換就在下面「每一次快照」裡挑一張</span>
          <button
            v-if="canWrite && detail.accepted?.snapshot" class="btn-mini" :disabled="skipping"
            title="不用自己選的這張，改回系統抓的那一張（第一張有 Ping 結果的快照）"
            data-test="baseline-auto" @click="setBaseline([openRow], 'auto')"
          >改回系統抓的</button>
        </div>
        <div v-if="openRow.status !== 'ok'" class="note-line" :class="openRow.status === 'fail' ? 'bad' : 'warn'" data-test="status-note">
          {{ statusTitle(openRow) }}。
        </div>
        <div v-if="detail.blank?.length" class="note-line quiet" data-test="blank-note">
          {{ detail.blank.join('、') }}從基準到現在都沒有值。和基準一樣所以不影響結果；如果它應該要有，可能是一直沒撈到。
        </div>
        <div v-if="detail.missing" class="note-line quiet">
          連續兩次撈取都沒有任何設備看到這個 MAC（以前看得到）。位置不影響驗收。
        </div>
        <div v-else-if="detail.unseen" class="note-line quiet" data-test="unseen-note">
          最新一次撈取沒有設備看到這個 MAC。位置不影響驗收。
        </div>
        <div v-else-if="detail.outside" class="note-line quiet" data-test="outside-note">
          最新一次只在往上層的介面看得到它（{{ lastCandidates.join('、') }}）：它接的設備不在這批設備裡。
        </div>
        <div v-else-if="detail.suspect" class="note-line warn" data-test="suspect-note">
          最新一次只在 Port-Channel 上看到它，位置可疑；這種快照不會被當成基準。它真的接在這裡的話，把這張快照選成基準。
        </div>
        <div v-else-if="detail.uncertain" class="note-line quiet">
          最新一次同時出現在不只一個介面，系統不猜：{{ lastCandidates.join('、') }}
        </div>
        <div v-if="detail.ip_taken_by" class="note-line warn" data-test="ip-taken-note">
          這個 IP 現在是 {{ detail.ip_taken_by }} 在用，可能是換了網卡。確認是同一台機器的話，把現在這張快照選成基準。
        </div>
        <div v-if="detail.ip_changed" class="note-line quiet" data-test="ip-changed-note">
          IP 和第一次不一樣（依 Router 的 ARP 表更新，不影響驗收）。
        </div>
        <div v-if="detail.flapped?.length" class="note-line quiet" data-test="flapped-note">
          {{ detail.flapped.join('、') }}中途變過，現在已經和第一次一樣（通過）。
        </div>
        <div v-if="!detail.columns.length" class="text-sm text-slate-500 py-2">
          這個客戶端還沒有快照（下一次撈取後就會有）。
        </div>

        <template v-else>
        <!-- 先回答「跟基準快照比，現在哪裡不一樣」：一列一個指標，不一樣的那一列標起來 -->
        <table class="compare" data-test="compare">
          <thead>
            <tr>
              <th></th>
              <th>基準快照<span class="sub">{{ baselineTime ? fullTime(baselineTime) : '還沒有' }}</span></th>
              <th class="now">現在<span class="sub">{{ fullTime(detail.columns[detail.columns.length - 1].time) }}</span></th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in compareRows" :key="r.key" :class="r.tone" :data-test="`compare-${r.key}`">
              <th>{{ r.label }}</th>
              <td :class="r.beforeTone && `val-${r.beforeTone}`">{{ r.before }}</td>
              <td class="now" :class="r.nowTone && `val-${r.nowTone}`">{{ r.now }}</td>
              <!-- 這一項的結論（圖示）：一樣、不一樣、只是換了位置 -->
              <td class="mark" :title="MARK_TITLE[r.tone || 'same']"><i class="ico" :class="MARK[r.tone || 'same']"></i></td>
            </tr>
          </tbody>
        </table>

        <!-- 什麼時候變的 -->
        <div class="drawer-title">變化紀錄</div>
        <p v-if="!events.length" class="text-xs text-slate-500" data-test="no-events">從第一次快照到現在沒有變化。</p>
        <ol v-else class="events" data-test="events">
          <li v-for="(e, i) in events" :key="i" :class="e.tone">
            <a
              class="when" href="#" title="跳到這一次快照" :data-test="`event-jump-${i}`"
              @click.prevent="jumpToSnap(e.time)"
            >{{ fullTime(e.time) }}</a>
            <span class="tag what" :class="{ bad: e.tone === 'bad', ok: e.tone === 'good' }">{{ e.label }}</span>
            <span class="from">{{ e.from }}</span>
            <span class="arrow">→</span>
            <span class="to">{{ e.to }}</span>
          </li>
        </ol>

        <button class="btn-mini mt-3" data-test="all-snaps-toggle" @click="toggleSnaps">
          每一次快照（{{ detail.columns.length }}）{{ showSnaps ? '▴' : '▾' }}
        </button>
        <div v-if="showSnaps" ref="snapsWrap" class="snaps-wrap mt-2">
          <table class="snaps">
            <thead>
              <tr>
                <th class="sticky-col">指標</th>
                <th
                  v-for="(col, i) in detail.columns"
                  :key="col.time"
                  :class="{ latest: i === detail.columns.length - 1, base: col.baseline, jumped: jumped === col.time }"
                  :data-test="`snap-col-${i}`"
                >
                  <div>{{ shortTime(col.time) }}</div>
                  <div class="sub">{{ dayOf(col.time) }}{{ i === detail.columns.length - 1 ? ' 最新' : '' }}</div>
                  <div v-if="col.baseline" class="base-tag" title="基準快照：拿這一張和現在比" :data-test="`baseline-col-${i}`">基準</div>
                  <button
                    v-else-if="canWrite" class="pick-base" :disabled="skipping"
                    title="拿這一張當基準：之後都和它比。這一張就是對的樣子的話選它；之後可以再換"
                    :data-test="`set-baseline-${i}`" @click="setBaseline([openRow], col.time)"
                  >設為基準</button>
                  <div
                    v-if="col.not_collected.length"
                    class="miss"
                    :title="`這次沒撈到：${col.not_collected.map((k) => NOT_COLLECTED[k] || k).join('、')}`"
                  >沒撈到</div>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <th class="sticky-col">Ping</th>
                <td
                  v-for="col in detail.columns"
                  :key="col.time"
                  class="cell"
                  :class="[`ping-${col.ping}`, { jumped: jumped === col.time }]"
                >{{ PING_TEXT[col.ping] }}</td>
              </tr>
              <tr
                v-for="r in orderedRows"
                :key="r.attribute"
                :class="{ secondary: LOCATION.includes(r.attribute) }"
                :data-test="`grid-${r.attribute}`"
              >
                <th class="sticky-col">
                  {{ r.label }}
                  <AiBadge v-if="r.attribute === 'acl_rules_applied' && aclByAi" kind="mark" />
                </th>
                <td
                  v-for="(c, i) in r.cells"
                  :key="i"
                  class="cell"
                  :class="[c.state, valueTone(c.value) ? `val-${valueTone(c.value)}` : '', { jumped: jumped === detail.columns[i].time }]"
                  :title="LOCATION.includes(r.attribute) && c.state === 'changed' ? '換了位置（不影響驗收）' : cellTitle(c, detail.columns[i], r.attribute)"
                >{{ cellText(c, detail.columns[i], r.attribute) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        </template>

        <!-- 備註 -->
        <div v-if="detail.case_id" class="notes" data-test="follow">
          <!-- 認領和備註放一起：誰在看、看到什麼 -->
          <div class="drawer-title">
            <span class="who" :title="`${notes.length} 則備註`" aria-label="備註" data-test="notes-count"><svg viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M2.500 3.500h11v7.500H7l-3 2.500v-2.500H2.500Z"/></svg>{{ notes.length }}</span>
            <span v-if="detail.watchers?.length" class="who" :title="`${detail.watchers.length} 人關注`" data-test="watchers-count"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"><path d="M1.5 8S4 3.5 8 3.500 14.500 8 14.500 8 12 12.500 8 12.500 1.500 8 1.500 8Z" /><circle cx="8" cy="8" r="2" /></svg>{{ detail.watchers.length }}</span>
          </div>
          <ul v-if="detail.watchers?.length" class="watchers items-center" data-test="watchers">
            <span class="text-xs text-slate-400 mr-1">關注的人</span>
            <li v-for="name in detail.watchers" :key="name">{{ name }}</li>
          </ul>
          <div v-for="n in notes" :key="n.id" class="note" data-test="note">
            <div class="meta">
              <span>{{ formatTime(n.created_at) }}</span>
              <b>{{ n.author }}</b>
              <template v-if="n.editable && editingNote !== n.id">
                <button class="btn-mini icon ml-auto" title="修改" aria-label="修改" :data-test="'note-edit-' + n.id" @click.stop="startEditNote(n)"><i class="ico edit"></i></button>
                <button
                  class="btn-mini danger" :class="deletingNote === n.id ? '' : 'icon'" title="刪除" aria-label="刪除" :data-test="'note-delete-' + n.id"
                  @click.stop="deleteNote(n)" @blur="deletingNote = null"
                ><template v-if="deletingNote === n.id">確定刪除</template><i v-else class="ico trash"></i></button>
              </template>
            </div>
            <div v-if="editingNote === n.id" class="editing" :data-test="'note-editing-' + n.id">
              <div class="flex gap-2 mt-1">
                <input
                  v-model="editText" class="search flex-1" maxlength="2000" :data-test="'note-edit-input-' + n.id"
                  @click.stop @keydown.enter="onEditEnter($event, n)" @keydown.esc.stop="editingNote = null"
                >
                <button class="btn-mini icon" :disabled="!editText.trim()" :data-test="'note-save-' + n.id" title="儲存" aria-label="儲存" @click.stop="saveNote(n)"><i class="ico ok"></i></button>
                <button class="btn-mini icon" title="取消" aria-label="取消" @click.stop="editingNote = null"><i class="ico x"></i></button>
              </div>
              <!-- 正在改的這一則有自己的表情列：按了是加到這一則，不是加到下面新的那一則 -->
              <OraPicker class="mt-1.5" @pick="editText = (editText + ' ' + $event).trimStart()" />
              <p v-if="hasOra(editText)" class="preview" data-test="note-edit-preview"><OraText :text="editText" /></p>
            </div>
            <p v-else class="text-slate-200 whitespace-pre-wrap"><OraText :text="n.content" /></p>
          </div>
          <div class="flex gap-2 mt-1">
            <input
              v-model="newNote"
              class="search flex-1"
              placeholder="寫下處理狀況…"
              maxlength="2000"
              data-test="note-input"
              @click.stop
              @keydown.enter="onNoteEnter"
            >
            <button class="btn-quiet" :disabled="!newNote.trim()" data-test="note-add" @click.stop="addNote">加入</button>
          </div>
          <OraPicker v-if="editingNote === null" class="mt-1.5" data-test="new-note-picker" @pick="newNote = (newNote + ' ' + $event).trimStart()" />
          <p v-if="hasOra(newNote)" class="preview" data-test="note-preview"><OraText :text="newNote" /></p>
        </div>
      </div>
      </div>
    </aside>
    </Transition>

    <div v-if="total > 0" class="flex items-center justify-end gap-2 mt-2 pr-20 text-xs text-slate-400" data-test="pager">
      <span>共 {{ total }} 個</span>
      <select :value="limit" class="pager-field" title="一頁顯示幾個" aria-label="一頁顯示幾個" data-test="page-size" @change="resize($event.target.value)">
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
  </div>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import api from '@/utils/api'
import AiBadge from '@/components/AiBadge.vue'
import OraText from '@/components/OraText.vue'
import OraPicker from '@/components/OraPicker.vue'
import { splitOra } from '@/utils/oraEmoji'
import DeviceName from '@/components/DeviceName.vue'
import LivePing from '@/components/LivePing.vue'
import MockPhase from '@/components/MockPhase.vue'
import { formatTime, parseUtc, valueTone } from '@/utils/inventory'
import { canWrite } from '@/utils/auth'

const maintenanceId = inject('maintenanceId', ref(''))

// 人工通過的後面寫「人工」
const STATUS = { fail: '不通過', pending: '待確認', ok: '通過' }
// 負責人自己選過基準快照的：狀態旁邊標一下
const statusNote = (row) => (row.accepted?.snapshot ? '自選基準' : row.accepted && row.status === 'ok' ? '人工' : '')
// 為什麼是這個狀態：都是「和基準快照比」
const statusTitle = (row) => {
  const base = row.base_ping
  if (row.status === 'ok') {
    if (base === 'fail' && row.ping === 'fail') return '基準時就 Ping 不到，現在也一樣：和基準一樣，通過'
    return row.accepted?.snapshot ? `${row.accepted.by || '負責人'} 選了基準快照；和它一樣，通過` : ''
  }
  const why = []
  if (row.changed?.length) why.push(`和基準不一樣：${row.changed.join('、')}`)
  if (row.lost?.length) why.push(`基準有、現在沒有值：${row.lost.join('、')}`)
  if (row.status === 'fail') {
    if (base !== 'fail' && row.ping !== 'ok') why.unshift('基準時 Ping 得到，現在 Ping 不到')
    return `${why.join('；') || '和基準不一樣'}。現在這樣才是對的話，把基準換成最新的快照`
  }
  // 待確認：沒辦法比
  if (!row.ip_address) return '沒有 IP，沒辦法 Ping'
  if (base === 'fail' && row.ping === 'ok') return '基準時 Ping 不到，現在通了：把基準換成一張正常的快照'
  if (base !== 'ok' && row.ping !== 'ok') return '從來沒有 Ping 通過'
  if (row.suspect) return '只在 Port-Channel 上看得到，位置可疑'
  if (row.not_collected?.length || row.gained?.length) {
    const said = []
    if (row.not_collected?.length) said.push(`這次撈取失敗：${row.not_collected.join('、')}，沒得比`)
    if (row.gained?.length) said.push(`基準沒有、現在有了：${row.gained.join('、')}。在下面挑一張有這些值的快照當基準`)
    return said.join('；')
  }
  return why.join('；') || '沒辦法和基準比'
}
const ipTitle = (row) => {
  if (row.ip_taken_by) return `這個 IP 現在是 ${row.ip_taken_by} 在用（可能換了網卡）`
  if (row.ip_changed) return 'IP 和第一次不一樣（不影響驗收）'
  return row.ip_address ? '' : '沒有 IP，沒辦法 Ping'
}
// 清單上每個指標一格，顏色就是狀態；不寫句子
const INDICATORS = [['連線狀態', '連線'], ['速率', '速率'], ['雙工', '雙工'], ['VLAN', 'VLAN'], ['ACL', 'ACL']]
const IND_TITLE = {
  lost: '以前有、最新一次沒有', changed: '和第一次不一樣',
  pending: '基準沒有、現在有了（要重選基準）', unread: '這次撈取失敗，沒得比',
  blank: '基準和現在都沒有值：不影響結果，但可能是一直沒撈到', flapped: '中途變過，現在已經和第一次一樣（通過）', ok: '和第一次一樣',
  na: '這次看不到它接在哪裡，無法核對',
}
function indicators(row) {
  // 整個不見、或位置不確定時，這些指標沒有東西可以比：不能畫成「和第一次一樣」
  const blind = row.missing || row.unseen || row.outside || row.uncertain
  // 每一個指標都是基準和現在都沒有值：合成一格，不要排一整排
  if (INDICATORS.every(([label]) => row.blank?.includes(label))) {
    return [{ label: '全部指標', short: '全部指標', state: 'blank', title: `全部指標：${IND_TITLE.blank}` }]
  }
  return INDICATORS.map(([label, short]) => {
    const state = row.lost?.includes(label) ? 'lost'
      : row.changed?.includes(label) ? 'changed'
        : row.not_collected?.includes(label) ? 'unread'
          : row.gained?.includes(label) ? 'pending'
          : row.blank?.includes(label) ? 'blank'
          : blind ? 'na'
            : row.flapped?.includes(label) ? 'flapped' : 'ok'
    // 不一樣的寫出「原本 → 現在」
    const c = row.changes?.[label]
    const text = c && (state === 'changed' || state === 'lost') ? `${short} ${c.from ?? '無'} → ${c.to ?? '無'}` : short
    return { label, short: text, state, title: `${label}：${IND_TITLE[state]}` }
  })
}
const PING = { ok: 'Ping 通', fail: 'Ping 不通', none: '沒有 Ping 結果', absent: '當時還沒有這個客戶端' }
const PING_WORD = { ok: '通', fail: '不通', none: '沒有結果', absent: '還沒出現' }
const PING_TONE = { ok: 'text-emerald-300', fail: 'text-red-300', none: 'text-slate-500', absent: 'text-slate-500' }
// 基準是第一次「有結果」的 Ping：第一次快照通常還沒 Ping 過
// 畫面上只有最近幾次快照；不通過就是「以前通、現在不通」，不靠畫面上這幾次猜
const firstPing = (row) => (row.status === 'fail' ? 'ok'
  : row.pings.find((p) => p === 'ok' || p === 'fail') || row.pings[0])
const nowPing = (row) => row.ping || row.pings[row.pings.length - 1] || 'none'
// 清單上畫最近幾次快照的燈號，最後一顆是現在
const PING_LIGHTS = 5
const recentPings = (row) => {
  const lights = row.pings.slice(-PING_LIGHTS)
  if (!lights.length) return [nowPing(row)]
  lights[lights.length - 1] = nowPing(row)
  return lights
}
const PING_TEXT = { ok: '通', fail: '不通', none: '┄', absent: '' }
// 滑鼠移上去才看得到的補充：第一次有結果時是什麼
const pingTitle = (row) => (row.pings.length > 1
  ? `第一次有結果：${PING_WORD[firstPing(row)]} → 現在：${PING_WORD[nowPing(row)]}` : PING[nowPing(row)])
const NOT_COLLECTED = { interface: '介面狀態', acl: 'ACL', mac: '部分設備的 MAC 表' }
// 一頁顯示幾個：使用者選的記在這台電腦上
const PAGE_SIZES = [20, 50, 100, 200]
const DEFAULT_PAGE_SIZE = 50
const PAGE_SIZE_KEY = 'clients.pageSize'
function savedPageSize() {
  try {
    const n = Number(localStorage.getItem(PAGE_SIZE_KEY))
    return PAGE_SIZES.includes(n) ? n : DEFAULT_PAGE_SIZE
  } catch { return DEFAULT_PAGE_SIZE }
}
const limit = ref(savedPageSize())
const REFRESH_MS = 30000

const data = ref(null)
const error = ref('')
const search = ref('')
const filter = ref('')
// 另外勾的條件（狀態以外的）：{ 條件: 值 }，同一種條件一次一個值
const blankCols = () => ({})
const cols = ref(blankCols())
const CONDITIONS = [
  { key: 'has_ip', value: 'no', label: '沒有 IP', title: 'Router 的 ARP 表裡查不到，沒辦法 Ping' },
  { key: 'place', value: 'outside', label: '不在這批設備底下', title: '只在往上層的介面看得到：它接的設備不在這批設備裡' },
  { key: 'place', value: 'suspect', label: '位置可疑', title: '只在 Port-Channel 上看到它' },
  { key: 'place', value: 'uncertain', label: '位置不確定', title: '同時出現在不只一個介面' },
  { key: 'place', value: 'moved', label: '換了位置', title: '換了交換器或介面（不影響驗收）' },
  { key: 'place', value: 'missing', label: '消失', title: '以前看得到，現在沒有任何設備看到它' },
  { key: 'ping', value: 'fail', label: 'Ping 不通' },
  { key: 'ping', value: 'none', label: '沒有 Ping 結果' },
  { key: 'changed', value: 'any', label: '指標不一樣', title: '任何一個指標和第一次不一樣' },
  { key: 'changed', value: 'link', label: '連線' },
  { key: 'changed', value: 'speed', label: '速率' },
  { key: 'changed', value: 'duplex', label: '雙工' },
  { key: 'changed', value: 'vlan', label: 'VLAN' },
  { key: 'changed', value: 'acl', label: 'ACL' },
  { key: 'blank', value: 'any', label: '缺指標', title: '有指標從基準到現在都沒有值（例如一直沒有 ACL）。和基準一樣所以不影響結果，但可能是一直沒撈到，值得進去看一下' },
  { key: 'talk', value: 'watched', label: '有人關注' },
  { key: 'talk', value: 'noted', label: '有備註' },
  { key: 'skipped_by', value: 'system', label: '自動略過', title: '系統自己略過的：沒有 IP 或不在這批設備底下，而且從來沒有 Ping 通過' },
].map((c) => ({ ...c, name: `${c.key}:${c.value}` }))
// 沒有這種客戶端的不佔位置；正在用的留著，才按得掉
const conditionChips = computed(() => {
  const facets = data.value?.facets || {}
  return CONDITIONS
    .map((c) => ({ ...c, count: facets[c.name] || 0 }))
    .filter((c) => c.count || cols.value[c.key] === c.value)
})
function toggleCondition(c) {
  const next = { ...cols.value }
  if (next[c.key] === c.value) delete next[c.key]
  else next[c.key] = c.value
  cols.value = next
  onColumnPick()
}
const filtering = computed(() => Object.values(cols.value).some((v) => String(v).trim()))
// 清單、匯出、「選取全部符合的」都用同一組條件
function conditions() {
  const found = { search: search.value.trim(), status: filter.value }
  for (const [key, value] of Object.entries(cols.value)) {
    if (String(value).trim()) found[key] = String(value).trim()
  }
  return found
}
const page = ref(1)
const openId = ref(null)
const detail = ref(null)
const snapsWrap = ref(null)
const notes = ref([])
const newNote = ref('')
const skipping = ref(false)
const showLegend = ref(false)
const openRow = computed(() => items.value.find((r) => r.client_id === openId.value) || null)
const close = () => { openId.value = null }
// 開著明細時，↑ ↓ 直接換上一個 / 下一個；在輸入框裡打字時不搶
const neighbour = (offset) => {
  const at = items.value.findIndex((r) => r.client_id === openId.value)
  return at < 0 ? null : items.value[at + offset] || null
}
function step(offset) {
  const row = neighbour(offset)
  if (!row) return
  show(row)
  nextTick(() => document.querySelector(`[data-row="${row.client_id}"]`)?.scrollIntoView?.({ block: 'nearest' }))
}
const onKey = (e) => {
  if (e.key === 'Escape') return close()
  if (!openRow.value || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target?.tagName || '')) return
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    step(e.key === 'ArrowDown' ? 1 : -1)
  }
}

// 接在哪台交換器、哪個介面是次要的（施工時設備常整台換掉）：排在最後、不搶眼
const LOCATION = ['switch_hostname', 'interface_name']
const orderedRows = computed(() => {
  const rows = detail.value?.rows || []
  return [
    ...rows.filter((r) => !LOCATION.includes(r.attribute)),
    ...rows.filter((r) => LOCATION.includes(r.attribute)),
  ]
})

// 「基準快照」那一欄和最新一次比；基準那格沒值的，取它之後第一次有值的
const MARK = { same: 'ok', bad: 'bad', moved: 'move', blank: 'none' }
const MARK_TITLE = { same: '和基準快照一樣', bad: '和基準快照不一樣', moved: '換了位置（不影響驗收）', blank: '現在沒有資料，沒辦法比' }
const PING_VAL_TONE = { ok: "good", fail: "bad" }
const hasValue = (c) => c && c.value !== null && c.value !== undefined
const PING_KNOWN = ['ok', 'fail']
const compareRows = computed(() => {
  const d = detail.value
  if (!d?.columns.length) return []
  const last = d.columns.length - 1
  const base = Math.max(0, d.columns.findIndex((c) => c.baseline))
  const firstPingCol = d.columns.slice(base).find((c) => PING_KNOWN.includes(c.ping))
  const pingNow = d.columns[last].ping
  const out = [{
    key: 'ping', label: 'Ping',
    before: firstPingCol ? PING_TEXT[firstPingCol.ping] : '┄',
    now: PING_TEXT[pingNow] || '┄',
    tone: PING_KNOWN.includes(pingNow) && firstPingCol && firstPingCol.ping !== pingNow ? 'bad' : '',
    beforeTone: PING_VAL_TONE[firstPingCol?.ping] || '', nowTone: PING_VAL_TONE[pingNow] || '',
  }]
  for (const r of orderedRows.value) {
    const first = r.cells.slice(base).find(hasValue)
    const now = r.cells[last]
    const moved = LOCATION.includes(r.attribute)
    let tone = ''
    if (now.state === 'lost') tone = moved ? 'moved' : 'bad'
    else if (first && hasValue(now) && String(first.value) !== String(now.value)) tone = moved ? 'moved' : 'bad'
    // 整個 MAC 都不見了：標在「交換器」那一列（沒看到）
    else if (d.missing && r.attribute === 'switch_hostname') tone = 'bad'
    // 以前有值、現在沒資料：不能打勾說「一樣」
    else if (first && !hasValue(now)) tone = 'blank'
    out.push({
      key: r.attribute, label: r.label,
      before: first ? String(first.value) : '┄',
      now: cellText(now, d.columns[last], r.attribute),
      tone,
      beforeTone: first ? valueTone(first.value) : '', nowTone: valueTone(now.value),
    })
  }
  return out
})
// 每一次「跟上一次不一樣」各記一筆，最新的在最上面
const events = computed(() => {
  const d = detail.value
  if (!d?.columns.length) return []
  const out = []
  let ping = null
  d.columns.forEach((col, i) => {
    if (PING_KNOWN.includes(col.ping)) {
      if (ping && ping !== col.ping) {
        out.push({ time: col.time, label: 'Ping', from: PING_TEXT[ping], to: PING_TEXT[col.ping], tone: col.ping === 'fail' ? 'bad' : 'good' })
      }
      ping = col.ping
    }
    if (!i) return
    for (const r of orderedRows.value) {
      const c = r.cells[i]
      if (c.state !== 'changed' && c.state !== 'lost') continue
      const prev = r.cells.slice(0, i).reverse().find(hasValue)
      out.push({
        time: col.time, label: r.label,
        from: prev ? String(prev.value) : '┄',
        to: cellText(c, col, r.attribute),
        tone: LOCATION.includes(r.attribute) ? 'moved' : 'bad',
      })
    }
  })
  return out.reverse()
})
const showSnaps = ref(true)
// 從變化紀錄跳過去的那一次快照：表格捲到那一欄，整欄標起來
const jumped = ref(null)
function jumpToSnap(time) {
  showSnaps.value = true
  jumped.value = time
  nextTick(() => {
    const i = (detail.value?.columns || []).findIndex((c) => c.time === time)
    const th = snapsWrap.value?.querySelector(`[data-test="snap-col-${i}"]`)
    th?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest', inline: 'center' })
  })
}
function toggleSnaps() {
  showSnaps.value = !showSnaps.value
  if (showSnaps.value) nextTick(() => { if (snapsWrap.value) snapsWrap.value.scrollLeft = snapsWrap.value.scrollWidth })
}

const loaded = computed(() => !!data.value)
const items = computed(() => data.value?.items || [])
const times = computed(() => data.value?.times || [])
const total = computed(() => data.value?.total || 0)
const pages = computed(() => Math.max(1, Math.ceil(total.value / limit.value)))
const counts = computed(() => data.value?.counts || {})

const filters = computed(() => {
  const c = counts.value
  const list = [
    { key: '', label: '全部', count: (c.fail || 0) + (c.pending || 0) + (c.ok || 0) + (c.ignored || 0), tone: '' },
    { key: 'fail', label: '不通過', count: c.fail || 0, tone: c.fail ? 'bad' : '' },
    { key: 'pending', label: '待確認', count: c.pending || 0, tone: c.pending ? 'warn' : '' },
    { key: 'ok', label: '通過', count: c.ok || 0, tone: '' },
  ]
  // 沒有的時候不佔位置；正在看那一類時留著，才按得回來
  if (c.ignored || filter.value === 'ignored') list.push({ key: 'ignored', label: '略過', count: c.ignored || 0, tone: '' })
  return list
})

const snapshotInfo = computed(() => {
  if (!data.value) return ''
  const n = data.value.snapshot_count
  if (!n) return '還沒有快照（每次撈取結束會留一份）'
  return `共 ${n} 次快照 · 最新 ${formatTime(times.value[times.value.length - 1])}`
})

const lastCandidates = computed(() => {
  const cols = detail.value?.columns || []
  return cols.length ? cols[cols.length - 1].candidates : []
})
const aclByAi = computed(() => (detail.value?.columns || []).some((c) => c.ai.includes('acl')))

function shortTime(value) {
  const t = parseUtc(value)
  return t ? t.format('HH:mm') : '—'
}
function dayOf(value) {
  const t = parseUtc(value)
  return t ? t.format('MM/DD') : ''
}
function fullTime(value) {
  return formatTime(value)
}

/** 這一列要使用者注意什麼，最嚴重的寫在最前面。 */



function cellText(cell, column, attribute) {
  if (cell.state === 'absent') return ''
  if (cell.value !== null && cell.value !== undefined) return String(cell.value)
  if (attribute === 'switch_hostname') {
    if (column.location === 'missing') return '沒看到'
    if (column.location === 'uncertain') return '不確定'
    if (column.location === 'outside') return '不在這批設備底下'
  }
  return cell.state === 'lost' ? '最新無資料' : '┄'
}

function cellTitle(cell, column, attribute) {
  if (column.location === 'suspect' && (attribute === 'switch_hostname' || attribute === 'interface_name')) {
    return '這一次只在 Port-Channel 上看到它，位置可疑；這次的值不當基準'
  }
  if (cell.state === 'changed') return '和上一次撈到的值不同'
  if (cell.state === 'lost') return '以前撈得到，最新一次沒有'
  if (cell.state === 'none') {
    if (attribute === 'switch_hostname' && column.location === 'uncertain') {
      return `同時出現在：${column.candidates.join('、')}`
    }
    if (attribute === 'switch_hostname' && column.location === 'outside') {
      return `只在往上層的介面看得到：${column.candidates.join('、')}`
    }
    return '這次沒有資料（不算變化）'
  }
  return ''
}

function errorText(e, fallback) {
  return e?.response?.data?.detail || fallback
}

// 只認最後送出的那一次：慢回來的舊回應不能蓋掉新的（換頁、換篩選、換專案）
let request = 0

async function load() {
  if (!maintenanceId.value) return
  const mine = ++request
  try {
    const { data: body } = await api.get(`/clients/${encodeURIComponent(maintenanceId.value)}`, {
      params: { ...conditions(), page: page.value, limit: limit.value },
    })
    if (mine !== request) return
    data.value = body
    error.value = ''
    // 筆數變少了、這一頁已經不存在：退到最後一頁
    const last = Math.max(1, Math.ceil((body.total || 0) / limit.value))
    if (page.value > last) {
      page.value = last
      await load()
    }
  } catch (e) {
    if (mine === request) error.value = errorText(e, '載入失敗')
  }
}

// 注音、倉頡選字時按的 Enter 不算送出
function onNoteEnter(event) {
  if (event.isComposing || event.keyCode === 229) return
  addNote()
}
function onEditEnter(event, note) {
  if (event.isComposing || event.keyCode === 229) return
  saveNote(note)
}

// 改、刪備註。別人同時也在改同一則：不蓋掉對方的，換成最新的給你看
const editingNote = ref(null)
const editText = ref('')
// 輸入框裡表情是一串代號：有表情時在下面先畫出來，存之前就看得到是哪一個
const hasOra = (text) => splitOra(text).some((part) => part.emoji)
const deletingNote = ref(null)
function startEditNote(note) {
  editingNote.value = note.id
  editText.value = note.content
  deletingNote.value = null
}
async function reloadNotes() {
  const caseId = detail.value?.case_id
  if (!caseId) return
  try {
    const { data } = await api.get(`/cases/${encodeURIComponent(maintenanceId.value)}/${caseId}/notes`)
    if (detail.value?.case_id === caseId) notes.value = data.notes || []
  } catch { /* 留著舊的 */ }
}
async function saveNote(note) {
  const content = editText.value.trim()
  if (!content || !detail.value?.case_id) return
  if (content === note.content) { editingNote.value = null; return }
  const mid = encodeURIComponent(maintenanceId.value)
  try {
    const { data } = await api.put(`/cases/${mid}/${detail.value.case_id}/notes/${note.id}`, { content, previous: note.content })
    notes.value = notes.value.map((n) => (n.id === note.id ? { ...n, ...data.note } : n))
    editingNote.value = null
  } catch (e) {
    error.value = errorText(e, '備註沒有改成功')
    if ([404, 409].includes(e.response?.status)) { editingNote.value = null; await reloadNotes() }
  }
}
async function deleteNote(note) {
  if (deletingNote.value !== note.id) { deletingNote.value = note.id; return }
  deletingNote.value = null
  if (!detail.value?.case_id) return
  const mid = encodeURIComponent(maintenanceId.value)
  try {
    await api.delete(`/cases/${mid}/${detail.value.case_id}/notes/${note.id}`)
  } catch (e) {
    // 已經被別人刪掉也算刪成功
    if (e.response?.status !== 404) { error.value = errorText(e, '備註沒有刪成功'); return }
  }
  notes.value = notes.value.filter((n) => n.id !== note.id)
  const row = items.value.find((r) => r.client_id === openId.value)
  if (row) row.note_count = Math.max(0, (row.note_count || 0) - 1)
}

// 看過的明細先留著：再點同一個馬上有畫面，背景再更新
const seenDetail = new Map()
const loadingDetail = ref(false)
async function loadDetail(row) {
  const mid = encodeURIComponent(maintenanceId.value)
  loadingDetail.value = true
  try {
    const { data: body } = await api.get(`/clients/${mid}/${row.client_id}`)
    seenDetail.set(`${mid}/${row.client_id}`, body)
    if (openId.value !== row.client_id) return
    detail.value = body
    loadingDetail.value = false
    // 最新的一欄在最右邊：打開就捲到那裡，不用自己拉
    nextTick(() => { if (snapsWrap.value) snapsWrap.value.scrollLeft = snapsWrap.value.scrollWidth })
    if (body.case_id) {
      const { data: n } = await api.get(`/cases/${mid}/${body.case_id}/notes`)
      if (openId.value === row.client_id) notes.value = n.notes || []
    }
  } catch (e) {
    error.value = errorText(e, '載入失敗')
  } finally {
    if (openId.value === row.client_id) loadingDetail.value = false
  }
}

function toggle(row) {
  if (openId.value === row.client_id) {
    openId.value = null
    return
  }
  show(row)
}
function show(row) {
  openId.value = row.client_id
  // 看過的先用上次的內容；沒看過的保留前一個的版面（變淡），不要閃一下「載入中」
  const kept = seenDetail.get(`${encodeURIComponent(maintenanceId.value)}/${row.client_id}`)
  if (kept) detail.value = kept
  notes.value = []
  newNote.value = ''
  loadDetail(row)
}

async function addNote() {
  const content = newNote.value.trim()
  // 剛切到另一個客戶端、明細還沒載回來時，畫面上還是前一個的：不能把備註寫到它身上
  if (!content || detail.value?.client_id !== openId.value || !detail.value?.case_id) return
  const mid = encodeURIComponent(maintenanceId.value)
  try {
    const { data: body } = await api.post(`/cases/${mid}/${detail.value.case_id}/notes`, { content })
    notes.value = [body.note, ...notes.value]
    newNote.value = ''
    const row = items.value.find((r) => r.client_id === openId.value)
    if (row) row.note_count = (row.note_count || 0) + 1
  } catch (e) {
    error.value = errorText(e, '備註沒有存成功')
  }
}

// 勾選的客戶端（跨頁、跨篩選都留著，換專案才清掉）
const picked = ref(new Set())
function pick(row, on) {
  const next = new Set(picked.value)
  if (on) next.add(row.client_id)
  else next.delete(row.client_id)
  picked.value = next
}
function pickAll(on) {
  const next = new Set(picked.value)
  for (const row of items.value) {
    if (on) next.add(row.client_id)
    else next.delete(row.client_id)
  }
  picked.value = next
}
watch(maintenanceId, () => { picked.value = new Set() })
const pageAllPicked = computed(() => items.value.length > 0 && items.value.every((r) => picked.value.has(r.client_id)))
/** 符合目前搜尋和篩選的全部選起來（不只這一頁）。 */
async function pickEverything() {
  skipping.value = true
  try {
    const { data: body } = await api.get(`/clients/${encodeURIComponent(maintenanceId.value)}/ids`, { params: conditions() })
    picked.value = new Set(body.client_ids || [])
    error.value = ''
  } catch (e) {
    error.value = errorText(e, '沒有選取成功')
  } finally {
    skipping.value = false
  }
}

async function setPickedIgnored(ignored) {
  const ids = [...picked.value]
  if (ignored && !window.confirm(
    `略過所選的 ${ids.length} 個客戶端？排到最後面、照常監控、不計入通過率；系統不會自己取消，要再看到它請按「取消略過」。`,
  )) return
  skipping.value = true
  try {
    await api.put(`/clients/${encodeURIComponent(maintenanceId.value)}/ignore`, { client_ids: ids, ignored })
    // 選取先留著，按錯了旁邊的「取消略過」馬上改得回來
    error.value = ''
    await load()
    const open = items.value.find((r) => r.client_id === openId.value)
    if (open && ids.includes(open.client_id)) await loadDetail(open)
  } catch (e) {
    error.value = errorText(e, '沒有改成功')
  } finally {
    skipping.value = false
  }
}

/** 換基準快照：which = 'latest'（最新的那張）/ 'auto'（改回系統抓的）/ 某一張的時間。整批只問一次。 */
async function setBaseline(rows, which) {
  const ids = rows.map((r) => r.client_id)
  if (!ids.length || !which) return
  const body = { client_ids: ids }
  if (which === 'auto') body.auto = true
  else if (which !== 'latest') body.at = which
  if (ids.length > 1 && !window.confirm(
    which === 'auto'
      ? `${ids.length} 個客戶端的基準改回系統抓的那一版？`
      : `${ids.length} 個客戶端都改用${which === 'latest' ? '最新的快照' : `${dayOf(which)} ${shortTime(which)} 的快照`}當基準？之後拿它和現在比，可以再改。`,
  )) return
  skipping.value = true
  try {
    const { data: result } = await api.put(`/clients/${encodeURIComponent(maintenanceId.value)}/baseline`, body)
    await load()
    const open = rows.find((r) => r.client_id === openId.value)
    if (open) await loadDetail(open)
    error.value = result?.skipped ? `${result.skipped} 個不在那張快照裡，基準沒有改` : ''
  } catch (e) {
    error.value = errorText(e, '沒有改成功')
  } finally {
    skipping.value = false
  }
}
// 不在這一頁上的看不到狀態，當成有
function pickedHas(field) {
  const here = new Map(items.value.map((r) => [r.client_id, r]))
  return [...picked.value].some((id) => !here.has(id) || here.get(id)[field])
}
// 選取可以跨頁：不在這一頁上的也要一起送
function setPickedBaseline(event) {
  const which = event.target.value
  event.target.value = ''  // 下拉選單當按鈕用：選完回到「設為基準…」
  return setBaseline(
    [...picked.value].map(
      (client_id) => items.value.find((r) => r.client_id === client_id) || { client_id },
    ),
    which,
  )
}
// 整批可以選的舊快照（新 → 舊；最新的那張另外有一項）
const olderTimes = computed(() => [...times.value].reverse().slice(1))
// 現在當基準的那一張：負責人選的，或系統抓的
const baselineTime = computed(() => detail.value?.accepted?.snapshot
  || (detail.value?.columns || []).find((c) => c.baseline)?.time || null)

/** 略過：排到最後面、不計入通過率，隨時可以取消。 */
async function setIgnored(row, ignored) {
  if (ignored && !window.confirm(
    `略過 ${row.mac_address}？排到最後面、照常監控、不計入通過率；系統不會自己取消，要再看到它請按「取消略過」。`,
  )) return
  skipping.value = true
  try {
    await api.put(
      `/clients/${encodeURIComponent(maintenanceId.value)}/${row.client_id}/ignore`,
      { ignored },
    )
    if (detail.value && openId.value === row.client_id) {
      detail.value.ignored = ignored
      detail.value.ignored_by = ignored ? 'user' : null
    }
    await load()
  } catch (e) {
    error.value = errorText(e, '沒有存成功')
  } finally {
    skipping.value = false
  }
}

const AUTO_SKIPPED_WHY = {
  no_ip: '沒有 IP（Router 的 ARP 表裡查不到）',
  port_channel: '只在 Port-Channel 或往上層的介面看得到（它接的設備不在這批裡）',
}
const autoSkipped = (row) => `系統自動略過：${AUTO_SKIPPED_WHY[row?.ignored_reason] || '沒有 IP，或只在 Port-Channel / 往上層的介面看得到'}，而且從來沒有 Ping 通過。排到最後面、不計入通過率；原因不在了會自動取消略過。`

// ── 認領關注 ─────────────────────────────────
const following = ref(false)
function applyFollow(clientId, state) {
  if (detail.value && openId.value === clientId) Object.assign(detail.value, state)
  const row = items.value.find((r) => r.client_id === clientId)
  if (row) {
    row.watchers = state.watchers.length
    row.watching = state.watching
  }
}
async function follow(path, body, fallback) {
  const clientId = openId.value
  if (!clientId || following.value || detail.value?.client_id !== clientId) return null
  following.value = true
  try {
    const { data } = await api.put(`/clients/${encodeURIComponent(maintenanceId.value)}/${clientId}/${path}`, body)
    applyFollow(clientId, data)
    return data
  } catch (e) {
    error.value = errorText(e, fallback)
    return null
  } finally {
    following.value = false
  }
}
const setWatching = (watching) => follow('watch', { watching }, '沒有存成功')

// ── 匯出 ─────────────────────────────────────────────
const showExport = ref(false)
const exporting = ref(false)
const closeExport = () => { showExport.value = false }

async function exportCsv(history) {
  showExport.value = false
  exporting.value = true
  try {
    const { data: blob } = await api.get(
      `/clients/${encodeURIComponent(maintenanceId.value)}/export-csv`,
      { params: { ...conditions(), history }, responseType: 'blob' },
    )
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${maintenanceId.value}_${history ? 'client_snapshots' : 'clients'}.csv`
    link.click()
    URL.revokeObjectURL(url)
  } catch (e) {
    error.value = errorText(e, '匯出失敗')
  } finally {
    exporting.value = false
  }
}

function setFilter(key) {
  filter.value = key
  page.value = 1
  openId.value = null
  load()
}

function go(n) {
  page.value = Math.min(Math.max(1, n), pages.value)
  openId.value = null
  load()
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

function onColumnPick() {
  page.value = 1
  openId.value = null
  load()
}
function clearFilters() {
  cols.value = blankCols()
  onColumnPick()
}

let searchTimer = null
function onSearch() {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    page.value = 1
    load()
  }, 300)
}

// 從提醒點過來：停在那一類
const route = useRoute()
const router = useRouter()
async function applyShow(show) {
  if (!show) return false
  router?.replace?.({ query: {} })
  setFilter(show === 'pending' ? 'pending' : 'fail')
  return true
}
watch(() => route?.query?.show, (show) => { applyShow(show) })

let timer = null
onMounted(() => {
  applyShow(route?.query?.show).then((applied) => { if (!applied) load() })
  // Ping 一直在更新；展開的那一列不動，免得看到一半被換掉
  timer = setInterval(load, REFRESH_MS)
  document.addEventListener('click', closeExport)
  document.addEventListener('keydown', onKey)
})
onUnmounted(() => {
  document.removeEventListener('click', closeExport)
  document.removeEventListener('keydown', onKey)
  clearInterval(timer)
  clearTimeout(searchTimer)
})
watch(maintenanceId, () => {
  request += 1 // 還在路上的舊回應作廢
  data.value = null
  error.value = ''
  openId.value = null
  detail.value = null
  jumped.value = null
  seenDetail.clear()
  page.value = 1
  load()
})
</script>

<style scoped>
.search {
  @apply px-3 py-1.5 text-sm rounded-lg border border-slate-600 bg-slate-900 text-slate-100 placeholder-slate-500 outline-none;
}
.search:focus { @apply border-cyan-500; }
.menu {
  @apply absolute right-0 mt-1 w-56 rounded-lg border border-slate-600 bg-slate-800 shadow-xl z-20 overflow-hidden;
}
.menu button { @apply block w-full px-3 py-2 text-left text-sm text-slate-200 hover:bg-slate-700; }
.menu button span { @apply block text-[12px] text-slate-500; }
.menu .hint { @apply px-3 py-1.5 text-[12px] text-slate-500 border-t border-slate-700; }

/* 每一欄的篩選：比標題矮一點、淡一點，有填的才亮起來 */

.banner { @apply rounded-lg border border-slate-700 bg-slate-800/60 px-4 py-6 text-sm text-slate-400 text-center; }
.banner.error { @apply border-red-500/30 bg-red-500/10 text-red-200; }

/* 清單自己捲，標題列固定：頁面不會越來越長 */
.table-wrap { @apply rounded-xl border border-slate-700 overflow-auto; max-height: calc(100vh - 13.5rem); min-height: 12rem; }
table.list { @apply w-full text-sm; }
table.list > thead th { @apply sticky top-0 z-10 px-3 py-2; }
table.list > tbody > tr.row { @apply cursor-pointer; }
table.list > tbody > tr.row > td { @apply px-3 py-[3px] align-middle whitespace-nowrap; }
table.list > tbody > tr.row.open { @apply bg-cyan-500/10; box-shadow: inset 3px 0 0 var(--action); }
/* 不通過：整列左邊一條紅線；待確認是黃線 */
tr.row.fail { box-shadow: inset 3px 0 0 var(--bad); }
tr.row.pending { box-shadow: inset 3px 0 0 var(--warn); }
tr.row.ignored { @apply opacity-60; box-shadow: none; background: none; }

.status { @apply font-semibold; }
/* 狀態前面的圖示（不只靠顏色） */
.status::before {
  content: ''; display: inline-block; flex: none; width: 1em; height: 1em; margin-right: 4px;
  background-color: currentColor;
  -webkit-mask: var(--ico) center / contain no-repeat; mask: var(--ico) center / contain no-repeat;
}
.status.ok::before { --ico: var(--ico-ok); }
/* 不通過是叉、待確認是驚嘆號；燈號只留給 Ping */
.status.fail { @apply bg-transparent text-red-300 border-transparent px-0; }
.status.fail::before { --ico: var(--ico-x); }
.status.pending { @apply bg-transparent text-amber-300 border-transparent px-0; }
.status.pending::before { --ico: var(--sym-warn); }
.status.ok { @apply font-normal; }
.status small { @apply ml-1.5 text-[11px] font-normal text-slate-400; }
/* 沒問題的列只把文字放淡；燈號不放淡，不然綠燈看起來像灰的 */
tr.row.ok .ping-words { opacity: 0.55; }

/* 指標格：沒事的幾乎看不到，有事的才有顏色 */
.ind { @apply inline-block mr-1 px-1.5 py-px text-[12px] leading-4 rounded border border-transparent; }
/* 清單裡只列不一樣的：和第一次一樣的、沒得比的都不顯示，有事的那幾個才看得到 */
.ind.ok, .ind.na { display: none; }
.ind.changed { @apply bg-red-500/25 text-red-100 border-red-400/50 font-semibold; }
.ind.lost { @apply bg-red-500/25 text-red-100 border-red-400/50 font-semibold; }
.ind.unread { @apply text-amber-300 border-dashed border-amber-500/50; }
.ind.unread::after { content: ' 撈取失敗'; }
.ind.blank { @apply text-slate-400 border-dashed border-slate-500; }
.ind.blank::after { content: ' 無'; }
.ind.pending { @apply text-amber-300 border-dashed border-amber-500/50; }
.ind.na { @apply text-slate-500 border-dashed border-slate-700 line-through; }
.ind.flapped { @apply text-slate-400 border-dotted border-slate-600; }
table.snaps td.cell.val-good { @apply text-emerald-300; }
table.snaps td.cell.val-bad { @apply text-red-300 font-semibold; }
.flag { @apply inline-block px-1 rounded text-[12px] leading-4; }
.flag.warn { @apply bg-amber-500/20 text-amber-100 ring-1 ring-inset ring-amber-400/50; }
.flag.unsure { @apply text-amber-300 ring-1 ring-inset ring-amber-500/50; }
.flag.quiet { @apply text-slate-400; }

.strip { @apply flex items-center gap-1; }

/* 面板本身的樣子（圓角、標題列、動畫）和設備頁共用，在 style.css 的 .side-drawer。
   和設備頁同一個邏輯：寬螢幕從右邊蓋上來、同樣的寬度，清單不被擠 */
@media (min-width: 1024px) { .client-drawer { width: min(62vw, 980px); } }
.note-line { @apply text-xs mb-2 px-3 py-1.5 rounded-lg; }
.note-line.bad { @apply bg-red-500/10 text-red-200; }
.note-line.warn { @apply bg-amber-500/10 text-amber-200; }
.note-line.info { @apply bg-sky-500/10 text-sky-200; }
.note-line.quiet { @apply bg-slate-700/40 text-slate-300; }

.snaps-wrap { @apply overflow-x-auto rounded border border-slate-700; }

/* 維修前 / 現在 對照 */
.compare { @apply w-full text-xs border-collapse rounded-lg overflow-hidden border border-slate-700; }
.compare thead th { @apply px-3 py-1.5 text-left font-medium text-slate-300 bg-slate-800; }
.compare thead th.now { @apply text-cyan-200 bg-cyan-500/10; }
.compare thead .sub { @apply ml-2 text-[12px] font-normal text-slate-500; }
.compare tbody th { @apply w-20 px-3 py-1.5 text-left font-medium text-slate-300 whitespace-nowrap bg-slate-800/50; }
.compare tbody td { @apply px-3 py-1.5 text-slate-400 break-all; }
.compare tbody td.now { @apply text-slate-100 bg-cyan-500/5; }
.compare tbody tr { @apply border-t border-slate-700; }
/* 值本身的好壞：通 / up 綠，不通 / down 紅 */
.compare td.val-good { @apply text-emerald-300; }
.compare td.now.val-good { @apply text-emerald-300; }
.compare td.val-bad, .compare td.now.val-bad { @apply text-red-300 font-semibold; }
/* 每一列的結論 */
.compare td.mark { @apply w-8 px-0 text-center text-sm text-emerald-400/80; }
.compare tr.bad { box-shadow: inset 3px 0 0 var(--bad); }
.compare tr.bad th, .compare tr.bad td { @apply bg-red-500/10; }
.compare tr.bad th { @apply text-red-200; }
.compare tr.bad td.now { @apply text-red-100 font-semibold; }
.compare tr.bad td.mark { @apply text-red-300 font-bold; }
/* 換位置不影響驗收：不是狀態，不上色，只把新的值加亮 */
.compare tr.moved { box-shadow: inset 3px 0 0 #7a8aa3; }
.compare tr.moved td.now { @apply text-slate-50 font-medium bg-slate-500/15; }
.compare tr.moved td.mark { @apply text-slate-300; }
.compare tr.blank td.mark { @apply text-slate-500; }

.section-title { @apply mt-4 mb-1.5 text-xs font-medium text-slate-300; }
.events { @apply text-xs rounded-lg border border-slate-700 overflow-hidden; }
.events li { @apply flex items-baseline gap-2 px-3 py-1.5 border-t border-slate-700; }
.events li:first-child { border-top: 0; }
.events li.bad { box-shadow: inset 3px 0 0 var(--bad); }
.events li.good { box-shadow: inset 3px 0 0 var(--ok); }
.events li.moved { box-shadow: inset 3px 0 0 #7a8aa3; }
.events .when { @apply w-24 shrink-0 text-cyan-300 tabular-nums underline decoration-dotted underline-offset-2 hover:text-cyan-100; }
table.snaps .jumped { @apply bg-cyan-400/15; }
table.snaps thead th.jumped { box-shadow: inset 0 2px 0 theme('colors.cyan.300'); }
.events .what { @apply shrink-0; }
.events .from { @apply text-slate-400 break-all; }
.events .arrow { @apply text-slate-500; }
.events .to { @apply text-slate-100 break-all; }
.events li.bad .to { @apply text-red-200 font-semibold; }
.events li.good .to { @apply text-emerald-300 font-medium; }
.events li.moved .to { @apply text-slate-50 font-medium; }
table.snaps thead th.latest { @apply bg-cyan-500/5; }
table.snaps { @apply text-xs border-collapse; }
table.snaps th, table.snaps td { @apply px-2.5 py-1.5 border-b border-r border-slate-700 whitespace-nowrap; }
table.snaps thead th { @apply bg-slate-800 text-slate-300 font-semibold text-center; }
table.snaps thead th.latest { @apply text-cyan-200; }
table.snaps thead th.base { @apply bg-amber-500/15; box-shadow: inset 0 2px 0 theme('colors.amber.400'); }
table.snaps thead .base-tag { @apply text-[12px] font-semibold text-amber-300; }
table.snaps thead .pick-base { @apply text-[12px] font-normal text-cyan-300 underline decoration-dotted hover:text-cyan-100 disabled:opacity-50; }
table.snaps thead .sub { @apply text-[12px] font-normal text-slate-500; }
table.snaps thead .miss { @apply text-[12px] font-normal text-slate-400 underline decoration-dotted cursor-help; }
table.snaps .sticky-col { @apply sticky left-0 bg-slate-800 text-left text-slate-300 font-semibold z-10; }
.cell { @apply text-center text-slate-200; }
.cell.changed { @apply bg-red-500/25 text-red-100 font-semibold; }
.cell.lost { @apply bg-red-500/25 text-red-100 font-semibold; }
.cell.none { @apply text-slate-500; }
/* 位置：次要資訊。換了位置不算問題，只用底線標出來 */
tr.secondary .sticky-col, tr.secondary .cell { @apply text-xs text-slate-500 font-normal; }
tr.secondary .cell.changed { @apply bg-transparent text-slate-300 font-normal underline decoration-dotted underline-offset-2; }
.cell.ping-ok { @apply text-emerald-300; }
.cell.ping-fail { @apply bg-red-500/30 text-red-100 font-semibold; }
.cell.ping-none { @apply text-slate-500; }


td.heat { @apply text-center text-sm font-semibold tabular-nums text-slate-200; }
td.heat.mine { color: var(--action); }
.notes .who { @apply inline-flex items-center gap-1 font-normal text-[12px] text-cyan-200/90; }
/* 關注的人：一人一格的列表，人多了往下折，不擠成一長句 */
.notes .watchers { @apply flex flex-wrap gap-1.5 mb-2; }
.notes .watchers li { @apply px-2 py-0.5 rounded-md border border-cyan-500/30 bg-cyan-500/10 text-[12px] text-cyan-100; }
/* 關注是這一區最主要的動作：實心按鈕；已經在關注時換成亮框，看得出現在的狀態 */
/* 抽屜裡的動作同一排、同一種大小：關注是實心的主要動作，其餘是框線 */
.act-btn { @apply inline-flex items-center gap-1.5 px-3.5 py-[5px] text-[13px] leading-5 font-medium rounded-lg text-slate-100 transition-colors; box-shadow: inset 0 0 0 1.5px rgb(148 163 184 / 0.55); }
.act-btn:hover { @apply bg-slate-700/70; }
.act-btn:disabled { @apply opacity-50 cursor-not-allowed; }
.watch-btn { @apply inline-flex items-center gap-1.5 px-3.5 py-[5px] text-[13px] leading-5 font-medium rounded-lg text-white bg-cyan-600 shadow-sm transition-colors; }
.watch-btn:hover { @apply bg-cyan-500; }
.watch-btn:disabled { @apply opacity-50 cursor-not-allowed; }
.watch-btn.on { color: var(--action); background: color-mix(in srgb, var(--action) 16%, transparent); box-shadow: inset 0 0 0 1.5px var(--action); }
.watch-btn.on:hover { background: color-mix(in srgb, var(--action) 26%, transparent); }
.note { @apply text-xs py-1.5 border-t border-slate-700; }
.notes .preview { @apply mt-1.5 text-xs text-slate-200 whitespace-pre-wrap; }
.note:first-of-type { @apply border-t-0; }
.note .meta { @apply flex items-center gap-2 text-slate-500 min-h-[24px]; }
.note .meta b { @apply font-medium text-slate-300; }
</style>
