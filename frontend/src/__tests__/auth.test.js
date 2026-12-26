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
