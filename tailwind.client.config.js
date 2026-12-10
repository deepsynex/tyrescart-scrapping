/**
 * Tailwind build for the customer site (templates/Client, templates/quickpay).
 * The admin panel keeps its own build (tailwind.config.js -> static/css/tailwind.css).
 *
 * Build:  npm run build:client-css   (watch: npm run watch:client-css)
 * Output: static/css/tw-client.css, loaded by templates/Client/layout.html.
 *
 * `important: '#tv'` scopes every utility under <html id="tv">, so utilities win over the
 * legacy class rules in client.css / page.css while those files are being retired.
 * Inline styles (Alpine x-show) still win over utilities.
 */
const base = require('./tailwind.config.js');

module.exports = {
  important: '#tv',
  content: [
    './templates/Client/**/*.html',
    './templates/quickpay/**/*.html',
    './templates/404.html',
    './static/js/client.js',
    './static/js/cart.js',
    './app/siteapp/**/*.py',
  ],
  theme: {
    extend: {
      ...base.theme.extend,
      colors: {
        ...base.theme.extend.colors,
        // Site tokens (were CSS variables in client.css :root)
        ink: { DEFAULT: '#0F172A', 2: '#1E293B' },
        body: '#334155',
        muted: '#64748B',
        line: '#E2E8F0',
        soft: '#f7f4fd',
        lilac: '#ede5fa',
        wa: { DEFAULT: '#25D366', hover: '#1EBE5D' },
      },
      maxWidth: { site: '1280px' },
      boxShadow: {
        ...base.theme.extend.boxShadow,
        flat: '0 1px 3px rgba(15, 23, 42, 0.05)',
        card: '0 4px 20px -2px rgba(75, 35, 123, 0.08), 0 2px 6px -1px rgba(15, 23, 42, 0.04)',
        float: '0 16px 36px -4px rgba(75, 35, 123, 0.18), 0 4px 12px rgba(15, 23, 42, 0.06)',
        deep: '0 24px 60px -12px rgba(15, 23, 42, 0.28)',
      },
      transitionTimingFunction: { smooth: 'cubic-bezier(0.16, 1, 0.3, 1)' },
      keyframes: {
        'modal-in': { from: { transform: 'translateX(-100px)', opacity: '0' }, to: { transform: 'translateX(0)', opacity: '1' } },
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
      },
      animation: {
        'modal-in': 'modal-in 0.35s cubic-bezier(0.16, 1, 0.3, 1) forwards',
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
      },
    },
  },
  plugins: [
    // `phone:` = phones on screen only: unlike max-md, never applies when printing (an A4 page is ~700px wide).
    // Used by the printable receipt (Client/order_receipt.html). A variant, not a `screens` entry: a raw screen
    // would switch off the min-[..] / max-[..] variants the whole site uses.
    ({ addVariant }) => addVariant('phone', '@media screen and (max-width: 760px)'),
  ],
};
