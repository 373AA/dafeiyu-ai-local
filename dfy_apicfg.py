# -*- coding: utf-8 -*-
"""用户端 API 记忆：key / 模型只存一份，放用户数据目录。

以前的毛病：百炼 key 在 search_config.json 里写了两遍（rewrite + embed），
截图转述又单独读一次。源码换目录、重装、给别人拷一份，都得重填；
而且明文 key 跟着源码走，容易误提交。

现在统一收到 <DFY_DATA_DIR>/api_config.json：
  * 用户填一次（或脚本写一次），之后改写 / 向量 / 截图转述都认这份
  * 程序每次现读，改完不用重启
  * 读不到就返回空，调用方各自退化成「没有这个能力」，不抛异常

优先级：search_config.json 里显式写了 key 就用它（老配置照样生效），
没写才回落到这里——所以这个文件是「默认值」，不是「覆盖」。
"""
import json
import os
import time

DEFAULTS = {
    "provider": "dashscope",
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key": "",
    "text_model": "qwen3-vl-plus",      # Query 改写
    "embed_model": "text-embedding-v4",  # 语义重排
    "vision_model": "qwen3-vl-plus",     # 截图转述
    "updated": "",
}


def _data_dir():
    return os.environ.get("DFY_DATA_DIR") or r"G:\dafeiyu_v2\data"


def path():
    return os.path.join(_data_dir(), "api_config.json")


def get():
    """读用户端配置，缺的字段用默认值补齐。"""
    c = dict(DEFAULTS)
    try:
        with open(path(), "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        if isinstance(d, dict):
            c.update(d)
    except Exception:
        pass
    return c


def save(patch, path_override=None):
    """写用户端配置。

    空 api_key 视为「不修改」——前端换渠道时会把 Key 框清空，
    照写就会把已存的 Key 抹掉，下次请求 401 更难查（和 api_base 一个规矩）。
    先写 .tmp 再 replace，避免断电/崩溃留下半个 JSON。
    """
    c = get()
    for k, v in (patch or {}).items():
        if k not in DEFAULTS or v is None:
            continue
        if k == "api_key" and not str(v).strip():
            continue
        c[k] = v
    c["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    p = path_override or path()
    d = os.path.dirname(p)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)
    return c


def key():
    return str(get().get("api_key") or "").strip()


def base_url():
    return str(get().get("base_url") or DEFAULTS["base_url"]).strip().rstrip("/")


def masked():
    """给界面看的版本：key 只留长度和头尾，不回显全文。"""
    c = get()
    k = str(c.get("api_key") or "")
    c["api_key"] = ("%s…%s（%d 位）" % (k[:6], k[-4:], len(k))) if k else ""
    c["has_key"] = bool(k)
    c["path"] = path()
    return c


def _selftest():
    """离线自检：默认值补齐 / 保存原子写 / 空 key 不覆盖 / 未知键忽略 / masked 脱敏 / path_override。临时 DFY_DATA_DIR。"""
    import shutil
    import tempfile
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    old = os.environ.get("DFY_DATA_DIR")
    tmp = tempfile.mkdtemp(prefix="dfy_apicfg_selftest_")
    try:
        os.environ["DFY_DATA_DIR"] = tmp
        chk("path under tmp", path() == os.path.join(os.path.abspath(tmp), "api_config.json"), path())
        g = get()
        chk("defaults filled", g.get("provider") == "dashscope" and g.get("api_key") == ""
            and g.get("text_model") == DEFAULTS["text_model"], g)
        chk("empty defaults", key() == "" and base_url() == DEFAULTS["base_url"].rstrip("/") and masked()["has_key"] is False)

        c = save({"api_key": "test-key-123456", "text_model": "m1", "bogus": 1, "provider": None})
        chk("save persists known, ignores unknown/None", c.get("text_model") == "m1" and c.get("provider") == "dashscope"
            and "bogus" not in c and os.path.exists(path()), c)
        chk("get reads back & key/base_url", get().get("api_key") == "test-key-123456"
            and key() == "test-key-123456" and get().get("text_model") == "m1")
        c2 = save({"api_key": "   ", "text_model": "m2", "base_url": "https://x.example/v1/"})
        chk("blank key does not erase stored key", c2.get("api_key") == "test-key-123456"
            and c2.get("text_model") == "m2", c2)
        chk("base_url strips trailing slash", base_url() == "https://x.example/v1", base_url())
        mk = masked()
        chk("masked hides raw key", mk["has_key"] is True and "test-key-123456" not in json.dumps(mk, ensure_ascii=False)
            and "test-k…3456（15 位）" == mk["api_key"] and mk["path"] == path(), mk.get("api_key"))
        chk("no leftover .tmp", not os.path.exists(path() + ".tmp"))

        other = os.path.join(tmp, "other", "api_config.json")
        save({"api_key": "other-key-999999"}, path_override=other)
        chk("path_override writes elsewhere only", os.path.exists(other) and key() == "test-key-123456",
            (os.path.exists(other), key()))
        with open(path(), "w", encoding="utf-8") as f:
            f.write("{broken")
        chk("corrupted file falls back to defaults", key() == "" and get().get("provider") == "dashscope")
    finally:
        if old is None:
            os.environ.pop("DFY_DATA_DIR", None)
        else:
            os.environ["DFY_DATA_DIR"] = old
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_apicfg.py --selftest")