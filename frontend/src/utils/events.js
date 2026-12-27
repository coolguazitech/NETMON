// 使用者改了東西（不是讀取）時在 window 上發這個事件：靠這些資料的元件聽到就馬上重算
export const DATA_CHANGED = 'data-changed'
// 點了某台設備的名稱：設備頁聽到就打開它的明細（detail 是名稱）
export const OPEN_DEVICE = 'open-device'
