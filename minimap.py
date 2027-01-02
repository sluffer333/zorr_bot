"""小地图解析（右上角）：鼠标悬停在小地图上会展开成 ~226x226 的大地图（不用点击）。

地图画在主画布 #canvas 上（没有独立 DOM）：黑=墙/不可走，白=可走的通道，肉粉色小圆点=自己（队友是绿色点+粉色名字）。

「深入」的定义：地图是一条条通道的迷宫，从**出生点**（每次进场/复活时自己在小地图上的位置）出发在通道里做 BFS，
步数最大的格子 = 离出生点最远（最深）的地方；再从小地图上自己的位置沿 BFS 梯度走 14px 得到「下一步往哪走」的方向，
喂给 brain 当游走导航（屏幕/世界方向与地图方向一致：x 右、y 下）。
"""
import math
from collections import deque

import cv2
import numpy as np

import config as C

REG = (980, 0, 1280, 280)   # 小地图/展开后大地图所在区域（x0, y0, x1, y1）
MIN_RECT = 160              # 展开后地图边长阈值（未展开时只有 ~90px）
INSET = 4                   # 黑色圆角边框内缩


def hover_point():
    """悬停点：小地图中心（实测 (1218,55) 处可触发展开；小图范围 ≈ x1184..1258, y4..100）"""
    return 1220, 52


def is_expanded(rect):
    """展开动画结束了吗：展开完约 226x226（内框 ~218）；动画中途只有 160~190（偏小、会晃）"""
    return rect is not None and rect[2] >= 205 and rect[3] >= 205


def find_rect(gray):
    """在右上角区域里找最大的黑色方块 → 返回 (x, y, w, h)；没展开返回 None。"""
    x0, y0, x1, y1 = REG
    sub = gray[y0:y1, x0:x1]
    dark = (sub < 20).astype(np.uint8)
    n, lab, st, ct = cv2.connectedComponentsWithStats(dark, 8)
    best = None
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if w >= MIN_RECT and h >= MIN_RECT and a > 0.2 * w * h and abs(w - h) <= 24:
            if best is None or a > best[0]:
                best = (a, x, y, w, h)
    if best is None:
        return None
    _, x, y, w, h = best
    return (x0 + int(x), y0 + int(y), int(w), int(h))


def _bfs_dist(walk, sources):
    """4 邻域 BFS，返回每格最短步数（-1=不可达）"""
    H, W = walk.shape
    dist = np.full((H, W), -1, dtype=np.int32)
    dq = deque()
    for (y, x) in sources:
        if 0 <= y < H and 0 <= x < W and walk[y, x] and dist[y, x] < 0:
            dist[y, x] = 0
            dq.append((y, x))
    while dq:
        y, x = dq.popleft()
        d = dist[y, x] + 1
        if y > 0 and walk[y - 1, x] and dist[y - 1, x] < 0:
            dist[y - 1, x] = d; dq.append((y - 1, x))
        if y + 1 < H and walk[y + 1, x] and dist[y + 1, x] < 0:
            dist[y + 1, x] = d; dq.append((y + 1, x))
        if x > 0 and walk[y, x - 1] and dist[y, x - 1] < 0:
            dist[y, x - 1] = d; dq.append((y, x - 1))
        if x + 1 < W and walk[y, x + 1] and dist[y, x + 1] < 0:
            dist[y, x + 1] = d; dq.append((y, x + 1))
    return dist


def find_player_dot(sub_bgr):
    """肉粉色小圆点 = 自己。返回 [(cx, cy, area)] 候选（面积大的在前）。"""
    B = sub_bgr[:, :, 0].astype(np.int16)
    G = sub_bgr[:, :, 1].astype(np.int16)
    R = sub_bgr[:, :, 2].astype(np.int16)
    m = ((R > 195) & (G > 155) & (G < 220) & (B > 135) & (B < 210)
         & (R - G > 15) & (R - G < 70) & (G - B > -5) & (G - B < 35))
    m = m.astype(np.uint8)
    n, lab, st, ct = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if 3 <= w <= 11 and 3 <= h <= 11 and 5 <= a <= 110 and abs(w - h) <= 6:
            out.append((int(ct[i][0]), int(ct[i][1]), int(a)))
    out.sort(key=lambda t: -t[2])
    return out


def _gradient_dir(comp, d2, py, px, lookahead=14, prev=None):
    """找「朝目标点的最短路径第一步」，走 lookahead 步 → 单位方向 (ux,uy) 或 None。

    v1.8.1：迷宫里常有两条差不多长的路（环）——只看「邻格 d2 最小」会随 JPEG 噪声在两条路之间来回翻 → 原地转圈。
    改成对 8 个邻格各自沿最速下降走 lookahead-1 步，用「已走步数 + 终点剩余 d2」算总路程；
    总路程差 ≤1 步的都算并列 → 用上一帧方向 prev 做连贯性裁决（和 prev 夹角最小的优先）。"""
    H, W = comp.shape

    def descend(sy, sx, steps):
        cy, cx = sy, sx
        used = 0
        for _ in range(steps):
            best = None
            for oy in (-1, 0, 1):
                for ox in (-1, 0, 1):
                    if ox == 0 and oy == 0:
                        continue
                    ny, nx = cy + oy, cx + ox
                    if 0 <= ny < H and 0 <= nx < W and d2[ny, nx] >= 0:
                        if best is None or d2[ny, nx] < best[0]:
                            best = (int(d2[ny, nx]), ny, nx)
            if best is None or best[0] >= d2[cy, cx]:
                break
            cy, cx = best[1], best[2]
            used += 1
        return cy, cx, used

    cands = []
    for oy in (-1, 0, 1):
        for ox in (-1, 0, 1):
            if ox == 0 and oy == 0:
                continue
            ny, nx = py + oy, px + ox
            if not (0 <= ny < H and 0 <= nx < W) or d2[ny, nx] < 0:
                continue
            ey, ex, used = descend(ny, nx, lookahead - 1)
            total = 1 + used + int(d2[ey, ex])
            ddx, ddy = ex - px, ey - py
            n = math.hypot(ddx, ddy)
            if n < 1e-3:
                continue
            cands.append((total, ddx / n, ddy / n))
    if not cands:
        return None
    tmin = min(c[0] for c in cands)
    ties = [c for c in cands if c[0] <= tmin + 1]      # 差 ≤1 步算并列
    if prev is not None:
        pn = math.hypot(prev[0], prev[1]) or 1.0
        best = max(ties, key=lambda c: (c[1] * prev[0] + c[2] * prev[1]) / pn)
    else:
        best = ties[0]
    return (best[1], best[2])


DEEP_TIE_TOL = 10     # d_spawn 与最大值差 ≤ 10 步的格子都算「并列最深处」（迷宫常有两条差不多深的岔路）
DEEP_STICK_PX = 12    # 上次选定的最深处（归一化后换算回像素）这个范围内还有并列格 → 继续用它，不换岔路


def pick_deep(d_spawn, dmax, W, H, deep_norm=None):
    """挑「最深处」并返回 ((dx, dy), 新归一化坐标)。

    v1.8.1：直接 np.argmax(d_spawn) 时，迷宫里两条深度只差 1~2 步的岔路会随着 JPEG 噪声 / 出生点 1px 抖动
    轮流当第一名 → 导航方向 180° 翻转 → 机器人在岔路口来回转圈。
    这里改成「粘住上一次的最深处」：只要上次那片仍落在并列带（≥ dmax-DEEP_TIE_TOL）里且离上次 Deep < DEEP_STICK_PX，
    就继续用它；只有它不再够深（或还没选过）才重新 argmax。"""
    ys, xs = np.where(d_spawn >= dmax - DEEP_TIE_TOL)
    if deep_norm is not None and len(ys):
        gx, gy = deep_norm[0] * W, deep_norm[1] * H
        d2 = (xs - gx) ** 2 + (ys - gy) ** 2
        k = int(np.argmin(d2))
        if d2[k] <= DEEP_STICK_PX ** 2:
            dx_, dy_ = int(xs[k]), int(ys[k])
            return (dx_, dy_), (round((dx_ + 0.5) / W, 4), round((dy_ + 0.5) / H, 4))
    k = int(np.argmax(d_spawn))
    dy_, dx_ = np.unravel_index(k, d_spawn.shape)
    dx_, dy_ = int(dx_), int(dy_)
    return (dx_, dy_), (round((dx_ + 0.5) / W, 4), round((dy_ + 0.5) / H, 4))


class MinimapNav:
    """有状态的小地图导航：记住出生点（只存归一化坐标，展开动画中途读到的「偏小地图」也能对上）。

    坐标一律归一化 npos = ((x+0.5)/W, (y+0.5)/H)，W/H 是这一帧里小地图内框的宽高
    （地图展开动画中截到的帧只有 170~190px，展开完约 218px；归一化后同一位置对得上）。
    """

    def __init__(self):
        self.spawn = None      # 出生点（归一化坐标）
        self.deep_norm = None  # 上一次选定的「最深处」（归一化）——粘住它，防止在两条同样深的岔路间来回跳
        self.last_dir = None   # 上一次给出的导航方向——用于并列路线时的连贯性裁决
        self.goal = None       # v1.3：临时目标（死后赶回记住的怪位置，归一化坐标）；None=正常「往最深处」
        self.last_npos = None  # 上一次读到的自己位置（归一化）——用于「瞬移」自检
        self.last = None       # 上一次 parse 结果
        self.last_err = None   # 上一次解析失败原因（no_frame / no_rect / small / no_dot）

    def set_goal(self, npos):
        """v1.3：设临时目标（归一化坐标）→ 导航改为 BFS 到该点而不是最深处"""
        self.goal = (float(npos[0]), float(npos[1]))
        self.last_dir = None

    def clear_goal(self):
        self.goal = None
        self.last_dir = None

    def reset(self):
        """复活/换图后调用：下次读图时把当前自己位置当作出生点。"""
        self.spawn = None
        self.deep_norm = None
        self.last_dir = None
        self.goal = None
        self.last_npos = None

    def parse(self, frame_bgr):
        """解析展开的大地图 → dict（不依赖 spawn 的字段先填好）；失败 None"""
        if frame_bgr is None:
            self.last_err = "no_frame"
            return None
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        rect = find_rect(gray)
        if rect is None:
            self.last_err = "no_rect"
            return None
        self.last_err = None
        x0, y0, w, h = rect
        sub = frame_bgr[y0:y0 + h, x0:x0 + w]
        g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)[INSET:h - INSET, INSET:w - INSET]
        sub = sub[INSET:h - INSET, INSET:w - INSET]
        H, W = g.shape
        if H < 60 or W < 60:
            self.last_err = "small"
            return None
        walk = (g >= 60).astype(bool)       # 黑=墙，其余（白通道+覆盖的点/名字）都可走
        dots = find_player_dot(sub)
        if not dots:
            self.last_err = "no_dot"
            return None
        px, py = dots[0][0], dots[0][1]
        py = min(max(py, 0), H - 1)
        px = min(max(px, 0), W - 1)
        if not walk[py, px]:
            R = 6
            ys, xs = np.where(walk[max(0, py - R):py + R + 1, max(0, px - R):px + R + 1])
            if len(ys) == 0:
                return None
            ys = ys + max(0, py - R); xs = xs + max(0, px - R)
            k = int(np.argmin((ys - py) ** 2 + (xs - px) ** 2))
            py, px = int(ys[k]), int(xs[k])
        n, lab = cv2.connectedComponents(walk.astype(np.uint8), 8)
        comp = (lab == lab[py, px])
        return {"rect": rect, "map_size": (W, H), "comp": comp, "player": (px, py),
                "n_comp": int(comp.sum())}

    def update(self, frame_bgr):
        """完整解析：找出生点 → BFS 最深处 → 给出导航方向。返回 dict 或 None。"""
        m = self.parse(frame_bgr)
        if m is None:
            return None
        comp, (px, py) = m["comp"], m["player"]
        H, W = comp.shape
        npos = (round((px + 0.5) / W, 4), round((py + 0.5) / H, 4))
        info = {"rect": m["rect"], "player": (px, py), "map_size": (W, H), "npos": npos,
                "spawn": None, "depth": 0.0, "dir": None, "deep": (px, py), "dist_px": 0, "arrived": False}
        # 瞬移自检：两次读图之间自己位置跳了 > 30% 地图 → 多半是认错了点（粉字/队友点/动画中间帧）→ 这帧作废
        if self.last_npos is not None:
            if math.hypot(npos[0] - self.last_npos[0], npos[1] - self.last_npos[1]) > 0.30:
                info["suspicious"] = True
                self.last = info
                return info
        self.last_npos = npos
        if self.spawn is None:
            self.spawn = npos
            self.deep_norm = None            # 新的一次生命（新地图位置）→ 最深处重新选
            self.last_dir = None
        sx = min(W - 1, max(0, int(self.spawn[0] * W)))
        sy = min(H - 1, max(0, int(self.spawn[1] * H)))
        if not comp[sy, sx]:
            # 出生点（缩放后）落在墙/不在玩家的连通域里：
            #   ① 8px 内能找到可走格（缩放抖动 / 1px 噪声）→ 就近吸附（不改 self.spawn）
            #   ② 找不到 → 多半是这一帧把自己点认错 / 通道被噪声截断 → 整帧作废，不动 spawn/deep/last_npos。
            #      （v1.8.1 教训：以前这里会把 spawn 重置成当前位置——玩家在出生点附近走两步就会被噪声诱骗，重选最深处 → 导航换向转圈）
            R = 8
            ys, xs = np.where(comp[max(0, sy - R):sy + R + 1, max(0, sx - R):sx + R + 1])
            if len(ys):
                ys = ys + max(0, sy - R); xs = xs + max(0, sx - R)
                k = int(np.argmin((ys - sy) ** 2 + (xs - sx) ** 2))
                sy, sx = int(ys[k]), int(xs[k])
            else:
                info["suspicious"] = True
                info["why"] = "spawn_unreachable"
                self.last = info
                return info
        info["spawn"] = (sx, sy)
        d_spawn = _bfs_dist(comp, [(sy, sx)])          # 离出生点的距离 = 深度
        dmax = int(d_spawn.max())
        if dmax <= 0:
            self.last = info
            return info
        info["depth"] = float(d_spawn[py, px]) / dmax
        if self.goal is not None:
            # v1.3：死者赶回旧位置——BFS 目标改成「记住的怪位置」最近的可行走格，而不是最深处
            gx, gy = int(self.goal[0] * W), int(self.goal[1] * H)
            best = None
            for r in range(max(0, gy - 8), min(H, gy + 9)):
                for c in range(max(0, gx - 8), min(W, gx + 9)):
                    if comp[r, c] and d_spawn[r, c] >= 0:
                        dd = (r - gy) ** 2 + (c - gx) ** 2
                        if best is None or dd < best[0]:
                            best = (dd, r, c)
            if best is not None:
                gr, gc = best[1], best[2]
                d2g = _bfs_dist(comp, [(gr, gc)])
                dist_g = int(d2g[py, px])
                info["goal"] = True
                info["dist_px"] = dist_g
                info["deep"] = (gc, gr)
                if dist_g < 0:
                    info["why"] = "goal_unreachable"
                    return info
                if dist_g <= C.RUSH_GOAL_DIST:
                    info["arrived"] = True
                    info["dir"] = None
                    return info
                dvec = _gradient_dir(comp, d2g, py, px, prev=self.last_dir)
                if dvec is not None:
                    info["dir"] = dvec
                    self.last_dir = dvec
                return info
        deep, self.deep_norm = pick_deep(d_spawn, dmax, W, H, self.deep_norm)
        info["deep"] = deep
        d2 = _bfs_dist(comp, [(deep[1], deep[0])])     # 离最深处的距离
        info["dist_px"] = int(d2[py, px])
        if info["dist_px"] < 0 or d_spawn[py, px] < 0:
            # 自己 / 最深处在彼此到不了的连通域里 → 这一帧的通道图被噪声截断了（或自己点认错）→ 作废
            # （以前这里会落进「arrived=True」分支：dist=-1 ≤ 10 → 误判「已到最深处」→ 解除打怪门槛自由游走）
            info["suspicious"] = True
            info["why"] = "unreachable"
            self.last = info
            return info
        dvec = _gradient_dir(comp, d2, py, px, prev=self.last_dir)
        if dvec is None or info["dist_px"] <= 10:
            info["arrived"] = True
        else:
            info["dir"] = dvec
            self.last_dir = dvec
        if dvec is None or info["dist_px"] <= 10:
            info["arrived"] = True
        else:
            info["dir"] = dvec
        # 矛盾自检：说「已到最深处」但深度还很浅 → 多半是把自己点认错了（例如认到粉色名字/队友点）→ 这帧作废
        if info["arrived"] and info["depth"] < 0.55:
            info["arrived"] = False
            info["dir"] = None
            info["suspicious"] = True
        self.last = info
        return info


def draw_debug(frame_bgr, info):
    """把解析结果画在帧上出调试图"""
    img = frame_bgr.copy()
    if not info or not info.get("rect"):
        return img
    x0, y0, w, h = info["rect"]
    cv2.rectangle(img, (x0, y0), (x0 + w, y0 + h), (0, 255, 255), 2)
    px, py = info["player"]
    dx, dy = info["deep"]
    cv2.circle(img, (x0 + px + INSET, y0 + py + INSET), 5, (0, 0, 255), 2)
    cv2.circle(img, (x0 + dx + INSET, y0 + dy + INSET), 7, (255, 0, 255), 2)
    if info.get("dir"):
        ux, uy = info["dir"]
        cv2.arrowedLine(img, (x0 + px + INSET, y0 + py + INSET),
                        (int(x0 + px + INSET + ux * 40), int(y0 + py + INSET + uy * 40)), (0, 255, 0), 2)
    cv2.putText(img, "depth %.2f dist %d" % (info.get("depth", 0), info.get("dist_px", -1)),
                (max(0, x0 - 20), min(img.shape[0] - 5, y0 + h + 22)), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (0, 255, 255), 1, cv2.LINE_AA)
    return img