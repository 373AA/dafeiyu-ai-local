# -*- coding: utf-8 -*-
"""把资料库 pending 向量补完（CLI，跑完退出）。"""
import json
import os
import sys
import time

SRC = r"E:\doubaozhuangyong\dafeiyu\src\dafeiyu-ai-local"
os.environ.setdefault("DFY_DATA_DIR", r"G:\dafeiyu_v2\data")
sys.path.insert(0, SRC)

import dfy_library as L  # noqa: E402


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    t0 = time.time()
    rounds = 0
    while rounds < 2000:
        st = L.index_status()
        pending = int(st.get("pending_vec") or 0)
        if pending <= 0:
            break
        if not L.embed_available(0.4, fresh=True):
            print("8082 不可用，停；pending=%d" % pending)
            break
        r = L.embed_pending(limit=64, time_budget=20.0)
        rounds += 1
        if not r.get("embedded"):
            if not r.get("available"):
                print("embed 失败，停；pending=%d" % pending)
                break
            time.sleep(0.2)
        if rounds % 5 == 0:
            print("round %d pending %d elapsed %.1fs" % (rounds, r.get("pending"), time.time() - t0), flush=True)
    st = L.index_status()
    print(json.dumps({"rounds": rounds, "elapsed_s": round(time.time() - t0, 1),
                      "chunks": st.get("chunks"), "vecs": st.get("vecs"),
                      "pending_vec": st.get("pending_vec"), "mode": st.get("mode")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()