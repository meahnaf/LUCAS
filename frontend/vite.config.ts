import react from "@vitejs/plugin-react";
import tailwindcss from "tailwindcss";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  css: {
    postcss: { plugins: [tailwindcss({ content: ["./index.html", "./src/**/*.{ts,tsx}"] })] },
  },
  // Match the production gateway so the browser always uses same-origin /api URLs.
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
  build: {
    assetsDir: "static",
    // Keep the shared runtime cached across changes to either view.
    rollupOptions: {
      output: { manualChunks: { react: ["react", "react-dom", "react-router-dom"] } },
    },
  },
});
