<template>
  <div class="min-h-screen flex items-center justify-center px-4">
    <!-- 登入成功的過場：Ora 開心地迎接，再進系統 -->
    <Transition name="welcome">
      <div v-if="welcoming" class="welcome" data-test="welcome" role="status" aria-live="polite">
        <div class="welcome-stage">
          <span class="ring"></span><span class="ring late"></span>
          <Mascot :size="168" bust mood="happy" class="welcome-ora" data-test="welcome-mascot" />
        </div>
        <p class="welcome-name">{{ welcomeName }}</p>
        <span class="welcome-bar"><i></i></span>
      </div>
    </Transition>
    <div class="w-full max-w-sm login-panel" :class="{ leaving: welcoming }">
      <div class="text-center mb-6">
        <Mascot :size="84" bust :mood="mood" class="mx-auto mb-3" data-test="login-mascot" />
        <!-- 名稱對齊吉祥物正中間；AI 掛在名稱右上角，不佔寬度 -->
        <div class="relative inline-block">
          <span class="brand big">
            <span class="text-xl font-extrabold tracking-wide text-slate-100">{{ APP_TITLE }}</span>
            <span class="brand-sub">維修驗收系統</span>
          </span>
          <span class="ai-mark absolute left-full top-0" title="這一版有 AI 幫忙：解析設備輸出、判定版本、小助手">AI</span>
        </div>
      </div>

      <!-- 表單卡片 -->
      <div class="bg-slate-900 border border-slate-700 rounded-xl p-6">
        <!-- 登入表單 -->
        <form @submit.prevent="handleLogin">
          <!-- 錯誤訊息 -->
          <Transition name="slide-down">
          <div v-if="errorMsg" key="login-error" class="shake mb-4 p-3 bg-red-500/10 border border-red-700/50 rounded-xl text-red-300 text-sm">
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
              class="w-full px-4 py-2.5 bg-slate-900 border border-slate-600 rounded-lg text-slate-50 focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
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
                @focus="typingPassword = true"
                @blur="typingPassword = false"
                class="w-full px-4 py-2.5 pr-10 bg-slate-900 border border-slate-600 rounded-lg text-slate-50 focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent transition"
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

      </div>

      <!-- 訪客：不用帳號密碼，只能看 -->
      <form class="guest-enter" data-test="guest-form" @submit.prevent="handleGuest">
        <input
          v-model="guestNameInput"
          maxlength="20"
          placeholder="取個名字（系統中識別用）"
          :class="{ bad: guestError }"
          @input="guestError = ''"
          @focus="typingName = true"
          @blur="typingName = false"
          data-test="guest-name"
        >
        <button type="submit" :disabled="!guestNameInput.trim() || entering" data-test="enter-guest">訪客進入</button>
      </form>
      <p v-if="guestError" class="mt-2 px-3 py-2 text-sm text-red-200 bg-[#2a1418] border border-red-700/60 rounded-xl" data-test="guest-error">{{ guestError }}</p>
      <p class="mt-2 px-3 py-1.5 text-center text-xs text-slate-300 bg-slate-950/75 rounded-xl">訪客不用帳號密碼：可以看所有專案、寫備註，不能改設定。</p>
    </div>
  </div>
</template>

<script setup>
import { APP_TITLE } from '@/utils/appTitle'
import Mascot from '@/components/Mascot.vue'
import { ORA_EMOJI } from '@/utils/oraEmoji'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { login, enterAsGuest, guestName } from '@/utils/auth'

const router = useRouter()

// 登入表單
const username = ref('')
const password = ref('')
const showPassword = ref(false)

// 狀態
const loading = ref(false)
const errorMsg = ref('')

// 登入成功後的過場要停多久（毫秒）；系統設定成減少動態效果時縮短
const WELCOME_MS = 1500
const welcoming = ref(false)
const welcomeName = ref('')
let welcomeTimer = null
const welcome = (name) => new Promise((resolve) => {
  welcomeName.value = name
  welcoming.value = true
  const calm = typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches
  welcomeTimer = setTimeout(resolve, calm ? 400 : WELCOME_MS)
})

// 過場上顯示的是使用者的顯示名稱；拿不到就用打進來的帳號
const shownName = () => {
  try { return JSON.parse(localStorage.getItem('auth_user') || '{}').display_name || '' } catch { return '' }
}

const goNext = () => {
  const redirect = router.currentRoute.value.query.redirect || '/'
  const safePath = (typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//')) ? redirect : '/'
  router.push(safePath)
}

const guestNameInput = ref(guestName.value)

const guestError = ref('')
// Ora 的表情：打密碼時閉眼不偷看、登入中在想、出錯了擔心、取好名字開心
const typingPassword = ref(false)
// 正在取名字才開心；名字是上次留下來的就不算，不然會一直停在開心
const typingName = ref(false)
const mood = computed(() => {
  if (welcoming.value) return 'happy'
  if (loading.value) return 'thinking'
  if (typingPassword.value && !showPassword.value) return 'shy'
  if (errorMsg.value || guestError.value) return 'worried'
  if (typingName.value && guestNameInput.value.trim()) return 'happy'
  return whim.value
})
// 大多時間維持原樣，隔好一陣子才換個表情；摀眼睛只留給打密碼的時候（系統裡那幾個表情貼圖輪著來，不連續出同一個），過一下就變回來
const WHIMS = ORA_EMOJI.map((e) => e.mood).filter((m) => m && m !== 'shy')
let lastWhim = ''
const whim = ref('')
let whimTimer = null
const scheduleWhim = () => {
  whimTimer = setTimeout(() => {
    const others = WHIMS.filter((m) => m !== lastWhim)
    lastWhim = whim.value = others[Math.floor(Math.random() * others.length)]
    whimTimer = setTimeout(() => { whim.value = ''; scheduleWhim() }, 3500)
  }, 15000 + Math.random() * 20000)
}
onMounted(scheduleWhim)
onBeforeUnmount(() => { clearTimeout(whimTimer); clearTimeout(welcomeTimer) })
const entering = ref(false)

const handleGuest = async () => {
  if (!guestNameInput.value.trim() || entering.value) return
  entering.value = true
  guestError.value = ''
  const result = await enterAsGuest(guestNameInput.value)
  if (result.ok) {
    await welcome(guestNameInput.value.trim())
    goNext()
  } else guestError.value = result.error || '沒辦法進入'
  entering.value = false
}

// 登入處理
const handleLogin = async () => {
  if (!username.value || !password.value || loading.value) return

  loading.value = true
  errorMsg.value = ''

  try {
    const result = await login(username.value, password.value)

    if (result.ok) {
      await welcome(shownName() || username.value.trim())
      goNext()
    } else {
      errorMsg.value = result.error || '登入失敗'
    }
  } catch (e) {
    errorMsg.value = '連線失敗，請稍後再試'
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
/* ── 登入成功的過場 ── */
.login-panel { transition: opacity 0.3s ease, transform 0.3s ease, filter 0.3s ease; }
.login-panel.leaving { opacity: 0; transform: translateY(10px) scale(0.98); filter: blur(3px); pointer-events: none; }
.welcome {
  @apply fixed inset-0 z-50 flex flex-col items-center justify-center gap-5;
  background: radial-gradient(circle at 50% 46%, rgba(8, 51, 68, 0.72), rgba(2, 6, 23, 0.94) 62%);
  backdrop-filter: blur(2px);
}
.welcome-enter-active { transition: opacity 0.3s ease; }
.welcome-enter-from { opacity: 0; }
.welcome-stage { @apply relative flex items-center justify-center; width: 220px; height: 220px; }
.welcome-ora { animation: welcome-pop 0.6s cubic-bezier(0.2, 1.5, 0.4, 1) both; }
@keyframes welcome-pop {
  0% { transform: translateY(18px) scale(0.55); opacity: 0; }
  60% { opacity: 1; }
  100% { transform: none; opacity: 1; }
}
/* 像哨兵確認安全後往外擴的一圈 */
.ring {
  @apply absolute rounded-full border border-cyan-400/60;
  inset: 20px;
  animation: welcome-ring 1.3s ease-out 0.15s both;
}
.ring.late { animation-delay: 0.5s; }
@keyframes welcome-ring {
  0% { transform: scale(0.7); opacity: 0; }
  25% { opacity: 0.9; }
  100% { transform: scale(1.55); opacity: 0; }
}
.welcome-name {
  @apply text-lg font-semibold tracking-wide text-slate-100;
  animation: welcome-rise 0.45s ease-out 0.3s both;
}
@keyframes welcome-rise { from { transform: translateY(8px); opacity: 0; } to { transform: none; opacity: 1; } }
.welcome-bar { @apply block h-0.5 w-28 overflow-hidden rounded-full bg-slate-700/70; animation: welcome-rise 0.3s ease-out 0.35s both; }
.welcome-bar i { @apply block h-full w-full origin-left bg-cyan-400; animation: welcome-fill 1.05s ease-in-out 0.4s both; }
@keyframes welcome-fill { from { transform: scaleX(0); } to { transform: scaleX(1); } }
@media (prefers-reduced-motion: reduce) {
  .welcome-ora, .ring, .welcome-name, .welcome-bar, .welcome-bar i { animation: none; }
  .ring { display: none; }
}
.guest-enter {
  @apply mt-3 flex items-center gap-2 p-2 bg-slate-900/90 border border-slate-600 rounded-xl;
}
.guest-enter input {
  @apply flex-1 min-w-0 px-3 py-2 text-sm text-slate-50 bg-slate-950 border border-slate-700 rounded-lg
         focus:outline-none focus:ring-2 focus:ring-cyan-500 focus:border-transparent;
}
.guest-enter input.bad { @apply border-red-500/70; }
.guest-enter button {
  @apply px-4 py-2 text-sm font-medium text-slate-100 bg-slate-700 rounded-lg whitespace-nowrap transition-colors
         hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed;
}
</style>
