import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/**
 * The daemon serves the built console from the same origin, so production needs
 * no proxy. In dev, Vite proxies /api to the loopback daemon and therefore the
 * browser never needs CORS.
 */
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:7890",
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    sourcemap: false,
    target: "es2020",
  },
});
