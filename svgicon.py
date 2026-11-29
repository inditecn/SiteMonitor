# -*- coding: utf-8 -*-
"""
svgicon.py —— 极简 SVG 栅格化，仅用于把 SVG 格式的 favicon 转成 PIL 图像。

支持：viewBox / width / height、g 继承、transform(translate/scale/rotate/matrix)、
rect(含圆角) / circle / ellipse / line / polygon / polyline / path
（M L H V C S Q T A Z，A 按直线近似）、fill/stroke/描边宽度、linearGradient 取首色。

不支持：渐变光影、clipPath、mask、filter、text、image、use。遇到就跳过该元素。
"""

import math
import re
import xml.etree.ElementTree as ET

from PIL import Image, ImageDraw

_NUM = re.compile(r"-?\d*\.?\d+(?:[eE][-+]?\d+)?")
_TAGFIX = re.compile(r"\sxmlns(:\w+)?=\"[^\"]*\"")

_NAMED = {
    "white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 0, 0),
    "green": (0, 128, 0), "blue": (0, 0, 255), "gray": (128, 128, 128),
    "grey": (128, 128, 128), "silver": (192, 192, 192), "orange": (255, 165, 0),
    "yellow": (255, 255, 0), "purple": (128, 0, 128), "pink": (255, 192, 203),
    "navy": (0, 0, 128), "teal": (0, 128, 128), "gold": (255, 215, 0),
    "brown": (165, 42, 42), "cyan": (0, 255, 255), "magenta": (255, 0, 255),
    "lime": (0, 255, 0), "olive": (128, 128, 0), "maroon": (128, 0, 0),
}


def _len(v, default=0.0):
    if v is None:
        return float(default)
    if isinstance(v, (int, float)):
        return float(v)
    v = str(v).strip()
    m = _NUM.match(v)
    if not m:
        return float(default)
    val = float(m.group(0))
    if v.endswith("%"):
        return val / 100.0 * 64.0
    return val


def _color(v, grads):
    if not v:
        return None
    v = str(v).strip().lower()
    if v in ("none", "transparent"):
        return None
    if v.startswith("url("):
        m = re.search(r"#([-\w.]+)", v)
        return grads.get(m.group(1)) if m else None
    if v.startswith("#"):
        h = v[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) >= 6:
            try:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
            except ValueError:
                return None
        return None
    m = re.match(r"rgba?\(([^)]*)\)", v)
    if m:
        parts = [p for p in re.split(r"[,\s/]+", m.group(1).strip()) if p]
        try:
            r, g, b = (int(float(p)) for p in parts[:3])
            a = 255
            if len(parts) > 3:
                f = float(parts[3])
                a = int(round(f * 255)) if f <= 1 else int(round(f))
            return (r, g, b, max(0, min(255, a)))
        except (ValueError, StopIteration):
            return None
    return _NAMED.get(v)


def _mat_mul(a, b):
    return (a[0] * b[0] + a[2] * b[1],
            a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3],
            a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4],
            a[1] * b[4] + a[3] * b[5] + a[5])


def _pt(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _transform(s):
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    for fn, arg in re.findall(r"(\w+)\s*\(([^)]*)\)", s or ""):
        n = [float(x) for x in _NUM.findall(arg)]
        if not n:
            continue
        if fn == "translate":
            m = _mat_mul(m, (1, 0, 0, 1, n[0], n[1] if len(n) > 1 else 0))
        elif fn == "scale":
            m = _mat_mul(m, (n[0], 0, 0, n[1] if len(n) > 1 else n[0], 0, 0))
        elif fn == "matrix" and len(n) >= 6:
            m = _mat_mul(m, tuple(n[:6]))
        elif fn == "rotate":
            a = math.radians(n[0])
            c, s_ = math.cos(a), math.sin(a)
            m = _mat_mul(m, (c, s_, -s_, c, 0, 0))
    return m


def _bez3(p0, p1, p2, p3, n=12):
    out = []
    for k in range(1, n + 1):
        t = k / float(n)
        u = 1 - t
        out.append((u * u * u * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t * t * t * p3[0],
                    u * u * u * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t * t * t * p3[1]))
    return out


def _bez2(p0, p1, p2, n=10):
    out = []
    for k in range(1, n + 1):
        t = k / float(n)
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
                    u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))
    return out


def _path_subpaths(d):
    """把 path 的 d 属性拆成若干 (点列表, 是否闭合)"""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?", d or "")
    i, n = 0, len(toks)
    cur = (0.0, 0.0)
    start = (0.0, 0.0)
    ctrl = None
    pts = []
    subs = []
    cmd = ""
    prev_q = None   # 二次贝塞尔上一控制点
    prev_c = None   # 三次贝塞尔上一控制点

    def num():
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    while i < n:
        t = toks[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd in "Zz":
                if pts:
                    subs.append((pts, True))
                pts = []
                cur = start
                prev_c = prev_q = None
                continue
        if not cmd:
            break
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            x, y = num(), num()
            if rel:
                x, y = cur[0] + x, cur[1] + y
            if pts:
                subs.append((pts, False))
            cur = start = (x, y)
            pts = [cur]
            cmd = "l" if rel else "L"
            prev_c = prev_q = None
        elif c == "L":
            x, y = num(), num()
            if rel:
                x, y = cur[0] + x, cur[1] + y
            cur = (x, y)
            pts.append(cur)
            prev_c = prev_q = None
        elif c == "H":
            x = num()
            cur = (cur[0] + x if rel else x, cur[1])
            pts.append(cur)
            prev_c = prev_q = None
        elif c == "V":
            y = num()
            cur = (cur[0], cur[1] + y if rel else y)
            pts.append(cur)
            prev_c = prev_q = None
        elif c == "C":
            x1, y1, x2, y2, x, y = (num() for _ in range(6))
            if rel:
                x1, y1 = cur[0] + x1, cur[1] + y1
                x2, y2 = cur[0] + x2, cur[1] + y2
                x, y = cur[0] + x, cur[1] + y
            pts.extend(_bez3(cur, (x1, y1), (x2, y2), (x, y)))
            cur = (x, y)
            prev_c = (x2, y2)
            prev_q = None
        elif c == "S":
            x2, y2, x, y = (num() for _ in range(4))
            if rel:
                x2, y2 = cur[0] + x2, cur[1] + y2
                x, y = cur[0] + x, cur[1] + y
            if prev_c:
                x1, y1 = 2 * cur[0] - prev_c[0], 2 * cur[1] - prev_c[1]
            else:
                x1, y1 = cur
            pts.extend(_bez3(cur, (x1, y1), (x2, y2), (x, y)))
            cur = (x, y)
            prev_c = (x2, y2)
            prev_q = None
        elif c == "Q":
            x1, y1, x, y = (num() for _ in range(4))
            if rel:
                x1, y1 = cur[0] + x1, cur[1] + y1
                x, y = cur[0] + x, cur[1] + y
            pts.extend(_bez2(cur, (x1, y1), (x, y)))
            cur = (x, y)
            prev_q = (x1, y1)
            prev_c = None
        elif c == "T":
            x, y = num(), num()
            if rel:
                x, y = cur[0] + x, cur[1] + y
            if prev_q:
                x1, y1 = 2 * cur[0] - prev_q[0], 2 * cur[1] - prev_q[1]
            else:
                x1, y1 = cur
            pts.extend(_bez2(cur, (x1, y1), (x, y)))
            cur = (x, y)
            prev_q = (x1, y1)
            prev_c = None
        elif c == "A":
            for _ in range(5):
                num()
            x, y = num(), num()
            if rel:
                x, y = cur[0] + x, cur[1] + y
            cur = (x, y)
            pts.append(cur)      # 弧线退化为直线
            prev_c = prev_q = None
        else:
            i += 1
    if pts:
        subs.append((pts, False))
    return subs


def _to_px(pts, m, scale, ox, oy):
    out = []
    for x, y in pts:
        px, py = _pt(m, x, y)
        out.append((ox + px * scale, oy + py * scale))
    return out


def svg_to_image(data, px):
    """把 SVG 字节渲染成 px×px 的 RGBA 图；失败返回 None"""
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8", "ignore")
        except Exception:
            return None
    try:
        root = ET.fromstring(_TAGFIX.sub("", data.strip(), count=1))
    except Exception:
        return None
    if root is None or not root.tag.lower().endswith("svg"):
        return None

    vx = vy = 0.0
    vb = root.get("viewBox")
    if vb:
        nums = [float(x) for x in _NUM.findall(vb)]
        if len(nums) >= 4:
            vx, vy, vw, vh = nums[0], nums[1], nums[2], nums[3]
        else:
            vw = vh = 64.0
    else:
        vw = _len(root.get("width"), 64)
        vh = _len(root.get("height"), vw)
    if vw <= 0 or vh <= 0:
        return None

    scale = px / float(max(vw, vh))
    ox = (px - vw * scale) / 2.0
    oy = (px - vh * scale) / 2.0

    im = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # 渐变只取第一个色标
    grads = {}
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("linearGradient", "radialGradient", "pattern"):
            gid = el.get("id")
            col = None
            for c in el.iter():
                if c.tag.split("}")[-1] == "stop":
                    col = _color(c.get("stop-color"), {})
                    if col:
                        break
            if gid and col:
                grads[gid] = col

    base = (1.0, 0.0, 0.0, 1.0, -vx, -vy)

    def walk(el, style, m):
        tag = el.tag.split("}")[-1].lower()
        st = dict(style)
        for k in ("fill", "stroke", "stroke-width", "opacity", "fill-opacity", "stroke-opacity"):
            v = el.get(k)
            if v is not None:
                st[k] = v
        tr = el.get("transform")
        mm = _mat_mul(m, _transform(tr)) if tr else m

        if tag in ("g", "a", "symbol", "svg"):
            for ch in el:
                walk(ch, st, mm)
            return

        fill = _color(st.get("fill", "#000000"), grads)
        stroke = _color(st.get("stroke"), grads)
        sw = _len(st.get("stroke-width"), 0)
        wpx = max(1, int(round(sw * scale))) if stroke and sw > 0 else 0

        if tag == "rect":
            x = _len(el.get("x")); y = _len(el.get("y"))
            w = _len(el.get("width")); h = _len(el.get("height"))
            if w <= 0 or h <= 0:
                return
            rx = _len(el.get("rx", el.get("ry")), 0)
            p1 = _to_px([(x, y)], mm, scale, ox, oy)[0]
            p2 = _to_px([(x + w, y + h)], mm, scale, ox, oy)[0]
            box = [min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])]
            if rx > 0:
                d.rounded_rectangle(box, radius=max(1, rx * scale), fill=fill,
                                    outline=stroke, width=wpx)
            else:
                d.rectangle(box, fill=fill, outline=stroke, width=wpx)

        elif tag in ("circle", "ellipse"):
            cx = _len(el.get("cx")); cy = _len(el.get("cy"))
            rxx = _len(el.get("r")) if tag == "circle" else _len(el.get("rx"))
            ryy = rxx if tag == "circle" else _len(el.get("ry"))
            if rxx <= 0 or ryy <= 0:
                return
            c = _to_px([(cx, cy)], mm, scale, ox, oy)[0]
            d.ellipse([c[0] - rxx * scale, c[1] - ryy * scale,
                       c[0] + rxx * scale, c[1] + ryy * scale],
                      fill=fill, outline=stroke, width=wpx)

        elif tag == "line":
            pts = _to_px([(_len(el.get("x1")), _len(el.get("y1"))),
                          (_len(el.get("x2")), _len(el.get("y2")))], mm, scale, ox, oy)
            if stroke:
                d.line(pts, fill=stroke, width=max(1, wpx))

        elif tag in ("polygon", "polyline"):
            nums = [float(x) for x in _NUM.findall(el.get("points", ""))]
            pts = _to_px(list(zip(nums[0::2], nums[1::2])), mm, scale, ox, oy)
            if len(pts) >= 2:
                if tag == "polygon":
                    d.polygon(pts, fill=fill, outline=stroke, width=wpx)
                else:
                    if stroke:
                        d.line(pts, fill=stroke, width=max(1, wpx), joint="curve")

        elif tag == "path":
            for pts, closed in _path_subpaths(el.get("d")):
                p = _to_px(pts, mm, scale, ox, oy)
                if len(p) < 2:
                    continue
                if fill and len(p) > 2:
                    d.polygon(p, fill=fill)
                if stroke and wpx:
                    d.line(p + [p[0]] if closed else p, fill=stroke, width=wpx,
                           joint="curve")
                    # 线头补圆点，模拟 round cap
                    r = wpx / 2.0
                    for q in (p[0], p[-1]):
                        d.ellipse([q[0] - r, q[1] - r, q[0] + r, q[1] + r], fill=stroke)

    try:
        walk(root, {}, base)
    except Exception:
        return None
    return im
