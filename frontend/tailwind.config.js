/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "#0D1117",
        panel: "#161B22",
        raised: "#1C2330",
        line: "#2A313C",
        ink: "#E6EDF3",
        muted: "#8B949E",
        up: "#3FB950",
        down: "#F85149",
        buy: "#1F6FEB",
        sell: "#DA3633",
        warn: "#D29922",
      },
      fontFamily: { mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"] },
    },
  },
  plugins: [],
};
