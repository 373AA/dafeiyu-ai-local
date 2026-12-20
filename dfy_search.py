# -*- coding: utf-8 -*-
"""大肥鱼 联网检索 —— 多引擎采集 + 相关性排序。

为什么要重写
------------
旧实现（ddgs 单 backend → Bing 直抓）有两个硬伤，实测都复现了：

1. **单引擎决定一切**。查「国产 CAD 二次开发 招聘」，Bing 返回的是
   「国产视频」「国产剧集在线观看」这类影视 SEO 站，真正对口的智联招聘
   一条都没有；同一个词给 360，前几条就是对的。中文垂类查询，Bing 靠不住。
2. **拿到什么返回什么**。没有相关性判断，不相关的条目照样交给模型，
   模型只能照着编。

做法
----
* 每个引擎一个 `eng_*` 函数，返回统一的 (title, url, snippet) 三元组，
  互相不依赖；并发跑，任何一家挂了不影响其它家。
* 合并后先去掉打不开的链接和重复项，再用查询词命中率打分，
  低于阈值的直接不进结果。宁可少给几条，也不给一堆不相关的。
* 垃圾站两级过滤：标题命中娱乐/小说特征而查询本身不相关 → 丢；
  同一域名刷满一屏且相关度低 → 整段丢。

引擎可抓性（2026-12 实测，同一查询）
------------------------------------
* 360（so.com）  489KB / 8 块 / 直连 1.0s —— 可用，且有 `data-mdurl` 给真实网址
* Bing（cn）     106KB / 10 块 / 直连 0.4s —— 可用，中文垂类质量差
* 百度            3.2KB，命中「安全验证 / captcha」—— 直连被拦，需要 cookie
* 搜狗            4.4KB，命中「captcha」—— 同上

百度/搜狗暂不接入：不是解析不出来，是拿不到结果页。要接得先解决
cookie/验证码，收益不如先把 360 + Bing 的相关性做对。
"""
import gzip
import html as _html
import io
import json
import math
import os
import re
import threading
import time
import time
import urllib.parse
import urllib.request

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# 相关度低于这个值的条目不进结果。0.22 是拿下面几个真实查询调出来的：
#   "国产 CAD 二次开发 招聘" 正确结果 0.45~0.75，影视垃圾站 0.0~0.18
MIN_SCORE = 0.22
DEFAULT_N = 8

# 娱乐/小说特征词：标题或摘要里出现，而查询本身没提这些词，判为跑偏
_OFFTOPIC = (
    "国产视频", "在线观看", "高清免费", "免费观看", "全集", "剧集", "综艺",
    "动漫", "短剧", "电影推荐", "影视", "小说", "全文阅读", "无弹窗",
    "笔趣阁", "txt下载", "漫画",
    # 校园动态不是新闻。Google News 会把这些收进「英国 中国 报道 最新消息」
    # 这类宽泛查询，靠的是标题里的国名和来源校名，词频上分不开。
    "来校作报告", "来我校", "作专题报告", "学术报告会", "讲座预告",
    # 课程作业/毕设类套壳项目。它们命中「AI大模型」是因为用了这个词，
    # 不是讲这个词，纯词频同样分不开。
    "毕业设计", "课程设计", "开题报告", "系统设计与实现",
)

# ------------------------------------------------------------ 来源可信度
# 这是 Tavily 那套「evidence quality」里最便宜的一半：不判断内容好坏，
# 只看来源是谁。国内搜索真正的病根是搬运站和下载站占满了结果页——
# 它们标题写得比原文还全，词频打分必然给高分，只能从来源上下手。
_AUTH_HOST = (
    # 官方文档（开发类查询的正确答案基本都在这里）
    "docs.python.org", "developer.mozilla.org", "learn.microsoft.com",
    "docs.nvidia.com", "developer.apple.com", "docs.oracle.com",
    "developer.android.com", "dev.mysql.com", "postgresql.org",
    "redis.io", "docker.com", "kubernetes.io", "nodejs.org",
    "autodesk.com", "revitapidocs.com", "revapidocs.com", "rvtdocs.com",
    "github.com", "stackoverflow.com", "arxiv.org", "openai.com",
    # 政府与国际机构（政策类查询）
    "gov.cn", "gov.uk", "europa.eu", "who.int", "un.org", "imf.org",
    "stats.gov.cn", "pbc.gov.cn", "mof.gov.cn", "miit.gov.cn",
    # 一线媒体：中文垂类要真依据，只能信这几家
    "xinhuanet.com", "news.cn", "people.com.cn", "thepaper.cn",
    "caixin.com", "yicai.com", "cls.cn", "stcn.com", "21jingji.com",
    "36kr.com", "jiqizhixin.com", "infoq.cn", "leiphone.com",
    "reuters.com", "bbc.com", "bbc.co.uk", "ft.com", "wsj.com",
    "bloomberg.com", "nytimes.com", "theguardian.com", "apnews.com",
    "zaobao.com.sg", "dw.com",
)

# 下载站/系统站：正文是「立即下载」「点击查看」，抓回来对模型零价值
_FARM_HOST = (
    "onlinedown.net", "downxia.com", "pc6.com", "cr173.com", "jb51.net",
    "xitongzhijia.net", "win7sky.com", "ddooo.com", "xiazaizhijia.com",
)

_SITES_JSON = r"E:\doubaozhuangyong\tools\dev-sites\sites.json"
_AUTH_EXTRA = set()


def _load_auth_extra(path=_SITES_JSON, into=None):
    """把开发者站点库里的域名并进权威集合。

    那份库是手工维护的「能用的站」，比任何算法猜都准，所以直接复用。
    读不到就静默跳过——检索不能因为一个本地文件缺失而不可用。
    """
    target = _AUTH_EXTRA if into is None else into
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for s in data.get("sites") or []:
            h = urllib.parse.urlparse(s.get("url") or "").netloc.lower()
            if h.startswith("www."):
                h = h[4:]
            if h:
                target.add(h)
    except Exception:
        pass
    return target


_load_auth_extra()


def _host_match(host, suffix):
    return host == suffix or host.endswith("." + suffix)


def source_weight(url):
    """给来源打一个加减分。

    权威站 +0.08，自有站点库 +0.06，下载站 −0.15，其余 0。
    数值刻意都做小：来源只是旁证，不能盖过「到底相不相关」。
    """
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return 0.0
    if not host:
        return 0.0
    for s in _FARM_HOST:
        if _host_match(host, s):
            return -0.15
    # 硬编码表优先于站点库：两边都有的（如 MDN）取高的一档
    for s in _AUTH_HOST:
        if _host_match(host, s):
            return 0.08
    for s in _AUTH_EXTRA:
        if _host_match(host, s):
            return 0.06
    return 0.0


_STOP2 = {
    "什么", "怎么", "如何", "可以", "需要", "这个", "那个", "我们", "你们",
    "他们", "一个", "哪些", "是不", "不是", "有没", "没有", "以及", "或者",
    "而且", "但是", "因为", "所以", "如果", "就是", "还是", "已经",
}


# ------------------------------------------------------------------ 取页面

def http_get(url, timeout=15, proxy=None):
    """取一页 HTML：带 UA、解 gzip、按 charset 或常见中文编码解码。

    proxy 传 "http://127.0.0.1:7897" 时走代理（Google 这类必须）。
    """
    req = urllib.request.Request(url, headers=UA)
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        opener = urllib.request.build_opener()
    with opener.open(req, timeout=timeout) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
        charset = r.headers.get_content_charset()
    if "gzip" in enc:
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    for cs in ([charset] if charset else []) + ["utf-8", "gbk", "gb18030"]:
        try:
            return raw.decode(cs)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "ignore")


def _clean(s):
    """去标签 + 解实体。实体必须用 unescape：Bing 的摘要里塞的是
    `&ensp;&#0183;&ensp;` 这种数字实体，只替换几个命名实体会把它们留给模型看。"""
    s = re.sub(r"<[^>]+>", "", s or "")
    s = _html.unescape(s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------------------ 引擎

def eng_360(query, n=10, timeout=12):
    """360 搜索。实测中文垂类质量最好的一家，且结果带真实网址。

    结构：<li class="res-list"> ... <h3 class="res-title"><a href=跳转链
    data-mdurl=真实URL>标题<em>高亮</em></a></h3> ... <p class="res-desc">
    <span data-result-summary>摘要</span></p>
    """
    url = "https://www.so.com/s?q=%s&pn=1" % urllib.parse.quote(query)
    html = http_get(url, timeout=timeout)
    out = []
    for part in re.split(r'<li class="res-list"', html)[1:]:
        m = re.search(r'<h3[^>]*class="res-title[^"]*"[^>]*>\s*<a\b([^>]*)>(.*?)</a>', part, re.S)
        if not m:
            continue
        attrs, title = m.group(1), _clean(m.group(2))
        if not title:
            continue
        real = re.search(r'data-mdurl="([^"]+)"', attrs)
        href = re.search(r'href="([^"]+)"', attrs)
        link = (real.group(1) if real else (href.group(1) if href else ""))
        link = link.replace("&amp;", "&")
        if not link.startswith("http"):
            continue                     # 360 的 /link?m= 跳转链点不开，直接不要
        snip = ""
        sm = re.search(r'data-result-summary[^>]*>(.*?)</span>', part, re.S)
        if not sm:
            sm = re.search(r'<p class="res-desc"[^>]*>(.*?)</p>', part, re.S)
        if sm:
            snip = _clean(sm.group(1))
        out.append((title, link, snip))
        if len(out) >= n:
            break
    return out


def eng_bing(query, n=10, timeout=12):
    """Bing 中国站。中文垂类不如 360，但当备用源、且对英文查询更稳。"""
    url = ("https://cn.bing.com/search?q=%s&setlang=zh-CN&count=%d"
           % (urllib.parse.quote(query), max(n * 2, 20)))
    html = http_get(url, timeout=timeout)
    out = []
    for part in re.split(r'<li class="b_algo"', html)[1:]:
        m = re.search(r'<h2[^>]*>.*?<a[^>]+href="(http[^"]+)"[^>]*>(.*?)</a>', part, re.S)
        if not m:
            continue
        link, title = m.group(1).replace("&amp;", "&"), _clean(m.group(2))
        if not title:
            continue
        sm = re.search(r"<p[^>]*>(.*?)</p>", part, re.S)
        out.append((title, link, _clean(sm.group(1)) if sm else ""))
        if len(out) >= n:
            break
    return out


_DDGS_DEAD_UNTIL = 0.0


def eng_ddgs(query, n=10, timeout=12):
    """ddgs 库（多引擎轮转）。装不上或被限流就返回空，不影响其它引擎。

    四个 backend 是**备选**不是叠加：第一个有结果就返回。必须给总预算，
    否则 bing 卡住 9 秒、duckduckgo 再卡 9 秒，整条检索就被拖到 13 秒。

    试过加熔断（全空就停 3 分钟），结果更糟：ddgs 一停，中文垂类只剩
    360/Bing 扛，360 一旦也不稳，「国产 CAD 招聘」直接掉到只剩一条垃圾站。
    免费引擎就是这么不稳定，彼此还得互相兜着——宁可变慢，不能变少。
    """
    global _DDGS_DEAD_UNTIL
    if time.time() < _DDGS_DEAD_UNTIL:
        return []
    try:
        from ddgs import DDGS
    except Exception:
        return []
    out = []
    end = time.time() + max(3.0, min(timeout, 7.0))
    for backend in ("bing", "duckduckgo", "brave", "google"):
        left = end - time.time()
        if left < 1.5:
            break
        try:
            raw = DDGS(timeout=min(left, 5)).text(query, max_results=n, backend=backend)
        except Exception:
            continue
        for r in raw or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("href") or r.get("url") or "")
            title = str(r.get("title") or "").strip()
            if not title or not url.startswith("http"):
                continue                 # brave 给 /go/v1/ 跳转链，点不开
            out.append((title, url, " ".join(str(r.get("body") or "").split())))
        if out:
            return out
    return out


_TIMEY = ("最近", "最新", "今天", "昨天", "本周", "这个月", "进展", "发布",
          "上线", "动态", "新闻", "更新", "2026", "2027")


def _is_timey(q):
    return any(w in (q or "") for w in _TIMEY)


_PROXY = "http://127.0.0.1:7897"


def _news_fetch(query, timeout):
    """抓一次 Google News RSS，返回 [(datetime|None, 标题, 链接)]。"""
    from email.utils import parsedate_to_datetime
    url = ("https://news.google.com/rss/search?q=%s"
           "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans" % urllib.parse.quote(query))
    html = http_get(url, timeout=timeout, proxy=_PROXY)
    rows = []
    for it in re.findall(r"<item>(.*?)</item>", html, re.S)[:40]:
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        l = re.search(r"<link>(.*?)</link>", it, re.S)
        d = re.search(r"<pubDate>(.*?)</pubDate>", it, re.S)
        if not (t and l):
            continue
        title = _clean(t.group(1))
        if not title:
            continue
        dt = None
        if d:
            try:
                dt = parsedate_to_datetime(d.group(1).strip()).astimezone()
            except Exception:
                dt = None
        rows.append((dt, title, l.group(1).strip()))
    return rows


def eng_news(query, n=10, timeout=10):
    """Google News RSS：时效类查询的专用源。

    为什么必须单开一个：问「最近 AI 大模型有什么进展」时，网页搜索给的
    全是各家官网首页（腾讯元宝、千问、Kimi 各来一条），一条新闻都没有——
    引擎对「最近/进展」这种词的回应就是给你官网导航。新闻源才对路。

    为什么要挂 when: 时间窗：RSS 默认按相关性排，不按时间排。实测
    「美国政府 关税 新政策 最新」不加窗返回 65 条，最新的一条是 11-26、
    最早到 4 月；加 when:7d 之后 50 条全在 12-06 到 12-12 之间。
    所以先试 7 天，条数不够放宽到 30 天，再不够才全量——冷门话题
    （比如「Revit 2027 新功能」这种还没发生的）总得有兜底。
    国内直连不通，走系统代理；代理没开立刻返回空，不拖累其它引擎。
    """
    import socket
    try:
        sk = socket.create_connection(("127.0.0.1", 7897), timeout=0.8)
        sk.close()
    except Exception:
        return []

    rows = []
    # 三级回退要共用一份预算：三次串行各等 9 秒就是 27 秒，
    # 实测就是这么把「英国 中国 报道」拖到 13 秒的。
    end = time.time() + max(4.0, min(timeout, 8.0))
    for win in ("when:7d", "when:30d", ""):
        left = end - time.time()
        if left < 2.0:
            break
        try:
            rows = _news_fetch((query + " " + win).strip(), min(left, 6))
        except Exception:
            rows = []
        if len(rows) >= 3:
            break
    if not rows:
        return []

    now = time.time()
    rows.sort(key=lambda r: r[0].timestamp() if r[0] else 0, reverse=True)
    out = []
    for dt, title, link in rows[:n]:
        if dt:
            age = max(0, int((now - dt.timestamp()) // 86400))
            snip = ("今天" if age == 0 else "%d天前" % age) + " · " + dt.strftime("%m-%d")
        else:
            snip = ""
        out.append((title, link, snip))
    return out


ENGINES = (
    ("360", eng_360),
    ("bing", eng_bing),
    ("ddgs", eng_ddgs),
)


# ------------------------------------------------------------------ 排序

_NOISE = ("什么", "怎么", "如何", "哪些", "最近", "最新", "有没有", "一下")

def tokens_of(query):
    """把查询拆成用于命中的 token。

    英文/数字按词，中文按 2-gram —— 中文没有空格，按整段比会永远不命中，
    按单字比又会把"的/是"这种也算上，2-gram 是折中。

    先删掉疑问词和时间词再切：不删的话「ai大模型最近有什么大进展」会切出
    「么大」「有什」「近有」这种跨词边界的碎片，标题里永远不会出现，
    等于把命中率的分母凭空撑大一倍，好结果反而被压到阈值以下。
    时间语义由 `_is_timey` 和新闻源的 when: 时间窗负责，token 里不需要留。
    """
    q = (query or "").lower()
    for w in _NOISE:
        q = q.replace(w, " ")
    toks = {w for w in re.findall(r"[a-z0-9_\-\.\+#]{2,}", q)}
    for seg in re.findall(r"[\u4e00-\u9fff]+", q):
        if len(seg) == 1:
            toks.add(seg)
            continue
        for i in range(len(seg) - 1):
            g = seg[i:i + 2]
            if g not in _STOP2:
                toks.add(g)
    return toks


def score_of(toks, title, snip, url):
    if not toks:
        return 0.0
    blob = (title + " " + snip).lower()
    hit = sum(1 for k in toks if k in blob)
    s = hit / float(len(toks))
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(k in host for k in toks):
        s += 0.08
    return min(s, 1.0)


def _url_key(url):
    p = urllib.parse.urlparse(url)
    keep = [(k, v) for k, v in urllib.parse.parse_qsl(p.query)
            if not k.startswith("utm_") and k not in ("spm", "from", "ref", "src", "f")]
    path = p.path.rstrip("/") or "/"
    return (p.netloc.lower().replace("www.", ""), path, tuple(keep))


_RE_SITE = re.compile(r"\bsite:\s*([a-z0-9.\-]+\.[a-z]{2,})", re.I)


def _split_site(query):
    """抽掉 site:xxx 限定，返回（剩余查询, 域名）。

    为什么要自己处理：site: 是搜索引擎语法，但 360 根本不理它——
    实测 `site:github.com anima lora` 里 360 一条 github 都没给，
    混进来的是 B 站视频和模型站。所以限定必须在自己这层兜底：
    引擎爱给什么给什么，最后按域名硬筛一遍。
    注意：送给引擎的仍是原始 query，因为 bing 和 ddgs 是认 site: 的，
    提前剥掉反而丢掉它们的过滤能力。
    """
    q = (query or "").strip()
    m = _RE_SITE.search(q)
    if not m:
        return q, ""
    return _RE_SITE.sub(" ", q).strip(), m.group(1).lower().strip(".")


def _title_key(title):
    return re.sub(r"[\s\W_]+", "", title.lower())[:24]


def _df_weights(toks, blobs):
    """常见词降权：一批结果里大半都含这个词，说明它没有区分度。

    这是从 Tavily 的「evidence quality」里学的最便宜的一招——不做语义模型，
    只统计 token 在**本次候选集**里的出现率。实测问「英国 中国 报道 最新消息」
    时，「英国」出现在 6/6 条里，「利物浦大学某教授来校作报告」和
    「彭丽媛连任文联副主席」全靠这一个词混到 0.68 分，把真正的新闻顶下去了。
    权重分三档而不是连续函数：样本只有十几条，连续值看着精细其实是噪声。
    """
    n = float(max(1, len(blobs)))
    w = {}
    for t in toks:
        rate = sum(1 for b in blobs if t in b) / n
        if rate >= 0.9:
            # 几乎每条都含：这时候它已经不是"泛词"而是"本批结果的主题"，
            # 降权只会把整批分数一起压低，反而失去了区分能力。
            w[t] = 1.0
        elif rate <= 0.34:
            w[t] = 1.0
        elif rate <= 0.67:
            w[t] = 0.45
        else:
            w[t] = 0.15
    return w


def _wscore(toks, w, title, snip, url):
    """按权重算命中率，效果等同于 TF-IDF 里的 IDF 那一半。"""
    if not toks:
        return 0.0
    blob = (title + " " + snip).lower()
    tot = sum(w.get(t, 1.0) for t in toks) or 1.0
    got = sum(w.get(t, 1.0) for t in toks if t in blob)
    s = got / tot
    host = urllib.parse.urlparse(url).netloc.lower()
    if any(k in host for k in toks):
        s += 0.08
    return min(s, 1.0)


def _is_offtopic(query, title, snip):
    q = (query or "")
    for w in _OFFTOPIC:
        if (w in title or w in snip) and w not in q:
            return True
    return False


# ------------------------------------------------------------------ 主流程

_CFG_PATH = os.environ.get("DFY_SEARCH_CONFIG", os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "search_config.json"))
_CFG = {}


def _cfg():
    """每次现读配置：换 key / 换模型不用重启主程序。

    读不到就是空字典，后面每一步都会自然退化成「没有这个能力」，
    而不是抛异常——检索必须在任何配置状态下都能跑起来。
    """
    global _CFG
    try:
        with open(_CFG_PATH, "r", encoding="utf-8") as f:
            _CFG = json.load(f) or {}
    except Exception:
        _CFG = {}
    # 用户端记忆优先补位：search_config 里没写 key 时，用 <DFY_DATA_DIR>/api_config.json
    # 那份（用户只填一次，改写/向量/截图转述共用）。写了就照 search_config 的来。
    try:
        import dfy_apicfg as _ac
        _u = _ac.get()
    except Exception:
        _u = {}
    if str(_u.get("api_key") or "").strip():
        for _sec in ("rewrite", "embed"):
            _blk = _CFG.get(_sec)
            if isinstance(_blk, dict) and not str(_blk.get("key") or "").strip():
                _blk["key"] = _u["api_key"]
                if not _blk.get("base_url") and _u.get("base_url"):
                    _blk["base_url"] = _u["base_url"]
    return _CFG


_cfg()
_REWRITE_CFG = _CFG.get("rewrite") or {}
_EMB_CFG = _CFG.get("embed") or {}

# 没有 search_config.json 时退回本机 8090（旧行为）
_LLM_URL = os.environ.get("DFY_REWRITE_URL") or "http://127.0.0.1:8090/v1/chat/completions"
_LLM_MODEL = os.environ.get("DFY_REWRITE_MODEL") or "qwen4-quality"

# 同句改写缓存：query -> (时间, 结果)。重复提问不该反复打模型（实测 1.28s/次）
_REWRITE_MEM = {}

_REWRITE_PROMPT = (
    "把用户问题改写成搜索引擎关键词，输出 2-5 个词，空格分隔。"
    "只用原句里的实体和动作，不要加同义词，不要加「新闻」「资讯」「最新」这类泛词，"
    "**专有名词要整词保留，不要拆开**（「ai大模型」不能拆成「ai 大模型」，"
    "「SpringBoot」不能拆成「Spring Boot」），"
    "不要解释，不要引号。直接输出关键词：\n"
)


def _post_json(url, payload, timeout, key=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=body, headers=headers)
    return json.loads(urllib.request.urlopen(req, timeout=timeout)
                      .read().decode("utf-8", "ignore"))


def rewrite_query(query, timeout=None):
    """把口语化长问句压成检索式关键词；不需要改写或失败时返回空串。

    这是豆包「Query 改写」和 Perplexica「Query Optimization」里最见效的一半：
    用户问「我最近想了解一下英国那边关于中国的报道有什么新消息」，
    搜索引擎根本不知道该怎么匹配；压成「英国 中国 报道」就对了。

    走云端 API 而不是本机 8090：8090 同时在跑主对话，改写挤进去会抢显存、
    拖慢正在生成的那条回复。云端一条改写 1 秒内，不占本机资源。

    三条边界：
    * 明显的检索式（已用空格分词且不长）直接跳过，一次网络往返都省掉。
      精确查询被改写是有害的，「Revit 2027 API 变动」改出同义词只会丢召回。
    * 云端失败静默回退本机；两边都不行就放弃，绝不拖慢检索。
    * 改写结果如果和原句差不多长、或者整段没变，当作没改写。
    """
    if os.environ.get("DFY_QUERY_REWRITE", "1") == "0":
        return ""
    q = (query or "").strip()
    if len(q) < 6:
        return ""
    # 已经是检索式：短、且空格分词后每段都像词
    parts = [p for p in re.split(r"\s+", q) if p]
    if len(parts) >= 2 and len(q) <= 16:
        return ""
    # 一小时内的同句改写结果直接复用：重复提问（"今天广州天气"）不该反复打模型
    _hit = _REWRITE_MEM.get(q)
    if _hit and time.time() - _hit[0] < 3600:
        return _hit[1]

    out = ""
    try:
        import dfy_models as _dm
        out = (_dm.chat("rewrite", [{"role": "user", "content": _REWRITE_PROMPT + q}]) or "").strip()
    except Exception:
        out = ""
    cfg = _cfg().get("rewrite") or {}
    if not out and cfg.get("enabled", True) and cfg.get("key"):
        try:
            r = _post_json(
                (cfg.get("base_url") or "").rstrip("/") + "/chat/completions",
                {"model": cfg.get("model") or "qwen-plus",
                 "messages": [{"role": "user", "content": _REWRITE_PROMPT + q}],
                 "max_tokens": 40, "temperature": 0},
                timeout or cfg.get("timeout") or 6,
                cfg.get("key"))
            out = (r["choices"][0]["message"]["content"] or "").strip()
        except Exception:
            out = ""

    if not out:
        # 云端不可用时退回本机，本机也没开就算了
        url = _LLM_URL or (cfg.get("local_fallback") or "")
        if url:
            try:
                r = _post_json(
                    url,
                    {"model": _LLM_MODEL,
                     "messages": [{"role": "user", "content": _REWRITE_PROMPT + q}],
                     "max_tokens": 40, "temperature": 0},
                    timeout or 3.0)
                out = (r["choices"][0]["message"]["content"] or "").strip()
            except Exception:
                out = ""
    out = out.strip().strip("「」\"'“”").replace("\n", " ").strip()
    if not out or out == q or len(out) < 2:
        return ""
    if len(out) > 60:                 # 模型开始念经了，别用
        return ""
    # 型号/版本号被压扁了（qwen3-vl:2b -> qwen3vl2b）：标点一删精确匹配就废了，
    # 用程序把原样补回去，不指望小模型记住"别拆专有名词"。
    try:
        import dfy_text_guard as _g
        _fixed = _g.keep_entities(out, q)
        if _fixed:
            out = _fixed
    except Exception:
        pass
    # 原句带时效意图就把时间词带回来，否则新闻源不会挂上
    if _is_timey(q) and not _is_timey(out):
        out += " 最新"
    if len(_REWRITE_MEM) > 300:       # 别长住内存
        _REWRITE_MEM.clear()
    _REWRITE_MEM[q] = (time.time(), out)
    return out


def _cos(a, b):
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return s / (na * nb) if na and nb else 0.0


def embed_texts(texts, timeout=None):
    """把一批文本打成向量，失败返回 []（调用方据此跳过重排）。

    必须分批：dashscope 的 embedding 单次最多 10 条，超了整批被拒。
    第一版一次送了 13 条，接口报错、这里返回空、重排静默跳过——
    表现是"代码看着跑了但分数没变"，排查花了些时间。
    """
    if not texts:
        return []
    # 先问场景路由（dfy_models.embed）：以后换本地 embedding 只改 models.json
    try:
        import dfy_models as _dm
        v = _dm.embed([t[:1200] for t in texts])
        if v:
            return v
    except Exception:
        pass
    cfg = _cfg().get("embed") or {}
    if not cfg.get("enabled", True) or not cfg.get("key"):
        return []
    url = (cfg.get("base_url") or "").rstrip("/") + "/embeddings"
    model = cfg.get("model") or "text-embedding-v3"
    out = []
    for i in range(0, len(texts), 10):
        batch = [t[:1200] for t in texts[i:i + 10]]
        try:
            r = _post_json(
                url,
                {"model": model, "input": batch, "encoding_format": "float"},
                timeout or cfg.get("timeout") or 8,
                cfg.get("key"))
            data = sorted(r.get("data") or [], key=lambda d: d.get("index", 0))
            if len(data) != len(batch):
                return []
            out.extend(d["embedding"] for d in data)
        except Exception:
            return []
    return out


def sem_rerank(hits, query, top=None):
    """用 embedding 余弦相似度给前几条重排，和词频分加权融合。

    为什么值得多花 0.4 秒：词频永远分不清「讲 AI 模型」和「用 AI 模型做的
    商城系统」，「英国某教授来校作报告」也能靠国名拿到高分。语义相似度分得开。
    这是 Perplexica 的核心一步（cosine + 阈值 + top15），也是 Tavily 的 reranking。

    融合比例给 0.35 而不是纯语义：词频在型号、版本号、专有名词上比 embedding 准，
    纯语义会把「Revit 2027」排到「Revit 2021」后面。两者各管一段。

    低于 min_sim 的**不直接丢**，只降权——embedding 对中文短标题偶尔会低估，
    真丢会误伤；降权让它自然沉到底就够了。
    """
    cfg = _cfg().get("embed") or {}
    if not hits:
        return hits
    if not cfg.get("enabled", True) or not cfg.get("key"):
        return hits
    top = int(top or cfg.get("top") or 12)
    sub = list(hits[:top])
    vecs = embed_texts([query] + [h["title"] + " " + (h.get("snippet") or "")
                                  for h in sub])
    if len(vecs) != len(sub) + 1:
        return hits

    qv, docs = vecs[0], vecs[1:]
    w = float(cfg.get("weight") or 0.35)
    floor = float(cfg.get("min_sim") or 0.0)
    for h, v in zip(sub, docs):
        c = max(0.0, _cos(qv, v))
        h["sim"] = round(c, 3)
        merged = (1.0 - w) * float(h.get("score") or 0) + w * c
        if floor and c < floor:
            merged *= 0.6              # 语义上不像，压下去但不判死
        h["score"] = round(min(1.0, merged), 3)
    sub.sort(key=lambda r: -r["score"])
    return sub + hits[top:]


def search(query, n=DEFAULT_N, engines=None, timeout=9, want_debug=False):
    """对外入口：必要时先用改写后的查询检索，跑砸了退回原句。

    本来想做 Perplexity 那种「原句 + 改写句两路并行再融合」，实测行不通：
    ddgs 有速率限制、Google News 只有一条代理通道，两路并发的结果是
    **全部查询从 3 秒涨到 13 秒**，而且 ddgs 被限流后 raw 从几十条掉到 10 条，
    「Revit 2027」的官方文档站直接消失。免费引擎的并发额度是有限资源，
    分给两路等于每路都吃不饱。

    所以改成串行取舍：改写靠谱就用改写，一条路走完；
    只有写糊了（一条都没捞到）才退回原句再跑一次。多花的时间上限是一次搜索，
    而且只在真的失败时才会发生。
    """
    query = (query or "").strip()
    if not query:
        return ([], {}) if want_debug else []

    # 类脑四期 P1：语义缓存（相似问法直接复用结果）——时效类只缓 15 分钟，其余 6 小时；
    # search_config.json 写 {"semcache": false} 或环境变量 DFY_SEARCH_CACHE=0 可关。
    # want_debug=True 的探针调用（tooltest 等）不读也不写语义缓存：
    # 缓存里只有命中的结果列表，没有 raw/uniq/rewrite 这些现场计数，命中后返回的 debug 字典缺字段。
    try:
        _sc_cfg = _cfg() or {}
        _sc_on = (_sc_cfg.get("semcache", True) and os.environ.get("DFY_SEARCH_CACHE", "1") != "0"
                  and not want_debug
                  and "site:" not in query.lower())   # site: 精确检索不走语义缓存（要求域名精确，也不该被相似问法复用）
    except Exception:
        _sc_on = not want_debug
    if _sc_on:
        try:
            import dfy_semcache as _sc
            _hit = _sc.get(query, scope="search", threshold=0.88)
            if _hit and isinstance(_hit.get("value"), list):
                if want_debug:
                    return _hit["value"][:n], {"cache": True, "cache_sim": _hit.get("sim"),
                                               "cache_age_s": _hit.get("age_s"), "cached_q": _hit.get("q"),
                                               "rewrite": ""}
                return _hit["value"][:n]
        except Exception:
            pass

    rw = rewrite_query(query)
    q = rw or query
    hits, dbg = _search_once(q, n=n, engines=engines,
                             timeout=timeout, want_debug=True)
    if rw and not hits:
        hits, dbg = _search_once(query, n=n, engines=engines,
                                 timeout=timeout, want_debug=True)
        dbg["fallback"] = True
    if _sc_on and hits and engines is None:      # 指定引擎的探针调用不进缓存，免得污染真实结果
        try:
            import dfy_semcache as _sc
            _sc.put(query, hits[:max(int(n), 12)], scope="search",
                    ttl=(900 if _is_timey(query) else 21600))
        except Exception:
            pass
    if want_debug:
        dbg["rewrite"] = rw
        return hits[:n], dbg
    return hits[:n]


def _search_once(query, n=DEFAULT_N, engines=None, timeout=9, want_debug=False):
    """单条查询跑一遍：并发各引擎，合并去重打分。

    engines 传名字列表可限制只跑某几家（探针用）。
    """
    query = (query or "").strip()
    if not query:
        return ([], {}) if want_debug else []

    chosen = [(name, fn) for name, fn in ENGINES
              if engines is None or name in engines]
    # 时效类查询额外挂上新闻源；不是时效查询就别多花一次代理往返
    if engines is None and _is_timey(query):
        chosen.append(("news", eng_news))
    bag = []                      # (engine, title, url, snippet)
    lock = threading.Lock()

    def run(name, fn):
        try:
            hits = fn(query, n=n * 2, timeout=timeout)
        except Exception:
            return
        with lock:
            for t, u, s in hits:
                bag.append((name, t, u, s))

    threads = [threading.Thread(target=run, args=(nm, fn), daemon=True) for nm, fn in chosen]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 1.5)     # 单引擎超时 + 小余量；引擎自己已有总预算

    # ---- 去重：先按 URL，再按标题（不同站转载同一篇很常见）
    seen_url, seen_title = set(), set()
    uniq = []
    for engine, title, url, snip in bag:
        if not url.startswith("http"):
            continue
        uk, tk = _url_key(url), _title_key(title)
        if uk in seen_url or (tk and tk in seen_title):
            continue
        seen_url.add(uk)
        if tk:
            seen_title.add(tk)
        uniq.append((engine, title, url, snip))

    # ---- 打分 + 垃圾过滤
    q2, site = _split_site(query)
    toks = tokens_of(q2)
    blobs = [(t + " " + s + " " + u).lower() for _, t, u, s in uniq]
    w = _df_weights(toks, blobs)
    rows = []
    for engine, title, url, snip in uniq:
        host = urllib.parse.urlparse(url).netloc.lower()
        on_site = bool(site) and host.endswith(site)
        if site and not on_site:
            continue                      # 带 site: 限定就只要这个站
        if _is_offtopic(q2, title, snip):
            continue
        # 只命中被降权的泛词，等于没命中。这条比调阈值干净：
        # 「英国利物浦某教授来校作报告」只沾到「英国」，「彭丽媛连任文联副主席」
        # 只沾到「中国」，两条都靠单字活口混进来，还各自吃到新闻新鲜度加成。
        blob = (title + " " + snip).lower()
        strong = sum(1 for t in toks if t in blob and w.get(t, 1.0) >= 0.45)
        if len(toks) > 1 and strong == 0:
            continue
        sc = _wscore(toks, w, title, snip, url) if toks else 0.6
        sw = source_weight(url)
        if sw:
            sc = max(0.0, min(1.0, sc + sw))
        if on_site:
            sc = min(1.0, sc + 0.12)      # 站内结果优先，但别单靠它拔尖
        if engine == "news":
            # 新闻靠新鲜度说话：三天内的顶上来，一个月外的等于没有
            m = re.match(r"(今天|(\d+)天前)", snip or "")
            if m:
                age = 0 if m.group(1) == "今天" else int(m.group(2))
                sc = min(1.0, sc + (0.18 if age <= 2 else 0.10 if age <= 7
                                    else 0.04 if age <= 30 else 0.0))
        rows.append({
            "title": title,
            "url": url,
            "snippet": snip[:220] + ("…" if len(snip) > 220 else ""),
            "score": round(sc, 3),
            "engine": engine,
        })

    # 该站一条都没有：别交白卷，退回不过滤，但全部标低相关
    if site and not rows:
        for engine, title, url, snip in uniq:
            rows.append({
                "title": title,
                "url": url,
                "snippet": snip[:220] + ("…" if len(snip) > 220 else ""),
                "score": round(_wscore(toks, w, title, snip, url) if toks else 0.3, 3),
                "engine": engine,
                "low_conf": True,
            })

    # ---- 同域名刷屏且整体不相关：整段丢（影视/小说站常一次铺满）
    by_host = {}
    for r in rows:
        by_host.setdefault(urllib.parse.urlparse(r["url"]).netloc.lower(), []).append(r)
    drop_hosts = set()
    for host, group in by_host.items():
        if len(group) >= 3 and max(x["score"] for x in group) < MIN_SCORE:
            drop_hosts.add(host)
    if drop_hosts:
        rows = [r for r in rows
                if urllib.parse.urlparse(r["url"]).netloc.lower() not in drop_hosts]

    rows.sort(key=lambda r: -r["score"])
    keep = [r for r in rows if r["score"] >= MIN_SCORE]

    # 一条够格的都没有：给前几条并标低置信，让模型知道"这批不靠谱"，
    # 而不是空手回去让它瞎编。只有高相关时就不硬塞低分的进来。
    if not keep and rows:
        keep = rows[:3]
        for r in keep:
            r["low_conf"] = True

    # 语义重排在阈值判定之后做：先保证进 keep 的都是词频可解释的，
    # 再让 embedding 把「词对但意思不对」的往下压。顺序反了会让
    # 语义高分但词频为零的结果绕过所有过滤。
    keep = sem_rerank(keep, query)

    if want_debug:
        return keep, {"raw": len(bag), "uniq": len(uniq),
                      "scored": len(rows), "tokens": sorted(toks)}
    return keep[:n]


def format_hits(hits, header=None):
    """把结果排成给人/给模型看的文本。"""
    if not hits:
        return "[搜索没有返回结果]"
    lines = [header or "（%d 条）" % len(hits)]
    for i, h in enumerate(hits, 1):
        flag = "  ⚠低相关" if h.get("low_conf") else ""
        lines.append("%d. %s%s" % (i, h["title"], flag))
        lines.append("   %s" % h["url"])
        if h.get("content"):
            lines.append("   正文：" + h["content"])
        elif h.get("snippet"):
            lines.append("   " + h["snippet"])
    return "\n".join(lines)


# ------------------------------------------------------------------ 正文

# 这些标签里的内容不是正文，先整块删掉，否则菜单/广告/脚本会混进来
_DROP_TAG = re.compile(
    r"<(script|style|noscript|iframe|svg|canvas|form|nav|header|footer|aside)\b"
    r"[^>]*>.*?</\1>", re.S | re.I)
_BLOCK = re.compile(r"</(p|div|li|h[1-6]|tr|section|article)>", re.I)


def _para_score(t):
    """段落像不像正文：长度是基础，标点是正面证据，导航特征扣分。

    为什么要扣分而不是只加分：导航行也能很长（"27考研定制班 | 28考研领学班 | …"），
    光看长度会把它排在正文前面。实测 study.163.com 的课程页就是这么被骗的——
    交给模型的"正文"全是课程分类。竖线堆砌、"更多>>"、按钮词都是导航特征，
    有句号的连续叙述才是正文。
    """
    s = len(t)
    s += len(re.findall(r"[，。；！？,.;!?、]", t)) * 25
    s -= t.count("|") * 30
    if ">>" in t:                       # "更多>>" 是导航/推荐位铁证
        return -999
    if "。" in t:
        s += 80
    if t.startswith(("更多", "登录", "注册", "首页")):
        s -= 200
    return s


def extract_text(html, max_chars=800):
    """从整页 HTML 里抽正文。

    为什么要挑段落而不是整页去标签：课程页、门户页的正文只有几十字，
    但导航、推荐位、页脚加起来几千字。整页去标签再截前 800 字，拿到的
    全是"考研定制班 / 编程语言 / 更多>>"，模型读了等于没读（实测
    study.163.com 就是这样）。
    做法：候选段落先按 `_para_score` 过一道及格线，剩下按分数取前 5 段，
    再按原本顺序拼回去——顺序乱了读起来就不像文章了。
    """
    if not html:
        return ""
    body = _DROP_TAG.sub(" ", html)

    cands = []
    for i, raw in enumerate(re.findall(r"<p\b[^>]*>(.*?)</p>", body, re.S | re.I)):
        if len(re.findall(r"<a\b", raw)) >= 4:
            continue                      # 一段里塞 4 个以上链接 = 导航/推荐位，不是正文
        t = _clean(raw)
        if len(t) >= 15:
            cands.append((i, t))

    if sum(len(t) for _, t in cands) < 200:
        # 没有像样的 <p>：按块切开再挑（老站点、纯 div 排版）
        blocks = re.split(r"</(?:div|li|tr|section|article|h[1-6])>", body, flags=re.I)
        cands = [(i, _clean(b)) for i, b in enumerate(blocks)]
        cands = [(i, t) for i, t in cands if len(t) >= 25]

    cands = [(i, t) for i, t in cands if _para_score(t) >= 60]
    if not cands:
        return ""
    top = sorted(cands, key=lambda x: -_para_score(x[1]))[:5]
    top.sort(key=lambda x: x[0])
    text = "\n".join(t for _, t in top)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    if len(text) < 120:                   # 挑完还是碎片，就当没抓到
        return ""
    # 一段有长度、却一个句末标点都没有，基本是列表/标签堆（招聘页的岗位名连排就是）
    if len(text) > 250 and not (text.count("。") + len(re.findall(r"[.!?]\s", text))):
        return ""
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
    return text


def fetch_page(url, timeout=10, max_chars=800):
    """抓一页正文。失败就返回空串——正文是加分项，不该拖垮整个搜索。"""
    try:
        html = http_get(url, timeout=timeout)
    except Exception:
        return ""
    return extract_text(html, max_chars=max_chars)


def enrich(hits, top=2, max_chars=800, timeout=10):
    """给前 top 条结果补正文。并发抓，谁慢都不拖住别人。"""
    todo = [h for h in hits[:top] if not h.get("content")]
    if not todo:
        return hits
    lock = threading.Lock()

    def run(h):
        txt = fetch_page(h["url"], timeout=timeout, max_chars=max_chars)
        if txt:
            with lock:
                h["content"] = txt

    threads = [threading.Thread(target=run, args=(h,), daemon=True) for h in todo]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 3)
    return hits


def _selftest():
    """离线自检：分词 / 打分与降权 / 来源权重 / site: 拆分 / 去重键 / 跑偏判定 / 正文抽取。不联网。"""
    ok = True

    def chk(name, cond, detail=None):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  << " + str(detail)[:240]))
        if not cond:
            ok = False

    chk("_clean strips tags & entities", _clean("<b>你好</b>&ensp;世界&nbsp;!") == "你好 世界 !",
        repr(_clean("<b>你好</b>&ensp;世界&nbsp;!")))
    toks = tokens_of("AI大模型最近有什么进展")
    chk("tokens_of removes noise & 2-grams", {"ai", "大模", "模型", "进展"} <= toks
        and "什么" not in toks and "最近" not in toks, sorted(toks))
    chk("score_of full hit capped at 1.0", score_of({"python"}, "Python 入门", "", "https://docs.python.org/") == 1.0)
    chk("score_of unrelated -> 0", score_of({"python"}, "做饭教程", "", "https://example.com/") == 0.0)
    w = _df_weights({"alpha", "beta", "gamma"}, ["alpha x", "alpha y", "alpha z", "beta w"])
    chk("_df_weights 3-tier weights", w == {"alpha": 0.15, "beta": 1.0, "gamma": 1.0}, w)
    ws = _wscore({"alpha", "beta"}, {"alpha": 0.15, "beta": 1.0}, "alpha", "", "https://example.com/")
    chk("_wscore uses weights", abs(ws - 0.15 / 1.15) < 1e-9, ws)
    chk("source_weight auth host +0.08", source_weight("https://docs.python.org/3/library/") == 0.08)
    chk("source_weight farm host -0.15", source_weight("https://www.onlinedown.net/soft/1.htm") == -0.15)
    chk("source_weight neutral 0", source_weight("https://example.com/a") == 0.0)
    chk("_split_site extracts domain", _split_site("site:GitHub.com anima lora") == ("anima lora", "github.com"),
        _split_site("site:GitHub.com anima lora"))
    chk("_split_site no site passes through", _split_site("python 教程") == ("python 教程", ""))
    chk("_url_key lowercases host & drops tracking",
        _url_key("https://www.Example.com/a/?utm_source=x&id=1&spm=2#frag") == ("example.com", "/a", (("id", "1"),)),
        _url_key("https://www.Example.com/a/?utm_source=x&id=1&spm=2#frag"))
    chk("_title_key strips punctuation/space", _title_key(" Hello, 世界! ") == "hello世界", _title_key(" Hello, 世界! "))
    chk("_is_offtopic flags drama title", _is_offtopic("英国 中国 报道", "某教授来校作报告", "") is True)
    chk("_is_offtopic keeps requested topic", _is_offtopic("小说 推荐", "小说 在线阅读", "") is False)

    chk("format_hits empty", format_hits([]) == "[搜索没有返回结果]")
    txt = format_hits([{"title": "T1", "url": "https://e.com/1", "snippet": "摘要A", "low_conf": True},
                       {"title": "T2", "url": "https://e.com/2", "snippet": "摘要B", "content": "正文B"}])
    chk("format_hits marks low_conf & prefers content",
        "1. T1  ⚠低相关" in txt and "https://e.com/1" in txt and "摘要A" in txt
        and "正文B" in txt and "摘要B" not in txt, txt)

    html = ("<html><head><script>BAD_SCRIPT</script><style>.x{}</style></head><body>"
            "<p>首页 | 更多>> | 登录</p>"
            "<p>空压机每运行五百小时需要更换润滑油并清洗空气滤芯，同时检查皮带张紧度与储气罐排水阀是否正常，发现异常噪声或振动应立即停机排查并记录处理结果。</p>"
            "<p>冷干机每季度清洗冷凝器翅片，检查自动排水器是否堵塞，并记录蒸发压力与露点温度，确保压缩空气露点稳定在工艺要求范围内，长期停机后排净管路积水。</p>"
            "<p>日常点检需要记录机房温度湿度与设备运行噪声，检查管路接头有无渗漏，核对压力表读数并填写巡检台账，交接班时说明未完成事项与备件消耗情况。</p>"
            "<p>设备润滑管理应建立台账，按周期补充或更换润滑油脂，不同牌号不得混用，废油集中回收并做好标识，避免污染环境或引发设备故障。</p>"
            "</body></html>")
    ex = extract_text(html, max_chars=800)
    chk("extract_text keeps paragraphs in order", "空压机每运行" in ex and "日常点检" in ex
        and ex.index("空压机每运行") < ex.index("日常点检"), ex[:120])
    chk("extract_text drops script/nav", "BAD_SCRIPT" not in ex and "更多>>" not in ex and ".x{}" not in ex, ex[:120])
    chk("extract_text truncates with ellipsis", extract_text(html, max_chars=60).endswith("…")
        and len(extract_text(html, max_chars=60)) <= 61, len(extract_text(html, max_chars=60)))
    chk("extract_text empty input", extract_text("") == "" and extract_text("<p>hi</p>") == "")

    print("SELFTEST " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print("usage: dfy_search.py --selftest")