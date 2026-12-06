// qa-agent：回放 Playwright 录制用的 Playwright Test 配置。由 scripts/replay.py 调用（环境变量 QA_JOB 指向作业文件），不要直接跑。
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const here = path.dirname(fileURLToPath(import.meta.url));
const job = JSON.parse(fs.readFileSync(process.env.QA_JOB, "utf8"));
export default defineConfig({
  testDir: here,
  testMatch: "replay.spec.mjs",
  outputDir: path.join(job.runDir, ".pw", job.testId),
  timeout: job.timeoutMs,
  expect: { timeout: 8000 },
  retries: 0, // 重跑由 replay.py 管（区分 flaky）
  workers: 1,
  reporter: [["list"]],
  use: { headless: process.env.QA_HEADED !== "1", actionTimeout: 10000, navigationTimeout: 60000 },
});
