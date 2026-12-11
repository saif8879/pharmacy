/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        brand: { DEFAULT: '#25D366', hover: '#128C7E', deep: '#075E54', soft: '#ECFDF5', pale: '#F0FDF4' },
        canvas: '#F8FAFC',
        surface: '#FFFFFF',
        line: '#E2E8F0',
        ink: '#0F172A',
        muted: '#475569',
        danger: '#DC2626',
        warning: '#EA580C',
        success: '#16A34A',
      },
    },
  },
}
