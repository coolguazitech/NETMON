<!-- 吉祥物 Ora（光的意思）：一隻站哨的小狐獴，直直站著幫你盯著。也是小助手的樣子。
     平常會自己眨眼、左右張望；alert = 有事要講（整隻挺得更直、頭抬高、張望得更勤）
     mood = 當下的表情，眼睛嘴巴跟著變，旁邊再加一點小東西：
     happy 頭旁邊冒小愛心加臉紅、worried 皺眉嘴角往下加一滴汗、thinking 眼睛往上瞄加三個點、
     wow 眼睛睜大嘴巴張圓加頭上三道線、shy 兩隻手摀住眼睛加臉紅
     小尺寸畫不下整隻，只畫臉部特寫；bust 是頭加上半身 -->
<template>
  <svg :width="size" :height="size" :viewBox="close ? '11 0.5 26 26' : half ? '9 0.800 30 30' : '0 0 48 48'" class="mascot" :class="[{ alert, bust: half, face: close, still }, mood && 'mood-' + mood]" :data-mood="mood || null" :data-bust="half ? '1' : null" :data-face="close ? '1' : null" role="img" aria-label="Ora">
    <g class="tail"><path d="M29.5 41.5c5.5 1 8.5-2.5 7.500-6.5" stroke="#bf8f5a" stroke-width="3" stroke-linecap="round" fill="none"/></g>
    <ellipse cx="20" cy="44.3" rx="3.4" ry="1.7" fill="#bf8f5a"/><ellipse cx="28" cy="44.3" rx="3.4" ry="1.7" fill="#bf8f5a"/>
    <g class="body"><g class="breath">
      <rect x="16.5" y="19" width="15" height="25.5" rx="7.5" fill="#e2b683"/>
      <ellipse cx="24" cy="33.5" rx="4.6" ry="8" fill="#f8e8cd"/>
      <ellipse class="arm" cx="19.3" cy="28.5" rx="1.9" ry="4.2" transform="rotate(14 19.3 28.5)" fill="#bf8f5a"/>
      <ellipse class="arm" cx="28.7" cy="28.5" rx="1.9" ry="4.2" transform="rotate(-14 28.7 28.5)" fill="#bf8f5a"/>
    </g></g>
    <g class="head"><g class="look">
      <g class="ear l"><ellipse cx="14" cy="14.4" rx="2" ry="2.4" fill="#35261c"/><ellipse cx="14.200" cy="14.600" rx="1" ry="1.300" fill="#7a5a44"/></g>
      <g class="ear r"><ellipse cx="34" cy="14.4" rx="2" ry="2.4" fill="#35261c"/><ellipse cx="33.800" cy="14.600" rx="1" ry="1.300" fill="#7a5a44"/></g>
      <ellipse cx="24" cy="14.3" rx="9.8" ry="9.1" fill="#e2b683"/>
      <!-- 頭頂到額頭一片比較深的毛，中間往下收一個小尖 -->
      <path class="cap" d="M16.04 8.99A9.8 9.1 0 0 1 31.96 8.99c-1.1.7-2.3.7-3.46.1C26.700 8.300 25.100 9 24 10.700 22.900 9 21.300 8.300 19.500 9.090c-1.16.6-2.36.6-3.46-.1Z" fill="#c48f58"/>
      <path d="M24 14.2c2.3 0 3.9 1.9 3.9 4.6 0 2.7-1.7 4.6-3.9 4.6s-3.900-1.900-3.900-4.600c0-2.700 1.600-4.600 3.900-4.600Z" fill="#f8e8cd"/>
      <ellipse cx="18.2" cy="13.5" rx="3.8" ry="2.5" transform="rotate(-13 18.2 13.5)" fill="#35261c"/>
      <ellipse cx="29.8" cy="13.5" rx="3.8" ry="2.5" transform="rotate(13 29.8 13.5)" fill="#35261c"/>
      <g class="eyes open">
        <circle cx="18.6" cy="13.5" r="1.75" fill="#0c0906"/><circle cx="29.4" cy="13.5" r="1.75" fill="#0c0906"/>
        <g class="glint"><circle cx="19.15" cy="12.9" r=".5" fill="#fff"/><circle cx="29.95" cy="12.9" r=".5" fill="#fff"/></g>
      </g>
      <!-- 瞇眼笑 ∩ ∩ -->
      <path class="eyes-happy" d="M16.400 14.400q2-2.900 4 0M27.600 14.400q2-2.900 4 0" stroke="#f8e8cd" stroke-width="1.200" stroke-linecap="round" fill="none"/>
      <!-- 閉眼 ‿ ‿（藏在手後面） -->
      <path class="eyes-shut" d="M16.800 13.600h3.200M28 13.600h3.200" stroke="#f8e8cd" stroke-width="1.100" stroke-linecap="round" fill="none"/>
      <!-- 皺眉 -->
      <path class="brows" d="M16.100 9.400l2.800.9M31.900 9.400l-2.800.9" stroke="#35261c" stroke-width=".9" stroke-linecap="round" fill="none"/>
      <ellipse cx="24" cy="18.3" rx="1.9" ry="1.35" fill="#35261c"/>
      <path class="mouth" d="M24 19.6v1.100M22.800 21.200c.4.5.8.5 1.200-.5.4.5.8.5 1.200.5" stroke="#35261c" stroke-width=".7" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
      <path class="mouth-happy" d="M21.400 20.800c.6 1.500 1.900 1.500 2.600.2.7 1.300 2 1.300 2.600-.2" stroke="#35261c" stroke-width=".8" stroke-linecap="round" stroke-linejoin="round" fill="none"/>
      <!-- 開心時眼睛裡多一顆小星光 -->
      <g class="sparkle" fill="#fff"><circle cx="17.800" cy="14.200" r=".36"/><circle cx="29" cy="14.200" r=".36"/></g>
      <!-- 臉紅 -->
      <g class="blush" fill="#e58a7a" opacity=".75"><ellipse cx="16.300" cy="17.300" rx="1.700" ry="1"/><ellipse cx="31.700" cy="17.300" rx="1.700" ry="1"/></g>
      <!-- 冒汗 -->
      <path class="sweat" d="M33 6.500c1 1.500 1.500 2.300 1.500 3.100a1.500 1.500 0 0 1-3 0c0-.8.500-1.600 1.500-3.100Z" fill="#7cc4f0"/>
      <!-- 在想：旁邊三個點 -->
      <g class="dots" fill="#dbe4f5"><circle cx="30.600" cy="6.400" r=".8"/><circle cx="32.500" cy="5.200" r=".95"/><circle cx="34.300" cy="4.100" r="1.100"/></g>
      <!-- 嚇一跳：頭上兩道 -->
      <path class="shock" d="M15.300 5.500l-1.800-2.200M32.700 5.500l1.800-2.200M24 3.800v-2" stroke="#f3d27a" stroke-width="1" stroke-linecap="round"/>
      <ellipse class="mouth-wow" cx="24" cy="22" rx="1.300" ry="1.700" fill="#7a3b3b" stroke="#35261c" stroke-width=".5"/>
      <!-- 不偷看：兩隻手舉起來摀住眼睛 -->
      <g class="paws">
        <path d="M17.6 25.5C15.2 21.5 15.6 17.5 18 14.2M30.400 25.500C32.800 21.500 32.400 17.500 30 14.200" stroke="#bf8f5a" stroke-width="3.4" stroke-linecap="round" fill="none"/>
        <ellipse cx="18.3" cy="13.5" rx="4.1" ry="3" transform="rotate(-10 18.3 13.5)" fill="#cc9c66"/>
        <ellipse cx="29.7" cy="13.5" rx="4.1" ry="3" transform="rotate(10 29.7 13.5)" fill="#cc9c66"/>
        <path d="M17 11.3v2.100M18.900 11v2.300M20.700 11.300v2.100M27.300 11.300v2.100M29.100 11v2.300M31 11.300v2.100" stroke="#8f6a45" stroke-width=".6" stroke-linecap="round"/>
      </g>
      <path class="mouth-worried" d="M21.900 22.400q2.100-1.900 4.200 0" stroke="#35261c" stroke-width=".9" stroke-linecap="round" fill="none"/>
    </g></g>
    <!-- 開心：頭旁邊冒小愛心（不跟著頭轉，才不會被甩出框） -->
    <g class="hearts" fill="#ff6b8b">
      <g transform="translate(14.800 5.400) scale(1.500)"><path d="M0 1.700C-2.300-.2-1.300-2.200 0-.9 1.300-2.200 2.300-.2 0 1.700Z"/></g>
      <g transform="translate(33.600 9.200) scale(1.300)"><path d="M0 1.700C-2.300-.2-1.300-2.200 0-.9 1.300-2.200 2.300-.2 0 1.700Z"/></g>
      <g transform="translate(19.400 3) scale(.9)"><path d="M0 1.700C-2.300-.2-1.300-2.200 0-.9 1.300-2.200 2.300-.2 0 1.700Z"/></g>
    </g>
  </svg>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  size: { type: Number, default: 28 },
  alert: { type: Boolean, default: false },
  bust: { type: Boolean, default: false },
  mood: { type: String, default: '' },
  // 不要動（當成標誌用的地方）
  still: { type: Boolean, default: false },
  // 不管多大都用臉部特寫（表情貼圖：全身的話表情小到看不出差別）
  face: { type: Boolean, default: false },
})
const half = computed(() => props.bust)
const close = computed(() => !props.bust && (props.face || props.size < 40))
</script>

<style scoped>
.mascot { display: block; flex: none; overflow: visible; }
.mascot.bust { overflow: hidden; border-radius: 0 0 40% 40%; }
/* 臉部特寫墊一塊深色的底（比導覽列亮一點）：耳朵看得見，底色也不會被當成臉的一部分 */
.mascot.face { overflow: hidden; border-radius: 30%; background: #2b3856; box-shadow: inset 0 0 0 1px rgb(255 255 255 / 0.08); }
.head, .body { transition: transform 0.25s cubic-bezier(0.22, 1, 0.36, 1); }
.head, .look { transform-origin: 24px 22px; }
.body, .breath { transform-origin: 24px 44px; }
.tail { transform-origin: 29.5px 41.5px; }
.eyes { transform-origin: 24px 13.4px; }
.ear.l { transform-origin: 17px 14px; }
.ear.r { transform-origin: 31px 14px; }

/* 平常：呼吸、眨眼、左右張望、尾巴輕輕擺 */
.breath { animation: breath 3.6s ease-in-out infinite; }
.eyes { animation: blink 4.6s ease-in-out infinite; }
.look { animation: look 9s ease-in-out infinite; }
.tail { animation: wag 3.6s ease-in-out infinite; }
.ear.l { animation: twitch 7s ease-in-out infinite; }
.ear.r { animation: twitch 7s ease-in-out 0.12s infinite; }
@keyframes breath { 50% { transform: scaleY(1.025); } }
@keyframes blink { 0%, 93%, 100% { transform: scaleY(1); } 96% { transform: scaleY(0.1); } }
@keyframes look {
  0%, 38%, 100% { transform: none; }
  44%, 56% { transform: translateX(-1.2px) rotate(-7deg); }
  64%, 78% { transform: translateX(1.2px) rotate(7deg); }
  86% { transform: none; }
}
@keyframes wag { 50% { transform: rotate(-10deg); } }
@keyframes twitch { 0%, 90%, 100% { transform: none; } 94% { transform: rotate(-14deg); } }

/* 有事要講：挺直、抬頭、張望得更勤 */
.alert .body { transform: scaleY(1.05); }
.alert .head { transform: translateY(-2px); }
.alert .look { animation-duration: 3.2s; }
.alert .tail { animation-duration: 1.2s; }

/* 表情：平常只畫張開的眼睛和一般的嘴，其他的收起來 */
.paws, .hearts, .eyes-happy, .eyes-shut, .brows, .sparkle, .mouth-happy, .mouth-worried, .mouth-wow, .blush, .sweat, .dots, .shock { opacity: 0; }
/* 換表情用淡入淡出，眼睛耳朵慢慢移過去，不要一下跳過去 */
.paws, .hearts, .eyes-happy, .eyes-shut, .brows, .sparkle, .mouth, .mouth-happy, .mouth-worried, .mouth-wow, .blush, .sweat, .dots, .shock, .arm { transition: opacity 0.45s ease; }
.eyes, .ear { transition: transform 0.45s ease, opacity 0.45s ease; }
/* 開心：眼睛亮亮的、嘴角上揚、臉紅、整隻蹦一下、尾巴搖得快 */
.mood-happy .blush, .mood-happy .hearts, .mood-happy .mouth-happy { opacity: 1; }
.mood-happy .mouth { opacity: 0; }
.mood-happy .hearts path { animation: heart 1.8s ease-out infinite; }
.mood-happy .hearts g:nth-child(2) path { animation-delay: 0.6s; }
.mood-happy .hearts g:nth-child(3) path { animation-delay: 1.1s; }
@keyframes heart { 0% { transform: translateY(1.5px) scale(0.5); opacity: 0; } 20%, 75% { opacity: 1; } 100% { transform: translateY(-1.5px) scale(1); opacity: 0; } }
.mood-happy .body, .mood-happy .head { animation: hop 1.6s cubic-bezier(0.3, 0, 0.3, 1) infinite; }
.mood-happy .tail { animation-duration: 0.7s; }
@keyframes hop { 0%, 60%, 100% { transform: none; } 30% { transform: translateY(-1.6px); } }
/* 擔心：皺眉、嘴角往下、耳朵垂下來、微微發抖 */
.mood-worried .brows, .mood-worried .sweat, .mood-worried .mouth-worried { opacity: 1; }
.mood-worried .mouth { opacity: 0; }
.mood-worried .sweat { animation: drip 1.8s ease-in infinite; }
@keyframes drip { 0% { transform: translateY(-1px); opacity: 0; } 25% { opacity: 1; } 100% { transform: translateY(3px); opacity: 0; } }
.mood-worried .ear.l { animation: none; transform: rotate(-12deg) translateY(0.6px); }
.mood-worried .ear.r { animation: none; transform: rotate(12deg) translateY(0.6px); }
.mood-worried .glint { animation: tremble 0.5s ease-in-out infinite; }
@keyframes shiver { 0%, 70%, 100% { transform: none; } 74%, 82%, 90% { transform: translateX(-0.5px); } 78%, 86% { transform: translateX(0.5px); } }
@keyframes tremble { 50% { transform: translate(0.15px, 0.15px); } }
/* 在想：歪著頭、眼睛往上看、一邊耳朵動 */
.mood-thinking .look { animation: ponder 2.6s ease-in-out infinite; }
.mood-thinking .eyes.open { animation: none; transform: translate(0.9px, -0.9px); }
.mood-thinking .dots { opacity: 1; }
.mood-thinking .dots circle { animation: dot 1.5s ease-in-out infinite; }
.mood-thinking .dots circle:nth-child(2) { animation-delay: 0.2s; }
.mood-thinking .dots circle:nth-child(3) { animation-delay: 0.4s; }
@keyframes dot { 0%, 100% { opacity: 0.25; } 50% { opacity: 1; } }
.mood-thinking .ear.r { animation: twitch 1.3s ease-in-out infinite; }
@keyframes ponder { 0%, 100% { transform: rotate(8deg); } 50% { transform: rotate(11deg) translateY(-0.4px); } }
/* 嚇一跳：眼睛睜大、嘴巴張圓、耳朵豎起來 */
.mood-wow .eyes.open { animation: none; transform: scale(1.18); }
.mood-wow .shock { opacity: 1; animation: flash 0.9s ease-in-out infinite; }
.mood-wow .mouth-wow { opacity: 1; }
.mood-wow .mouth { opacity: 0; }
@keyframes flash { 50% { opacity: 0.35; } }
.mood-wow .head { transform: translateY(-1px); }
.mood-wow .ear.l { animation: none; transform: rotate(12deg) translateY(-0.6px); }
.mood-wow .ear.r { animation: none; transform: rotate(-12deg) translateY(-0.6px); }
/* 不偷看：閉上眼睛 */
.mood-shy .eyes.open { opacity: 0; }
.mood-shy .paws, .mood-shy .blush { opacity: 1; }
.mood-shy .arm { opacity: 0; }
.mood-happy .blush, .mood-shy .blush { opacity: 0.75; }
.mood-shy .paws { animation: cover 0.4s cubic-bezier(0.22, 1, 0.36, 1); }
@keyframes cover { from { transform: translateY(6px); opacity: 0; } }
.mood-shy .look { animation: none; }

/* 滑鼠移上去：歪一下頭、眨一下眼 */
.mascot:hover .look { animation: tilt 0.6s ease; }
@keyframes tilt { 35% { transform: rotate(-10deg); } 70% { transform: rotate(6deg); } }
.mascot:hover .eyes { animation: wink 0.35s ease 0.15s; }
@keyframes wink { 50% { transform: scaleY(0.15); } }

/* 當標誌用：完全不動，滑鼠移上去也不動 */
.mascot.still *, .mascot.still:hover * { animation: none !important; transition: none !important; }

@media (prefers-reduced-motion: reduce) {
  .breath, .eyes, .look, .tail, .ear, .glint, .sweat, .hearts path, .dots circle, .shock, .body, .head, .mascot:hover .look, .mascot:hover .eyes { animation: none !important; }
}
</style>
