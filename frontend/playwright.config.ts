import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "./e2e", testMatch: "*.spec.ts", workers: 1, timeout: 120_000, expect: { timeout: 20_000 }, reporter: [["list"]],
  use: { baseURL: process.env.BASE_URL ?? "http://localhost:8411", channel: "chrome", viewport: { width: 1440, height: 960 }, screenshot: "only-on-failure" },
});
