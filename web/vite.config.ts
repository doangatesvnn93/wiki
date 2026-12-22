import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // Lúc phát triển, API chạy riêng ở cổng 8000.
  server: { port: 5173, proxy: { "/api": "http://localhost:8000" } },
});
