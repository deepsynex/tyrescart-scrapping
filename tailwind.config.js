/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./templates/**/*.html",
    "./static/**/*.js",
    "./app/**/*.py",
    // Classes used in CMS HTML stored in the DB (pages, sections, blogs): app/export_cms_classes.py
    "./static/css/tw-src/cms-classes.txt",
  ],
  // Used in product category descriptions (categories.description in the DB), which
  // export_cms_classes.py does not scan.
  safelist: ["border-gray-200", "text-gray-700"],
  theme: {
    extend: {
           screens: {
        'sm': '640px',
        // => @media (min-width: 640px) { ... }
        'md': '768px',
        // => @media (min-width: 768px) { ... }
        'lg': '1024px',
        // => @media (min-width: 1024px) { ... }
        'xl': '1280px',
        // => @media (min-width: 1280px) { ... }
         'xl2': '1440px',
        // => @media (min-width: 1440px) { ... }
        '2xl': '1536px' // => @media (min-width: 1536px) { ... }
      },
      colors: {
        brand: {
          50:      '#f7f4fd',
          100:     '#ede5fa',
          200:     '#daccf5',
          300:     '#c0a8ed',
          400:     '#9f7dde',
          500:     '#4B237B',
          600:     '#3a1960',
          700:     '#2b1247',
          800:     '#3a1960',
          900:     '#2b1247',
          950:     '#1c0b30',
          /* Semantic aliases */
          primary: '#4B237B',
          deep:    '#2b1247',
          bright:  '#9f7dde',
          tint:    '#f7f4fd',
          border:  '#c0a8ed',
          ink:     '#0E1108',
          green:   '#4B237B',
        },
        'theme-primary': '#170147',
        'theme-secondary': '#9f13fb',
        // Customer-site tokens (were CSS variables in client.css :root)
        ink: { DEFAULT: '#0F172A', 2: '#1E293B' },
        body: '#334155',
        muted: '#64748B',
        line: '#E2E8F0',
        soft: '#f7f4fd',
        lilac: '#ede5fa',
        wa: { DEFAULT: '#25D366', hover: '#1EBE5D' },
      },
      boxShadow: {
        xs: '0 1px 2px 0 rgb(0 0 0 / 0.05)',
        flat: '0 1px 3px rgba(15, 23, 42, 0.05)',
        card: '0 4px 20px -2px rgba(75, 35, 123, 0.08), 0 2px 6px -1px rgba(15, 23, 42, 0.04)',
        float: '0 16px 36px -4px rgba(75, 35, 123, 0.18), 0 4px 12px rgba(15, 23, 42, 0.06)',
        deep: '0 24px 60px -12px rgba(15, 23, 42, 0.28)',
      },
      maxWidth: { site: '1280px' },
      transitionTimingFunction: { smooth: 'cubic-bezier(0.16, 1, 0.3, 1)' },
keyframes: {
        // Order thank-you page (Client/order_success.html)
        'ag-drift': { from: { transform: 'translate3d(0,0,0) scale(1)' }, to: { transform: 'translate3d(40px,30px,0) scale(1.08)' } },
        'ag-floor': { to: { backgroundPosition: '0 56px, 0 0' } },
        'ag-bob': { '0%, 100%': { transform: 'translateY(0)' }, '50%': { transform: 'translateY(-10px)' } },
        'ag-spin': { to: { transform: 'rotate(360deg)' } },
        'ag-pop': { from: { transform: 'scale(0.2)', opacity: '0' } },
        'ag-draw': { from: { strokeDashoffset: '26' } },
        'ag-shadow': { '0%, 100%': { transform: 'scale(1)', opacity: '1' }, '50%': { transform: 'scale(0.8)', opacity: '0.6' } },
        'ag-spark': { '0%': { opacity: '1', transform: 'translate(0,0) scale(0.4)' }, '100%': { opacity: '0', transform: 'translate(var(--sx),var(--sy)) scale(1)' } },
        'ag-rise': { from: { opacity: '0', transform: 'perspective(1000px) translate3d(0,48px,-80px) rotateX(12deg)' } },
        'ag-fade': { from: { opacity: '0', transform: 'translateY(16px)' } },
        // 404 page (templates/404.html): the tyre that stands in for the "0" floats up and down
        'tyre-float': { '0%': { transform: 'translateY(0) rotate(0deg)' }, '100%': { transform: 'translateY(-6px) rotate(1.5deg)' } },
      },
      animation: {
        'ag-drift': 'ag-drift 16s ease-in-out infinite alternate',
        'ag-floor': 'ag-floor 6s linear infinite',
        'ag-bob': 'ag-bob 5s ease-in-out infinite',
        'ag-spin': 'ag-spin 9s linear infinite',
        'ag-spin-rev': 'ag-spin 13s linear infinite reverse',
        'ag-pop': 'ag-pop 0.7s cubic-bezier(0.34, 1.56, 0.64, 1) 0.15s backwards',
        'ag-draw': 'ag-draw 0.55s ease-out 0.6s backwards',
        'ag-shadow': 'ag-shadow 5s ease-in-out infinite',
        'ag-spark': 'ag-spark 1.1s ease-out 0.75s backwards',
        'ag-rise': 'ag-rise 0.9s cubic-bezier(0.16, 1, 0.3, 1) backwards',
        'ag-fade': 'ag-fade 0.8s cubic-bezier(0.16, 1, 0.3, 1) backwards',
        'tyre-float': 'tyre-float 4s ease-in-out infinite alternate',
      },

      dropShadow: {
        xs: '0 1px 1px rgb(0 0 0 / 0.05)',
      },
      fontFamily: {
        sans: ['Plus Jakarta Sans', 'Poppins', 'Inter', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [
    // `phone:` = phones on screen only: unlike max-md, never applies when printing (an A4 page is ~700px wide).
    // Used by the printable receipt (Client/order_receipt.html).
    ({ addVariant }) => addVariant('phone', '@media screen and (max-width: 760px)'),
  ],
}
