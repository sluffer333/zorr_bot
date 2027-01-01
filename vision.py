"""视觉感知模块：输入一帧 BGR 图像，输出结构化 GameView。

核心思路（不读内存、不碰协议，只看像素）：
1. 把 HUD 区域涂成背景色，消除界面文字干扰。
2. 找"怪物血条"：一条长 30~120px、高 4~18px 的亮色横向胶囊（满血白色 / 受损后黄绿色填充）。
   - 用横向开运算去掉文字、花瓣等短横条；
   - 在血条下方 1~20px 的区域采样稀有度文字的颜色（沿用 florr 配色表）判稀有度；
   - 怪物身体中心 ≈ 血条上方 30px。
3. 读取自己血条：屏幕中心下方一条粉色横条（#fc9cbc）的宽度比例。
4. 找掉落：稀有度底色的小方块卡片（~40x40，旋转），以及亮绿色吸附气泡。
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import cv2
import numpy as np

import config as C


@dataclass
class Mob:
    x: int              # 估计的怪物身体中心
    y: int
    bar_cx: int
    bar_top: int
    rarity: str         # Rarity 名 或 "unknown"
    hp: Optional[float] = None   # 0..1（能算出来时）
    area: int = 0
    species: str = ""   # v1.3：血条上方名字文字（模板匹配得到的种名，如 "wasp"/"termite hole"；认不出=""）


@dataclass
class Drop:
    x: int
    y: int
    area: int
    kind: str = "bubble"


@dataclass
class View:
    player_hp: float = 1.0
    player_hp_px: int = 0
    dead: bool = False
    mobs: List[Mob] = field(default_factory=list)
    drops: List[Drop] = field(default_factory=list)
    n_mobs: int = 0
    wall_grid: Optional[np.ndarray] = None   # 16x20 墙体占比网格


# ---------- 颜色掩码（cv2.inRange：按通道 ±tol，速度快） ----------
def _mask_bgr(img_bgr: np.ndarray, rgb, tol: int) -> np.ndarray:
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    lo = (max(0, b - tol), max(0, g - tol), max(0, r - tol))
    hi = (min(255, b + tol), min(255, g + tol), min(255, r + tol))
    return cv2.inRange(img_bgr, lo, hi)


class Vision:
    def __init__(self, hud_rects=None, farm_rarities=None):
        self.hud_rects = list(C.HUD_RECTS if hud_rects is None else hud_rects)
        self.rarity_items = list(C.RARITY_COLORS.items())
        self.farm_rarities = set(C.FARM_RARITIES) if farm_rarities is None else set(farm_rarities)
        self.k_open = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 1))
        self.k_close5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        self.k_close3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        self.k_wall_dilate = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))   # Jungle 细藤条墙膨胀用
        self.tutorial_rect = None
        self.player_hp_full_px = 45.0   # 满血时 白+粉 连续段长度（实测 44~45，运行时只增不减）
        # v1.3：怪物种名模板（Fredoka One 渲染，见 bot/templates/*.png）——用来认 Wasp / 洞穴类
        self.name_templates = []   # [(name, mask(原尺寸 float32), aspect)]
        tdir = Path(__file__).resolve().parent / "templates"
        if tdir.is_dir():
            for fp in sorted(tdir.glob("*.png")):
                im = cv2.imread(str(fp))
                if im is None:
                    continue
                m = (im.min(axis=2) > 140).astype(np.float32)
                ys, xs = np.where(m > 0)
                if len(ys) == 0:
                    continue
                m = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
                self.name_templates.append((fp.stem.replace("_", " "), m, m.shape[1] / float(m.shape[0])))

    def _species_mask(self, img_bgr, cx, bar_top):
        H, W = img_bgr.shape[:2]
        y0, y1 = max(0, bar_top - 34), bar_top - 2
        x0, x1 = max(0, cx - 110), min(W, cx + 110)
        if y1 - y0 < 8:
            return None
        roi = img_bgr[y0:y1, x0:x1]
        m = (roi.min(axis=2) > 205).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 2)))
        n, lab, st, cen = cv2.connectedComponentsWithStats(m, 8)
        best = None
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if not (8 <= h <= 28 and 26 <= w <= 230 and w >= 1.6 * h):
                continue
            if a < 0.15 * w * h:
                continue
            ccx = x0 + x + w / 2.0
            score = abs(ccx - cx)
            if best is None or score < best[0]:
                best = (score, x, y, w, h)
        if best is None:
            return None
        _, x, y, w, h = best
        return (m[y:y + h, x:x + w] > 0).astype(np.float32)

    def _classify_species(self, img_bgr, cx, bar_top):
        if not self.name_templates:
            return ""
        mask = self._species_mask(img_bgr, cx, bar_top)
        if mask is None or mask.shape[0] < 6 or mask.shape[1] < 20:
            return ""
        ar = mask.shape[1] / float(mask.shape[0])
        a = mask - mask.mean()
        na = float(np.linalg.norm(a)) or 1.0
        sc = []
        for name, tm, tar in self.name_templates:
            if not (0.75 <= ar / tar <= 1.33):     # 宽高比对不上直接不算（防短词误配长名字）
                continue
            b = cv2.resize(tm, (mask.shape[1], mask.shape[0]), interpolation=cv2.INTER_AREA)
            b = b - b.mean()
            sc.append((float((a * b).sum() / (na * (float(np.linalg.norm(b)) or 1.0))), name))
        if not sc:
            return ""
        sc.sort(reverse=True)
        top, name = sc[0]
        second = sc[1][0] if len(sc) > 1 else 0.0
        if top < 0.55 or top < second * 1.06:
            return ""
        return name

    # ---------- 主入口 ----------
    def analyze(self, frame_bgr: np.ndarray, dead_hint: bool = False) -> View:
        v = View(dead=dead_hint)
        H, W = frame_bgr.shape[:2]
        img = frame_bgr.copy()
        # 1) HUD 涂背景
        for (x0, y0, x1, y1) in self.hud_rects:
            img[max(0, y0):min(H, y1), max(0, x0):min(W, x1)] = C.BG
        if self.tutorial_rect is not None:
            x0, y0, x1, y1 = self.tutorial_rect
            img[max(0, y0):min(H, y1), max(0, x0):min(W, x1)] = C.BG

        # 2) 自己血条（粉色横条）
        v.player_hp_px, v.player_hp = self._player_hp(img)

        # 3) 怪物血条 → 稀有度
        v.mobs = self._find_mobs(img)

        # 4) 掉落
        v.drops = self._find_drops(img)
        if v.drops:
            # 掉落气泡的白芯会被误当成血条 → 附近有掉落的 unknown 怪剔除
            v.mobs = [m for m in v.mobs if not (m.rarity == "unknown" and any(abs(m.bar_cx - d.x) < 30 and abs(m.bar_top - d.y) < 40 for d in v.drops))]
        v.n_mobs = len(v.mobs)

        # 5) 墙体网格（缩小后再算，省时间）；v1.2：按当前地图配色的规则（Plains 棕色 ±tol / Jungle 深绿藤条）
        small = cv2.resize(img, (320, 200), interpolation=cv2.INTER_AREA)
        wall = self._wall_mask(small)
        if C.WALL_RULE == "jungle":
            # Jungle 的墙是 ~6px 宽的深绿藤条：不膨胀的话缩到 16x20 网格后每格占比 <0.2，brain 的 >0.42 判不出墙
            wall = cv2.dilate(wall, self.k_wall_dilate)
        v.wall_grid = cv2.resize(wall, (20, 16), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        return v

    @staticmethod
    def _wall_mask(img_bgr: np.ndarray) -> np.ndarray:
        """墙体掩码（uint8 0/255）。"flat": 颜色 ±WALL_TOL；"jungle": 深绿藤条专用规则。"""
        if C.WALL_RULE == "jungle":
            b = img_bgr[:, :, 0].astype(np.int16)
            g = img_bgr[:, :, 1].astype(np.int16)
            r = img_bgr[:, :, 2].astype(np.int16)
            # Jungle 实测：地表 (57,160,71)/(50,168,82)/(54,152,67)，墙 (41,134,64)（JPEG 后 133~137）。
            # 墙：G 落到 [124,148]、R<=54、B<=82 且明显偏绿。g>=124 能排除教程的半透明深绿指示箭头 (~44,119,52)。
            m = (g >= 124) & (g <= 148) & (r <= 54) & (b <= 82) & ((g - r) >= 60) & ((g - b) >= 40)
            return m.astype(np.uint8) * 255
        return _mask_bgr(img_bgr, C.WALL, C.WALL_TOL)

    # ---------- 自己血条 ----------
    def _player_hp(self, img_bgr):
        """自己血条：中心下方一行，左对齐向右填充。颜色会随状态变化：
        粉 #fc9cbc（普通血量）/ 白（Sunflower 等给盾时整条变白）/ 黄 #ffe65d（另一种护盾/增益态）。
        只数粉色会把"有盾满血"误判成残血 0（实测白条满宽却 hp=0.00 并死循环 retreat）→
        这里把 白/粉/黄 任一都算填充，取填充连续段长度 / 满宽。"""
        x0, y0, x1, y1 = C.CX - 28, C.CY + 38, C.CX + 30, C.CY + 47
        roi = img_bgr[y0:y1, x0:x1].astype(np.int32)
        b, g, r = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        pink = (np.abs(r - C.PLAYER_HP[0]) < 45) & (np.abs(g - C.PLAYER_HP[1]) < 45) & (np.abs(b - C.PLAYER_HP[2]) < 45)
        white = roi.min(axis=2) > 215
        yellow = (r > 225) & (g > 195) & (b < 150)
        fill = pink | white | yellow
        best = 0
        for row in range(roi.shape[0]):
            idx = np.where(fill[row])[0]
            if idx.size == 0:
                continue
            runs = []
            s = p = idx[0]
            for x in idx[1:]:
                if x - p <= 3:
                    p = x
                else:
                    runs.append((s, p))
                    s = p = x
            runs.append((s, p))
            for a, bb in runs:
                if not (2 <= a <= 12):      # 血条从固定左端开始（排除居中文字/走位花瓣的干扰）
                    continue
                L = min(bb - a + 1, 50)
                if L > best:
                    best = L
        if best <= 0:
            return 0, 0.0
        if best > self.player_hp_full_px and best <= 60:
            self.player_hp_full_px = float(best)
        full = min(max(self.player_hp_full_px, 45.0), 60.0)
        return int(best), float(min(1.0, best / full))

    # ---------- 怪物 ----------
    def _find_mobs(self, img_bgr):
        # 血条掩码：白 或 黄绿填充
        white = cv2.inRange(img_bgr, (232, 232, 232), (255, 255, 255))
        lime = _mask_bgr(img_bgr, C.BAR_LIME, 42)
        bar = cv2.bitwise_or(white, lime)
        bar = cv2.morphologyEx(bar, cv2.MORPH_OPEN, self.k_open)   # 只留 >=25px 长横条
        n, labels, stats, cents = cv2.connectedComponentsWithStats(bar, 8)
        mobs = []
        H, W = img_bgr.shape[:2]
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if not (30 <= w <= 120 and 4 <= h <= 18):
                continue
            if area < 0.45 * w * h:
                continue
            cx = x + w // 2
            # 排除自己血条：位置固定在屏幕中心下方；Sunflower 给盾时会变白（满血白条）
            # → 会被白条掩码当成「怪物血条」，其下方 Lv 文字是黄的 → 误判成 Unusual 怪，然后被一直锁定
            if abs(cx - C.CX) <= 36 and (C.CY + 26) <= y <= (C.CY + 62):
                continue
            bar_top, bar_bot = y, y + h
            # 受损血条右侧的暗色空槽 → 估算血量
            hp = None
            filled = cv2.countNonZero(lime[y:y + h, x:x + w])
            if filled > 0 and white[y:y + h, x:x + w].max() == 0:
                ext = 0
                for dx in range(0, 45):
                    xx = x + w + dx
                    if xx >= W:
                        break
                    col = img_bgr[y + max(0, h // 2 - 1):y + h // 2 + 1, xx]
                    if col.max() < 80:
                        ext += 1
                    else:
                        break
                total_w = w + ext
                hp = w / float(total_w) if total_w else None
            rarity, _ = self._classify_rarity(img_bgr, cx, bar_bot + 1)
            species = self._classify_species(img_bgr, cx, bar_top) if self.name_templates else ""
            mobs.append(Mob(x=cx, y=bar_top - 30, bar_cx=cx, bar_top=bar_top, rarity=rarity, hp=hp, area=int(area), species=species))
        mobs.sort(key=lambda m: abs(m.bar_cx - C.CX) + abs(m.y - C.CY))
        return mobs

    def _classify_rarity(self, img_bgr, cx, y0):
        H, W = img_bgr.shape[:2]
        x0, x1 = max(0, cx - 46), min(W, cx + 46)
        y1 = min(H, y0 + 20)
        if y1 <= y0 + 4:
            return "unknown", 0
        roi = img_bgr[y0:y1, x0:x1]
        best_name, best_cnt = "unknown", 0
        for name, col in self.rarity_items:
            cnt = cv2.countNonZero(_mask_bgr(roi, col, 34))
            if cnt > best_cnt:
                best_name, best_cnt = name, cnt
        if best_cnt < 12:
            return "unknown", best_cnt
        return best_name, best_cnt

    # ---------- 掉落 ----------
    def _find_drops(self, img_bgr):
        drops = []
        # (a) 绿色吸附气泡
        m = _mask_bgr(img_bgr, C.DROP_GREEN, 30)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, self.k_close5)
        n, labels, stats, cents = cv2.connectedComponentsWithStats(m, 8)
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if 250 <= area <= 4000 and 12 <= w <= 70 and 12 <= h <= 70 and abs(w - h) <= 14:
                drops.append(Drop(x=int(x + w // 2), y=int(y + h // 2), area=int(area), kind="bubble"))
        # (b) 掉落花瓣卡片：稀有度底色小方块（**歪着/旋转的**，~34x34 正方形）
        #     v1.8.3：卡片是半透明叠加的，底色比稀有度纯色暗一截（Unusual 实测 RGB≈(228,212,90) vs (255,230,93)），
        #     原来 tol=28 + area>=125 + fill>0.42 对旋转的卡片经常踩线漏检（实测面积 115~124 → 整个漏掉）。
        #     改为：tol=46 宽掩码 + 缩略图粗筛 + 全分辨率精化（正方形/尺寸/填充率/圆度/大块剔除）。
        #     在 1/2 缩略图上检测（4 倍提速），坐标 ×2 还原
        half = cv2.resize(img_bgr, (img_bgr.shape[1] // 2, img_bgr.shape[0] // 2), interpolation=cv2.INTER_AREA)
        k3 = self.k_close3
        H, W = img_bgr.shape[:2]
        for name, col in self.rarity_items:
            mm = _mask_bgr(half, col, 46)
            mm = cv2.morphologyEx(mm, cv2.MORPH_CLOSE, k3)
            nn, _, st, ct = cv2.connectedComponentsWithStats(mm, 8)
            for i in range(1, nn):
                x, y, w, h, area = st[i]
                # 旋转后的正方形包围盒会变大（45° 时 ×1.41）：半分辨率下 11~24
                if not (11 <= w <= 24 and 11 <= h <= 24 and area >= 80):
                    continue
                if area / float(w * h) < 0.30 or abs(w - h) > 12:
                    continue
                cx, cy = int(ct[i][0]) * 2, int(ct[i][1]) * 2
                if (cx - C.CX) ** 2 + (cy - C.CY) ** 2 < 60 ** 2:   # 自己花脸也是黄色，排除中心区
                    continue
                ok, fx, fy, farea = self._verify_drop_card(img_bgr, col, cx, cy)
                if not ok:
                    continue
                cx, cy = int(fx), int(fy)
                if any(abs(d.x - cx) < 22 and abs(d.y - cy) < 22 for d in drops):
                    continue
                drops.append(Drop(x=cx, y=cy, area=int(farea), kind=name))
        return drops

    def _verify_drop_card(self, img_bgr, col, cx, cy):
        """全分辨率复核一个候选是不是「掉落卡片」：返回 (ok, x, y, area)。
        卡片：≈34x34 的实心正方形（可能旋转），面积 280~1300，填充率>=0.33，圆度低（不是圆形怪脸/大虫子），
        最大边<=40（Ladybug/蜜蜂这类 40~50px 的怪不要）。"""
        H, W = img_bgr.shape[:2]
        r = 28
        x0, y0 = max(0, cx - r), max(0, cy - r)
        box = img_bgr[y0:min(H, cy + r), x0:min(W, cx + r)]
        if box.size == 0:
            return False, cx, cy, 0
        fm = _mask_bgr(box, col, 46)
        fm = cv2.morphologyEx(fm, cv2.MORPH_CLOSE, self.k_close3)
        nn, ll, ss, cc = cv2.connectedComponentsWithStats(fm, 8)
        best, bd = None, None
        for j in range(1, nn):
            if ss[j][4] < 200:
                continue
            d = abs(cc[j][0] - (cx - x0)) + abs(cc[j][1] - (cy - y0))
            if bd is None or d < bd:
                best, bd = j, d
        if best is None:
            return False, cx, cy, 0
        fx, fy, fw, fh, fa = [int(v) for v in ss[best]]
        if not (280 <= fa <= 1300):
            return False, cx, cy, 0
        if not (20 <= fw <= 40 and 20 <= fh <= 40):
            return False, cx, cy, 0
        if fa / float(fw * fh) < 0.33:
            return False, cx, cy, 0
        m2 = (ll == best).astype(np.uint8) * 255
        cnts, _ = cv2.findContours(m2, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            return False, cx, cy, 0
        cnt = max(cnts, key=cv2.contourArea)
        peri = cv2.arcLength(cnt, True)
        circ = 4 * np.pi * fa / float(peri * peri) if peri > 16 else 0.0
        if circ > 0.78:          # 圆形（怪脸/圆虫）→ 不是卡片
            return False, cx, cy, 0
        return True, x0 + fx + fw / 2.0, y0 + fy + fh / 2.0, fa

    # ---------- 可视化 ----------
    @staticmethod
    def draw(frame_bgr, view: View, extra_text=None):
        img = frame_bgr.copy()
        cv2.circle(img, (C.CX, C.CY), 6, (255, 255, 255), 2)
        col_map = {
            "Common": (109, 239, 126), "Unusual": (93, 230, 255), "Rare": (227, 82, 77),
            "Epic": (222, 31, 134), "Legendary": (31, 31, 222), "Mythic": (222, 219, 31),
            "Ultra": (117, 43, 255), "Super": (163, 255, 43), "unknown": (128, 128, 128),
        }
        for m in view.mobs:
            col = col_map.get(m.rarity, (200, 200, 200))
            cv2.circle(img, (m.x, m.y), 16, col, 2)
            cv2.line(img, (m.bar_cx - 20, m.bar_top), (m.bar_cx + 20, m.bar_top), col, 1)
            tag = f"{m.rarity}" + (f" {m.hp*100:.0f}%" if m.hp is not None else "")
            cv2.putText(img, tag, (m.bar_cx - 30, m.bar_top - 30), cv2.FONT_HERSHEY_SIMPLEX, 0.42, col, 1, cv2.LINE_AA)
        for d in view.drops:
            cv2.circle(img, (d.x, d.y), 18, (255, 0, 255), 2)
            cv2.putText(img, d.kind[:4], (d.x - 14, d.y - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 0, 255), 1, cv2.LINE_AA)
        cv2.putText(img, f"HP {view.player_hp*100:.0f}% ({view.player_hp_px}px) mobs {len(view.mobs)} drops {len(view.drops)}",
                    (300, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
        if extra_text:
            cv2.putText(img, extra_text, (300, 55), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2, cv2.LINE_AA)
        return img