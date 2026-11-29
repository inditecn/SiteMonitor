# -*- coding: utf-8 -*-
"""
站点监控 SiteMonitor
--------------------
无边框小窗，逐行显示网站 favicon + 绿/红灯，定时并发探测可用性。
配置保存在同目录 sites.json，图标缓存在 .cache/ 下。
运行：pythonw site_monitor.py  （或双击 启动监控.vbs）
"""

import ctypes
import hashlib
import json
import os
import queue
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.parse import urlparse

import tkinter as tk
import tkinter.font as tkfont

try:
    from PIL import Image, ImageTk
except Exception:
    ctypes.windll.user32.MessageBoxW(0, "缺少 Pillow 库\n\n请先执行：pip install pillow",
                                     "站点监控", 0x10)
    sys.exit(1)

import svgicon

# ----------------------------------------------------------------------------- 基础
APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0] if sys.argv[0] else __file__))
CONFIG_PATH = os.path.join(APP_DIR, "sites.json")
CACHE_DIR = os.path.join(APP_DIR, ".cache")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False           # 监控可用性：忽略证书链问题
SSL_CTX.verify_mode = ssl.CERT_NONE

# 配色
BG = "#FFFFFF"
BORDER = "#E1E5EA"
SEP = "#F1F3F6"
TEXT = "#1F2328"
SUB = "#6E7781"
MUTED = "#9AA4AE"
HOVER = "#F5F7FA"
BTN_HOVER = "#EDEFF3"
GREEN = "#22C55E"
GREEN_BG = "#DDF7E5"
RED = "#EF4444"
RED_BG = "#FDE4E4"
AMBER = "#F59E0B"
AMBER_BG = "#FDF0D5"
GREY = "#C6CDD5"
GREY_BG = "#F1F3F6"

FONT_FAMILY = "Microsoft YaHei UI"

DEFAULT_SITES = [
    {"name": "百度", "url": "https://www.baidu.com"},
    {"name": "腾讯", "url": "https://www.qq.com"},
    {"name": "GitHub", "url": "https://github.com"},
]

DEFAULT_CFG = {"interval": 30, "timeout": 8, "topmost": True, "mini": False,
               "mini_vertical": False, "pos": None, "sites": DEFAULT_SITES}


# ----------------------------------------------------------------------------- 配置
def load_config():
    cfg = dict(DEFAULT_CFG)
    cfg["sites"] = [dict(s) for s in DEFAULT_SITES]
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in ("interval", "timeout", "topmost", "mini", "mini_vertical", "pos"):
                if k in data:
                    cfg[k] = data[k]
            if isinstance(data.get("sites"), list) and data["sites"]:
                sites = []
                for s in data["sites"]:
                    if isinstance(s, dict) and s.get("url"):
                        sites.append({"name": s.get("name") or urlparse(s["url"]).netloc,
                                      "url": s["url"]})
                    elif isinstance(s, str) and s.strip():
                        u = s.strip()
                        if "://" not in u:
                            u = "https://" + u
                        sites.append({"name": urlparse(u).netloc, "url": u})
                if sites:
                    cfg["sites"] = sites
    except Exception:
        save_config(cfg)
    return cfg


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def parse_site_lines(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            name, url = line.split("|", 1)
            name, url = name.strip(), url.strip()
        else:
            name, url = "", line
        if not url:
            continue
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        if not name:
            name = urlparse(url).netloc
        out.append({"name": name, "url": url})
    return out


# ----------------------------------------------------------------------------- 网络
def _http_get(url, timeout=8, limit=None):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        data = r.read(limit) if limit else r.read()
    return data


def check_site(url, timeout):
    """返回 (是否正常, HTTP状态码, 耗时ms)"""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "*/*", "Cache-Control": "no-cache"})
    t0 = time.perf_counter()
    try:
        r = urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX)
        code = getattr(r, "status", 200) or 200
        try:
            r.read(64)
        except Exception:
            pass
        try:
            r.close()
        except Exception:
            pass
        ms = int((time.perf_counter() - t0) * 1000)
        return (200 <= code < 400), code, ms
    except urllib.error.HTTPError as e:
        ms = int((time.perf_counter() - t0) * 1000)
        try:
            e.close()
        except Exception:
            pass
        return False, e.code, ms
    except Exception:
        return False, 0, int((time.perf_counter() - t0) * 1000)


_TAG_RE = re.compile(r"<link\b[^>]*>", re.I)
_ATTR_RE = re.compile(r"""([\w:-]+)\s*=\s*["']([^"']*)["']""")


def _icon_links(html, root):
    big, small = [], []
    for m in _TAG_RE.finditer(html):
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(m.group(0))}
        rel = attrs.get("rel", "").lower()
        href = attrs.get("href", "").strip()
        if not href or "icon" not in rel:
            continue
        if href.startswith("//"):
            href = "https:" + href
        elif href.startswith("/"):
            href = root + href
        elif not href.lower().startswith("http"):
            href = root + "/" + href
        (big if "apple" in rel else small).append(href)
    return big + small


def _fit(im, px):
    w, h = im.size
    if w <= 0 or h <= 0:
        return im
    scale = px / float(max(w, h))
    size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
    if size != im.size:
        im = im.resize(size, Image.LANCZOS)
    return im


def fetch_favicon(url, px, timeout=6):
    """返回 PIL.Image(RGBA) 或 None"""
    p = urlparse(url)
    if not p.netloc:
        return None
    root = "%s://%s" % (p.scheme or "https", p.netloc)
    key = hashlib.md5(p.netloc.encode("utf-8")).hexdigest() + ".png"
    cf = os.path.join(CACHE_DIR, key)
    if os.path.exists(cf) and (time.time() - os.path.getmtime(cf) < 14 * 86400):
        try:
            return _fit(Image.open(cf).convert("RGBA"), px)
        except Exception:
            pass

    cands = []
    try:
        html = _http_get(root, timeout=timeout, limit=300000).decode("utf-8", "ignore")
        cands.extend(_icon_links(html, root))
    except Exception:
        pass
    cands += [root + "/apple-touch-icon.png", root + "/favicon.ico"]

    seen = set()
    for u in cands:
        if u in seen:
            continue
        seen.add(u)
        try:
            data = _http_get(u, timeout=timeout, limit=2 * 1024 * 1024)
        except Exception:
            continue
        head = data[:400].lstrip().lower()
        if head.startswith(b"<svg") or b"<svg" in head[:200]:
            im = svgicon.svg_to_image(data, px)
            if im is None:
                continue
        else:
            try:
                im = Image.open(BytesIO(data))
                im.load()
                im = im.convert("RGBA")
                if im.size[0] < 4 or im.size[1] < 4:
                    continue
            except Exception:
                continue
        im = _fit(im, px)
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            im.save(cf, "PNG")
        except Exception:
            pass
        return im
    return None


# ----------------------------------------------------------------------------- 界面
class MonitorApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.withdraw()
        self.cfg = load_config()
        self.sites = self.cfg["sites"]

        self.stat = ["unknown"] * len(self.sites)
        self.latency = [None] * len(self.sites)

        self.icon_imgs = {}      # netloc -> PIL.Image
        self._photos = {}        # (netloc, px) -> PhotoImage
        self._icon_tried = set()
        self._q = queue.Queue()
        self._gen = 0
        self._dirty = False
        self._hover_row = -1
        self._hover_btn = None
        self._btn_rect = {}
        self._drag = None
        self._moved = False
        self._last_check = None
        self.mini = bool(self.cfg.get("mini", False))
        self.m_vertical = bool(self.cfg.get("mini_vertical", False))
        self._mini_ctrl_hover = None
        self._mini_hover = -1
        self._tip = None
        self._tip_label = None
        self._tip_idx = -1

        self.S = self.winfo_fpixels("1i") / 96.0
        self._init_metrics()
        self._init_fonts()
        self._build()

        self.after(60, self._pump)
        self.after(120, self.refresh_all)
        self._schedule_tick()

    # -- 尺寸换算 -------------------------------------------------------------
    def s(self, v):
        return int(round(v * self.S))

    def _init_metrics(self):
        self.W_FULL = self.s(330)
        self.HEADER_H = self.s(44)
        self.ROW_H = self.s(46)
        self.FOOTER_H = self.s(26)
        self.PAD = self.s(14)
        self.ICON = self.s(20)
        self.ICON_PX = max(16, self.s(20))
        # 极小模式（图标条）
        self.M_ICON = self.s(19)
        self.M_GAP = self.s(7)
        self.M_PAD = self.s(6)
        self.CTRL_BTN = self.s(18)
        self.CTRL_SP = self.s(4)
        self.CTRL_GAP = self.s(8)
        self.CTRL_W = self.CTRL_BTN
        self.W = self._calc_w()

    def _mini_grid(self):
        """返回 (cols, rows)：横排一行，竖排一列"""
        n = max(1, len(self.sites))
        return (1, n) if self.m_vertical else (n, 1)

    def _mini_geom(self):
        cols, rows = self._mini_grid()
        step = self.M_ICON + self.M_GAP
        iw = cols * self.M_ICON + (cols - 1) * self.M_GAP
        ih = rows * self.M_ICON + (rows - 1) * self.M_GAP
        cw, ch = self.CTRL_W, self.CTRL_BTN
        g = {"cols": cols, "rows": rows, "step": step, "iw": iw, "ih": ih}
        if self.m_vertical:
            w = max(iw, cw)
            g["W"] = self.M_PAD * 2 + w
            g["H"] = self.M_PAD * 2 + ih + self.CTRL_GAP + ch
            g["icon_x0"] = self.M_PAD + (w - iw) // 2
            g["icon_y0"] = self.M_PAD
            g["ctrl_x0"] = self.M_PAD + (w - cw) // 2
            g["ctrl_y0"] = self.M_PAD + ih + self.CTRL_GAP
        else:
            g["W"] = self.M_PAD * 2 + iw + self.CTRL_GAP + cw
            g["H"] = self.M_PAD * 2 + ih
            g["icon_x0"] = self.M_PAD
            g["icon_y0"] = self.M_PAD
            g["ctrl_x0"] = self.M_PAD + iw + self.CTRL_GAP
            g["ctrl_y0"] = self.M_PAD + (ih - ch) // 2
        g["ctrls"] = {"layout": (g["ctrl_x0"], g["ctrl_y0"])}
        return g

    def _calc_w(self):
        if not self.mini:
            return self.W_FULL
        return self._mini_geom()["W"]

    def _calc_h(self):
        if self.mini:
            return self._mini_geom()["H"]
        rows = max(1, len(self.sites))
        body_h = min(rows * self.ROW_H, self.s(430))
        return self.HEADER_H + body_h + self.FOOTER_H

    def _init_fonts(self):
        f = FONT_FAMILY
        self.f_title = tkfont.Font(family=f, size=-self.s(13), weight="bold")
        self.f_name = tkfont.Font(family=f, size=-self.s(12))
        self.f_small = tkfont.Font(family=f, size=-self.s(10))
        self.f_stat = tkfont.Font(family=f, size=-self.s(10))

    # -- 构建 ---------------------------------------------------------------
    def _build(self):
        self.overrideredirect(True)
        self.configure(bg=BORDER)
        if self.cfg.get("topmost", True):
            self.attributes("-topmost", True)
        try:
            self.attributes("-alpha", 1.0)
        except Exception:
            pass

        self.outer = tk.Frame(self, bg=BG)
        self.outer.pack(fill="both", expand=True, padx=1, pady=1)

        self.header = tk.Canvas(self.outer, bg=BG, highlightthickness=0, bd=0,
                                width=self.W, height=self.HEADER_H)
        self.header.pack(fill="x", side="top")

        self.body = tk.Canvas(self.outer, bg=BG, highlightthickness=0, bd=0,
                              width=self.W, yscrollincrement=self.ROW_H)
        self.body.pack(fill="both", expand=True)

        self.footer = tk.Canvas(self.outer, bg=BG, highlightthickness=0, bd=0,
                                width=self.W, height=self.FOOTER_H)
        self.footer.pack(fill="x", side="bottom")

        self.mini_canvas = tk.Canvas(self.outer, bg=BG, highlightthickness=0, bd=0,
                                     width=self.W)
        if self.mini:
            self.header.pack_forget()
            self.body.pack_forget()
            self.footer.pack_forget()
            self.mini_canvas.pack(fill="both", expand=True)

        self._bind_events()
        self._place_window()
        self.recalc_height()
        try:
            self.iconbitmap(os.path.join(APP_DIR, "app.ico"))
        except Exception:
            pass
        self.deiconify()
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            pref = ctypes.c_int(2)   # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        except Exception:
            pass

    def _place_window(self):
        pos = self.cfg.get("pos")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            x, y = int(pos[0]), int(pos[1])
            x = max(0, min(x, sw - self.W))
            y = max(0, min(y, sh - 80))
        else:
            x = sw - self.W - self.s(28)
            y = sh - self.s(120) - self.s(220)
        self._x, self._y = x, y
        self.geometry("+%d+%d" % (x, y))

    def recalc_height(self):
        self.W = self._calc_w()
        total = self._calc_h() + 2
        if self.mini:
            self.mini_canvas.configure(width=self.W, height=total - 2)
        else:
            rows = max(1, len(self.sites))
            body_h = min(rows * self.ROW_H, self.s(430))
            self.body.configure(height=body_h, scrollregion=(0, 0, self.W, rows * self.ROW_H))
            self.body.yview_moveto(0)
        if self.cfg.get("pos") is None:
            self._x = self.winfo_screenwidth() - self.W - self.s(28)
            self._y = self.winfo_screenheight() - total - self.s(80)
        self.geometry("%dx%d+%d+%d" % (self.W, total, self._x, self._y))

    # -- 事件 ---------------------------------------------------------------
    def _bind_events(self):
        h = self.header
        h.bind("<ButtonPress-1>", self._hdr_press)
        h.bind("<B1-Motion>", self._hdr_drag)
        h.bind("<ButtonRelease-1>", self._hdr_release)
        h.bind("<Motion>", self._hdr_motion)
        h.bind("<Double-Button-1>", lambda e: self.refresh_all())

        b = self.body
        b.bind("<Motion>", self._body_motion)
        b.bind("<Leave>", lambda e: self._set_hover_row(-1))
        b.bind("<Double-Button-1>", self._body_open)
        b.bind("<Button-3>", self._body_menu)
        b.bind("<MouseWheel>", self._wheel)

        m = self.mini_canvas
        m.bind("<ButtonPress-1>", self._mini_press)
        m.bind("<B1-Motion>", self._mini_drag)
        m.bind("<ButtonRelease-1>", self._mini_release)
        m.bind("<Motion>", self._mini_motion)
        m.bind("<Leave>", self._mini_leave)
        m.bind("<Double-Button-1>", self._mini_open)
        m.bind("<Button-3>", self._mini_menu)

    def _hdr_press(self, e):
        self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())
        self._moved = False
        self._press = (e.x, e.y)

    def _hdr_drag(self, e):
        if self._drag is None:
            return
        if abs(e.x - self._press[0]) > 3 or abs(e.y - self._press[1]) > 3:
            self._moved = True
            self._x = e.x_root - self._drag[0]
            self._y = e.y_root - self._drag[1]
            self.geometry("+%d+%d" % (self._x, self._y))

    def _hdr_release(self, e):
        btn = self._hit_btn(e.x, e.y)
        moved = self._moved
        self._drag = None
        if moved:
            self.cfg["pos"] = [self._x, self._y]
            save_config(self.cfg)
            return
        if btn == "close":
            self.quit_app()
        elif btn == "refresh":
            self.refresh_all()
        elif btn == "settings":
            self.open_settings()
        elif btn == "pin":
            self.toggle_topmost()
        elif btn == "mini":
            self.set_mini(True)

    def _hit_btn(self, x, y):
        for k, (cx, cy, r) in self._btn_rect.items():
            if abs(x - cx) <= r and abs(y - cy) <= r:
                return k
        return None

    def _hdr_motion(self, e):
        b = self._hit_btn(e.x, e.y)
        if b != self._hover_btn:
            self._hover_btn = b
            self.redraw_header()
        self.configure(cursor="hand2" if b else "")

    def _body_motion(self, e):
        y = self.body.canvasy(e.y)
        row = int(y // self.ROW_H) if self.sites else -1
        if row >= len(self.sites):
            row = -1
        self._set_hover_row(row)

    def _set_hover_row(self, row):
        if row != self._hover_row:
            self._hover_row = row
            self.redraw_body()
            self.body.configure(cursor="hand2" if row >= 0 else "")

    def _body_open(self, e):
        row = int(self.body.canvasy(e.y) // self.ROW_H)
        if 0 <= row < len(self.sites):
            try:
                os.startfile(self.sites[row]["url"])
            except Exception:
                pass

    def _wheel(self, e):
        step = -1 if e.delta > 0 else 1
        self.body.yview_scroll(step, "units")
        self._body_motion(e)

    def _body_menu(self, e):
        row = int(self.body.canvasy(e.y) // self.ROW_H)
        m = tk.Menu(self, tearoff=0)
        if 0 <= row < len(self.sites):
            site = self.sites[row]
            m.add_command(label="打开网站", command=lambda: os.startfile(site["url"]))
            m.add_command(label="复制网址", command=lambda: self._copy(site["url"]))
            m.add_command(label="检查这一项", command=lambda: self.refresh_one(row))
            m.add_separator()
            m.add_command(label="移除该站点", command=lambda: self.remove_site(row))
            m.add_separator()
        m.add_command(label="立即全部检查", command=self.refresh_all)
        m.add_command(label="进入极小模式", command=lambda: self.set_mini(True))
        m.add_command(label="站点设置…", command=self.open_settings)
        m.add_command(label="取消置顶" if self.cfg.get("topmost", True) else "窗口置顶",
                      command=self.toggle_topmost)
        m.add_separator()
        m.add_command(label="退出", command=self.quit_app)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def toggle_topmost(self):
        self.cfg["topmost"] = not self.cfg.get("topmost", True)
        self.attributes("-topmost", bool(self.cfg["topmost"]))
        save_config(self.cfg)
        self.redraw_header()

    def _copy(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)

    def remove_site(self, row):
        if 0 <= row < len(self.sites):
            self.sites.pop(row)
            self.stat.pop(row)
            self.latency.pop(row)
            self.cfg["sites"] = self.sites
            save_config(self.cfg)
            self._hover_row = -1
            self.recalc_height()
            self.refresh_all()

    def quit_app(self):
        try:
            self.cfg["pos"] = [self._x, self._y]
            save_config(self.cfg)
        except Exception:
            pass
        self.destroy()

    # -- 绘制 ---------------------------------------------------------------
    def _ellipsize(self, text, font, maxw):
        if font.measure(text) <= maxw:
            return text
        while text and font.measure(text + "…") > maxw:
            text = text[:-1]
        return (text + "…") if text else ""

    def redraw_header(self):
        c = self.header
        c.delete("all")
        W, H = self.W, self.HEADER_H
        c.create_text(self.PAD, H / 2.0, text="站点监控", anchor="w",
                      font=self.f_title, fill=TEXT)
        ok = sum(1 for s in self.stat if s == "ok")
        tot = len(self.sites)
        tx = self.PAD + self.f_title.measure("站点监控") + self.s(8)
        c.create_text(tx, H / 2.0 + self.s(1), text="%d/%d 正常" % (ok, tot),
                      anchor="w", font=self.f_stat, fill=SUB)

        self._btn_rect = {}
        bx = W - self.PAD
        for kind in ("close", "settings", "mini", "pin", "refresh"):
            cx = bx - self.s(9)
            self._btn_rect[kind] = (cx, H / 2.0, self.s(10))
            if self._hover_btn == kind:
                r = self.s(9)
                c.create_oval(cx - r, H / 2.0 - r, cx + r, H / 2.0 + r,
                              fill=BTN_HOVER, outline="")
            self._draw_btn(c, kind, cx, H / 2.0, self.s(8))
            bx = cx - self.s(23)
        c.create_line(0, H - 0.5, W, H - 0.5, fill=SEP)

    def _draw_btn(self, c, kind, x, y, r):
        col = SUB if self._hover_btn == kind else "#7C858F"
        lw = max(1, self.s(1.2))
        if kind == "close":
            d = r * 0.56
            c.create_line(x - d, y - d, x + d, y + d, fill=col, width=lw, capstyle="round")
            c.create_line(x - d, y + d, x + d, y - d, fill=col, width=lw, capstyle="round")
        elif kind == "settings":
            d = r * 0.6
            for k in (-1, 0, 1):
                yy = y + k * r * 0.44
                c.create_line(x - d, yy, x + d, yy, fill=col, width=lw, capstyle="round")
        elif kind == "pin":
            d = r * 0.62
            on = bool(self.cfg.get("topmost", True))
            c.create_polygon(x, y - d * 0.95, x + d * 0.78, y + d * 0.12,
                             x - d * 0.78, y + d * 0.12,
                             fill=col if on else "", outline=col)
            c.create_line(x - d * 0.55, y + d * 0.65, x + d * 0.55, y + d * 0.65,
                          fill=col, width=lw, capstyle="round")
        elif kind == "mini":
            # 两个错位方框：切换图标模式
            d = r * 0.7
            c.create_rectangle(x - d, y - d, x + d * 0.35, y + d * 0.35,
                               fill="", outline=col, width=lw)
            c.create_rectangle(x - d * 0.2, y - d * 0.2, x + d, y + d,
                               fill=BG, outline=col, width=lw)
        elif kind == "refresh":
            d = r * 0.62
            c.create_arc(x - d, y - d, x + d, y + d, start=60, extent=270,
                         style="arc", outline=col, width=lw)
            px_, py_ = x + d * 0.5, y - d * 0.866
            c.create_polygon(px_ + d * 0.5, py_ - d * 0.12,
                             px_ - d * 0.18, py_ - d * 0.52,
                             px_ - d * 0.2, py_ + d * 0.36,
                             fill=col, outline=col)

    def redraw_footer(self):
        c = self.footer
        c.delete("all")
        W, H = self.W, self.FOOTER_H
        c.create_line(0, 0.5, W, 0.5, fill=SEP)
        stamp = time.strftime("%H:%M:%S", time.localtime(self._last_check)) if self._last_check else "--:--:--"
        c.create_text(self.PAD, H / 2.0 + self.s(1), text="上次检查 " + stamp,
                      anchor="w", font=self.f_small, fill=MUTED)
        c.create_text(W - self.PAD, H / 2.0 + self.s(1),
                      text="每 %d 秒" % int(self.cfg.get("interval", 30)),
                      anchor="e", font=self.f_small, fill=MUTED)

    def redraw_body(self):
        c = self.body
        c.delete("all")
        W, ROW = self.W, self.ROW_H
        right_x = W - self.PAD
        for i, site in enumerate(self.sites):
            y0 = i * ROW
            cy = y0 + ROW / 2.0
            if i == self._hover_row:
                c.create_rectangle(0, y0, W, y0 + ROW, fill=HOVER, outline="")
            if i > 0:
                c.create_line(self.PAD, y0, W - self.PAD, y0, fill=SEP)

            # 图标
            netloc = urlparse(site["url"]).netloc
            ph = self._photo(netloc, self.ICON)
            ix = self.PAD + self.ICON / 2.0
            if ph is not None:
                c.create_image(ix, cy, image=ph)
            else:
                self._draw_placeholder(c, ix, cy, site.get("name") or netloc, self.ICON)

            # 灯
            lamp_x = right_x - self.s(7)
            self._draw_lamp(c, lamp_x, cy, self.stat[i])

            # 延迟 / 状态码
            info = self._info_text(i)
            if info:
                c.create_text(lamp_x - self.s(14), cy + self.s(0.5), text=info,
                              anchor="e", font=self.f_small, fill=MUTED)
                name_max = lamp_x - self.s(14) - self.f_small.measure(info) - self.s(14) \
                    - (self.PAD + self.ICON + self.s(11))
            else:
                name_max = lamp_x - self.s(16) - (self.PAD + self.ICON + self.s(11))
            name = self._ellipsize(site.get("name") or netloc, self.f_name, max(self.s(40), name_max))
            c.create_text(self.PAD + self.ICON + self.s(11), cy, text=name,
                          anchor="w", font=self.f_name, fill=TEXT)

    def _info_text(self, i):
        st = self.stat[i]
        if st == "checking":
            return "检查中"
        if st == "unknown":
            return ""
        code, ms = self.latency[i] or (0, 0)
        if st == "ok":
            return "%dms" % ms
        if code:
            return "HTTP %d" % code
        return "无法连接"

    def _draw_lamp(self, c, x, y, st):
        if st == "ok":
            fg, bgc = GREEN, GREEN_BG
        elif st == "fail":
            fg, bgc = RED, RED_BG
        elif st == "checking":
            fg, bgc = AMBER, AMBER_BG
        else:
            fg, bgc = GREY, GREY_BG
        outer = self.s(7)
        inner = self.s(5)
        c.create_oval(x - outer, y - outer, x + outer, y + outer, fill=bgc, outline="")
        c.create_oval(x - inner, y - inner, x + inner, y + inner, fill=fg, outline="")

    def _draw_placeholder(self, c, x, y, name, size=None):
        size = size or self.ICON
        r = size / 2.0
        palette = ["#4C8DFF", "#10B981", "#F59E0B", "#8B5CF6", "#EF4444", "#0EA5E9"]
        col = palette[sum(ord(ch) for ch in (name or "?")) % len(palette)]
        c.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="")
        ch = (name or "?").strip()[:1].upper()
        c.create_text(x, y + self.s(0.5), text=ch, fill="#FFFFFF",
                      font=tkfont.Font(family=FONT_FAMILY, size=-int(size * 0.55), weight="bold"))

    def _photo(self, netloc, px):
        key = (netloc, px)
        ph = self._photos.get(key)
        if ph is not None:
            return ph
        im = self.icon_imgs.get(netloc)
        if im is None:
            return None
        im2 = im if max(im.size) == px else _fit(im, px)
        try:
            ph = ImageTk.PhotoImage(im2, master=self)
        except Exception:
            return None
        self._photos[key] = ph
        return ph

    # -- 极小模式 -----------------------------------------------------------
    def _apply_mode_layout(self):
        if self.mini:
            self.header.pack_forget()
            self.body.pack_forget()
            self.footer.pack_forget()
            if not self.mini_canvas.winfo_ismapped():
                self.mini_canvas.pack(fill="both", expand=True)
        else:
            self.mini_canvas.pack_forget()
            self.header.pack(fill="x", side="top")
            self.body.pack(fill="both", expand=True)
            self.footer.pack(fill="x", side="bottom")

    def _anchor_right(self, old_w):
        self._x = max(0, self._x + old_w - self.W)
        sh = self.winfo_screenheight()
        self._y = max(0, min(self._y, sh - (self._calc_h() + 2) - self.s(6)))
        self.geometry("%dx%d+%d+%d" % (self.W, self._calc_h() + 2, self._x, self._y))
        self.cfg["pos"] = [self._x, self._y]
        save_config(self.cfg)

    def set_mini(self, on):
        on = bool(on)
        if on == self.mini:
            return
        old_w = self.winfo_width() or self.W
        self.mini = on
        self.cfg["mini"] = on
        save_config(self.cfg)
        self._hide_tip()
        self._mini_hover = -1
        self._mini_ctrl_hover = None
        self._hover_btn = None
        self._apply_mode_layout()
        self.recalc_height()
        self._anchor_right(old_w)
        self.redraw_all()

    def toggle_vertical(self):
        old_w = self.winfo_width() or self.W
        self.m_vertical = not self.m_vertical
        self.cfg["mini_vertical"] = self.m_vertical
        self._hide_tip()
        self._mini_hover = -1
        self._mini_ctrl_hover = None
        self.recalc_height()
        self._anchor_right(old_w)
        self.redraw_all()

    def _mini_hit(self, x, y):
        """返回 ('ctrl', kind) / ('site', idx) / (None, None)"""
        g = self._mini_geom()
        b = self.CTRL_BTN
        for kind, (cx, cy) in g["ctrls"].items():
            if cx <= x <= cx + b and cy <= y <= cy + b:
                return "ctrl", kind
        step = g["step"]
        for i in range(len(self.sites)):
            col, row = i % g["cols"], i // g["cols"]
            x0 = g["icon_x0"] + col * step
            y0 = g["icon_y0"] + row * step
            if x0 <= x <= x0 + self.M_ICON and y0 <= y <= y0 + self.M_ICON:
                return "site", i
        return None, None

    def _mini_index_at(self, x, y):
        kind, val = self._mini_hit(x, y)
        return val if kind == "site" else -1

    def redraw_mini(self):
        c = self.mini_canvas
        c.delete("all")
        g = self._mini_geom()
        step = g["step"]
        for i, site in enumerate(self.sites):
            col, row = i % g["cols"], i // g["cols"]
            x0 = g["icon_x0"] + col * step
            y0 = g["icon_y0"] + row * step
            cx, cy = x0 + self.M_ICON / 2.0, y0 + self.M_ICON / 2.0
            if i == self._mini_hover:
                p = self.s(3)
                c.create_rectangle(x0 - p, y0 - p, x0 + self.M_ICON + p, y0 + self.M_ICON + p,
                                   fill=HOVER, outline="")
            netloc = urlparse(site["url"]).netloc
            ph = self._photo(netloc, self.M_ICON)
            if ph is not None:
                c.create_image(cx, cy, image=ph)
            else:
                self._draw_placeholder(c, cx, cy, site.get("name") or netloc, self.M_ICON)
            dx = x0 + self.M_ICON - self.s(1)
            dy = y0 + self.s(1)
            self._draw_dot(c, dx, dy, self.stat[i])
        for kind, (bx, by) in g["ctrls"].items():
            self._draw_ctrl(c, kind, bx, by)

    def _draw_dot(self, c, x, y, st):
        fg = {"ok": GREEN, "fail": RED, "checking": AMBER}.get(st, GREY)
        ring = self.s(4.6)
        r = self.s(3.2)
        c.create_oval(x - ring, y - ring, x + ring, y + ring, fill=BG, outline="")
        c.create_oval(x - r, y - r, x + r, y + r, fill=fg, outline="")

    def _draw_ctrl(self, c, kind, x, y):
        b = self.CTRL_BTN
        on = self._mini_ctrl_hover == kind
        if on:
            c.create_rectangle(x, y, x + b, y + b, fill=BTN_HOVER, outline="")
        cx, cy = x + b / 2.0, y + b / 2.0
        col = SUB if on else "#8A939D"
        lw = max(1, self.s(1.2))
        d = b * 0.28
        if kind == "min":
            c.create_line(cx - d, cy + b * 0.12, cx + d, cy + b * 0.12,
                          fill=col, width=lw, capstyle="round")
        elif kind == "restore":
            c.create_line(cx - d, cy + d * 0.35, cx, cy - d * 0.45, cx + d, cy + d * 0.35,
                          fill=col, width=lw, capstyle="round", joinstyle="round")
            c.create_line(cx - d, cy + d * 0.95, cx + d, cy + d * 0.95,
                          fill=col, width=lw, capstyle="round")
        elif kind == "layout":
            # 两条平行短线：方向即当前排列
            half = self.s(4.8)
            gap2 = self.s(3.4)
            w2 = max(1, self.s(1.8))
            if self.m_vertical:
                for ox in (-gap2, gap2):
                    c.create_line(cx + ox, cy - half, cx + ox, cy + half,
                                  fill=col, width=w2, capstyle="round")
            else:
                for oy in (-gap2, gap2):
                    c.create_line(cx - half, cy + oy, cx + half, cy + oy,
                                  fill=col, width=w2, capstyle="round")

    def _mini_press(self, e):
        self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())
        self._moved = False
        self._press = (e.x, e.y)

    def _mini_drag(self, e):
        self._hdr_drag(e)

    def _mini_release(self, e):
        moved = self._moved
        self._drag = None
        if moved:
            self.cfg["pos"] = [self._x, self._y]
            save_config(self.cfg)
            return
        kind, val = self._mini_hit(e.x, e.y)
        if kind == "ctrl" and val == "layout":
            self.toggle_vertical()

    def _mini_motion(self, e):
        kind, val = self._mini_hit(e.x, e.y)
        ch = val if kind == "ctrl" else None
        hov = val if kind == "site" else -1
        if ch != self._mini_ctrl_hover or hov != self._mini_hover:
            self._mini_ctrl_hover = ch
            self._mini_hover = hov
            self.redraw_mini()
            self.mini_canvas.configure(
                cursor="hand2" if (kind is not None) else "")
        if kind == "site":
            self._show_tip(val, e.x_root, e.y_root)
        elif kind == "ctrl":
            self._show_text_tip("切换为纵向" if not self.m_vertical else "切换为横向",
                                e.x_root, e.y_root)
        else:
            self._hide_tip()

    def _mini_leave(self, e):
        self._mini_hover = -1
        self._mini_ctrl_hover = None
        self.redraw_mini()
        self._hide_tip()

    def _mini_open(self, e):
        i = self._mini_index_at(e.x, e.y)
        if 0 <= i < len(self.sites):
            try:
                os.startfile(self.sites[i]["url"])
            except Exception:
                pass

    def _mini_menu(self, e):
        i = self._mini_index_at(e.x, e.y)
        m = tk.Menu(self, tearoff=0)
        if 0 <= i < len(self.sites):
            site = self.sites[i]
            m.add_command(label="打开 " + site["name"], command=lambda: os.startfile(site["url"]))
            m.add_command(label="检查这一项", command=lambda: self.refresh_one(i))
            m.add_separator()
        m.add_command(label="纵向排列" if not self.m_vertical else "横向排列",
                      command=self.toggle_vertical)
        m.add_command(label="退出极小模式", command=lambda: self.set_mini(False))
        m.add_command(label="立即全部检查", command=self.refresh_all)
        m.add_command(label="站点设置…", command=self.open_settings)
        m.add_command(label="取消置顶" if self.cfg.get("topmost", True) else "窗口置顶",
                      command=self.toggle_topmost)
        m.add_separator()
        m.add_command(label="退出", command=self.quit_app)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _status_word(self, i):
        st = self.stat[i]
        if st == "checking":
            return "检查中…"
        if st == "unknown":
            return "未检查"
        code, ms = self.latency[i] or (0, 0)
        if st == "ok":
            return "正常 · %dms" % ms
        if code:
            return "异常 · HTTP %d" % code
        return "异常 · 无法连接"

    def _show_tip(self, i, x_root, y_root):
        self._show_text_tip("%s　%s" % (self.sites[i]["name"], self._status_word(i)),
                            x_root, y_root)

    def _show_text_tip(self, text, x_root, y_root):
        if self._tip is None:
            self._tip = tk.Toplevel(self)
            self._tip.overrideredirect(True)
            self._tip.attributes("-topmost", True)
            self._tip_label = tk.Label(self._tip, text="", bg="#2B3038", fg="#FFFFFF",
                                       font=self.f_small, bd=0,
                                       padx=self.s(8), pady=self.s(3))
            self._tip_label.pack()
        self._tip_label.configure(text=text)
        self._tip.update_idletasks()
        tw = self._tip.winfo_reqwidth()
        th = self._tip.winfo_reqheight()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = max(self.s(4), min(x_root - tw // 2, sw - tw - self.s(4)))
        y = y_root + th + self.s(8)
        if y + th > sh - self.s(4):
            y = y_root - th - self.s(12)
        self._tip.geometry("+%d+%d" % (x, y))
        self._tip_idx = text
        self._tip.deiconify()

    def _hide_tip(self):
        if self._tip is not None:
            try:
                self._tip.withdraw()
            except Exception:
                pass
        self._tip_idx = -1

    # -- 探测 ---------------------------------------------------------------
    def _schedule_tick(self):
        interval = max(5, int(self.cfg.get("interval", 30)))
        self._tick_id = self.after(interval * 1000, self._on_tick)

    def _on_tick(self):
        self.refresh_all()
        self._schedule_tick()

    def refresh_all(self):
        self._gen += 1
        gen = self._gen
        self.stat = ["checking"] * len(self.sites)
        self.latency = [None] * len(self.sites)
        self.redraw_all()
        if not self.sites:
            return
        sites = list(self.sites)
        timeout = float(self.cfg.get("timeout", 8))
        px = self.ICON_PX
        threading.Thread(target=self._worker, args=(gen, sites, timeout, px),
                         daemon=True).start()

    def refresh_one(self, row):
        if not (0 <= row < len(self.sites)):
            return
        self.stat[row] = "checking"
        self.redraw_all()
        gen = self._gen
        site = self.sites[row]
        timeout = float(self.cfg.get("timeout", 8))

        def run():
            ok, code, ms = check_site(site["url"], timeout)
            self._q.put(("status", gen, row, ok, code, ms))

        threading.Thread(target=run, daemon=True).start()

    def _worker(self, gen, sites, timeout, px):
        results = [None] * len(sites)

        def task(idx):
            site = sites[idx]
            ok, code, ms = check_site(site["url"], timeout)
            self._q.put(("status", gen, idx, ok, code, ms))
            netloc = urlparse(site["url"]).netloc
            if netloc not in self._icon_tried:
                self._icon_tried.add(netloc)
                img = fetch_favicon(site["url"], px)
                if img is not None:
                    self._q.put(("icon", netloc, img))

        with ThreadPoolExecutor(max_workers=min(8, len(sites))) as ex:
            list(ex.map(task, range(len(sites))))
        self._q.put(("done", gen, time.time(), results))

    # -- 消息泵 -------------------------------------------------------------
    def _pump(self):
        try:
            while True:
                msg = self._q.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        if self._dirty:
            self._dirty = False
            self.redraw_all()
        self.after(70, self._pump)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "status":
            _, gen, idx, ok, code, ms = msg
            if gen != self._gen or idx >= len(self.sites):
                return
            self.stat[idx] = "ok" if ok else "fail"
            self.latency[idx] = (code, ms)
            self._dirty = True
        elif kind == "icon":
            _, netloc, img = msg
            self.icon_imgs[netloc] = img
            self._photos = {k: v for k, v in self._photos.items() if k[0] != netloc}
            self._dirty = True
        elif kind == "done":
            _, gen, ts, _ = msg
            if gen == self._gen:
                self._last_check = ts
                self._dirty = True

    # -- 设置窗口 -----------------------------------------------------------
    def open_settings(self):
        w = tk.Toplevel(self)
        w.title("站点设置")
        try:
            w.iconbitmap(os.path.join(APP_DIR, "app.ico"))
        except Exception:
            pass
        w.configure(bg=BG)
        w.resizable(False, False)
        try:
            w.transient(self)
        except Exception:
            pass

        pad = self.s(16)
        f = tkfont.Font(family=FONT_FAMILY, size=-self.s(12))
        fh = tkfont.Font(family=FONT_FAMILY, size=-self.s(13), weight="bold")
        fs = tkfont.Font(family=FONT_FAMILY, size=-self.s(10))

        tk.Label(w, text="监控站点", bg=BG, fg=TEXT, font=fh, anchor="w").pack(
            fill="x", padx=pad, pady=(pad, self.s(4)))
        tk.Label(w, text="每行一个，格式：名称 | 网址　（名称可省略，支持 http/https）",
                 bg=BG, fg=SUB, font=fs, anchor="w").pack(fill="x", padx=pad)

        txt = tk.Text(w, height=9, width=44, font=f, bg="#FAFBFC", fg=TEXT,
                      insertbackground=TEXT, relief="flat", highlightthickness=1,
                      highlightbackground="#DCE1E8", highlightcolor="#4C8DFF",
                      padx=self.s(8), pady=self.s(6), wrap="none")
        txt.pack(padx=pad, pady=(self.s(8), self.s(10)))
        content = "\n".join("%s | %s" % (s["name"], s["url"]) for s in self.sites)
        txt.insert("1.0", content)

        row = tk.Frame(w, bg=BG)
        row.pack(fill="x", padx=pad, pady=(0, self.s(6)))
        tk.Label(row, text="检查间隔", bg=BG, fg=SUB, font=fs).pack(side="left")
        iv = tk.StringVar(value=str(int(self.cfg.get("interval", 30))))
        sb = tk.Spinbox(row, from_=5, to=3600, increment=5, width=6, textvariable=iv,
                        font=f, relief="flat", bg="#FAFBFC", highlightthickness=1,
                        highlightbackground="#DCE1E8", buttonbackground="#F1F3F6")
        sb.pack(side="left", padx=(self.s(8), self.s(4)))
        tk.Label(row, text="秒", bg=BG, fg=SUB, font=fs).pack(side="left")
        chk_v = tk.BooleanVar(value=bool(self.cfg.get("topmost", True)))
        chk = tk.Checkbutton(row, text="窗口置顶", variable=chk_v, bg=BG, fg=SUB,
                             font=fs, activebackground=BG, selectcolor=BG,
                             highlightthickness=0, bd=0)
        chk.pack(side="right")

        btns = tk.Frame(w, bg=BG)
        btns.pack(fill="x", padx=pad, pady=(0, pad))

        def make_btn(parent, text, cmd, primary=False):
            b = tk.Button(parent, text=text, command=cmd, font=f, bd=0,
                          relief="flat", cursor="hand2",
                          bg="#2F6FED" if primary else "#F1F3F6",
                          fg="#FFFFFF" if primary else TEXT,
                          activebackground="#255FD0" if primary else "#E6E9EE",
                          activeforeground="#FFFFFF" if primary else TEXT,
                          padx=self.s(16), pady=self.s(6))
            return b

        def do_save():
            sites = parse_site_lines(txt.get("1.0", "end"))
            if not sites:
                return
            self.cfg["sites"] = sites
            self.sites = sites
            try:
                self.cfg["interval"] = max(5, int(iv.get()))
            except Exception:
                self.cfg["interval"] = 30
            self.cfg["topmost"] = bool(chk_v.get())
            self.attributes("-topmost", self.cfg["topmost"])
            save_config(self.cfg)
            self.stat = ["unknown"] * len(sites)
            self.latency = [None] * len(sites)
            self.icon_imgs = {}
            self._photos = {}
            self._icon_tried = set()
            self._hover_row = -1
            try:
                self._tick_id and self.after_cancel(self._tick_id)
            except Exception:
                pass
            self._schedule_tick()
            self.recalc_height()
            self.redraw_all()
            w.destroy()
            self.refresh_all()

        make_btn(btns, "取消", w.destroy).pack(side="right", padx=(self.s(8), 0))
        make_btn(btns, "保存并检查", do_save, True).pack(side="right")

        w.update_idletasks()
        ww, wh = w.winfo_reqwidth(), w.winfo_reqheight()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        x = self._x + (self.W - ww) // 2
        y = self._y + self.s(20)
        x = max(self.s(8), min(x, sw - ww - self.s(8)))
        y = max(self.s(8), min(y, sh - wh - self.s(40)))
        w.geometry("+%d+%d" % (x, y))
        w.attributes("-topmost", True)
        w.grab_set()
        w.focus_force()
        txt.focus_set()

    # -- 其它 ---------------------------------------------------------------
    def redraw_all(self):
        if self.mini:
            self.redraw_mini()
        else:
            self.redraw_header()
            self.redraw_body()
            self.redraw_footer()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    app = MonitorApp()
    app.protocol("WM_DELETE_WINDOW", app.quit_app)
    app.mainloop()


if __name__ == "__main__":
    main()
