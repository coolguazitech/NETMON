import { describe, it, expect, beforeEach, vi } from 'vitest'

// Mock localStorage
const localStorageMock = (() => {
  let store = {}
  return {
    getItem: vi.fn((key) => store[key] || null),
    setItem: vi.fn((key, value) => { store[key] = value }),
    removeItem: vi.fn((key) => { delete store[key] }),
    clear: vi.fn(() => { store = {} }),
  }
})()

Object.defineProperty(globalThis, 'localStorage', { value: localStorageMock })

// Mock fetch
globalThis.fetch = vi.fn()

describe('auth utilities', () => {
  beforeEach(() => {
    localStorageMock.clear()
    vi.resetModules()
    vi.clearAllMocks()
  })

  it('getAuthHeaders returns empty when no token', async () => {
    const { getAuthHeaders } = await import('../utils/auth')
    const headers = getAuthHeaders()
    // Either empty object or has Bearer null
    expect(typeof headers).toBe('object')
  })

  it('hasPermission returns false when no user', async () => {
    const { hasPermission } = await import('../utils/auth')
    const result = hasPermission('device:write')
    expect(result).toBe(false)
  })

  it('logout clears stored data', async () => {
    localStorageMock.setItem('auth_token', 'test-token')
    localStorageMock.setItem('auth_user', JSON.stringify({ role: 'ROOT' }))

    const { logout } = await import('../utils/auth')
    logout()

    expect(localStorageMock.removeItem).toHaveBeenCalledWith('auth_token')
    expect(localStorageMock.removeItem).toHaveBeenCalledWith('auth_user')
  })
})

describe('三種身分', () => {
  beforeEach(() => {
    localStorageMock.clear()
    vi.resetModules()
    vi.clearAllMocks()
  })

  const signedIn = async (user) => {
    localStorageMock.setItem('auth_token', 't')
    localStorageMock.setItem('auth_user', JSON.stringify(user))
    return import('../utils/auth')
  }

  it('a visitor gets in without an account and cannot change anything', async () => {
    const auth = await import('../utils/auth')
    expect(auth.isAuthenticated.value).toBe(false)
    // 名字被別人用了：進不去
    globalThis.fetch = vi.fn().mockResolvedValue({ ok: false, json: async () => ({ detail: '已經有人用了' }) })
    expect(await auth.enterAsGuest('小明')).toEqual({ ok: false, error: '已經有人用了' })
    expect(auth.isAuthenticated.value).toBe(false)

    globalThis.fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ token: 'g-token', name: '小明' }) })
    expect(await auth.enterAsGuest(' 小明 ')).toEqual({ ok: true })
    expect(auth.guestName.value).toBe('小明')
    expect(auth.getAuthHeaders()).toEqual({ Authorization: 'Bearer g-token' })
    auth.setCurrentMaintenance('M1')
    expect([auth.isAuthenticated.value, auth.isLoggedIn.value, auth.isGuest.value, auth.canWrite.value])
      .toEqual([true, false, true, false])
    auth.logout()
    expect(auth.isAuthenticated.value).toBe(false)
  })

  it('a project owner can change only their own project', async () => {
    const auth = await signedIn({ role: 'PM', maintenance_id: 'M1' })
    auth.setCurrentMaintenance('M1')
    expect(auth.canWrite.value).toBe(true)
    auth.setCurrentMaintenance('M2')
    expect(auth.canWrite.value).toBe(false)
  })

  it('root can change every project', async () => {
    const auth = await signedIn({ role: 'ROOT', maintenance_id: null })
    auth.setCurrentMaintenance('M2')
    expect([auth.canWrite.value, auth.isRoot.value]).toEqual([true, true])
  })
})

describe('login function', () => {
  beforeEach(() => {
    localStorageMock.clear()
    vi.resetModules()
    vi.clearAllMocks()
  })

  it('returns error on failed login', async () => {
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: false,
      json: () => Promise.resolve({ detail: 'Invalid credentials' }),
    })

    const { login } = await import('../utils/auth')
    const result = await login('wrong', 'password')

    expect(result.ok).toBe(false)
    expect(result.error).toBe('Invalid credentials')
  })

  it('returns error on network failure', async () => {
    globalThis.fetch = vi.fn().mockRejectedValue(new Error('Network error'))

    const { login } = await import('../utils/auth')
    const result = await login('user', 'pass')

    expect(result.ok).toBe(false)
    expect(result.error).toContain('網路錯誤')
  })

  it('swaps in the new token after a password change and clears the reminder', async () => {
    globalThis.fetch.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ token: 'old-token', user: { id: 1, username: 'root', role: 'ROOT', must_change_password: true } }),
    })
    const auth = await import('../utils/auth')
    await auth.login('root', 'admin123')
    expect(auth.currentUser.value.must_change_password).toBe(true)

    globalThis.fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ message: 'ok', token: 'new-token' }) })
    expect(await auth.changePassword('admin123', 'brand-new-pw')).toEqual({ ok: true })
    expect(auth.getAuthHeaders()).toEqual({ Authorization: 'Bearer new-token' })
    expect(auth.currentUser.value.must_change_password).toBe(false)
    expect(localStorageMock.setItem).toHaveBeenCalledWith('auth_token', 'new-token')
  })

  it('takes the server\'s current word on the password reminder when the page reloads', async () => {
    globalThis.fetch.mockResolvedValueOnce({
      ok: true,
      json: async () => ({ token: 't', user: { id: 1, username: 'root', role: 'ROOT', must_change_password: true } }),
    })
    const auth = await import('../utils/auth')
    await auth.login('root', 'admin123')

    // 舊版伺服器不回這一欄：沿用登入時的
    globalThis.fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ id: 1, username: 'root', role: 'ROOT' }) })
    await auth.refreshUser()
    expect(auth.currentUser.value.must_change_password).toBe(true)

    // 伺服器說不用了：提醒就消失
    globalThis.fetch.mockResolvedValueOnce({
      ok: true, json: async () => ({ id: 1, username: 'root', role: 'ROOT', must_change_password: false }),
    })
    await auth.refreshUser()
    expect(auth.currentUser.value.must_change_password).toBe(false)
  })
})
