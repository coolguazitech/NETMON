<!-- 標示「這個結果有用到 AI」。全站同一個樣子：灰框的「AI」小標。
     kind="judged"：結論是 AI 下的；kind="parsed"：資料是 AI 從設備輸出讀出來的。 -->
<template>
  <span
    class="ai-badge"
    :title="title || HINT[kind]"
    data-ai-badge
  >{{ label || LABEL[kind] }}</span>
</template>

<script setup>
defineProps({
  kind: { type: String, default: 'parsed' },
  label: { type: String, default: '' },
  title: { type: String, default: '' },
})

const LABEL = { judged: 'AI 判定', parsed: 'AI 解析', mark: 'AI' }
const HINT = {
  judged: '寫法和標準不同，由 AI 判斷是不是同一版。覺得不對可以人工改判。',
  parsed: '一般解析器讀不出這台設備的輸出，這份資料由 AI 解析（每個值都核對過原始輸出，對不上的已丟棄）。',
  mark: '這個結果有用到 AI',
}
</script>

<style scoped>
.ai-badge {
  display: inline-flex;
  align-items: center;
  padding: 0 0.375rem;
  border-radius: 0.25rem;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--muted);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1.25rem;
  white-space: nowrap;
  cursor: help;
}
</style>
