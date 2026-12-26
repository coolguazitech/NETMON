// 產品名稱不寫死在程式裡：後端送出頁面時依 .env 的 APP_NAME 填進 <meta name="app-title">
export const APP_TITLE =
  document.querySelector('meta[name="app-title"]')?.getAttribute('content') || 'NETMON'
