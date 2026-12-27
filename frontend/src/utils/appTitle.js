// 產品名稱不寫死在程式裡：後端送出頁面時依 .env 的 APP_NAME 填進 <meta name="app-title">
export const APP_TITLE =
  document.querySelector('meta[name="app-title"]')?.getAttribute('content') || 'NETMON'

// 現在跑的版本（後端送頁面時填進 <meta name="app-version">）；查不到就是空的，畫面上不顯示
const version = document.querySelector('meta[name="app-version"]')?.getAttribute('content') || ''
export const APP_VERSION = version && !/^v/i.test(version) ? `v${version}` : version
