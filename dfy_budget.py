# -*- coding: utf-8 -*-
"""自适应推理预算（dfy_budget）—— 按请求难度的启发式分档，零成本、可解释（类脑三期）。

为什么需要：工作区请求走 11437 中转 → Basalt(8090)，原来所有请求都吃服务端默认的
思考预算（实测 auto 会给到 6k 量级），一句「你好」也长考；反过来超长任务又可能不够。

做法：只看最后一条 user 文本（+ 是否带 tools）：
  - 寒暄/确认短句（≤24 字、无复杂词、命中简单句式）        → low
  - 命中复杂关键词且够长 / 很长 / 带工具且长且命中复杂词    → high
  - 其余够长 / 带工具 / 命中复杂词                          → medium
  - 其它                                                    → low
返回 {"level","effort","budget_tokens","chars","hits","why"}；
预算默认 low=512 / medium=2048 / high=6144，可由 sampling.json 的三档覆盖。

只被 dfy_sampling_proxy._patch 调用；不是模型判定，纯启发式（推断：能挡住寒暄长考、
给复杂任务留足预算，但不保证每题都正好）。
"""
import re
import sys

DEFAULT_LEVELS = {"low": 512, "medium": 2048, "high": 6144}

SIMPLE_RE = re.compile(
    r"^(你好|您好|在吗|嗨|哈喽|早上好|晚上好|早安|晚安|hi|hello|hey|谢谢|感谢|多谢|好的|行|嗯+|哦+|收到|继续|确认|是的|对|可以|行吧|ok|okay|辛苦了)[!！。.~～？?\s]*$",
    re.I,
)

# 复杂关键词：命中任意一个且语句不是极短，就认为值得多给思考预算
COMPLEX_KW = (
    "代码", "函数", "脚本", "重构", "调试", "报错", "异常", "堆栈", "traceback", "bug",
    "算法", "证明", "推导", "公式", "数学", "计算", "求解",
    "设计", "架构", "方案", "分析", "对比", "评估", "为什么", "原理", "机制", "规划", "优化",
    "正则", "sql", "api", "多步", "流程", "排查", "部署", "配置", "测试", "修复", "实现",
    "写一个", "生成", "改造", "迁移", "编写",
    "debug", "refactor", "plan", "design", "analyze", "implement", "optimi", "architecture",
)


def _text_of(content):
    """把 OpenAI / Ollama 风格的 content 统一成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                t = p.get("text")
                if t is None and isinstance(p.get("content"), str):
                    t = p.get("content")
                if isinstance(t, str):
                    parts.append(t)
        return "\n".join(parts)
    return ""


def _last_user_text(messages):
    try:
        for m in reversed(messages or []):
            if isinstance(m, dict) and str(m.get("role") or "").lower() == "user":
                return _text_of(m.get("content")).strip()
    except Exception:
        pass
    return ""


def _clean_levels(levels):
    out = dict(DEFAULT_LEVELS)
    if isinstance(levels, dict):
        for k in ("low", "medium", "high"):
            try:
                if levels.get(k) is not None:
                    out[k] = max(128, min(32768, int(levels[k])))
            except Exception:
                pass
    return out


def estimate(messages, tools=None, levels=None):
    """返回难度档与预算（永不打异常）。"""
    try:
        lv = _clean_levels(levels)
        txt = _last_user_text(messages)
        L = len(txt)
        tools_on = bool(tools)
        if not txt:
            lvl, why = ("medium" if tools_on else "low"), "no_user_text"
        else:
            low_txt = txt.lower()
            hits = sum(1 for k in COMPLEX_KW if k in low_txt)
            simple = bool(L <= 24 and hits == 0 and SIMPLE_RE.match(txt))
            if simple:
                lvl, why = "low", "greeting_or_ack"
            elif (hits >= 1 and L >= 6) or L >= 120 or (tools_on and hits >= 1 and L >= 24) or (tools_on and L >= 200):
                lvl, why = "high", "complex_or_long"
            elif L >= 40 or hits >= 1 or tools_on:
                lvl, why = "medium", "normal"
            else:
                lvl, why = "low", "short"
        return {"level": lvl, "effort": lvl, "budget_tokens": int(lv[lvl]),
                "chars": L, "hits": (sum(1 for k in COMPLEX_KW if k in txt.lower()) if txt else 0), "why": why,
                "levels": lv}
    except Exception:
        return {"level": "medium", "effort": "medium", "budget_tokens": 2048, "chars": 0, "hits": 0,
                "why": "error_fallback", "levels": dict(DEFAULT_LEVELS)}


def route_model(default_model, level, routes):
    """难度感知模型路由（类脑四期 P1）：routes 形如 {"enabled":true,"low":"快模型","high":"强模型"}。

    仅当 enabled 且该档位配了非空模型 id 时才替换；其它档位/关闭/异常一律原样返回默认模型。
    """
    try:
        if not isinstance(routes, dict) or not routes.get("enabled"):
            return default_model
        cand = routes.get(str(level or "").lower())
        if isinstance(cand, str) and cand.strip():
            return cand.strip()
    except Exception:
        pass
    return default_model


def _selftest():
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else ("  << " + str(detail)[:200])))
        if not cond:
            ok = False

    def est(text, tools=None, levels=None):
        return estimate([{"role": "user", "content": text}], tools=tools, levels=levels)

    r = est("你好")
    chk("greeting -> low", r["level"] == "low" and r["budget_tokens"] == 512, r)
    chk("thanks -> low", est("谢谢！")["level"] == "low")
    chk("ack with tools -> low", est("继续", tools=[{"type": "function"}])["level"] == "low")
    r = est("帮我把这段 Python 代码重构一下，顺便排查报错")
    chk("complex code -> high", r["level"] == "high" and r["budget_tokens"] == 6144 and r["hits"] >= 2, r)
    r = est("今天天气不错，我打算下午去公园散步，顺便买点水果回来，晚上简单做顿饭吃，你觉得怎么样")
    chk("plain long (~40+) -> medium", r["level"] == "medium" and r["budget_tokens"] == 2048, r)
    r = est("把昨天的文件按日期归类到对应文件夹")
    chk("tool request short -> medium", est("看看这个", tools=[{}])["level"] == "medium")
    r = est("请分析一下这个方案的架构和优化点")
    chk("complex reasoning -> high", r["level"] == "high", r)
    r = est("你好", levels={"low": 300, "medium": 1000, "high": 5000})
    chk("levels override", r["budget_tokens"] == 300, r)
    # 多段 content
    r = estimate([{"role": "user", "content": [{"type": "text", "text": "请证明这个公式"}]}])
    chk("multimodal parts text", r["level"] == "high", r)
    r = estimate([])
    chk("empty -> low", r["level"] == "low" and r["why"] == "no_user_text", r)
    # 类脑四期 P1：难度感知模型路由（opt-in）
    routes = {"enabled": True, "low": "glm-flash", "high": "glm-pro"}
    chk("route_model low/high mapped", route_model("default-m", "low", routes) == "glm-flash"
        and route_model("default-m", "high", routes) == "glm-pro", route_model("default-m", "high", routes))
    chk("route_model medium falls back", route_model("default-m", "medium", routes) == "default-m")
    chk("route_model disabled -> default", route_model("default-m", "low", dict(routes, enabled=False)) == "default-m")
    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_budget.py --selftest")