import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

/** The SSD Studio backend (`ssd-studio --dev`). Override with `SSD_STUDIO_URL`. */
const BACKEND_URL = process.env.SSD_STUDIO_URL ?? "http://127.0.0.1:8765";
const backend = new URL(BACKEND_URL);

/** `@agent-loom/chat-ui` is consumed as TypeScript source from the sibling repository. */
const AGENT_LOOM_FRONTEND = fileURLToPath(new URL("../../agent-loom/frontend", import.meta.url));

// Keep the browser's Host and Origin (`changeOrigin: false`): the backend validates both together
// with the session cookie (architecture.md §4.1). `ws: true` forwards the terminal/event sockets.
const backendProxy = { target: BACKEND_URL, changeOrigin: false, ws: true } as const;

export default defineConfig({
  define: {
    "import.meta.env.VITE_SSD_STUDIO_BACKEND_PORT": JSON.stringify(
      process.env.NODE_ENV === "development" ? backend.port || (backend.protocol === "https:" ? "443" : "80") : "",
    ),
  },
  // The backend serves `dist/` at `/`; relative asset URLs keep the bundle location-independent.
  base: "./",
  plugins: [react()],
  resolve: {
    // chat-ui resolves from its real path, next to agent-loom's own node_modules. Force a single
    // React copy (two copies break hooks).
    dedupe: ["react", "react-dom"],
  },
  server: {
    // Loopback only: the dev server forwards to a backend that can open shells.
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    headers: { "X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'; frame-src 'none'" },
    fs: { allow: [".", AGENT_LOOM_FRONTEND] },
    proxy: {
      "/api": backendProxy,
      "/agent": backendProxy,
      "/dev-agent": backendProxy,
      "/excel-agent": backendProxy,
      "/db-agent": backendProxy,
      "/_studio": backendProxy,
    },
  },
  // No `preview` config: the backend only admits its own origin and the dev server's (5173), so a
  // `vite preview` origin would be rejected. Check a production build through the backend itself.
  build: {
    outDir: "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 900,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            { name: "react-runtime", test: /[/\\]node_modules[/\\](?:react|react-dom|scheduler)[/\\]/ },
            { name: "xterm", test: /[/\\]node_modules[/\\]@xterm[/\\]/ },
          ],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
    css: false,
  },
});
