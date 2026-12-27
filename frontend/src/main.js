import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import './style.css'
import { isAuthenticated, isLoggedIn, isRoot, initAuth } from './utils/auth'
import { setupErrorReporter } from './utils/errorReporter'

// 路由設定
const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('./views/Login.vue'),
    meta: { guest: true },
  },
  {
    path: '/',
    name: 'Dashboard',
    component: () => import('./views/Dashboard.vue'),
    meta: { requiresAuth: true },
  },
  {
    path: '/inventory',
    name: 'Inventory',
    component: () => import('./views/Inventory.vue'),
    meta: { requiresAuth: true },
  },
  {
    // 舊網址相容：設備頁現在在 /inventory
    path: '/devices',
    redirect: '/inventory',
  },
  {
    path: '/contacts',
    name: 'Contacts',
    component: () => import('./views/Contacts.vue'),
    meta: { requiresAuth: true },
  },
  {
    path: '/clients',
    name: 'Clients',
    component: () => import('./views/Clients.vue'),
    meta: { requiresAuth: true },
  },
  // 舊的案件頁已由客戶端快照頁取代
  { path: '/cases', redirect: '/clients' },
  {
    path: '/users',
    name: 'Users',
    component: () => import('./views/Users.vue'),
    meta: { requiresAuth: true, requiresRoot: true },
  },
  {
    path: '/system-logs',
    name: 'SystemLogs',
    component: () => import('./views/SystemLogs.vue'),
    meta: { requiresAuth: true, requiresRoot: true },
  },
  { path: '/:pathMatch(.*)*', name: 'NotFound', redirect: '/' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// 路由守衛
router.beforeEach(async (to, from, next) => {
  // 初始化認證狀態（只在第一次載入時）
  if (!router._authInitPromise) {
    router._authInitPromise = initAuth().catch(() => {})
  }
  await router._authInitPromise

  // 需要登入的頁面
  if (to.meta.requiresAuth && !isAuthenticated.value) {
    return next({ name: 'Login', query: { redirect: to.fullPath } })
  }

  // 需要 root 權限的頁面
  if (to.meta.requiresRoot && !isRoot.value) {
    return next({ name: 'Dashboard' })
  }

  // 已登入時不能進入登入頁
  if (to.meta.guest && isLoggedIn.value) {
    return next({ name: 'Dashboard' })
  }

  next()
})

const app = createApp(App)
app.use(router)
setupErrorReporter(app)
app.mount('#app')
