// vite.config.ts - builds the Control Room.
//   npm run dev         work on the page; /api goes to the running bank (uv run hawk live)
//   npm run build       web/dist, served by the Control API at http://localhost:8070
//   npm run build:demo  web/dist-demo, the public version: no backend. A small bank runs in the browser (src/sim.ts); public/recording.json is a real run
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig(({ mode }) => ({
  base: "./", // Relative paths, so the demo works from any folder of any host.
  // The plugin that understands React.
  plugins: [react()],
  // The recording belongs only in the demo; the live page does not need it.
  publicDir: mode === "demo" ? "public" : false,
  // During development, calls to /api go to the Python program.
  server: { proxy: { "/api": "http://127.0.0.1:8070" } },
}));
