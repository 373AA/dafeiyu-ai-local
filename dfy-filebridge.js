/*
 * 大肥鱼 · file:// -> 本机媒体服务 兼容层（由 dfy_files.py 注入）
 *
 * 界面跑在 http://127.0.0.1 起源时，Chromium 会拦截 file:// 图片/音视频。
 * 这里在不改动各业务模块的前提下，统一把媒体类 file:// 地址改写为
 * http://127.0.0.1:<port>/f?token=...&p=... ：
 *   1) 劫持 src/srcset/href 属性 setter（覆盖 new Image() 等未入 DOM 的对象）；
 *   2) 劫持 setAttribute（覆盖属性写法）；
 *   3) MutationObserver 兜底 innerHTML 解析出的节点与后续动态渲染；
 *   4) 处理 style="background-image:url(file://...)"。
 * 非媒体文件（.txt/.py/目录等）一律不动，避免影响下载/打开逻辑。
 */
(function () {
  if (window.__dfyFileBridge) return;
  window.__dfyFileBridge = true;

  var CFG = window.__DFY_FILE_CFG || {};
  var BASE = CFG.base || "";
  var TOKEN = CFG.token || "";
  if (!BASE || !TOKEN) return;

  // 与后端 MEDIA_EXT 保持一致（只处理浏览器会当媒体加载的地址）。
  var MEDIA_RE = /\.(gif|png|jpe?g|webp|bmp|ico|svg|avif|mp3|wav|m4a|ogg|aac|flac|mp4|webm|mov|m4v)(?:[?#]|$)/i;
  var FILE_RE = /^file:\/\/(?:localhost)?\//i;
  var URL_IN_STYLE_RE = /url\(\s*(['"]?)(file:\/\/\/[^'")]+)\1\s*\)/gi;

  function toHttp(u) {
    if (typeof u !== "string" || u.indexOf("file://") !== 0) return u;
    var m = u.match(FILE_RE);
    if (!m) return u;
    var path = u.slice(m[0].length); // G:/a/b.gif[?#...]
    if (!MEDIA_RE.test(path)) return u;
    try { path = decodeURIComponent(path); } catch (e) {}
    // 去掉 query/hash 后再编码路径；媒体文件名一般无 query，整体编码也可。
    return BASE + "?token=" + encodeURIComponent(TOKEN) + "&p=" + encodeURIComponent(path);
  }

  function toSrcset(v) {
    if (typeof v !== "string" || v.indexOf("file://") < 0) return v;
    return v.split(",").map(function (part) {
      var seg = part.trim();
      var sp = seg.split(/\s+/);
      if (sp.length && sp[0].indexOf("file://") === 0) {
        sp[0] = toHttp(sp[0]);
      }
      return sp.join(" ");
    }).join(", ");
  }

  function toStyle(v) {
    if (typeof v !== "string" || v.indexOf("file://") < 0) return v;
    return v.replace(URL_IN_STYLE_RE, function (_all, q, fu) {
      return "url(" + q + toHttp(fu) + q + ")";
    });
  }

  function transformAttr(name, value) {
    var n = String(name || "").toLowerCase();
    if (n === "src" || n === "href") return toHttp(value);
    if (n === "srcset") return toSrcset(value);
    if (n === "style") return toStyle(value);
    return value;
  }

  // 1) 属性 setter（img.src = ... / new Image() / audio.src ...）
  function patchSetter(proto, key, wrapper) {
    if (!proto) return;
    var d = Object.getOwnPropertyDescriptor(proto, key);
    if (!d || !d.set || d.__dfyPatched) return;
    var origSet = d.set, origGet = d.get;
    var nd = {
      configurable: true,
      enumerable: d.enumerable,
      get: origGet,
      set: function (v) { origSet.call(this, wrapper(v)); }
    };
    nd.set.__dfyPatched = true;
    try { Object.defineProperty(proto, key, nd); } catch (e) {}
  }

  if (window.HTMLImageElement) {
    patchSetter(HTMLImageElement.prototype, "src", toHttp);
    patchSetter(HTMLImageElement.prototype, "srcset", toSrcset);
  }
  if (window.HTMLSourceElement) {
    patchSetter(HTMLSourceElement.prototype, "src", toHttp);
    patchSetter(HTMLSourceElement.prototype, "srcset", toSrcset);
  }
  if (window.HTMLMediaElement) {
    patchSetter(HTMLMediaElement.prototype, "src", toHttp);
  }
  if (window.HTMLInputElement) {
    patchSetter(HTMLInputElement.prototype, "src", toHttp);
  }
  if (window.HTMLAnchorElement) {
    patchSetter(HTMLAnchorElement.prototype, "href", toHttp);
  }

  // 2) setAttribute（el.setAttribute('src', ...)）
  try {
    var origSetAttribute = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function (name, value) {
      try {
        if (typeof value === "string") {
          value = transformAttr(name, value);
        }
      } catch (e) {}
      return origSetAttribute.call(this, name, value);
    };
  } catch (e) {}

  // 3) MutationObserver：innerHTML 解析与动态渲染
  var ATTRS = ["src", "href", "srcset", "style"];

  function fixElement(el) {
    if (!el || el.nodeType !== 1) return;
    for (var i = 0; i < ATTRS.length; i++) {
      var a = ATTRS[i];
      var v = el.getAttribute(a);
      if (v && v.indexOf("file://") >= 0) {
        var nv = transformAttr(a, v);
        if (nv !== v) el.setAttribute(a, nv);
      }
    }
  }

  function fixSubtree(root) {
    if (!root || root.nodeType !== 1) return;
    fixElement(root);
    if (root.querySelectorAll) {
      var list = root.querySelectorAll("[src],[href],[srcset],[style]");
      for (var i = 0; i < list.length; i++) fixElement(list[i]);
    }
  }

  var scheduled = false;
  var pending = [];
  function flush() {
    scheduled = false;
    var roots = pending.splice(0, pending.length);
    for (var i = 0; i < roots.length; i++) {
      try { fixSubtree(roots[i]); } catch (e) {}
    }
  }
  function schedule(root) {
    pending.push(root);
    if (!scheduled) {
      scheduled = true;
      // 微任务合并同一批 innerHTML，避免逐节点扫描
      if (window.Promise) Promise.resolve().then(flush);
      else setTimeout(flush, 0);
    }
  }

  try {
    var mo = new MutationObserver(function (mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === "attributes" && m.target) {
          fixElement(m.target);
        } else if (m.addedNodes && m.addedNodes.length) {
          for (var j = 0; j < m.addedNodes.length; j++) {
            var n = m.addedNodes[j];
            if (n.nodeType === 1) schedule(n);
          }
        }
      }
    });
    mo.observe(document.documentElement || document, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ATTRS
    });
  } catch (e) {}

  // 4) 启动时全量扫描一次（loaded 注入时首屏可能已用失败的 file:// 发起过请求）
  function initialScan() {
    try { fixSubtree(document.documentElement); } catch (e) {}
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialScan);
  } else {
    initialScan();
  }
  setTimeout(initialScan, 800);
  setTimeout(initialScan, 2500);
})();
