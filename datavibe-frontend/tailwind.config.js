/** @type {import('tailwindcss').Config} */
export default {
  content: [
    './index.html',
    './src/**/*.{ts,tsx}',
  ],
  theme: {
    extend: {
      // ----------------------------------------------------------------
      // Type stack — Fraunces (editorial serif display), Geist (technical
      // sans body), JetBrains Mono (terminal-style chips + code). Each
      // class falls back to the platform-neutral defaults so first paint
      // before the @import resolves looks OK on cold load.
      // The display serif carries the brand's "research / decision
      // document" gravitas; Geist gives the body a precise, slightly
      // technical edge without leaning on Inter / Arial defaults.
      // ----------------------------------------------------------------
      fontFamily: {
        sans: [
          '"Geist"',
          '"IBM Plex Sans SC"',
          'system-ui',
          '-apple-system',
          'BlinkMacSystemFont',
          '"PingFang SC"',
          '"Microsoft YaHei"',
          'sans-serif',
        ],
        display: [
          '"Fraunces"',
          '"Cormorant Garamond"',
          'Georgia',
          '"Songti SC"',
          'serif',
        ],
        mono: [
          '"JetBrains Mono"',
          '"SF Mono"',
          '"Fira Code"',
          'ui-monospace',
          'monospace',
        ],
      },
      // ----------------------------------------------------------------
      // Anchor palette. Orange stays the brand, but warmed slightly so
      // it reads less "SaaS template", more "tactical accent". The
      // ``ember`` family is the canonical brand color; ``ink`` is the
      // warm-grey text tone (replaces neutral-800 in critical spots);
      // ``paper`` is the warm off-white surface; ``steel`` is the cool
      // muted grey for secondary chrome. Component code still uses
      // Tailwind's built-in ``orange`` / ``neutral`` palette where the
      // existing call site is fine — these new families let us upgrade
      // the hero / chips / header chrome without a sweeping rename.
      // ----------------------------------------------------------------
      colors: {
        ember: {
          50:  '#FCE9DD',
          100: '#F9D2B9',
          200: '#F5B58E',
          300: '#F09362',
          400: '#E87842',
          500: '#E26A36',
          600: '#D9531C',   // primary anchor
          700: '#B3411A',
          800: '#8A3014',
          900: '#5C200E',
        },
        ink: {
          50:  '#F4F1EC',
          100: '#E6E0D5',
          200: '#C9C0B0',
          300: '#A89D8A',
          400: '#7C7160',
          500: '#574E40',
          600: '#3C342A',
          700: '#2A211B',
          800: '#1B1410',
          900: '#0E0A07',
        },
        paper: {
          50:  '#FAF8F4',
          100: '#F2EEE7',
          200: '#E8E2D6',
          300: '#D9D1C0',
        },
        steel: {
          400: '#9CA0A6',
          500: '#6F7378',
          600: '#4F5358',
        },
      },
      keyframes: {
        fadeIn: {
          '0%': { opacity: '0' },
          '100%': { opacity: '1' },
        },
        fadeOut: {
          '0%': { opacity: '1' },
          '100%': { opacity: '0' },
        },
        // Staggered editorial reveal for hero / landing.
        riseIn: {
          '0%':  { opacity: '0', transform: 'translateY(8px)' },
          '60%': { opacity: '1' },
          '100%': { opacity: '1', transform: 'translateY(0)' },
        },
        // Subtle 1Hz pulse on the in-flight bubble's status dot. Ramps
        // up briefly then returns to a quiet glow — visually conveys
        // "still alive" without the cliched solid opacity strobe.
        emberPulse: {
          '0%, 100%': { opacity: '0.55', transform: 'scale(1)' },
          '50%':      { opacity: '1',    transform: 'scale(1.18)' },
        },
        // Slow horizontal sweep for the loading "filament" bar — feels
        // mechanical, not cartoony like indeterminate spinners. Used on
        // the send button when isLoading.
        filament: {
          '0%':   { transform: 'translateX(-100%)' },
          '100%': { transform: 'translateX(200%)' },
        },
        cursorBlink: {
          '0%, 50%':   { opacity: '1' },
          '50.01%, 100%': { opacity: '0' },
        },
      },
      animation: {
        'rise-in': 'riseIn 0.8s cubic-bezier(0.22, 1, 0.36, 1) both',
        'ember-pulse': 'emberPulse 1.6s ease-in-out infinite',
        'filament': 'filament 1.4s linear infinite',
        'cursor-blink': 'cursorBlink 1.1s steps(1) infinite',
      },
      boxShadow: {
        // "Pressed paper" shadow — for elevated surfaces that should
        // feel like they sit on a slightly textured medium rather than
        // float in default-shadow space.
        paper: '0 1px 0 rgba(14, 10, 7, 0.04), 0 8px 24px -12px rgba(14, 10, 7, 0.12)',
        // Used on the launch / send button.
        ember: '0 1px 0 rgba(217, 83, 28, 0.4) inset, 0 8px 20px -6px rgba(217, 83, 28, 0.35)',
      },
    },
  },
  plugins: [
    require('@tailwindcss/typography'),
    require('tailwindcss-animate'),
  ],
};
