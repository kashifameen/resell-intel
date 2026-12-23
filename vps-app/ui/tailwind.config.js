module.exports = {
  darkMode: 'class',
  content: ['../app/templates/**/*.html', '../app/static/*.js'],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'ui-monospace', 'monospace'],
      },
      colors: {
        // the page, a card on it, a raised part of a card, and the hairlines between them
        ink: '#070b14',
        panel: '#0c1322',
        raised: '#121b2e',
        line: '#1c2740',
        // Tailwind's own slate-500 is too faint for small text on these backgrounds (4.0:1); this one reads at 5.5:1
        slate: { 500: '#7f8ea5' },
      },
    },
  },
};
