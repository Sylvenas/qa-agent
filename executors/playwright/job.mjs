// qa-agent：Python 脚本（replay.py、data.py、api.py、doctor.py）把一份作业交给 Playwright 执行。一般不直接用。
//
//   node job.mjs <作业文件.json>
//
// 作业文件：{ module: "<模块的绝对路径>", call: "<导出的函数名>", job: { …给函数的参数… } }
// job 里要有 project、engine、python、identity、login（qa.py env 的那几项），可选 role、base（打开哪个域名）、device。
// 调用 module[call](job, host)：host 有 taskSpace(名字, { role, origin, device })、listTaskSpaces()、profiles()，
// 和 ego 的用法一样（见 host.mjs）。结果打印成一行 QA_RESULT <JSON>。

import fs from "node:fs";
import { pathToFileURL } from "node:url";
import { launch, host as makeHost } from "./host.mjs";

const file = process.argv[2];
if (!file) {
  console.error("用法：node job.mjs <作业文件.json>");
  process.exit(2);
}
const { module, call, job } = JSON.parse(fs.readFileSync(file, "utf8"));
const browser = await launch();
const h = makeHost(browser, { project: job.project, engine: job.engine, python: job.python, identity: job.identity, login: job.login, web: job.base },
  { role: job.role, origin: job.base, device: job.device ?? null });
let res;
try {
  const mod = await import(pathToFileURL(module).href);
  if (typeof mod[call] !== "function") throw new Error(`${module} 没有导出 ${call}()`);
  res = await mod[call](job, h);
} catch (e) {
  res = { ok: false, verdict: "error", error: e.message, detail: e.message };
} finally {
  await h.closeAll().catch(() => {});
  await browser.close().catch(() => {});
}
console.log("QA_RESULT " + JSON.stringify(res));
