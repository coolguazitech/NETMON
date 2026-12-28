<template>
  <div class="min-h-screen" @click="isAuthenticated && closeUserMenu($event)">
    <Desert :dim="route.name !== 'Login'" />
    <!-- 頂部導航（登入後才顯示） -->
    <nav v-if="isAuthenticated && route.name !== 'Login'" class="relative z-50 bg-slate-900 border-b border-slate-700">
      <div class="max-w-screen-2xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="flex justify-between h-14">
          <!-- 左側：Logo + 導航 -->
          <div class="flex items-center">
            <router-link to="/" class="flex-shrink-0 flex items-center mr-3 sm:mr-8 ml-1 sm:ml-2 cursor-pointer">
              <Mascot :size="26" still class="mr-2" />
              <span class="brand">
                <span class="text-base leading-5 font-extrabold tracking-wide text-slate-100" data-test="app-title">{{ APP_TITLE }}</span>
                <span class="brand-sub">維修驗收系統</span>
              </span>
              <span class="ai-mark" title="這一版有 AI 幫忙：解析設備輸出、判定版本、小助手">AI</span>
              <span v-if="APP_VERSION" class="ml-3 mt-1.5 text-[11px] text-slate-500 tabular-nums" data-test="app-version">{{ APP_VERSION }}</span>
            </router-link>
            <div class="hidden sm:flex sm:space-x-1">
              <router-link
                to="/"
                class="nav-link"
                :class="{ active: route.path === '/' }"
              >
                總覽
              </router-link>
              <router-link
                to="/clients"
                class="nav-link"
                :class="{ active: route.path === '/clients' }"
              >
                客戶端
              </router-link>
              <router-link
                to="/inventory"
                class="nav-link"
                :class="{ active: route.path === '/inventory' }"
              >
                設備
              </router-link>
              <router-link
                to="/contacts"
                class="nav-link"
                :class="{ active: route.path === '/contacts' }"
              >
                通訊錄
              </router-link>
              <router-link
                v-if="isRoot"
                to="/users"
                class="nav-link relative"
                :class="{ active: route.path === '/users' }"
              >
                使用者
                <span
                  v-if="pendingUsersCount > 0"
                  class="absolute -top-1 -right-1 min-w-[18px] h-[18px] flex items-center justify-center px-1 text-[12px] font-bold text-white bg-red-500 rounded-full leading-none "
                >{{ pendingUsersCount > 99 ? '99+' : pendingUsersCount }}</span>
              </router-link>
              <router-link
                v-if="isRoot"
                to="/system-logs"
                class="nav-link"
                :class="{ active: route.path === '/system-logs' }"
              >
                日誌
              </router-link>
            </div>
          </div>
          <!-- 右側：專案選擇器 + 使用者 -->
          <div class="flex items-center space-x-3">
            <select
              v-model="selectedMaintenanceId"
              @change="onMaintenanceIdChange"
              class="px-2 py-1 text-sm bg-slate-900 border border-slate-700 text-slate-200 rounded-md focus:outline-none focus:border-cyan-500 max-w-[200px] truncate"
              title="選擇要看的專案"
              data-test="pick-maintenance"
            >
              <option value="">選擇專案</option>
              <option
                v-for="m in maintenanceList"
                :key="m.id"
                :value="m.id"
              >
                {{ m.name && m.name !== m.id ? m.name : m.id }}{{ m.id === ownMaintenanceId ? '（我的）' : '' }}
              </option>
            </select>
            <span v-if="selectedMaintenanceId && !canWrite" class="tag" data-test="read-only" title="這個專案你只能看，不能改">唯讀</span>
            <span
              v-if="backgroundDown"
              class="tag bad"
              data-test="background-down"
              title="背景工作沒有在跑：不會自動 Ping、不會自動撈取，客戶端狀態不會更新。請管理員檢查部署（只能有一個 Pod）並重啟。"
            >⚠ 背景停擺</span>
            <button
              v-if="isRoot"
              @click="showMaintenanceModal = true"
              class="text-slate-400 hover:text-slate-100 p-1.5 rounded-md hover:bg-slate-800 transition-colors"
              title="管理專案"
            >
              <svg xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
              </svg>
            </button>

            <!-- 分隔線 -->
            <div class="h-6 w-px bg-slate-700"></div>

            <!-- 使用者選單 -->
            <div class="relative user-menu-container">
              <button
                @click.stop="showUserMenu = !showUserMenu"
                class="flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-slate-700/50 transition"
              >
                <div class="w-6 h-6 rounded-full bg-slate-700 flex items-center justify-center text-slate-100 text-xs font-medium">
                  {{ displayName.charAt(0).toUpperCase() }}
                </div>
                <span class="text-sm text-slate-300 hidden md:block">{{ displayName }}</span>
                <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4 text-slate-400" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
                </svg>
              </button>

              <!-- 下拉選單 -->
              <Transition name="dropdown">
              <div
                v-if="showUserMenu"
                class="absolute right-0 mt-2 w-48 bg-slate-800 border border-slate-700 rounded-lg shadow-xl py-1 z-50"
              >
                <div class="px-3 py-2 border-b border-slate-700">
                  <div class="text-sm font-medium text-slate-50">{{ displayName }}</div>
                  <div class="text-xs text-slate-400">{{ currentUser?.username }}</div>
                  <div class="mt-1">
                    <span class="tag" :class="isRoot ? 'warn' : isLoggedIn ? 'info' : ''" data-test="my-role">{{ roleLabel }}</span>
                  </div>
                </div>
                <button
                  v-if="!isLoggedIn"
                  class="w-full px-3 py-2 text-left text-sm text-slate-200 hover:bg-slate-700/50 transition"
                  data-test="go-login"
                  @click="handleLogout"
                >
                  登入／換名字
                </button>
                <button
                  v-if="isLoggedIn"
                  class="w-full px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-700/50 transition"
                  data-test="open-change-password"
                  @click="showUserMenu = false; showChangePassword = true"
                >
                  變更密碼
                </button>
                <button
                  v-if="isRoot"
                  class="w-full px-3 py-2 text-left text-sm text-slate-300 hover:bg-slate-700/50 transition"
                  data-test="open-ai-settings"
                  @click="showUserMenu = false; showAiSettings = true"
                >
                  AI 設定
                </button>
                <button
                  v-if="isLoggedIn"
                  @click="handleLogout"
                  class="w-full px-3 py-2 text-left text-sm text-red-400 hover:bg-slate-700/50 transition flex items-center gap-2"
                >
                  <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1" />
                  </svg>
                  登出
                </button>
              </div>
              </Transition>
            </div>
          </div>
        </div>
        <!-- 手機：導覽改成一排可以左右滑的分頁 -->
        <div class="sm:hidden flex gap-1 overflow-x-auto no-scrollbar pb-2 -mx-1" data-test="mobile-nav">
          <router-link to="/" class="nav-link shrink-0" :class="{ active: route.path === '/' }">總覽</router-link>
          <router-link to="/clients" class="nav-link shrink-0" :class="{ active: route.path === '/clients' }">客戶端</router-link>
          <router-link to="/inventory" class="nav-link shrink-0" :class="{ active: route.path === '/inventory' }">設備</router-link>
          <router-link to="/contacts" class="nav-link shrink-0" :class="{ active: route.path === '/contacts' }">通訊錄</router-link>
          <router-link v-if="isRoot" to="/users" class="nav-link shrink-0" :class="{ active: route.path === '/users' }">使用者</router-link>
          <router-link v-if="isRoot" to="/system-logs" class="nav-link shrink-0" :class="{ active: route.path === '/system-logs' }">日誌</router-link>
        </div>
      </div>
    </nav>

    <!-- 主內容區 -->
    <main :class="isAuthenticated && route.name !== 'Login' ? 'max-w-screen-2xl mx-auto pt-[14px] pb-20 sm:px-6 lg:px-8' : ''">
      <router-view v-slot="{ Component }">
        <component :is="Component" :key="route.path" />
      </router-view>
    </main>

    <!-- 小助手：有新狀況主動提醒，也可以問問題 -->
    <Assistant
      v-if="isAuthenticated && selectedMaintenanceId && route.name !== 'Login'"
      :maintenance-id="selectedMaintenanceId"
    />

    <!-- 在別頁點設備名稱：直接開明細，不換頁 -->
    <DevicePeek
      v-if="isAuthenticated && selectedMaintenanceId && route.name !== 'Login'"
      :maintenance-id="selectedMaintenanceId"
    />

    <!-- 專案管理 -->
    <Transition name="modal">
      <MaintenanceManager
        v-if="showMaintenanceModal"
        :list="maintenanceList"
        :selected-id="selectedMaintenanceId"
        @close="showMaintenanceModal = false"
        @changed="loadMaintenanceList"
        @created="onCreated"
      />
    </Transition>

    <!-- 變更密碼：還在用出廠密碼的管理員一定要先改 -->
    <AiSettings
      v-if="isAuthenticated && isRoot && showAiSettings && route.name !== 'Login'"
      @close="showAiSettings = false"
    />
    <ChangePassword
      v-if="isAuthenticated && route.name !== 'Login' && (showChangePassword || mustChangePassword)"
      :forced="mustChangePassword"
      @close="showChangePassword = false"
    />

    <!-- 全域通知 -->
    <ToastContainer />

    <!-- 版本號 (右下角固定) -->
  </div>
</template>

<script setup>
import { ref, onMounted, provide, computed, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import Mascot from '@/components/Mascot.vue'
import Desert from '@/components/Desert.vue'
import Assistant from '@/components/Assistant.vue'
import DevicePeek from '@/components/DevicePeek.vue'
import ToastContainer from '@/components/ToastContainer.vue'
import MaintenanceManager from '@/components/MaintenanceManager.vue'
import ChangePassword from '@/components/ChangePassword.vue'
import AiSettings from '@/components/AiSettings.vue'
import { isAuthenticated, isLoggedIn, canWrite, guestName, currentUser, isRoot, setCurrentMaintenance, logout as authLogout } from '@/utils/auth'
import { APP_TITLE, APP_VERSION } from '@/utils/appTitle'
import { usePendingUsersBadge } from '@/composables/usePendingUsersBadge'
import api from '@/utils/api'

const router = useRouter()
const route = useRoute()

// 應用版本號

// 使用者選單
const showUserMenu = ref(false)

const displayName = computed(() => {
  if (!isLoggedIn.value) return guestName.value || '訪客'
  return currentUser.value?.display_name || currentUser.value?.username || '使用者'
})
const roleLabel = computed(() => (isRoot.value ? 'root' : isLoggedIn.value ? '專案負責人' : '訪客'))
// 專案負責人 自己的專案
const ownMaintenanceId = computed(() => (isLoggedIn.value && !isRoot.value ? currentUser.value?.maintenance_id || '' : ''))

const showChangePassword = ref(false)
const showAiSettings = ref(false)
const mustChangePassword = computed(() => !!currentUser.value?.must_change_password)

const handleLogout = () => {
  showUserMenu.value = false
  authLogout()
  router.push('/login')
}

// 點擊外部關閉選單
const closeUserMenu = (e) => {
  if (!e.target.closest('.user-menu-container')) {
    showUserMenu.value = false
  }
}

const selectedMaintenanceId = ref('')
const maintenanceList = ref([])

// 案件徽章（指派給我的待接受案件數）
const { pendingCount: pendingUsersCount } = usePendingUsersBadge()

// 專案管理
const showMaintenanceModal = ref(false)

const selectedMaintenance = computed(
  () => maintenanceList.value.find((m) => m.id === selectedMaintenanceId.value) || null,
)

// 新建的專案直接選起來
const onCreated = async (id) => {
  await loadMaintenanceList()
  if (maintenanceList.value.some((m) => m.id === id)) {
    selectedMaintenanceId.value = id
    onMaintenanceIdChange()
  }
}

const loadMaintenanceList = async () => {
  try {
    const { data } = await api.get('/maintenance')
    maintenanceList.value = data

    // 如果當前選中的不在列表中，重置選擇
    if (selectedMaintenanceId.value) {
      const found = maintenanceList.value.find(m => m.id === selectedMaintenanceId.value)
      if (!found) {
        if (maintenanceList.value.length > 0) {
          // 選擇第一個
          selectedMaintenanceId.value = maintenanceList.value[0].id
          onMaintenanceIdChange()
        } else {
          // 列表為空，清除選擇
          selectedMaintenanceId.value = ''
          localStorage.removeItem('selectedMaintenanceId')
        }
      }
    } else if (maintenanceList.value.length > 0) {
      // 沒有選擇時，選擇第一個
      // 專案負責人 一進來先看自己的專案
      const own = maintenanceList.value.find(m => m.id === ownMaintenanceId.value)
      const savedId = own ? own.id : localStorage.getItem('selectedMaintenanceId')
      const found = maintenanceList.value.find(m => m.id === savedId)
      if (found) {
        selectedMaintenanceId.value = savedId
      } else {
        selectedMaintenanceId.value = maintenanceList.value[0].id
        onMaintenanceIdChange()
      }
    }
  } catch (e) {
    console.error('載入專案列表失敗:', e)
  }
}

const onMaintenanceIdChange = () => {
  // 保存到 localStorage
  localStorage.setItem('selectedMaintenanceId', selectedMaintenanceId.value)
}

// 現在選的專案決定能不能改
watch(selectedMaintenanceId, (id) => setCurrentMaintenance(id), { immediate: true })

// 提供給所有子組件使用
provide('maintenanceId', selectedMaintenanceId)
provide('refreshMaintenanceList', loadMaintenanceList)

// 當打開專案管理 Modal 時重新載入列表
watch(showMaintenanceModal, async (isOpen) => {
  if (isOpen && isAuthenticated.value) {
    await loadMaintenanceList()
  }
})

// 當登入狀態改變時重新載入列表
watch(isAuthenticated, async (authenticated) => {
  if (authenticated) {
    const savedId = localStorage.getItem('selectedMaintenanceId')
    if (savedId) {
      selectedMaintenanceId.value = savedId
    }
    await loadMaintenanceList()
  }
})

// 背景工作（Ping、自動撈取）有沒有在跑：停了要直接標在畫面上
const backgroundDown = ref(false)
const BACKGROUND_STALE_SECONDS = 180

async function checkBackground() {
  try {
    const { data } = await api.get('/health', { baseURL: '/' })
    if (!data || typeof data.scheduler_running !== 'boolean') return
    const idle = data.scheduler_idle_seconds
    backgroundDown.value = data.scheduler_running === false
      || (typeof idle === 'number' && idle > BACKGROUND_STALE_SECONDS)
  } catch {
    // 連不上時別的地方會顯示，這裡不重複
  }
}

onMounted(() => {
  checkBackground()
  setInterval(checkBackground, 60000)
})

onMounted(async () => {
  // 僅在已登入時載入資料
  if (!isAuthenticated.value) return

  // 從 localStorage 恢復之前的選擇
  const savedId = localStorage.getItem('selectedMaintenanceId')
  if (savedId) {
    selectedMaintenanceId.value = savedId
  }

  // 載入專案列表
  await loadMaintenanceList()
})
</script>

<style>
.nav-link {
  @apply inline-flex items-center px-3 py-1.5 rounded-md text-sm font-medium text-slate-400 hover:text-slate-100 transition-colors duration-100;
}

.nav-link.active {
  @apply bg-cyan-50 text-cyan-400;
}
</style>
