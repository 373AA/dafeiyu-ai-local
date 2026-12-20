# -*- coding: utf-8 -*-
"""资料库来源同步 CLI（薄封装 dfy_library.sync_sources）。

用法：
  G:\\dafeiyu_v2\\venv\\Scripts\\python.exe G:\\dafeiyu_v2\\tools\\lib_sync.py [--dry-run] [--vec] [--status]
清单：G:\\dafeiyu_v2\\data\\library_sources.json
"""
import json
import os
import sys

SRC = r"E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local"
os.environ.setdefault("DFY_DATA_DIR", r"G:\dafeiyu_v2\data")
sys.path.insert(0, SRC)

import dfy_library as L  # noqa: E402


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    dry = "--dry-run" in sys.argv
    vec = "--vec" in sys.argv
    if "--status" in sys.argv:
        st = L.sources_status()
        print(json.dumps({k: v for k, v in st.items() if k != "items"}, ensure_ascii=False))
        for it in st.get("items", []):
            if it.get("status") != "in_sync":
                print(" ", it.get("status"), it.get("rel"), it.get("src_size"), "->", it.get("lib_size"))
        return
    r = L.sync_sources(dry_run=dry, with_vec=vec)
    print(json.dumps({k: v for k, v in r.items() if k != "actions"}, ensure_ascii=False))
    for a in r.get("actions", []):
        print(" ", a.get("action"), a.get("rel"), a.get("bytes") or a.get("src_size") or "", a.get("error") or "")
    if not dry and r.get("sync") is not None:
        s = r["sync"]
        print("sync:", json.dumps(s, ensure_ascii=False))
        if s.get("low_conf"):
            print("低置信拒入:", s.get("low_conf"))
        conf = L.confidence_summary()
        print("置信度:", json.dumps(conf, ensure_ascii=False)[:1200])


if __name__ == "__main__":
    main()