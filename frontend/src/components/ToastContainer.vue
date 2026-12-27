<template>
  <!-- 通用訊息 Modal -->
  <Transition name="modal">
  <div v-if="messageModal.show" class="fixed inset-0 bg-black/60 flex items-center justify-center z-[60]" @mousedown.self="closeMessage">
    <div class="modal-content bg-slate-900 border border-slate-700 rounded-xl p-6 w-96">
      <div class="flex items-start gap-3">
        <span v-if="messageModal.type === 'success'" class="sign ok"><i class="ico sym-ok"></i></span>
        <span v-else-if="messageModal.type === 'error'" class="sign bad"><i class="ico sym-bad"></i></span>
        <div class="flex-1">
          <h3 class="text-lg font-semibold text-slate-50 mb-2">{{ messageModal.title || '提示' }}</h3>
          <p class="text-slate-300 whitespace-pre-line">{{ messageModal.message }}</p>
        </div>
      </div>
      <div class="flex justify-end mt-6">
        <button @click="closeMessage" class="btn-primary">
          確定
        </button>
      </div>
    </div>
  </div>
  </Transition>

  <!-- 通用確認 Modal -->
  <Transition name="modal">
  <div v-if="confirmModal.show" class="fixed inset-0 bg-black/60 flex items-center justify-center z-[60]">
    <div class="modal-content bg-slate-900 border border-slate-700 rounded-xl p-6 w-96">
      <div class="flex items-start gap-3">
        <span class="sign warn"><i class="ico sym-warn"></i></span>
        <div class="flex-1">
          <h3 class="text-lg font-semibold text-slate-50 mb-2">{{ confirmModal.title || '確認' }}</h3>
          <p class="text-slate-300 whitespace-pre-line">{{ confirmModal.message }}</p>
        </div>
      </div>
      <div class="flex justify-end gap-2 mt-6">
        <button @click="cancelConfirm" class="btn-secondary">
          取消
        </button>
        <button @click="handleConfirm" class="btn-danger">
          確定
        </button>
      </div>
    </div>
  </div>
  </Transition>
</template>

<script setup>
import { useToast } from '@/composables/useToast'

const { messageModal, confirmModal, closeMessage, handleConfirm, cancelConfirm } = useToast()
</script>

<style scoped>
/* 和其他地方同一套狀態圖示 */
.sign { @apply inline-flex shrink-0 text-2xl leading-none mt-0.5; }
.sign.ok { @apply text-emerald-400; }
.sign.bad { @apply text-red-400; }
.sign.warn { @apply text-amber-400; }
</style>
