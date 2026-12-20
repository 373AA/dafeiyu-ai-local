# -*- coding: utf-8 -*-
"""SimHash 近重复检测（类脑四期 P1）：语序变化/小改动也能认出「同一句」。

bigram Jaccard 对语序敏感（「先备份再改」vs「改前先备份」相似度很低），
SimHash（Charikar 2002）把文本压成 64 位指纹，汉明距离 ≤ 阈值即近重复。
纯标准库（hashlib.blake2b 取 8 字节）。
"""
import hashlib
import re

_STRIP = re.compile(r"[\s，。,.!！?？、;；:：\"'“”‘’（）()\[\]【】「」《》<>\-—_]+")


def _tokens(text):
    s = _STRIP.sub("", str(text or "").lower())
    if len(s) < 2:
        return [s] if s else []
    return [s[i:i + 2] for i in range(len(s) - 1)]


def _h64(tok):
    return int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")


def simhash(text):
    """返回 64 位整数指纹；空文本返回 0。"""
    toks = _tokens(text)
    if not toks:
        return 0
    v = [0] * 64
    for t in toks:
        h = _h64(t)
        for b in range(64):
            v[b] += 1 if (h >> b) & 1 else -1
    out = 0
    for b in range(64):
        if v[b] > 0:
            out |= (1 << b)
    return out


def hamming(a, b):
    return bin((int(a) ^ int(b)) & ((1 << 64) - 1)).count("1")


def distance(text_a, text_b):
    """两段文本的 SimHash 汉明距离（0~64），空文本返回 64。"""
    ha, hb = simhash(text_a), simhash(text_b)
    if not ha or not hb:
        return 64
    return hamming(ha, hb)


def near_dup(text_a, text_b, max_hamming=6):
    """汉明距离 <= max_hamming 视为近重复。"""
    try:
        ha, hb = simhash(text_a), simhash(text_b)
        if not ha or not hb:
            return False
        return hamming(ha, hb) <= int(max_hamming)
    except Exception:
        return False


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    try:
        a = "长任务先备份文件再修改，改完核对行数再重启服务"
        b = "先备份文件再修改长任务，改完核对行数再重启服务"
        c = "今天下午广州天气晴朗，适合去公园散步"
        d = "今天下午广州天气晴朗，适合去公园散步。"
        chk("reordered sentence near dup", near_dup(a, b, 10) is True and distance(a, b) <= 10, distance(a, b))
        chk("different topic not dup", near_dup(a, c, 6) is False, distance(a, c))
        chk("punctuation-only change very close", distance(c, d) <= 4, distance(c, d))
        chk("deterministic", simhash(a) == simhash(a))
        chk("empty safe", simhash("") == 0 and near_dup("", a) is False)
        chk("hamming math", hamming(0, 1) == 1 and hamming(0, 0) == 0)
    except Exception as e:
        chk("no exception", False, repr(e))
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_minhash.py --selftest")