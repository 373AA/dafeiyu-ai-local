# -*- coding: utf-8 -*-
"""模型输出的小护栏：拦住"看着像那么回事、其实是胡说"的结果。

两个场景实测出来的病（2026-12-15，见 tools/eval_title.py / eval_rewrite.py）：

1. 标题：1.7B 遇到空串、"？？"、"我" 这类没信息量的输入会自己编
   ——"科技发展""主题：科技"；还见过把问句当答案的（"劳动仲裁时效一般为1年。"）；
   也见过中文界面标题写成英文（"Translate this text in..."）。

2. 检索词改写：整体不错（20 条里 19 条实体没丢），但会把
   "qwen3-vl:2b" 压成 "qwen3vl2b"——标点一删，精确匹配就没了。

**分寸很重要**：第一版把阈值设成"必须共享 3 个字"，结果拦掉 49%，
连"广州美食""批量重命名""Black Myth: Wukong"这些好标题也被误杀
——标题本来就是概括，允许换词。现在的判据只拦"明显是编的/明显在答问题"。

这里只放**纯函数、无 IO、无模型**的判断，方便单测。
"""
import re

# 标题末尾出现这些标点＝模型在回答而不是起标题
SENTENCE_END = re.compile(r"[。！？!?；;]$")
ASCII_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.\-:+]*|\d+(?:\.\d+)?")
CJK = re.compile(r"[\u4e00-\u9fff]")
ALNUM = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")
ASCII_TAIL = re.compile(r"[A-Za-z0-9_.\-:+]*$")


def _lcs(a, b):
    """最长公共子串长度。两个字符串都很短（<=30），直接暴力。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _fit(s, cap=20):
    """截到 cap 字，末尾落在英文词/型号中间就整段退掉。"""
    s = (s or "").strip()
    if len(s) <= cap:
        return s
    cut = s[:cap]
    m = ASCII_TAIL.search(cut)
    if m and m.group(0) and re.search(r"[A-Za-z0-9_.\-:+]", s[cap:cap + 1] or ""):
        cut = cut[:m.start()] or cut
    return cut.rstrip(" -_/：:，,→>")


def rule_title(msg, cap=20):
    """不调模型时的标题：剥寒暄、取第一句、别把英文词切断。"""
    s = (msg or "").strip()
    if not s:
        return "新对话"
    for _ in range(2):
        t = re.sub(r"^(?:你好|您好|在吗|在不在|请问|麻烦|帮我|帮忙|我想|我要|"
                   r"能不能|可不可以|可以|你|喂|hello|hi)[，,、：: \t]*", "", s, flags=re.I)
        if t == s:
            break
        s = t
    s = re.split(r"[。！？!?；;，,、\n]", s)[0].strip() or s
    s = re.sub(r"(?:吗|呢|吧|啊|呀|哈|嘛|么)[？?。！!]*$", "", s).strip()
    if len(s) < 2:
        s = (msg or "").strip()
    return _fit(s, cap) or "新对话"


def check_title(title, src, cap=20):
    """模型标题能不能用。返回 (采用的标题 或 None, 拒绝原因)。

    只拦四类硬伤，放过"换个说法"的概括：
        * 原句本身没内容（去标点后不到 2 个字母/汉字）→ 模型只能瞎编
        * 标题为空
        * 以句号/问号收尾 → 那是在回答问题，不是在起标题
        * 与原句一个像样的片段都没有，且也不是"三词以内的英文名"
          （"科技发展" <- "？？" 该拦；"Black Myth: Wukong" <- "黑神话悟空的英文名" 该放）
    超长的标题不拒，截到 cap 字（截断点不落在英文词中间）。
    """
    t = (title or "").strip().strip('"').strip()
    s = (src or "").strip()
    if len(ALNUM.findall(s)) < 2:
        return None, "原句没有实际内容（模型只能瞎编）"
    if not t or not ALNUM.search(t):
        return None, "标题为空"
    if SENTENCE_END.search(t):
        return None, "以句末标点结尾（在回答问题）"
    if _lcs(t, s) >= 2:
        return _fit(t, cap), ""
    if not CJK.search(t) and len(t.split()) <= 3 and len(t) <= cap:
        return t, ""          # 英文译名/型号，本身合理
    return None, "与原句没有一个共同的片段（疑似编造）"


def title_ok(title, src, cap=20):
    """布尔版，给不需要清洗结果的调用方。"""
    return check_title(title, src, cap)[0] is not None


def keep_entities(rewritten, src):
    """改写结果里被打散的英文词/型号/数字，用原样补回去。

    "qwen3-vl:2b → qwen3vl2b" 这种：标点一删，精确匹配就废了。
    只补"被压扁"的（说明模型确实提到了它），完全没出现的泛词不硬塞。
    """
    out = (rewritten or "").strip()
    if not out:
        return out
    flat = re.sub(r"[\s\-_:.+]", "", out).lower()
    add = []
    for tok in ASCII_TOKEN.findall(src or ""):
        tok = tok.strip(".-_:+")
        if len(tok) < 2:
            continue
        if tok.lower() in out.lower():
            continue
        if re.sub(r"[\s\-_:.+]", "", tok).lower() in flat:
            add.append(tok)
    if not add:
        return out
    merged = out + " " + " ".join(dict.fromkeys(add))
    return merged[:120].strip()