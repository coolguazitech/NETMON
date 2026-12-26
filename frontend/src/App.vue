<template>
  <div class="min-h-screen bg-slate-950" @click="isAuthenticated && closeUserMenu($event)">
    <!-- 頂部導航（登入後才顯示） -->
    <nav v-if="isAuthenticated && route.name !== 'Login'" class="relative z-50 bg-slate-950 border-b border-slate-800">
      <div class="max-w-screen-2xl mx-auto px-4 sm:px-6 lg:px-8">
        <div class="flex justify-between h-14">
          <!-- 左側：Logo + 導航 -->
          <div class="flex items-center">
            <router-link to="/" class="flex-shrink-0 flex items-baseline mr-8 ml-2 cursor-pointer">
              <span class="text-[15px] font-semibold tracking-wide text-slate-100" data-test="app-title">{{ APP_TITLE }}</span>
              <span class="ml-2 text-xs text-slate-500 hidden lg:inline">歲修驗收</span>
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
                客戶端比對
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
                  class="absolute -top-1 -right-1 min-w-[18px] h-[18px] flex items-center justify-center px-1 text-[10px] font-bold text-white bg-red-500 rounded-full leading-none "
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
          <!-- 右側：歲修選擇器 + 使用者 -->
          <div class="flex items-center space-x-3">
            <select
              v-model="selectedMaintenanceId"
              @change="onMaintenanceIdChange"
              :disabled="!isRoot"
              class="px-2 py-1 text-sm bg-slate-900 border border-slate-700 text-slate-200 rounded-md focus:outline-none focus:border-cyan-500 max-w-[160px] truncate disabled:opacity-60 disabled:cursor-not-allowed"
              :title="isRoot ? '選擇歲修' : '您只能查看被指派的歲修'"
            >
              <option value="">選擇歲修</option>
              <option
                v-for="m in maintenanceList"
                :key="m.id"
                :value="m.id"
              >
                {{ m.is_active === false ? '[已暫停] ' : '' }}{{ m.name && m.name !== m.id ? m.name : m.id }}
              </option>
            </select>
            <button
              v-if="isRoot"
              @click="showMaintenanceModal = true"
              class="text-slate-400 hover:text-slate-100 p-1.5 rounded-md hover:bg-slate-800 transition-colors"
              title="管理歲修"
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
                  <div class="text-sm font-medium text-white">{{ displayName }}</div>
                  <div class="text-xs text-slate-400">{{ currentUser?.username }}</div>
                  <div v-if="isRoot" class="mt-1">
                    <span class="px-1.5 py-0.5 bg-amber-600/30 text-amber-400 text-xs rounded">ROOT</span>
                  </div>
                </div>
                <button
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
      </div>
    </nav>

    <!-- 這場歲修暫停中：畫面上的資料不會再更新，要讓人一眼看到 -->
    <div
      v-if="isAuthenticated && route.name !== 'Login' && selectedMaintenance && selectedMaintenance.is_active === false"
      class="relative z-40 bg-amber-900/40 border-b border-amber-600/40 text-amber-200 text-sm"
      data-test="paused-banner"
    >
      <div class="max-w-screen-2xl mx-auto px-4 sm:px-6 lg:px-8 py-2 flex items-center gap-3">
        <span>這場歲修已暫停：不會自動撈取和 Ping，畫面上的資料不會更新。</span>
        <button
          v-if="isRoot"
          class="px-2.5 py-1 rounded-md bg-amber-600 hover:bg-amber-500 text-white text-xs disabled:opacity-50"
          :disabled="activating"
          data-test="paused-activate"
          @click="activateSelected"
        >{{ activating ? '啟用中…' : '啟用' }}</button>
        <span v-else class="text-amber-300/70">要啟用請找管理員。</span>
        <span v-if="activateError" class="text-red-300">{{ activateError }}</span>
      </div>
    </div>

    <!-- 主內容區 -->
    <main :class="isAuthenticated && route.name !== 'Login' ? 'max-w-screen-2xl mx-auto pt-6 pb-20 sm:px-6 lg:px-8' : ''">
      <router-view v-slot="{ Component }">
        <component :is="Component" :key="route.path" />
      </router-view>
    </main>

    <!-- 右側固定餐點狀態欄 -->
    <MealStatus v-if="isAuthenticated && selectedMaintenanceId && route.name !== 'Login'" />

    <!-- 小助手：有新狀況主動提醒，也可以問問題 -->
    <Assistant
      v-if="isAuthenticated && selectedMaintenanceId && route.name !== 'Login'"
      :maintenance-id="selectedMaintenanceId"
    />

    <!-- 歲修管理 -->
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
    <span v-if="appVersion && appVersion !== 'unknown'" class="fixed bottom-3 left-4 text-xs text-slate-500 font-mono z-10 select-none">{{ appVersion }}</span>
  </div>
</template>

<script setup>
import { ref, onMounted, provide, computed, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import Assistant from '@/components/Assistant.vue'
import MealStatus from '@/components/MealStatus.vue'
import ToastContainer from '@/components/ToastContainer.vue'
import MaintenanceManager from '@/components/MaintenanceManager.vue'
import ChangePassword from '@/components/ChangePassword.vue'
import AiSettings from '@/components/AiSettings.vue'
import { isAuthenticated, currentUser, isRoot, logout as authLogout } from '@/utils/auth'
import { APP_TITLE } from '@/utils/appTitle'
import { usePendingUsersBadge } from '@/composables/usePendingUsersBadge'
import api from '@/utils/api'

const router = useRouter()
const route = useRoute()

// 應用版本號
const appVersion = ref('')

// 使用者選單
const showUserMenu = ref(false)

const displayName = computed(() => {
  return currentUser.value?.display_name || currentUser.value?.username || '使用者'
})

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

// 歲修管理
const showMaintenanceModal = ref(false)

const selectedMaintenance = computed(
  () => maintenanceList.value.find((m) => m.id === selectedMaintenanceId.value) || null,
)

// 暫停提示上的「啟用」
const activating = ref(false)
const activateError = ref('')
const activateSelected = async () => {
  if (!selectedMaintenance.value || activating.value) return
  activating.value = true
  activateError.value = ''
  try {
    await api.patch(`/maintenance/${encodeURIComponent(selectedMaintenance.value.id)}/toggle-active`)
    await loadMaintenanceList()
  } catch (e) {
    activateError.value = `啟用失敗：${e.response?.data?.detail || '請稍後再試'}`
  } finally {
    activating.value = false
  }
}

// 新建的歲修直接選起來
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
      const savedId = localStorage.getItem('selectedMaintenanceId')
      const found = maintenanceList.value.find(m => m.id === savedId)
      if (found) {
        selectedMaintenanceId.value = savedId
      } else {
        selectedMaintenanceId.value = maintenanceList.value[0].id
        onMaintenanceIdChange()
      }
    }
  } catch (e) {
    console.error('載入歲修列表失敗:', e)
  }
}

const onMaintenanceIdChange = () => {
  // 保存到 localStorage
  localStorage.setItem('selectedMaintenanceId', selectedMaintenanceId.value)
}

// 提供給所有子組件使用
provide('maintenanceId', selectedMaintenanceId)
provide('refreshMaintenanceList', loadMaintenanceList)

// 當打開歲修管理 Modal 時重新載入列表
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

onMounted(async () => {
  // 取得版本號（不需登入，health 在根路徑不帶 /api/v1 prefix）
  try {
    const resp = await fetch('/health')
    if (resp.ok) {
      const data = await resp.json()
      appVersion.value = data.version || ''
    }
  } catch { /* ignore */ }

  // 僅在已登入時載入資料
  if (!isAuthenticated.value) return

  // 從 localStorage 恢復之前的選擇
  const savedId = localStorage.getItem('selectedMaintenanceId')
  if (savedId) {
    selectedMaintenanceId.value = savedId
  }

  // 載入歲修列表
  await loadMaintenanceList()
})
</script>

<style>
.nav-link {
  @apply inline-flex items-center px-3 py-1.5 rounded-md text-sm font-medium text-slate-400 hover:text-slate-100 transition-colors duration-100;
}

.nav-link.active {
  @apply bg-slate-800 text-slate-50;
}
</style>
