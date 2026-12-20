/* 大肥鱼 · 应用内浏览器画面（只读，右侧抽屉）
 *
 * 为什么单独一个文件：dist 是 Vite 构建产物，改 bundle 不好维护；
 * 这里只读宿主 dsh_host 的 /browser/frame（它把插件当前页截一帧出来），
 * 轮询频率由 minms 控制（宿主侧同一帧默认复用 800ms）。
 *
 * 形态：右侧抽屉，贴窗口右边缘占满高度；左边缘可左右拖拽改宽度，
 *      宽度记在 localStorage，下次打开沿用；双击把手还原默认宽度。
 * 边界：只显示画面，不转发点击/键盘——交互版再单独做。
 * 开关：抽屉上的「刷新」手动抓一帧；「✕」关闭抽屉并停止轮询。
 */
(function () {
  var HOST = 'http://127.0.0.1:6800';
  var POLL = 1200;
  var W_KEY = 'dfyBrowserPeekWidth';
  var W_DEFAULT = 620;
  var W_MIN = 360;
  var timer = null;
  var lastUrl = null;
  var box = null;
  var img = null;
  var tip = null;
  var stageEl = null;
  var btnTakeover = null;
  var badgeMode = null;
  var takeover = false;
  var textBuf = '';
  var dragging = false;
  var dragOrigin = null;
  var dragMoved = false;
  var dragLastAt = 0;
  var pageVp = null; // 页面真实 CSS 视口（随帧头返回）
  var pageFocus = null; // 最后一次点进页面的坐标，用于侧输入条把焦点还给页面
  var suppressClick = false;
  var tabChips = null;
  var tabTimer = null;
  var tabSig = '';
  var textBar = null;
  var textInp = null;
  var textBufTimer = null;
  var busy = false;

  function el(tag, css, text) {
    var n = document.createElement(tag);
    if (css) n.style.cssText = css;
    if (text != null) n.textContent = text;
    return n;
  }

  function setTip(s, bad) {
    if (!tip) return;
    tip.textContent = s;
    tip.style.color = bad ? '#ff8f8f' : '#8ea0bb';
  }

  function maxW() {
    return Math.max(W_MIN, window.innerWidth - 320);
  }

  function clampW(w) {
    return Math.min(maxW(), Math.max(W_MIN, Math.round(w)));
  }

  function readCookieW() {
    var m = document.cookie.match(/(?:^|;\s*)dfy_browser_peek_w=(\d+)/);
    return m ? parseInt(m[1], 10) : NaN;
  }

  function loadW() {
    // 桌面端每次启动端口会变，localStorage 按 origin 隔离会丢；cookie 只看主机，端口变了还在。
    var v = readCookieW();
    if (!isFinite(v)) v = parseInt(window.localStorage.getItem(W_KEY) || '', 10);
    return clampW(isFinite(v) && v > 0 ? v : W_DEFAULT);
  }

  function saveW(w) {
    try { document.cookie = 'dfy_browser_peek_w=' + w + '; path=/; max-age=31536000; SameSite=Lax'; } catch (e) {}
    try { window.localStorage.setItem(W_KEY, String(w)); } catch (e) {}
  }

  function applyW(w) {
    if (!box) return;
    box.style.width = w + 'px';
    if (tip) tip.dataset.w = String(w);
  }

  function widthTag() {
    if (!box) return '';
    return ' · ' + Math.round(box.getBoundingClientRect().width) + 'px';
  }

  function viewportSize() {
    if (!stageEl) return null;
    var w = Math.round(stageEl.clientWidth) - 14;
    var h = Math.round(stageEl.clientHeight);
    if (!(w >= 240) || !(h >= 240)) return null;
    return { w: Math.min(3000, w), h: Math.min(3000, h) };
  }

  // 图上坐标 → 页面 CSS 坐标。截图与视口同尺寸，scale 通常就是 1；
  // 这里仍按 naturalWidth 折算，避免将来加设备像素比时点偏。
  function toPageCoords(ev) {
    if (!img || !img.naturalWidth) return null;
    var rect = img.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    var pw = (pageVp && pageVp.w) || img.naturalWidth;
    var ph = (pageVp && pageVp.h) || img.naturalHeight;
    var sx = pw / rect.width;
    var sy = ph / rect.height;
    var x = Math.round((ev.clientX - rect.left) * sx);
    var y = Math.round((ev.clientY - rect.top) * sy);
    if (x < 0 || y < 0 || x >= pw || y >= ph) return null;
    return { x: x, y: y };
  }

  function sendInput(payload, refreshAfter, force) {
    // 切标签属于面板自身的导航操作，不看接管开关；点/滚/打字才必须接管
    if (!takeover && !force) return;
    fetch(HOST + '/browser/input', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || j.ok !== true) setTip('转发失败：' + ((j && j.error) || '未知错误'), true);
        else if (refreshAfter) {
          // 连取两帧：一次快照抓即时反馈，一次补异步渲染的内容
          setTimeout(grab, 260);
          setTimeout(grab, 900);
        }
      })
      .catch(function (e) { setTip('转发失败：' + (e && e.message ? e.message : e), true); });
  }

  // 打字缓冲：逐个 keydown 直接发会排队卡顿，攒 40ms 一起发
  function flushText() {
    if (textBufTimer) { clearTimeout(textBufTimer); textBufTimer = null; }
    var s = textBuf;
    textBuf = '';
    if (s) { sendInput({ kind: 'text', text: s, at: pageFocus }, true); setTip('已转发 ' + s.length + ' 字，等画面刷新'); }
  }

  function pushText(s) {
    textBuf += s;
    if (textBuf.length >= 80) { flushText(); return; }
    if (textBufTimer) clearTimeout(textBufTimer);
    textBufTimer = setTimeout(flushText, 40);
  }

  function onKeyDown(ev) {
    if (!takeover) return;
    if (ev.target && (ev.target === textInp || ev.target === btnTakeover)) return; // 抽屉自己的控件不转发
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return; // 组合键留给应用自己
    var k = ev.key;
    if (k === 'Backspace' || k === 'Delete' || k === 'Enter' || k === 'Tab' || k === 'Escape'
      || k === 'Home' || k === 'End' || k === 'PageUp' || k === 'PageDown'
      || k === 'ArrowUp' || k === 'ArrowDown' || k === 'ArrowLeft' || k === 'ArrowRight') {
      ev.preventDefault();
      flushText();
      sendInput({ kind: 'key', key: k, at: pageFocus }, true);
      setTip('已转发按键 ' + k);
      return;
    }
    if (k.length === 1) {
      ev.preventDefault();
      pushText(k);
    }
  }

  function onCompositionEnd(ev) {
    if (!takeover) return;
    var s = ev.data || '';
    if (s) pushText(s);
  }

  function onStageClick(ev) {
    if (!takeover) return;
    if (box && box.focus) { try { box.focus(); } catch (e) {} }
    if (suppressClick) { suppressClick = false; return; } // 刚做完拖拽，不再补一次点击
    var p = toPageCoords(ev);
    if (!p) return;
    ev.preventDefault();
    pageFocus = { x: p.x, y: p.y };
    sendInput({ kind: 'click', x: p.x, y: p.y }, true);
  }

  // 拖拽选中 / 右键：按下先不发，等位移超过 4px 才升级成拖拽；
  // 没位移就走原来的 kind:'click'（有光标和涟漪反馈，路径已验证）。
  function onStagePointerDown(ev) {
    if (!takeover || ev.button !== 0) return;
    if (box && box.focus) { try { box.focus(); } catch (e) {} }
    var p = toPageCoords(ev);
    if (!p) return;
    dragOrigin = p;
    dragMoved = false;
    dragging = true;
    if (img.setPointerCapture && ev.pointerId != null) { try { img.setPointerCapture(ev.pointerId); } catch (e) {} }
  }

  function onStagePointerMove(ev) {
    if (!dragging) return;
    var p = toPageCoords(ev);
    if (!p || !dragOrigin) return;
    if (!dragMoved) {
      if (Math.abs(p.x - dragOrigin.x) < 4 && Math.abs(p.y - dragOrigin.y) < 4) return;
      dragMoved = true;
      dragLastAt = 0;
      sendInput({ kind: 'pointer', action: 'down', x: dragOrigin.x, y: dragOrigin.y, button: 'left' }, false);
    }
    var now = Date.now();
    if (now - dragLastAt < 60) return; // 节流，避免每像素一个请求
    dragLastAt = now;
    sendInput({ kind: 'pointer', action: 'move', x: p.x, y: p.y, button: 'left' }, false);
  }

  function onStagePointerUp(ev) {
    if (!dragging) return;
    dragging = false;
    var p = toPageCoords(ev) || dragOrigin;
    var moved = dragMoved;
    dragOrigin = null;
    dragMoved = false;
    if (!p) return;
    if (moved) {
      suppressClick = true;
      sendInput({ kind: 'pointer', action: 'up', x: p.x, y: p.y, button: 'left' }, false);
      setTimeout(grab, 260);
      setTimeout(grab, 900);
      setTip('已转发拖拽（松手取新画面）');
      return;
    }
    suppressClick = true; // 交给下面显式发 click，避免浏览器 click 事件重复一次
    pageFocus = { x: p.x, y: p.y };
    sendInput({ kind: 'click', x: p.x, y: p.y }, true);
  }

  function onStageContextMenu(ev) {
    if (!takeover) return;
    if (suppressClick) { suppressClick = false; return; }
    var p = toPageCoords(ev);
    if (!p) return;
    ev.preventDefault();
    sendInput({ kind: 'pointer', action: 'click', x: p.x, y: p.y, button: 'right' }, true);
  }

  function onStageWheel(ev) {
    if (!takeover) return;
    var p = toPageCoords(ev);
    if (!p) return;
    ev.preventDefault();
    var dy = Math.round(ev.deltaY);
    var dx = Math.round(ev.deltaX);
    if (!dy && !dx) return;
    sendInput({ kind: 'wheel', x: p.x, y: p.y, deltaY: Math.max(-3000, Math.min(3000, dy)), deltaX: Math.max(-3000, Math.min(3000, dx)) }, true);
  }

  function setTakeover(on) {
    takeover = Boolean(on);
    if (btnTakeover) {
      btnTakeover.textContent = takeover ? '接管中' : '接管';
      btnTakeover.style.background = takeover ? '#2b5cff' : '#1d2740';
      btnTakeover.style.color = takeover ? '#ffffff' : '#c8d4e6';
      btnTakeover.style.borderColor = takeover ? '#4d78ff' : '#2c3a52';
    }
    if (img) img.style.cursor = takeover ? 'pointer' : 'default';
    if (badgeMode) {
      badgeMode.textContent = takeover ? '可点' : '只读';
      badgeMode.style.color = takeover ? '#bcd0ff' : '#7f8ea8';
      badgeMode.style.borderColor = takeover ? '#3b5c8c' : '#2c3a52';
    }
    if (tip) tip.dataset.mode = takeover ? 'takeover' : 'view';
    if (takeover) setTip('接管中 · 点击/滚轮/键盘都转给浏览器，点「接管中」可交还');
  }

  function grab() {
    if (busy || dragging || !box || !document.body.contains(box)) return;
    busy = true;
    var vp = viewportSize();
    var q = '/browser/frame?minms=800&t=' + Date.now();
    if (vp) q += '&w=' + vp.w + '&h=' + vp.h;
    fetch(HOST + q, { cache: 'no-store' })
      .then(function (r) {
        var ct = r.headers.get('Content-Type') || '';
        if (ct.indexOf('image/') !== 0) {
          return r.json().then(function (j) { throw new Error((j && j.error) || '取帧失败'); });
        }
        // 页真实视口，可能和图片像素尺寸不同；点坐标按它折算才不会点偏
        var pv = (r.headers.get('X-Page-Viewport') || '').split('x');
        pageVp = (pv.length === 2 && Number(pv[0]) > 0 && Number(pv[1]) > 0)
          ? { w: Number(pv[0]), h: Number(pv[1]) } : null;
        return r.blob();
      })
      .then(function (b) {
        var u = URL.createObjectURL(b);
        img.onload = function () {
          if (lastUrl) URL.revokeObjectURL(lastUrl);
          lastUrl = u;
        };
        img.src = u;
        setTip('实时画面 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false }) + widthTag());
      })
      .catch(function (e) {
        setTip('没有画面：' + (e && e.message ? e.message : e), true);
      })
      .then(function () { busy = false; });
  }

  function start() {
    stop();
    grab();
    timer = setInterval(grab, POLL);
    loadTabs();
    if (tabTimer) clearInterval(tabTimer);
    tabTimer = setInterval(loadTabs, 4000);
  }

  function stop() {
    if (timer) { clearInterval(timer); timer = null; }
    if (tabTimer) { clearInterval(tabTimer); tabTimer = null; }
  }

  function toggleTextBar(show) {
    if (!textBar) return;
    var on = show === undefined ? textBar.style.display === 'none' : show;
    textBar.style.display = on ? 'flex' : 'none';
    if (on && textInp) setTimeout(function () { try { textInp.focus(); } catch (e) {} }, 30);
  }

  function loadTabs() {
    if (!tabChips || !box || !document.body.contains(box)) return;
    fetch(HOST + '/browser/tabs', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || j.ok !== true || !tabChips) return;
        var tabs = j.tabs || [];
        var sig = tabs.map(function (t) { return t.id + ':' + t.title; }).join('|') + '#' + j.activeTabId;
        if (sig === tabSig) return; // 没变化就不重建，免得每 4 秒闪一次
        tabSig = sig;
        tabChips.innerHTML = '';
        tabs.slice(0, 8).forEach(function (t, i) {
          var on = t.id === j.activeTabId;
          var chip = el('button',
            'background:' + (on ? '#2b5cff' : '#1d2740') + ';color:' + (on ? '#fff' : '#a9b8cd') + ';' +
            'border:1px solid ' + (on ? '#4d78ff' : '#2c3a52') + ';border-radius:999px;font-size:11px;' +
            'padding:1px 8px;cursor:pointer;max-width:150px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;',
            (i + 1) + '. ' + (t.title || t.url || '标签'));
          chip.title = t.url || '';
          chip.onclick = function () {
            if (on) return;
            sendInput({ kind: 'tab', tabId: t.id }, false, true);
            setTip('切到标签 ' + (i + 1) + ' · 正在取画面');
            setTimeout(loadTabs, 420); setTimeout(grab, 260); setTimeout(grab, 900);
          };
          tabChips.appendChild(chip);
        });
      })
      .catch(function () {});
  }

  function close() {
    stop();
    if (box && box.parentNode) box.parentNode.removeChild(box);
    box = img = tip = stageEl = btnTakeover = badgeMode = tabChips = textBar = textInp = null;
    tabSig = '';
    pageVp = null;
    takeover = false;
    var b = document.getElementById('dfyBrowserPeekBtn');
    if (b) b.style.display = '';
  }

  function bindDrag(handle) {
    var active = false;

    function onMove(e) {
      if (!active) return;
      applyW(clampW(window.innerWidth - e.clientX));
      if (e.cancelable) e.preventDefault();
    }

    function onUp() {
      if (!active) return;
      active = false;
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      if (box) {
        box.style.transition = '';
        saveW(box.getBoundingClientRect().width);
      }
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
    }

    function onDown(ev) {
      active = true;
      ev.preventDefault();
      if (handle.setPointerCapture && ev.pointerId != null) {
        try { handle.setPointerCapture(ev.pointerId); } catch (e) {}
      }
      box.style.transition = 'none';
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      window.addEventListener('pointermove', onMove);
      window.addEventListener('pointerup', onUp);
      window.addEventListener('pointercancel', onUp);
    }

    handle.addEventListener('pointerdown', onDown);
    handle.addEventListener('mousedown', function (ev) { if (!active) onDown(ev); });
    handle.addEventListener('dblclick', function () { applyW(W_DEFAULT); saveW(W_DEFAULT); });
  }

  function open() {
    if (box) { close(); return; }
    var w = loadW();
    box = el('div',
      'position:fixed;top:0;right:0;height:100vh;z-index:1600;' +
      'background:#12161f;border-left:1px solid #253044;overflow:hidden;' +
      'box-shadow:-18px 0 48px rgba(0,0,0,.5);display:flex;flex-direction:column;' +
      'width:' + w + 'px;transition:width .16s ease;outline:none;');
    box.tabIndex = 0;
    box.addEventListener('keydown', onKeyDown);
    box.addEventListener('compositionend', onCompositionEnd);

    var handle = el('div',
      'position:absolute;left:0;top:0;bottom:0;width:14px;cursor:col-resize;z-index:3;' +
      'touch-action:none;display:flex;align-items:center;justify-content:center;' +
      'background:linear-gradient(90deg,rgba(120,160,230,.16),rgba(120,160,230,0));');
    handle.title = '左右拖动改宽度（双击还原）';
    var grip = el('div',
      'width:3px;height:52px;border-radius:2px;background:#2f405c;pointer-events:none;');
    handle.appendChild(grip);
    box.appendChild(handle);
    bindDrag(handle);

    var head = el('div',
      'display:flex;align-items:center;gap:8px;padding:7px 10px 7px 20px;background:#171d29;' +
      'border-bottom:1px solid #253044;font-size:12px;color:#c8d4e6;cursor:default;flex:0 0 auto;');
    head.appendChild(el('span', 'font-weight:600', '浏览器画面'));
    badgeMode = el('span', 'font-size:11px;color:#7f8ea8;border:1px solid #2c3a52;border-radius:6px;padding:0 5px', '只读');
    head.appendChild(badgeMode);
    head.appendChild(el('span', 'flex:1'));
    btnTakeover = el('button',
      'background:#1d2740;color:#c8d4e6;border:1px solid #2c3a52;border-radius:6px;' +
      'padding:2px 8px;font-size:11px;cursor:pointer;', '接管');
    btnTakeover.title = '打开后鼠标点这里就是点浏览器页面（滚轮也会转过去）';
    btnTakeover.onclick = function () { setTakeover(!takeover); };
    head.appendChild(btnTakeover);
    var btnType = el('button',
      'background:#1d2740;color:#c8d4e6;border:1px solid #2c3a52;border-radius:6px;' +
      'padding:2px 8px;font-size:11px;cursor:pointer;', '⌨ 输入');
    btnType.title = '在这里打字再一次性送进页面（中文候选框不会跑到角落）';
    btnType.onclick = function () { toggleTextBar(); };
    head.appendChild(btnType);
    var btnReload = el('button',
      'background:#1d2740;color:#c8d4e6;border:1px solid #2c3a52;border-radius:6px;' +
      'padding:2px 8px;font-size:11px;cursor:pointer;', '刷新');
    btnReload.onclick = grab;
    head.appendChild(btnReload);
    var btnClose = el('button',
      'background:transparent;color:#8ea0bb;border:0;font-size:14px;cursor:pointer;line-height:1;', '✕');
    btnClose.onclick = close;
    head.appendChild(btnClose);
    box.appendChild(head);

    // 标签条：列出插件里的标签，点一下切过去（只做 list/select，新建关闭交给模型）
    var tabBar = el('div',
      'display:flex;align-items:center;gap:6px;padding:4px 10px 4px 20px;background:#131a26;' +
      'border-bottom:1px solid #253044;font-size:11px;color:#8ea0bb;flex:0 0 auto;overflow:hidden;');
    tabChips = el('div', 'display:flex;gap:4px;flex:1;min-width:0;overflow:hidden;');
    tabBar.appendChild(tabChips);
    var btnTabs = el('button',
      'background:transparent;color:#7f8ea8;border:0;font-size:12px;cursor:pointer;', '⟳');
    btnTabs.title = '刷新标签列表';
    btnTabs.onclick = loadTabs;
    tabBar.appendChild(btnTabs);
    box.appendChild(tabBar);

    // 侧输入条：给中文/长文本用，一次 insert，不依赖页面里的输入框位置
    textBar = el('div',
      'display:none;align-items:center;gap:6px;padding:6px 10px 6px 20px;background:#131a26;' +
      'border-bottom:1px solid #253044;flex:0 0 auto;');
    textInp = el('input',
      'flex:1;min-width:0;background:#0f1521;color:#e6edf7;border:1px solid #2c3a52;border-radius:6px;' +
      'font-size:12px;padding:4px 6px;');
    textInp.placeholder = '打字后回车送进页面（Esc 关）';
    textInp.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') { toggleTextBar(false); return; }
      if (ev.key !== 'Enter') return;
      var s = textInp.value;
      if (!s) return;
      textInp.value = '';
      sendInput({ kind: 'text', text: s, at: pageFocus }, true);
      setTip('已送入 ' + s.length + ' 字');
    });
    textBar.appendChild(textInp);
    box.appendChild(textBar);

    var stage = el('div',
      'flex:1 1 auto;background:#0b0f16;overflow:hidden;display:flex;align-items:center;' +
      'justify-content:center;padding-left:14px;min-height:0;');
    stageEl = stage;
    img = el('img',
      'display:block;flex:0 0 auto;width:100%;max-width:100%;height:auto;margin:0 auto;');
    img.alt = '浏览器当前页';
    img.addEventListener('click', onStageClick);
    img.addEventListener('wheel', onStageWheel, { passive: false });
    img.addEventListener('pointerdown', onStagePointerDown);
    img.addEventListener('pointermove', onStagePointerMove);
    img.addEventListener('pointerup', onStagePointerUp);
    img.addEventListener('pointercancel', onStagePointerUp);
    img.addEventListener('contextmenu', onStageContextMenu);
    stage.appendChild(img);
    box.appendChild(stage);

    tip = el('div',
      'padding:5px 10px 5px 14px;font-size:11px;color:#8ea0bb;border-top:1px solid #253044;' +
      'background:#101620;flex:0 0 auto;', '正在取画面…');
    box.appendChild(tip);

    document.body.appendChild(box);
    var b = document.getElementById('dfyBrowserPeekBtn');
    if (b) b.style.display = 'none';
    start();
  }

  function mountButton() {
    if (document.getElementById('dfyBrowserPeekBtn')) return;
    var b = el('button',
      'position:fixed;right:18px;bottom:104px;z-index:1500;background:#1a2436;color:#cfe0ff;' +
      'border:1px solid #2c3a52;border-radius:999px;padding:7px 13px;font-size:12px;' +
      'cursor:pointer;box-shadow:0 8px 22px rgba(0,0,0,.45);', '🖥 浏览器');
    b.id = 'dfyBrowserPeekBtn';
    b.title = '看大肥鱼当前在浏览器里做什么（只读）';
    b.onclick = open;
    document.body.appendChild(b);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountButton);
  } else {
    mountButton();
  }
  window.dfyBrowserPeek = { open: open, close: close, grab: grab };
})();












