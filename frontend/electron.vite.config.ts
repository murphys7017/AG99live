import { motionBuildId } from "./scripts/motion-build-id";
import path from "node:path";
import { defineConfig, externalizeDepsPlugin } from "electron-vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  main: {
    plugins: [externalizeDepsPlugin()],
    build: {
      outDir: "out/main",
      rollupOptions: {
        input: path.resolve(__dirname, "electron/main/index.ts"),
        output: {
          format: "cjs",
          entryFileNames: "index.cjs",
        },
      },
    },
  },
  preload: {
    plugins: [externalizeDepsPlugin()],
    build: {
      outDir: "out/preload",
      rollupOptions: {
        input: path.resolve(__dirname, "electron/preload/index.ts"),
        output: {
          format: "cjs",
          entryFileNames: "index.cjs",
        },
      },
    },
  },
  renderer: {
    define: { __MOTION_BUILD_ID__: JSON.stringify(motionBuildId(__dirname)) },
    resolve: {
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
      // Electron development. The optimized path otherwise receives HTML.
      exclude: ["babylon-mmd"],
    },
    plugins: [vue()],
    root: ".",
    publicDir: "public",
    build: {
      outDir: "out/renderer",
      rollupOptions: {
        input: path.resolve(__dirname, "index.html"),
      },
    },
    server: {
      host: "127.0.0.1",
      port: 5173,
    },
  },
});
