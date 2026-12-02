import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// VITE_BASE is set by the GitHub Pages workflow ("/<repo>/"); the Docker build serves from "/".
export default defineConfig({
  base: process.env.VITE_BASE ?? "/",
  plugins: [react()],
  server: { proxy: { "/api": "http://localhost:8000" } },
  build: {
    chunkSizeWarningLimit: 2500,
    rollupOptions: {
      output: { manualChunks: { map: ["maplibre-gl", "react-map-gl"], deck: ["@deck.gl/core", "@deck.gl/layers", "@deck.gl/react"] } },
    },
  },
  test: { environment: "node" },
});
