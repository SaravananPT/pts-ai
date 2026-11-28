import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// base: "./" -> relative asset paths so the build works from file://, any
// subpath, or GitHub Pages without extra config.
export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
});
