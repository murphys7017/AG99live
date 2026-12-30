import { motionBuildId } from "./scripts/motion-build-id";
import path from "node:path";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  define: { __MOTION_BUILD_ID__: JSON.stringify(motionBuildId(__dirname)) },
  plugins: [vue()],
  resolve: {
    // babylon-mmd is intentionally kept out of dependency optimization so its
    // wasm-bindgen assets keep their relative paths. Dedupe Babylon Core at
    // the same time, otherwise babylon-mmd and the app get separate
    // ShaderStore instances and the MMD shader loader falls back to a
    // non-existent .fx URL.
    dedupe: ["@babylonjs/core"],
    alias: {
      "@": path.resolve(__dirname, "./src"),
      "@framework": path.resolve(
        __dirname,
        "./src/live2d/WebSDK/Framework/src",
      ),
      "@cubismsdksamples": path.resolve(__dirname, "./src/live2d/WebSDK/src"),
    },
  },
  optimizeDeps: {
    // Keep babylon-mmd's wasm-bindgen loader next to index_bg.wasm in
    // development. Moving it under .vite/deps breaks its relative URL.
    exclude: ["@babylonjs/core", "babylon-mmd"],
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
  },
});
