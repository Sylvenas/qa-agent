#!/usr/bin/env python3
"""给 AI 用的小工具。在项目目录里跑：

  python3 ~/.claude/skills/qa-agent/scripts/qa.py env        打印 JSON：引擎和项目的路径、测试环境地址、登录核对（identity）、造数配置。
                                                            网页用例用 web.py 开会话、每步取证（executors/playwright/README.md），不用自己贴这份
  python3 ~/.claude/skills/qa-agent/scripts/qa.py run-id     领一个新的运行编号（YYYYMMDD-NN-<个人标识>），建好 runs/<编号>/ 并打印
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_common  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["env", "run-id"])
    a = ap.parse_args()
    qa = qa_common.project()
    cfg = qa_common.config(qa)
    if a.cmd == "env":
        dc = qa_common.data_conf(cfg)
        print(json.dumps({
            "engine": str(qa_common.ENGINE),
            "project": str(qa),
            "format": cfg.get("format"),
            "web": ((cfg.get("env") or {}).get("web") or "").rstrip("/"),
            "identity": cfg.get("identity"),
            "login": cfg.get("login"),
            "python": sys.executable,
            "defaultRole": (cfg.get("defaults") or {}).get("role"),
            "user": qa_common.user_tag(qa),
            "executor": qa_common.web_executor(cfg),
            "hosts": qa_common.env_hosts(cfg),
            "data": {"prefix": dc["prefix"], "adapter": str((qa / dc["adapter"]).resolve()) if dc["adapter"] else None, "kinds": dc["kinds"]},
            "targets": cfg.get("targets") or {},
        }, ensure_ascii=False, indent=2))
    else:
        runs = qa / (cfg.get("runs_dir") or "runs")
        rid = qa_common.new_run_id(qa, runs)
        (runs / rid).mkdir(parents=True)
        print(rid)

if __name__ == "__main__":
    main()
