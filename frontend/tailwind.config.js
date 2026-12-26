/** @type {import('tailwindcss').Config} */
// 色票：畫面上的 slate-* 是中性灰（不帶藍），cyan-* 是唯一的強調色（沉穩的藍）。
// 綠 / 黃 / 紅只用來表示狀態。
export default {
  content: [
    "./index.html",
    "./src/**/*.{vue,js,ts,jsx,tsx}",
  ],
  theme: {
    extend: {
      colors: {
        slate: {
          50: '#fafafa', 100: '#f1f1f3', 200: '#e3e3e6', 300: '#c9c9cf', 400: '#9d9da7',
          500: '#71717b', 600: '#52525b', 700: '#38383f', 800: '#26262b', 900: '#18181b',
          950: '#0e0e10',
        },
        cyan: {
          50: '#eff5ff', 100: '#dce8ff', 200: '#bfd4fe', 300: '#94b6fc', 400: '#6593f8',
          500: '#4072f0', 600: '#2c58dc', 700: '#2546b8', 800: '#223c93', 900: '#203673',
          950: '#162147',
        },
      },
      borderRadius: {
        lg: '6px', xl: '8px', '2xl': '10px',
      },
    },
  },
  plugins: [],
}
