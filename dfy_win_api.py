# -*- coding: utf-8 -*-
"""阶段 2b（续）：窗口辅助 / 本地假模型服务（从主程序拆出）。"""
import ctypes
import time

WINDOW = None


def _win_hwnd():
    """拿到主窗口句柄。pywebview 的 Window 没暴露 hwnd，从 .native（WinForms Form）取。"""
    try:
        return int(WINDOW.native.Handle.ToInt64())
    except Exception:
        pass
    try:
        h = ctypes.windll.user32.FindWindowW(None, "大肥鱼AI")
        if h:
            return int(h)
    except Exception:
        pass
    return 0


def _grab_window(hwnd):
    """直接抓某个窗口的画面（PrintWindow），不受其他窗口遮挡影响。仅调试用。"""
    import ctypes.wintypes as wt
    from PIL import Image
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    # 有的进程里 GetWindowRect 的 argtypes 被别处改过（期望 LP__RECT），
    # 这里显式重置成 void*，免得 byref(RECT) 报 TypeError。
    try:
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.GetWindowRect.restype = ctypes.c_int
    except Exception:
        pass
    # 同理，GDI 这一票函数也可能被别处设了具体结构类型（LP__BMI）；这里全部显式声明，
    # 句柄一律按 void* 传，避免 int 截断或结构体类型不匹配。
    try:
        user32.GetWindowDC.argtypes = [ctypes.c_void_p]; user32.GetWindowDC.restype = ctypes.c_void_p
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]; user32.PrintWindow.restype = ctypes.c_int
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]; gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]; gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        gdi32.GetDIBits.restype = ctypes.c_int
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]; gdi32.DeleteObject.restype = ctypes.c_int
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]; gdi32.DeleteDC.restype = ctypes.c_int
    except Exception:
        pass
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        raise RuntimeError("窗口尺寸不对")
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)          # PW_RENDERFULLCONTENT

    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    bi = _BIH()
    bi.biSize = ctypes.sizeof(_BIH)
    bi.biWidth, bi.biHeight = w, -h
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    return Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB")



def _llmdown_half_server(port=11499):
    """假模型服务：吐两帧正文，然后 RST 断连（不发 done 帧）。

    模拟「模型说着说着网断了」，这才是能验「半句话有没有被保住」的场景；
    单纯连不上（11499 拒连）只验得到错误提示。
    """
    import socket as _sk
    import struct as _st
    import threading as _th
    srv = _sk.socket(_sk.AF_INET, _sk.SOCK_STREAM)
    srv.setsockopt(_sk.SOL_SOCKET, _sk.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(8)

    def _loop():
        while True:
            try:
                c, _a = srv.accept()
            except Exception:
                return
            try:
                c.recv(65536)
                frames = ('{"message":{"content":"这是半句"}}\n'
                          '{"message":{"content":"话，然后网断了"}}\n').encode("utf-8")
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                          b"Connection: close\r\n\r\n" + frames)
                time.sleep(0.2)
                c.setsockopt(_sk.SOL_SOCKET, _sk.SO_LINGER, _st.pack("ii", 1, 0))
                c.close()                                  # RST：不给 done，直接断
            except Exception:
                try:
                    c.close()
                except Exception:
                    pass

    _th.Thread(target=_loop, daemon=True).start()
    return srv


