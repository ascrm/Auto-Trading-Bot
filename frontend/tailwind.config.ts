import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: ["class"],
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "var(--bg-primary)",
        panel: "var(--bg-panel)",
        elevated: "var(--bg-elevated)",
        hover: "var(--bg-hover)",
        line: "var(--border-base)",
        ink: "var(--text-primary)",
        muted: "var(--text-secondary)",
        up: "var(--color-up)",
        down: "var(--color-down)",
        warn: "var(--color-warn)",
        accent: "var(--color-accent)",
      },
      fontFamily: {
        sans: ['"Segoe UI"', '"PingFang SC"', '"Microsoft YaHei UI"', "system-ui", "sans-serif"],
        mono: ['"JetBrains Mono"', '"SFMono-Regular"', '"Consolas"', "monospace"],
      },
    },
  },
  plugins: [],
};

export default config;
