# -*- coding: utf-8 -*-
"""工具执行审计：只记录，不拦截。

为什么只有记录
--------------
审批策略（`tools_policy.json`）已经是"要么放行要么拒绝"的开关，没有中间态；
再插一道拦截只会让 agent 循环停在等人点确认上。所以这里只做一件事：
把每一次工具调用（谁发起、什么参数、跑多久、成没成、返回多少字）追加进日线 JSONL，
事后能复盘"它到底动过什么"，而不改变任何执行结果。

落在哪
------
    <DFY_DATA_DIR>/logs/tool-audit-YYYY-MM-DD.jsonl

一行一个 JSON，方便 `jq` / Excel / 自己的小脚本读。关掉：`DFY_AUDIT=0`。

设计约束
--------
1. 绝不影响工具执行：写盘失败、目录没权限、磁盘满，全部吞掉，只记一行到 stderr。
2 **不落敏感值**：参数里 key/token/password/secret 这类字段只记长度，代码类超长内容只记首行。
3. 不引入依赖，纯标准库。
"""
import atexit
import datetime
import json
import os
import shutil
import sys
import threading

_LOCK = threading.Lock()
_MAX_ARG_LEN = 500          # 单个参数的落盘上限
_SENSITIVE = ("key", "token", "password", "passwd", "secret", "cookie", "authorization")

# ---- 写句柄复用（第七十二块） ----
# 每记一条就 open/close 一次，在工具密集调用的回合里是纯浪费；而且跨天那一刻
# 文件已经换了、旧句柄还开着的话，最后几行会写进昨天。
_FH = None                  # 当前打开的日志文件对象
_FH_DAY = None              # 它对应哪一天
_PRUNED = False             # 保留期清理只在进程内第一次打开时跑一次


def _data_dir():
    d = os.environ.get("DFY_DATA_DIR")
    if not d:
        here = os.path.dirname(os.path.abspath(__file__))
        d = os.path.join(os.path.dirname(here), "data")
    return d


def log_dir():
    d = os.path.join(_data_dir(), "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def log_path(day=None):
    day = day or datetime.date.today().strftime("%Y-%m-%d")
    return os.path.join(log_dir(), "tool-audit-%s.jsonl" % day)


def enabled():
    return str(os.environ.get("DFY_AUDIT", "1")) not in ("0", "false", "False", "off")


def keep_days():
    """保留天数，0 = 不清理（默认）。清理也只搬不删，见 prune()。"""
    try:
        return max(0, int(os.environ.get("DFY_AUDIT_KEEP_DAYS", "0") or 0))
    except (TypeError, ValueError):
        return 0


def _close():
    """关掉当前句柄。跨天、写失败、进程退出都走这里。"""
    global _FH, _FH_DAY
    try:
        if _FH is not None:
            _FH.flush()
            _FH.close()
    except Exception:
        pass
    _FH = None
    _FH_DAY = None


atexit.register(_close)


def _fh_for(day):
    """拿当天的写句柄；同一天复用，跨天换文件。调用方必须持有 _LOCK。"""
    global _FH, _FH_DAY, _PRUNED
    if _FH is not None and _FH_DAY == day and not _FH.closed:
        return _FH
    _close()
    if not _PRUNED:
        _PRUNED = True
        try:
            prune(keep_days())
        except Exception:
            pass
    _FH = open(log_path(day), "a", encoding="utf-8", buffering=1)   # 行缓冲：崩也只丢一行
    _FH_DAY = day
    return _FH


def prune(days=None):
    """把超过 days 天的日志搬出 logs 根目录，**不硬删**。

    优先丢回收站（装了 send2trash 时）；没有就移到 logs/expired/，人还能翻。
    days<=0 直接返回，什么都不做——默认就是这个状态。
    """
    d = int(days or 0)
    if d <= 0:
        return {"moved": [], "days": 0}
    root = log_dir()
    cut = datetime.date.today() - datetime.timedelta(days=d)
    moved, keep = [], []
    try:
        names = os.listdir(root)
    except Exception:
        return {"moved": moved, "days": d}
    for n in names:
        if not (n.startswith("tool-audit-") and n.endswith(".jsonl")):
            continue
        day_s = n[len("tool-audit-"):-len(".jsonl")]
        try:
            day = datetime.datetime.strptime(day_s, "%Y-%m-%d").date()
        except ValueError:
            continue                      # 名字不合规的不动它
        if day >= cut:
            keep.append(n)
            continue
        src = os.path.join(root, n)
        try:
            try:
                from send2trash import send2trash   # 有就用回收站
                send2trash(src)
            except Exception:
                dst_dir = os.path.join(root, "expired")
                os.makedirs(dst_dir, exist_ok=True)
                shutil.move(src, os.path.join(dst_dir, n))
            moved.append(n)
        except Exception:
            pass
    return {"moved": moved, "days": d}


def _clip(v, n=_MAX_ARG_LEN):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    if len(s) > n:
        return s[:n] + "…(%d 字)" % len(s)
    return s


def clean_args(args):
    """参数脱敏：敏感字段只留长度；长文本只留首行，避免把整段代码抄进日志。"""
    out = {}
    if not isinstance(args, dict):
        return {"_raw": _clip(args)}
    for k, v in args.items():
        lk = str(k).lower()
        if any(w in lk for w in _SENSITIVE):
            out[k] = "<%d 字，已省略>" % len(str(v))
        elif isinstance(v, str) and ("\n" in v or len(v) > 200):
            first = v.strip().split("\n")[0]
            out[k] = _clip(first, 120) + ("（共 %d 行 / %d 字）" % (v.count("\n") + 1, len(v)))
        else:
            out[k] = _clip(v)
    return out


def record(name, args=None, ok=True, ms=0, source="agent", error="",
           content_chars=0, extra=None, policy=None):
    """记一条。永远返回 None，永远不抛。

    policy：策略层这次的痕迹（版本、命中的规则、补了哪些默认参数），
    跟 extra 分开存，免得复盘时把"为什么这么调"和"按哪条规则判的"搅在一起。
    """
    if not enabled():
        return
    try:
        row = {
            "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "tool": str(name or ""),
            "src": source,
            "ok": bool(ok),
            "ms": int(ms or 0),
            "chars": int(content_chars or 0),
            "args": clean_args(args or {}),
        }
        if error:
            row["error"] = _clip(error, 300)
        if extra:
            row["extra"] = extra
        if policy:
            row["p"] = policy
        line = json.dumps(row, ensure_ascii=False)
        day = datetime.date.today().strftime("%Y-%m-%d")
        with _LOCK:
            f = _fh_for(day)
            f.write(line + "\n")
    except Exception as e:                       # 审计坏了也不许影响干活
        try:
            _close()                             # 句柄可能已坏，下次重开
        except Exception:
            pass
        try:
            sys.stderr.write("[audit] 写入失败：%r\n" % (e,))
        except Exception:
            pass


def tail(n=50, day=None):
    """读最近 n 条，给界面/调试用。文件不存在返回空列表。"""
    n = max(1, min(500, int(n or 50)))
    p = log_path(day)
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()[-n:]
    except Exception:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def stats(day=None, limit=0):
    """按工具聚合：调了几次、失败几次、总耗时、成功/失败各花了多少毫秒。

    limit<=0（默认）= 全量扫描，逐行流式读，不把整天的日志读进内存。
    以前固定 tail(500)，一天超过 500 条，「今天调了几次」就开始少算——
    面板越忙越不准，正好是最需要看准的时候。
    """
    n = 0
    if limit:
        try:
            n = max(1, min(50000, int(limit)))
        except (TypeError, ValueError):
            n = 500
    d = {}
    p = log_path(day)
    if not os.path.exists(p):
        return d
    lines = []
    try:
        with open(p, "r", encoding="utf-8", errors="ignore") as f:
            if n:
                import collections
                lines = list(collections.deque(f, maxlen=n))
            else:
                lines = f
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                k = r.get("tool") or "?"
                s = d.setdefault(k, {"calls": 0, "fail": 0, "ms": 0, "chars": 0,
                                     "ok_ms": 0, "fail_ms": 0})
                ms = int(r.get("ms") or 0)
                s["calls"] += 1
                s["ms"] += ms
                s["chars"] += int(r.get("chars") or 0)
                if r.get("ok"):
                    s["ok_ms"] += ms
                else:
                    s["fail"] += 1
                    s["fail_ms"] += ms
    except Exception:
        pass
    return d


def totals(day=None):
    """全量扫一遍，只回总数与失败数，给面板标题用。"""
    d = stats(day)
    calls = sum(x["calls"] for x in d.values())
    fail = sum(x["fail"] for x in d.values())
    return {"calls": calls, "fail": fail, "tools": len(d)}