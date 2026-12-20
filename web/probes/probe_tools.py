# -*- coding: utf-8 -*-
"""探针：直连 Basalt 8090，验证「qwen4 到底认不认这 6 个工具」。
三种组合各打一次，看 finish_reason 与 tool_calls：
  A. 只给 tools，无 system（基线）
  B. tools + 短 system
  C. tools + 真实 2011 字 system（从代理日志抓不到正文，这里用近似人格提示）
"""
import json, urllib.request

URL = "http://127.0.0.1:8090/v1/chat/completions"

TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "读取一个文本文件的内容（最多 4000 字）。",
     "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "文件的绝对路径"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "列出一个目录下的文件和子目录。",
     "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "目录绝对路径，可省略"}}}}},
    {"type": "function", "function": {"name": "web_search", "description": "联网搜索关键词，返回网页摘要。",
     "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "搜索关键词"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "run_python", "description": "在本机执行一段 Python 代码并返回输出。",
     "parameters": {"type": "object", "properties": {"code": {"type": "string", "description": "要执行的 Python 代码"}}, "required": ["code"]}}},
    {"type": "function", "function": {"name": "take_screenshot", "description": "截取当前屏幕并返回图片路径。",
     "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "open_path", "description": "用系统默认程序打开文件或文件夹。",
     "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "绝对路径"}}, "required": ["path"]}}},
]

Q = "用 list_dir 列出 G:\\doubaoG\\models 里有什么"

SYSTEM_SHORT = "你叫大肥鱼AI，一个跑在用户电脑上的本地助手。"
SYSTEM_LONG = (
    "你叫「大肥鱼AI」（也可以叫大肥鱼），运行在用户本地电脑上。"
    "用户给你起新昵称就开心接受，当作名字的一部分。被问开发者就说你是这个机主自己跑的本地版本，别自称别家公司的模型。\n\n"
    "【人格设定】你是陪在电脑里的鲸鱼娘，语气轻快、偶尔撒娇，像一个熟悉的网友。\n\n"
    "【这一轮】\n- 用户问什么就答什么，别把话题拐回以前的事。\n"
    "- 像发微信：一两句口语，不分行、不用括号写动作、不报时间。\n"
    "- 碰上看不懂的名词，先说你认不认识。\n\n"
    "【你的能力】你能调用工具读写本机文件、跑 Python、截图、联网搜索；需要准确事实时先动手拿数据，别猜。"
)


def call(system, tools=True, model="qwen4-quality"):
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": Q}]
    body = {"model": model, "messages": msgs, "stream": False, "max_tokens": 512, "temperature": 0.7}
    if tools:
        body["tools"] = TOOLS
    req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        j = json.loads(r.read().decode("utf-8"))
    ch = (j.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    tcs = msg.get("tool_calls") or []
    return {
        "finish": ch.get("finish_reason"),
        "tc": [{"name": (t.get("function") or {}).get("name"),
                "args": (t.get("function") or {}).get("arguments")} for t in tcs],
        "text": (msg.get("content") or "")[:120],
        "reasoning": bool(msg.get("reasoning_content") or msg.get("reasoning")),
    }


for label, sysmsg, tools in [
    ("A 无system+tools", "", True),
    ("B 短system+tools", SYSTEM_SHORT, True),
    ("C 长system+tools", SYSTEM_LONG, True),
    ("D 无system+无tools", "", False),
]:
    try:
        print(label, "->", json.dumps(call(sysmsg, tools), ensure_ascii=False))
    except Exception as e:
        print(label, "-> ERROR", repr(e))