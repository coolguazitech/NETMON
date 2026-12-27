/**
 * 認證狀態管理
 */
import { ref, computed } from 'vue'

const TOKEN_KEY = 'auth_token'
const USER_KEY = 'auth_user'
const GUEST_KEY = 'guest_mode'
const GUEST_NAME_KEY = 'guest_name'
const GUEST_TOKEN_KEY = 'guest_token'

// 認證狀態
const token = ref(localStorage.getItem(TOKEN_KEY) || null)
let _parsedUser = null
try {
  _parsedUser = JSON.parse(localStorage.getItem(USER_KEY) || 'null')
} catch (e) {
  _parsedUser = null
  localStorage.removeItem(USER_KEY)
}
const user = ref(_parsedUser)
// 不登入、以訪客身分進來看
const guest = ref(localStorage.getItem(GUEST_KEY) === '1')
// 訪客自己取的名字：寫備註時才知道是誰
const guestNameValue = ref(localStorage.getItem(GUEST_NAME_KEY) || '')
export const guestName = computed(() => guestNameValue.value)
// 畫面上現在選的專案（App.vue 在切換時更新）：專案負責人 只能改自己的那一個
const currentMaintenance = ref('')
export function setCurrentMaintenance(id) {
  currentMaintenance.value = id || ''
}

/**
 * 已經進到系統裡了：登入了，或以訪客身分進來
 */
export const isAuthenticated = computed(() => !!token.value || guest.value)

/** 有帳號登入（root 或專案負責人） */
export const isLoggedIn = computed(() => !!token.value)

/** 訪客：沒登入，只能看 */
export const isGuest = computed(() => !token.value)

/** 以訪客身分進入，不用帳號密碼 */
/**
 * 以訪客身分進入：名字要跟伺服器登記，一個名字同時只給一個人用。
 * 之前取過的名字（這個瀏覽器還留著當時的憑證）可以繼續用。
 * @returns {Promise<{ok: boolean, error?: string}>}
 */
export async function enterAsGuest(name = '') {
  try {
    const old = localStorage.getItem(GUEST_TOKEN_KEY)
    const res = await fetch('/api/v1/auth/guest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(old ? { Authorization: `Bearer ${old}` } : {}) },
      body: JSON.stringify({ name }),
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) return { ok: false, error: data.detail || '沒辦法進入，等一下再試' }
    localStorage.setItem(GUEST_TOKEN_KEY, data.token)
    guestNameValue.value = data.name
    localStorage.setItem(GUEST_NAME_KEY, data.name)
    guest.value = true
    localStorage.setItem(GUEST_KEY, '1')
    return { ok: true }
  } catch (e) {
    return { ok: false, error: '網路錯誤，請稍後再試' }
  }
}

/**
 * 當前使用者
 */
export const currentUser = computed(() => user.value)

/**
 * 是否為 root 使用者
 */
export const isRoot = computed(() => user.value?.role?.toUpperCase() === 'ROOT')

/**
 * 當前使用者角色
 */
export const userRole = computed(() => user.value?.role || null)

/**
 * 現在選的這個專案能不能改：root 都可以；專案負責人 只能改自己的專案；訪客不行
 */
export const canWrite = computed(() => {
  if (!token.value) return false
  const role = user.value?.role?.toUpperCase()
  if (role === 'ROOT') return true
  return role === 'PM' && !!user.value?.maintenance_id
    && user.value.maintenance_id === currentMaintenance.value
})

/**
 * 檢查是否有指定權限（向後相容，現在基於角色）
 *
 * NOTE: The current RBAC model is role-based only. The `permission` parameter
 * is accepted for API compatibility but is not used in the check. Access is
 * determined solely by role: ROOT and PM receive full access; all other roles
 * (e.g. GUEST) are read-only and this function returns false. When granular
 * permission checking is needed in the future, implement it here.
 *
 * @param {string} permission - 權限名稱（currently unused — role-based only）
 * @returns {boolean}
 */
export function hasPermission(permission) {
  return canWrite.value
}

/**
 * 取得認證 headers
 * @returns {Object} 包含 Authorization header 的物件
 */
export function getAuthHeaders() {
  // 沒登入的訪客帶訪客憑證（裡面是取的名字）
  const bearer = token.value || (guest.value ? localStorage.getItem(GUEST_TOKEN_KEY) : null)
  return bearer ? { Authorization: `Bearer ${bearer}` } : {}
}

/**
 * 登入
 * @param {string} username
 * @param {string} password
 * @returns {Promise<{ok: boolean, error?: string}>}
 */
export async function login(username, password) {
  try {
    const res = await fetch('/api/v1/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    })

    if (!res.ok) {
      const err = await res.json()
      return { ok: false, error: err.detail || '登入失敗' }
    }

    const data = await res.json()

    // 儲存 token 和使用者資訊
    token.value = data.token
    user.value = data.user
    localStorage.setItem(TOKEN_KEY, data.token)
    localStorage.setItem(USER_KEY, JSON.stringify(data.user))
    guest.value = false
    localStorage.removeItem(GUEST_KEY)

    return { ok: true }
  } catch (e) {
    console.error('登入錯誤:', e)
    return { ok: false, error: '網路錯誤，請稍後再試' }
  }
}

/**
 * 登出
 */
export function logout() {
  token.value = null
  user.value = null
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
  guest.value = false
  localStorage.removeItem(GUEST_KEY)
}

// 防止多個 401 同時觸發重複登出+跳轉
let _loggingOut = false

/**
 * 登出並跳轉至登入頁（帶去重保護）。
 * 多個併發 401 只會觸發一次跳轉。
 */
export function logoutAndRedirect() {
  if (_loggingOut) return
  _loggingOut = true
  logout()
  if (!window.location.pathname.includes('/login')) {
    window.location.href = '/login'
  }
  // 跳轉後重設旗標（若跳轉未發生，例如已在 /login）
  setTimeout(() => { _loggingOut = false }, 2000)
}

/**
 * 刷新使用者資訊
 * @returns {Promise<boolean>}
 */
export async function refreshUser() {
  if (!token.value) return false

  try {
    const res = await fetch('/api/v1/auth/me', {
      headers: getAuthHeaders(),
    })

    if (!res.ok) {
      // Token 無效，清除登入狀態
      if (res.status === 401) {
        logout()
      }
      return false
    }

    const data = await res.json()
    // 「還在用出廠密碼」以伺服器現在的答案為準；舊版伺服器不會回這一欄，才沿用登入時的
    const mustChange = typeof data.must_change_password === 'boolean'
      ? data.must_change_password
      : !!user.value?.must_change_password
    user.value = { ...data, must_change_password: mustChange }
    localStorage.setItem(USER_KEY, JSON.stringify(user.value))
    return true
  } catch (e) {
    console.error('刷新使用者資訊錯誤:', e)
    return false
  }
}

/**
 * 變更密碼
 * @param {string} oldPassword
 * @param {string} newPassword
 * @returns {Promise<{ok: boolean, error?: string}>}
 */
export async function changePassword(oldPassword, newPassword) {
  try {
    const res = await fetch('/api/v1/auth/change-password', {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeaders(),
      },
      body: JSON.stringify({
        old_password: oldPassword,
        new_password: newPassword,
      }),
    })

    if (!res.ok) {
      const err = await res.json()
      return { ok: false, error: err.detail || '變更失敗' }
    }

    // 舊的登入憑證已經失效，換成後端給的新的
    const data = await res.json()
    if (data.token) {
      token.value = data.token
      localStorage.setItem(TOKEN_KEY, data.token)
    }
    if (user.value) {
      user.value = { ...user.value, must_change_password: false }
      localStorage.setItem(USER_KEY, JSON.stringify(user.value))
    }
    return { ok: true }
  } catch (e) {
    console.error('變更密碼錯誤:', e)
    return { ok: false, error: '網路錯誤，請稍後再試' }
  }
}

/**
 * 帶認證的 fetch
 * @param {string} url
 * @param {Object} options
 * @returns {Promise<Response>}
 */
export async function authFetch(url, options = {}) {
  const headers = {
    ...options.headers,
    ...getAuthHeaders(),
  }

  const res = await fetch(url, { ...options, headers })

  // 若 401 則自動登出（透過 logoutAndRedirect 去重）
  if (res.status === 401) {
    logoutAndRedirect()
  }

  return res
}

/**
 * 初始化認證（檢查 token 是否有效）
 * @returns {Promise<boolean>}
 */
export async function initAuth() {
  if (!token.value) return false
  return await refreshUser()
}
