/** @type {import('tailwindcss').Config} */
// each colour is a CSS variable (see src/index.css), so the theme can change at run time
const v = (name) => `rgb(var(--${name}) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: v("bg"),
        panel: v("panel"),
        raised: v("raised"),
        line: v("line"),
        ink: v("ink"),
        muted: v("muted"),
        up: v("up"),
        down: v("down"),
        buy: v("buy"),
        sell: v("sell"),
        warn: v("warn"),
        accent: v("accent"),
      },
      fontFamily: { mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"] },
    },
  },
  plugins: [],
};
