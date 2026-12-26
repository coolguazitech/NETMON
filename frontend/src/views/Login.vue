<template>
  <div class="min-h-screen bg-slate-950 flex items-center justify-center px-4">
    <div class="w-full max-w-sm">
      <div class="text-center mb-6">
        <div class="text-xl font-semibold tracking-wide text-slate-100">{{ APP_TITLE }}</div>
        <div class="text-xs text-slate-500 mt-1">歲修驗收</div>
      </div>

      <!-- 表單卡片 -->
      <div class="bg-slate-900 border border-slate-800 rounded-lg p-6">
        <!-- Tab 切換 -->
        <div class="flex mb-6 bg-slate-950 border border-slate-800 rounded-md p-1">
          <button
            @click="activeTab = 'login'"
            :class="[
              'flex-1 py-2 text-sm font-medium rounded-md transition',
              activeTab === 'login'
                ? 'bg-slate-800 text-slate-50'
                : 'text-slate-400 hover:text-white'
            ]"
          >
            登入
          </button>
          <button
            @click="activeTab = 'register'"
            :class="[
              'flex-1 py-2 text-sm font-medium rounded-md transition',
              activeTab === 'register'
                ? 'bg-slate-800 text-slate-50'
                : 'text-slate-400 hover:text-white'
            ]"
          >
            訪客註冊
          </button>
        </div>

        <!-- 登入表單 -->
        <form v-if="activeTab === 'login'" @submit.prevent="handleLogin">
          <!-- 錯誤訊息 -->
          <Transition name="slide-down">
          <div v-if="errorMsg" key="login-error" class="shake mb-4 p-3 bg-red-900/30 border border-red-700/50 rounded-xl text-red-300 text-sm">
            {{ errorMsg }}
          </div>
          </Transition>

          <!-- 帳號 -->
          <div class="mb-4 field-stagger" style="animation-delay: 0ms">
            <label class="block text-sm text-slate-400 mb-1.5">帳號</label>
            <input
              v-model="username"
              type="text"
              autocomplete="username"
              class="w-full px-4 py-2.5 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
              placeholder="請輸入帳號"
              :disabled="loading"
            />
          </div>

          <!-- 密碼 -->
          <div class="mb-6 field-stagger" style="animation-delay: 80ms">
            <label class="block text-sm text-slate-400 mb-1.5">密碼</label>
            <div class="relative">
              <input
                v-model="password"
                :type="showPassword ? 'text' : 'password'"
                autocomplete="current-password"
                class="w-full px-4 py-2.5 pr-10 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
                placeholder="請輸入密碼"
                :disabled="loading"
              />
              <button
                type="button"
                @click="showPassword = !showPassword"
                class="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200 transition"
                tabindex="-1"
              >
                <svg v-if="showPassword" xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
                </svg>
                <svg v-else xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.875 18.825A10.05 10.05 0 0112 19c-4.478 0-8.268-2.943-9.543-7a9.97 9.97 0 011.563-3.029m5.858.908a3 3 0 114.243 4.243M9.878 9.878l4.242 4.242M9.88 9.88l-3.29-3.29m7.532 7.532l3.29 3.29M3 3l3.59 3.59m0 0A9.953 9.953 0 0112 5c4.478 0 8.268 2.943 9.543 7a10.025 10.025 0 01-4.132 5.411m0 0L21 21" />
                </svg>
              </button>
            </div>
          </div>

          <!-- 登入按鈕 -->
          <button
            type="submit"
            class="field-stagger w-full py-2.5 bg-cyan-600 hover:bg-cyan-500 disabled:bg-slate-600 disabled:cursor-not-allowed text-white font-medium rounded-lg transition flex items-center justify-center gap-2"
            style="animation-delay: 160ms"
            :disabled="loading || !username || !password"
          >
            <svg v-if="loading" class="w-4 h-4 animate-spin" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            <span>{{ loading ? '登入中...' : '登入' }}</span>
          </button>
        </form>

        <!-- 註冊表單 -->
        <form v-else @submit.prevent="handleRegister">
          <!-- 成功訊息 -->
          <Transition name="slide-down">
          <div v-if="successMsg" key="reg-success" class="mb-4 p-3 bg-green-900/30 border border-green-700/50 rounded-xl text-green-300 text-sm">
            {{ successMsg }}
          </div>
          </Transition>

          <!-- 錯誤訊息 -->
          <Transition name="slide-down">
          <div v-if="errorMsg" key="reg-error" class="shake mb-4 p-3 bg-red-900/30 border border-red-700/50 rounded-xl text-red-300 text-sm">
            {{ errorMsg }}
          </div>
          </Transition>

          <!-- 歲修 ID 選擇 -->
          <div class="mb-4 field-stagger" style="animation-delay: 0ms">
            <label class="block text-sm text-slate-400 mb-1.5">選擇歲修 <span class="text-red-400">*</span></label>
            <select
              v-model="regMaintenanceId"
              class="w-full px-4 py-2.5 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
              :disabled="loading || loadingMaintenances"
            >
              <option value="" disabled>{{ loadingMaintenances ? '載入中…' : '請選擇歲修' }}</option>
              <option v-for="m in maintenances" :key="m.id" :value="m.id">
                {{ m.name || m.id }}
              </option>
            </select>
          </div>

          <!-- 帳號 -->
          <div class="mb-4 field-stagger" style="animation-delay: 80ms">
            <label class="block text-sm text-slate-400 mb-1.5">帳號 <span class="text-red-400">*</span></label>
            <input
              v-model="regUsername"
              type="text"
              autocomplete="username"
              class="w-full px-4 py-2.5 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
              placeholder="請設定帳號"
              :disabled="loading"
            />
          </div>

          <!-- 顯示名稱 -->
          <div class="mb-4 field-stagger" style="animation-delay: 160ms">
            <div class="flex items-center gap-1.5 mb-1.5">
              <label class="text-sm text-slate-400">顯示名稱 <span class="text-red-400">*</span></label>
              <div class="relative group/dn">
                <svg class="w-[18px] h-[18px] text-slate-500 group-hover/dn:text-amber-400 transition cursor-help" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
                <div class="absolute left-0 bottom-full mb-2 w-80 px-4 py-3 bg-amber-50 border border-amber-300 rounded-lg shadow-lg text-sm text-amber-900 leading-relaxed opacity-0 invisible group-hover/dn:opacity-100 group-hover/dn:visible transition-all duration-200 z-50 pointer-events-none"
                  style="filter: drop-shadow(0 2px 8px rgba(217, 160, 0, 0.2));"
                >
                  此名稱將作為您在系統中的識別名稱，用於案件指派與操作記錄。名稱不可與其他使用者重複。
                  <div class="absolute left-3 top-full w-0 h-0 border-l-[6px] border-r-[6px] border-t-[6px] border-transparent border-t-amber-300"></div>
                  <div class="absolute left-3 top-full -mt-px w-0 h-0 border-l-[6px] border-r-[6px] border-t-[6px] border-transparent border-t-amber-50"></div>
                </div>
              </div>
            </div>
            <input
              v-model="regDisplayName"
              type="text"
              class="w-full px-4 py-2.5 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
              placeholder="您的名稱（不可與他人重複）"
              :disabled="loading"
            />
          </div>

          <!-- 密碼 -->
          <div class="mb-4 field-stagger" style="animation-delay: 240ms">
            <label class="block text-sm text-slate-400 mb-1.5">密碼 <span class="text-red-400">*</span></label>
            <div class="relative">
              <input
                v-model="regPassword"
                :type="showRegPassword ? 'text' : 'password'"
                autocomplete="new-password"
                class="w-full px-4 py-2.5 pr-10 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
                placeholder="請設定密碼"
                :disabled="loading"
              />
              <button
                type="button"
                @click="showRegPassword = !showRegPassword"
                class="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200 transition"
                tabindex="-1"
              >
                <svg v-if="showRegPassword" xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
                </svg>
                <svg v-else xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.875 18.825A10.05 10.05 0 0112 19c-4.478 0-8.268-2.943-9.543-7a9.97 9.97 0 011.563-3.029m5.858.908a3 3 0 114.243 4.243M9.878 9.878l4.242 4.242M9.88 9.88l-3.29-3.29m7.532 7.532l3.29 3.29M3 3l3.59 3.59m0 0A9.953 9.953 0 0112 5c4.478 0 8.268 2.943 9.543 7a10.025 10.025 0 01-4.132 5.411m0 0L21 21" />
                </svg>
              </button>
            </div>
            <p class="text-xs text-slate-500 mt-1">密碼至少需要 8 個字元</p>
          </div>

          <!-- 確認密碼 -->
          <div class="mb-6 field-stagger" style="animation-delay: 320ms">
            <label class="block text-sm text-slate-400 mb-1.5">確認密碼 <span class="text-red-400">*</span></label>
            <div class="relative">
              <input
                v-model="regPasswordConfirm"
                :type="showRegPasswordConfirm ? 'text' : 'password'"
                autocomplete="new-password"
                class="w-full px-4 py-2.5 pr-10 bg-slate-900 border border-slate-600 rounded-lg text-white focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
                placeholder="再次輸入密碼"
                :disabled="loading"
              />
              <button
                type="button"
                @click="showRegPasswordConfirm = !showRegPasswordConfirm"
                class="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-200 transition"
                tabindex="-1"
              >
                <svg v-if="showRegPasswordConfirm" xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
                </svg>
                <svg v-else xmlns="http://www.w3.org/2000/svg" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13.875 18.825A10.05 10.05 0 0112 19c-4.478 0-8.268-2.943-9.543-7a9.97 9.97 0 011.563-3.029m5.858.908a3 3 0 114.243 4.243M9.878 9.878l4.242 4.242M9.88 9.88l-3.29-3.29m7.532 7.532l3.29 3.29M3 3l3.59 3.59m0 0A9.953 9.953 0 0112 5c4.478 0 8.268 2.943 9.543 7a10.025 10.025 0 01-4.132 5.411m0 0L21 21" />
                </svg>
              </button>
            </div>
          </div>

          <!-- 註冊按鈕 -->
          <button
            type="submit"
            class="field-stagger w-full py-2.5 bg-cyan-600 hover:bg-cyan-500 disabled:bg-slate-600 disabled:cursor-not-allowed text-white font-medium rounded-lg transition flex items-center justify-center gap-2"
            style="animation-delay: 400ms"
            :disabled="loading || !canRegister"
          >
            <svg v-if="loading" class="w-4 h-4 animate-spin" fill="none" viewBox="0 0 24 24">
              <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
              <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            <span>{{ loading ? '註冊中...' : '申請帳號' }}</span>
          </button>

          <!-- 提示 -->
          <div class="mt-4 text-xs text-slate-500 text-center">
            訪客帳號為唯讀權限，註冊後需等待管理員啟用
          </div>
        </form>
      </div>

      <!-- 底部提示 -->
      <div class="text-center mt-4 text-xs text-slate-500">
        {{ activeTab === 'login' ? '首次使用可切換至「訪客註冊」申請帳號' : '已有帳號？切換至「登入」' }}
      </div>
    </div>
  </div>
</template>

<script setup>
import { APP_TITLE } from '@/utils/appTitle'
import { ref, computed, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { login } from '@/utils/auth'
import api from '@/utils/api'

const router = useRouter()

// Tab 狀態
const activeTab = ref('login')

// 登入表單
const username = ref('')
const password = ref('')
const showPassword = ref(false)

// 註冊表單
const regMaintenanceId = ref('')
const regUsername = ref('')
const regDisplayName = ref('')
const regPassword = ref('')
const regPasswordConfirm = ref('')
const showRegPassword = ref(false)
const showRegPasswordConfirm = ref(false)

// 歲修列表
const maintenances = ref([])
const loadingMaintenances = ref(false)

// 狀態
const loading = ref(false)
const errorMsg = ref('')
const successMsg = ref('')

// 計算是否可以註冊
const canRegister = computed(() => {
  return regMaintenanceId.value &&
    regUsername.value &&
    regDisplayName.value.trim() &&
    regPassword.value &&
    regPassword.value.length >= 8 &&
    regPassword.value === regPasswordConfirm.value
})

// 載入歲修列表（使用公開端點，不需要認證）
const loadMaintenances = async () => {
  loadingMaintenances.value = true
  try {
    const response = await api.get('/auth/maintenances-public')
    maintenances.value = response.data || []
  } catch (err) {
    console.error('載入歲修列表失敗:', err)
    errorMsg.value = '無法載入歲修列表，請重新整理頁面'
  } finally {
    loadingMaintenances.value = false
  }
}

// 登入處理
const handleLogin = async () => {
  if (!username.value || !password.value || loading.value) return

  loading.value = true
  errorMsg.value = ''
  successMsg.value = ''

  try {
    const result = await login(username.value, password.value)

    if (result.ok) {
      const redirect = router.currentRoute.value.query.redirect || '/'
      const safePath = (typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//')) ? redirect : '/'
      router.push(safePath)
    } else {
      errorMsg.value = result.error || '登入失敗'
    }
  } catch (e) {
    errorMsg.value = '連線失敗，請稍後再試'
  } finally {
    loading.value = false
  }
}

// 註冊處理
const handleRegister = async () => {
  if (!canRegister.value) return

  if (regPassword.value !== regPasswordConfirm.value) {
    errorMsg.value = '兩次輸入的密碼不一致'
    return
  }

  loading.value = true
  errorMsg.value = ''
  successMsg.value = ''

  try {
    await api.post('/auth/register-guest', {
      username: regUsername.value,
      password: regPassword.value,
      maintenance_id: regMaintenanceId.value,
      display_name: regDisplayName.value.trim(),
    })

    successMsg.value = '註冊成功！請聯繫管理員啟用您的帳號。'

    // 清空表單
    regUsername.value = ''
    regDisplayName.value = ''
    regPassword.value = ''
    regPasswordConfirm.value = ''
  } catch (err) {
    errorMsg.value = err.response?.data?.detail || '註冊失敗，請稍後再試'
  } finally {
    loading.value = false
  }
}

// 切換 tab 時清空訊息
const clearMessages = () => {
  errorMsg.value = ''
  successMsg.value = ''
}

watch(activeTab, () => { clearMessages() })

onMounted(() => {
  loadMaintenances()
})
</script>
