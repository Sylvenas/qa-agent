// qa-agent：录制里「是不是这个请求」的判定，回放（executors/playwright/net.mjs）和离线检查（tests/corpus_eval.mjs）共用。
//
//   { method: "POST", path: "/api/groups/add/" }                     // 精确：方法相同、地址的路径部分（不含域名和 ? 后面）完全相同
//   "/tax_group/add/"                                                // 片段：地址里含这一段就算（老录制的写法；会认成同前缀的别的接口）
//
// promote 生成的都用精确写法。片段写法只在「没发过某类请求」（net.find(m, "/delete/") 应为空）这种越宽越严的地方用。

export const pathOf = (url) => String(url || "").replace(/^https?:\/\/[^/]+/, "").split("?")[0].split("#")[0];

export function reqMatch(r, spec) {
  if (typeof spec === "string") return String(r.url || "").includes(spec);
  if (!spec || typeof spec !== "object" || !spec.path) throw new Error(`请求要写成 { method, path } 或地址片段，拿到的是 ${JSON.stringify(spec)}`);
  if (spec.method && String(r.method || "GET").toUpperCase() !== String(spec.method).toUpperCase()) return false;
  return pathOf(r.url) === spec.path;
}

export const reqName = (spec) => (typeof spec === "string" ? spec : `${spec?.method ? spec.method + " " : ""}${spec?.path}`);
