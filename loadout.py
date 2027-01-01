"""装备 / 合成管理（DOM + tooltip + 截图判色，列表可滚动）：

流程 manage_loadout():
  1) 点 Clear 卸下全部已装配花瓣（回到背包）
  2) 打开背包：滚轮滚动列表，悬停读 tooltip —— 一次扫描读全所有卡片（按 DOM 索引记录 名称/稀有度/描述）
  3) 合成：打开 Craft 面板 → 清空搜索 → 逐页滚动 craft 列表并用 CDP 截图判色：
       · 空槽（纯背景）/ 灰卡（不可合成，灰度有深浅但饱和度都很低）/ 彩色卡（可能可合成）
     → 只对彩色卡悬停读名字（稀有度剪枝：来源稀有度需 ≥ 持有最高稀有度-2，且 ≤ Rare）
     → 点卡上板 → occ==5（btnOn）才点 Craft；失败会摧毁 1~4 个 → 取下剩余；有新合成则从头再滚一波
  4) 装配：优先高稀有度、尽量不重复 → 至少 1 个回血/护盾花瓣 → 蛋最多 1 个 → 排除 LOADOUT_AVOID；
     持有高稀有度时不再装配低 2 级以下的花瓣（持有 Epic 不装 Unusual，持有 Legendary 不装 Rare…）；
     点击按 DOM index 定位（scrollIntoView 滚到卡片），点击后按 DOM 数量变化同步索引，不做重复全量扫描
     v1.1：槽位数不写死 —— 装配前读 build 区 .petal.slot 的个数（随等级解锁会变，read_slots）；
           持有最高稀有度 a → 不用 rank ≤ a-2 的花瓣合成（来源 rank ≥ a-1，craft_min_src）；
           同稀有度内按 config.LOADOUT_PREFER 排优先（当前含 Flower / Peas）
  5) 结果写入 loadout_state.json（equipped / heal / slots / held_max / craft），主循环据此更新「威胁豁免」阶梯与捡不捡的稀有度下限
"""
import base64
import json
import logging
import time
from pathlib import Path

import cv2
import numpy as np

import config as C

LOG = logging.getLogger("bot")

STATE_PATH = Path(__file__).with_name("loadout_state.json")


def state_path() -> Path:
    """装备状态文件；非默认域名带后缀（loadout_state_xxx.json），多开互不影响。"""
    return Path(__file__).with_name("loadout_state%s.json" % C.SUFFIX)

INV_CONTSEL = ".dialog.inventory .inventory-petals"
CRAFT_CONTSEL = ".dialog.absorb .inventory-petals"

# ---------- JS ----------
# 可滚动网格：返回 {cards:[[x,y,idx],...], n:卡片总数, st, maxst, clip:[x0,y0,x1,y1]}
GRID_JS = """([contsel, csel]) => {
  const c = document.querySelector(contsel);
  if (!c) return null;
  const isSc = (e) => { const cs = getComputedStyle(e); return (cs.overflowY === 'auto' || cs.overflowY === 'scroll') && e.scrollHeight > e.clientHeight + 2; };
  let sc = c;
  while (sc && sc !== document.body && !isSc(sc)) sc = sc.parentElement;
  if (sc === document.body) sc = null;
  const ce = sc || c;
  const cr = ce.getBoundingClientRect();
  const all = [...c.querySelectorAll(csel)].filter(e => e.getBoundingClientRect().width > 10);
  const cards = [];
  all.forEach((e, i) => {
    const r = e.getBoundingClientRect();
    const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
    if (cx >= cr.x && cx <= cr.right && cy >= cr.y && cy <= cr.bottom)
      cards.push([Math.round(cx), Math.round(cy), i]);
  });
  return { cards, n: all.length, st: sc ? sc.scrollTop : -1,
           maxst: sc ? (sc.scrollHeight - sc.clientHeight) : 0, clip: [cr.x, cr.y, cr.right, cr.bottom] };
}"""

SCROLL_ABS_JS = """([contsel]) => {
  const c = document.querySelector(contsel);
  if (!c) return null;
  const isSc = (e) => { const cs = getComputedStyle(e); return (cs.overflowY === 'auto' || cs.overflowY === 'scroll') && e.scrollHeight > e.clientHeight + 2; };
  let sc = c;
  while (sc && sc !== document.body && !isSc(sc)) sc = sc.parentElement;
  if (sc === document.body) sc = null;
  if (sc) sc.scrollTop = 0;
  return sc ? sc.scrollTop : -1;
}"""

COUNT_JS = """(contsel) => {
  const c = document.querySelector(contsel);
  if (!c) return -1;
  return [...c.querySelectorAll('.petal2, .item-slot2')].filter(e => e.getBoundingClientRect().width > 10).length;
}"""

# 把第 idx 张卡片滚到可见并返回中心坐标（scrollIntoView 会自动滚动最近的可滚动祖先）
CARD_AT_JS = """([contsel, csel, idx]) => {
  const c = document.querySelector(contsel);
  if (!c) return null;
  const all = [...c.querySelectorAll(csel)].filter(e => e.getBoundingClientRect().width > 10);
  const e = all[idx];
  if (!e) return null;
  e.scrollIntoView({ block: 'center', inline: 'center' });
  const q = e.getBoundingClientRect();
  const isSc = (z) => { const cs = getComputedStyle(z); return (cs.overflowY === 'auto' || cs.overflowY === 'scroll') && z.scrollHeight > z.clientHeight + 2; };
  let sc = c;
  while (sc && sc !== document.body && !isSc(sc)) sc = sc.parentElement;
  if (sc === document.body) sc = null;
  const cr = (sc || c).getBoundingClientRect();
  const cx = q.x + q.width / 2, cy = q.y + q.height / 2;
  return [Math.round(cx), Math.round(cy), (cx >= cr.x && cx <= cr.right && cy >= cr.y && cy <= cr.bottom)];
}"""

TOOLTIP_JS = """() => {
  const t = document.querySelector('.tooltip');
  if (!t) return null;
  const r = t.getBoundingClientRect();
  const cs = getComputedStyle(t);
  if (r.width < 5 || cs.display === 'none' || parseFloat(cs.opacity) < 0.5) return null;
  const ne = [...t.children].map(d => (d.getAttribute('stroke') || '').trim()).filter(Boolean);
  return { name: ne[0] || '', rarity: ne[1] || '', desc: ne[2] || '' };
}"""

CRAFT_STATE_JS = """() => {
  const d = document.querySelector('.dialog.absorb');
  if (!d) return null;
  const ca = d.querySelector('.craft-area');
  if (!ca) return null;
  const slots = [...ca.querySelectorAll('.board-petals .item-slot')].map(e => e.children.length);
  return {
    occ: slots.filter(x => x > 0).length,
    btnOn: !ca.querySelector('.craft-btn').className.includes('disabled'),
    rate: (ca.querySelector('.rate').getAttribute('stroke') || '').trim(),
    rarities: (d.querySelector('.inventory-rarities') ? d.querySelector('.inventory-rarities').innerText : '').trim().slice(0, 60),
  };
}"""

BOARD_SLOTS_JS = """() => {
  const d = document.querySelector('.dialog.absorb');
  if (!d) return [];
  const ca = d.querySelector('.craft-area');
  if (!ca) return [];
  return [...ca.querySelectorAll('.board-petals .item-slot')].filter(e => e.children.length > 0).map(e => {
    const r = e.getBoundingClientRect();
    return [Math.round(r.x + r.width / 2), Math.round(r.y + r.height / 2)];
  });
}"""

DIALOG_VIS_JS = """(sel) => {
  const d = document.querySelector(sel);
  if (!d) return false;
  const r = d.getBoundingClientRect();
  return r.width > 10 && r.x >= 0 && r.y >= 0 && r.x < innerWidth && r.y < innerHeight;
}"""

BUILD_JS = """() => {
  const rows = document.querySelectorAll('.petal-rows .petals');
  if (!rows[0]) return { n: 0, filled: 0 };
  const slots = [...rows[0].querySelectorAll('.petal.slot')];
  return { n: slots.length, filled: slots.filter(s => s.children.length > 0).length };
}"""

SET_SEARCH_JS = """(txt) => {
  const e = document.querySelector('.dialog.absorb .textbox.search');
  if (!e) return false;
  const proto = e.tagName === 'INPUT' ? window.HTMLInputElement.prototype : window.HTMLTextAreaElement.prototype;
  const desc = Object.getOwnPropertyDescriptor(proto, 'value');
  if (!desc || !desc.set) return false;
  desc.set.call(e, txt);
  e.dispatchEvent(new Event('input', { bubbles: true }));
  e.dispatchEvent(new Event('change', { bubbles: true }));
  return true;
}"""


# Craft 列表当前可见的卡片 rect（用于截图判色）：返回 {items:[[idx,x,y,w,h],...], n, st, maxst, clip}
CRAFT_VIS_JS = """() => {
  const c = document.querySelector('.dialog.absorb .inventory-petals');
  if (!c) return null;
  const isSc = (e) => { const cs = getComputedStyle(e); return (cs.overflowY === 'auto' || cs.overflowY === 'scroll') && e.scrollHeight > e.clientHeight + 2; };
  let sc = c;
  while (sc && sc !== document.body && !isSc(sc)) sc = sc.parentElement;
  if (sc === document.body) sc = null;
  const ce = sc || c;
  const cr = ce.getBoundingClientRect();
  const all = [...c.querySelectorAll('.item-slot2')].filter(e => e.getBoundingClientRect().width > 10);
  const out = [];
  all.forEach((e, i) => {
    const r = e.getBoundingClientRect();
    const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
    if (cx >= cr.x && cx <= cr.right && cy >= cr.y && cy <= cr.bottom)
      out.push([i, Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]);
  });
  return { items: out, n: all.length, st: sc ? sc.scrollTop : -1,
           maxst: sc ? (sc.scrollHeight - sc.clientHeight) : 0, clip: [cr.x, cr.y, cr.right, cr.bottom] };
}"""

_CDP = {"s": None, "page": None}


def _shot(page):
    """CDP 截图 → BGR ndarray（失败回退 Playwright screenshot）"""
    try:
        s = _CDP.get("s")
        if s is None or _CDP.get("page") is not page:
            s = page.context.new_cdp_session(page)
            _CDP["s"] = s
            _CDP["page"] = page
        res = s.send("Page.captureScreenshot", {"format": "jpeg", "quality": 85, "optimizeForSpeed": True})
        arr = np.frombuffer(base64.b64decode(res["data"]), np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is not None:
            return img
    except Exception:
        pass
    try:
        raw = page.screenshot(type="jpeg", quality=85)
        return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


def _slot_kind(img, x, y, w, h, clip=None):
    """按卡片（可见部分）中部区域的 HSV 饱和度区分：
       empty=空槽(纯背景) / gray=灰卡(不可合成) / color=彩色卡(可能可合成) / skip=被滚动条裁掉太多看不见。
    实测（1280x800）：空槽 S≈150 且几乎无方差；灰卡 S≈10~35（深浅不同但都低饱和）；彩色卡 S≈120。
    列表上下沿的行可能只露出半截 → 只采样与 clip 相交的区域，露太少(<45%)就跳过。"""
    if img is None:
        return "color"   # 没有截图 → 退回「全部当彩色」的老路径
    vx0, vy0, vx1, vy1 = x, y, x + w, y + h
    if clip:
        vx0 = max(vx0, int(clip[0]) + 1); vy0 = max(vy0, int(clip[1]) + 1)
        vx1 = min(vx1, int(clip[2]) - 1); vy1 = min(vy1, int(clip[3]) - 1)
    if vx1 - vx0 < w * 0.45 or vy1 - vy0 < h * 0.45:
        return "skip"
    x0 = int(vx0 + (vx1 - vx0) * 0.16); y0 = int(vy0 + (vy1 - vy0) * 0.16)
    x1 = int(vx0 + (vx1 - vx0) * 0.84); y1 = int(vy0 + (vy1 - vy0) * 0.84)
    roi = img[max(0, y0):y1, max(0, x0):x1]
    if roi.size == 0:
        return "skip"
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    S = float(hsv[:, :, 1].mean())
    Ssd = float(hsv[:, :, 1].std())
    if S > 100 and Ssd < 12:
        return "empty"
    return "color" if S > 65 else "gray"


def _center(page, sel):
    return page.evaluate("""(s) => { const e = document.querySelector(s); if (!e) return null; const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }""", sel)


def dialog_open(page, sel) -> bool:
    try:
        return bool(page.evaluate(DIALOG_VIS_JS, sel))
    except Exception:
        return False


def close_dialog(page, sel):
    """点对话框自己的关闭按钮（.close-btn）"""
    c = page.evaluate("""(s) => { const d = document.querySelector(s); if (!d) return null; const e = d.querySelector('.close-btn'); if (!e) return null; const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }""", sel)
    if c:
        page.mouse.click(c[0], c[1])
        time.sleep(0.35)


def cursor_info(page, x, y, prev_key=None, timeout=0.32):
    """悬停卡片 → 读 tooltip（名称 / 稀有度 / 描述）。polling 直到 tooltip 换成本卡的内容（name|rarity 变化）。"""
    page.mouse.move(x, y)
    t0 = time.time()
    last = None
    while True:
        try:
            info = page.evaluate(TOOLTIP_JS)
        except Exception:
            info = None
        if info and info.get("name"):
            last = info
            key = f'{info["name"]}|{info.get("rarity", "")}'
            if prev_key is None or key != prev_key:
                return info
        if time.time() - t0 > timeout:
            return last
        time.sleep(0.03)


def _key(info):
    return f'{info.get("name", "")}|{info.get("rarity", "")}'


def _current_key(page):
    """当前屏幕上残留的 tooltip 的 key（用来当 prev_key，强制 hover 等待 tooltip 换成本卡内容，避免读到上一个卡的旧 tooltip）"""
    try:
        info = page.evaluate(TOOLTIP_JS)
    except Exception:
        info = None
    return _key(info) if info and info.get("name") else None


def _wheel(page, contsel, csel, dy: float):
    """鼠标放到列表中心用滚轮滚，返回滚动后的 GRID_JS 结果"""
    g = page.evaluate(GRID_JS, [contsel, csel])
    if not g:
        return None
    x0, y0, x1, y1 = g["clip"]
    page.mouse.move((x0 + x1) / 2, (y0 + y1) / 2)
    page.mouse.wheel(0, dy)
    time.sleep(0.3)
    return page.evaluate(GRID_JS, [contsel, csel])


def _scroll_top(page, contsel):
    try:
        page.evaluate(SCROLL_ABS_JS, [contsel])
    except Exception:
        pass
    time.sleep(0.2)


# ---------- 1) 清空 build ----------
def unequip_all(page) -> bool:
    c = _center(page, ".build-btn.clear-build")
    if not c:
        return False
    page.mouse.click(*c)
    time.sleep(0.5)
    return True


# ---------- 2) 合成：任意「同稀有度同种 >=5」→ 尝试升一级 ----------
def _set_search(page, text: str) -> bool:
    """设置 Craft 面板搜索词。优先 JS 直接写 value + input 事件（快），失败回退键盘输入。"""
    try:
        if page.evaluate(SET_SEARCH_JS, text):
            time.sleep(0.25)
            return True
    except Exception:
        pass
    sb = _center(page, ".dialog.absorb .textbox.search")
    if not sb:
        return False
    page.mouse.click(*sb)
    time.sleep(0.12)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    if text:
        page.keyboard.type(text, delay=40)
    time.sleep(0.55)
    return True


def _unload_board(page, tries: int = 6):
    """把合成板上剩下的花瓣取下来（点板上格子）"""
    for _ in range(tries):
        slots = page.evaluate(BOARD_SLOTS_JS) or []
        if not slots:
            return
        page.mouse.click(*slots[0])
        time.sleep(0.22)


def _open_craft(page):
    if not dialog_open(page, ".dialog.absorb"):
        c = _center(page, ".absorb-btn")
        if not c:
            return False
        page.mouse.click(*c)
        time.sleep(0.75)
    return dialog_open(page, ".dialog.absorb")


# 把鼠标移到这个角落让 tooltip 收起（截图判色前用）
_PARK = (1272, 692)


def _click_craft_card(page, cx, cy, max_clicks=None):
    """v1.3.1：同一张卡连点多次，把花瓣尽量全放进合成台（满 5 片 / 再点数量不变就停）。
    返回最后一次 CRAFT_STATE_JS 结果。"""
    max_clicks = C.CRAFT_MAX_CLICKS if max_clicks is None else max_clicks
    try:
        prev_occ = (page.evaluate(CRAFT_STATE_JS) or {}).get("occ", 0)
    except Exception:
        prev_occ = 0
    st = {}
    for _ in range(max_clicks):
        page.mouse.click(cx, cy)
        time.sleep(0.16)
        try:
            st = page.evaluate(CRAFT_STATE_JS) or {}
        except Exception:
            st = {}
        if st.get("btnOn"):
            break
        occ = st.get("occ", 0)
        if occ <= prev_occ:
            break          # 再点也不会多 → 包里这摞放完了
        prev_occ = occ
    return st


def craft_all(page, max_rounds: int = None, min_src_rank: int = 0, max_src_rank: int = 2) -> dict:
    """截图判色 + 滚动扫描 craft 列表的合成流程（v1.3.1）。

    · 从列表顶部往下扫，**不因一次合成就回到顶部重来**（以前每次都从顶重扫 + wave/次数上限 → 只合得到排在
      最前面的 A/B 开头的卡；现在合成完就地把当前页重读一遍继续往下扫，扫完一整轮没得合才结束）
    · 每张彩卡悬停读 名称/稀有度（稀有度剪枝：min_src_rank ≤ rank ≤ max_src_rank）
    · **同一张卡连点多次**（_click_craft_card）：一次点一片，点到合成台满 5 片（btnOn）或再点数量不变 → 才点 Craft
    · 合成完把板上剩余取下，再继续
    """
    max_rounds = C.CRAFT_MAX_ROUNDS if max_rounds is None else max_rounds
    res = {"attempts": 0, "log": [], "rate": "", "waves": 0, "pages": 0, "colored": 0, "skipped": []}
    t_all = time.time()
    if not _open_craft(page):
        return res
    _set_search(page, "")
    _unload_board(page)
    done = False
    for sweep in range(10):
        if done or res["attempts"] >= max_rounds:
            break
        res["waves"] += 1
        _scroll_top(page, CRAFT_CONTSEL)
        crafted_in_sweep = False
        skipped = set()
        pi = 0
        while pi < 30:
            g = page.evaluate(CRAFT_VIS_JS)
            if not g or not g.get("items"):
                break
            res["pages"] += 1
            try:
                page.mouse.move(*_PARK)   # 先收掉残留 tooltip，避免盖住卡片影响判色
                time.sleep(0.08)
            except Exception:
                pass
            img = _shot(page)
            colors = []
            cnt = {"empty": 0, "gray": 0, "skip": 0}
            for (idx, x, y, w, h) in g["items"]:
                k = _slot_kind(img, x, y, w, h, g.get("clip"))
                if k == "color":
                    colors.append((idx, x, y, w, h))
                else:
                    cnt[k] = cnt.get(k, 0) + 1
            LOG.info("[craft] 页%d st=%s 可见%d 灰%d 空%d 裁掉%d → 彩卡%d", pi, g["st"], len(g["items"]),
                     cnt.get("gray", 0), cnt.get("empty", 0), cnt.get("skip", 0), len(colors))
            res["colored"] += len(colors)
            prev = _current_key(page)
            crafted = False
            for (idx, x, y, w, h) in colors:
                cx, cy = x + w // 2, y + h // 2
                try:
                    page.mouse.move(cx, cy)
                except Exception:
                    pass
                time.sleep(0.06)
                info = cursor_info(page, cx, cy, prev_key=prev)
                if not (info and info.get("name")):
                    continue
                prev = _key(info)
                name, rarity = info["name"], info["rarity"]
                if name in C.LOADOUT_AVOID:
                    continue
                rr = _rrank(rarity)
                if rr < min_src_rank or rr > max_src_rank:
                    if (name, rarity) not in skipped:
                        skipped.add((name, rarity))
                        res["skipped"].append(f"{rarity}:{name}")
                        res["log"].append(f"跳过 {rarity}:{name}（稀有度剪枝，持高分档 {C.RARITY_ORDER[min_src_rank]} 起）")
                    continue
                if (name, rarity) in skipped:
                    continue
                if res["attempts"] >= max_rounds:
                    done = True
                    break
                # v1.3.1：连点多次，把这一摞尽量都放进合成台
                st = _click_craft_card(page, cx, cy)
                res["rate"] = st.get("rate", res["rate"])
                if not st.get("btnOn"):
                    skipped.add((name, rarity))
                    res["log"].append(f"{rarity}:{name} 点满后 occ={st.get('occ')} 还是不够 5 → 跳过")
                    _unload_board(page)
                    continue
                cb = _center(page, ".dialog.absorb .craft-btn")
                if not cb:
                    _unload_board(page)
                    continue
                page.mouse.click(*cb)
                res["attempts"] += 1
                time.sleep(1.35)
                st2 = page.evaluate(CRAFT_STATE_JS) or {}
                res["log"].append(f"{rarity}:{name} 第{res['attempts']}次（{st.get('rate')}）→ occ={st2.get('occ')} btnOn={st2.get('btnOn')}")
                LOG.info("[craft] %s:%s 第 %d 次合成（%s）→ occ=%s btnOn=%s",
                         rarity, name, res["attempts"], st.get("rate"), st2.get("occ"), st2.get("btnOn"))
                if st2.get("occ", 0) > 0:
                    _unload_board(page)
                crafted = True
                crafted_in_sweep = True
                skipped.clear()     # 背包变了，之前跳过的卡可能凑够了 → 下轮重读当前页时再试
                break
            if crafted:
                continue            # 列表变了 → 重读当前页（不回到顶部）
            if g["st"] >= g["maxst"] - 1:
                break
            g2 = _wheel(page, CRAFT_CONTSEL, ".item-slot2", 170.0)
            if not g2 or g2["st"] <= g["st"]:
                break
            pi += 1
        if not crafted_in_sweep:
            break
    _unload_board(page)
    LOG.info("[craft] 完成：合成 %d 次，%d 波 %d 页，彩卡 %d 张，用时 %.1fs",
             res["attempts"], res["waves"], res["pages"], res["colored"], time.time() - t_all)
    return res


# ---------- 3) 装配 ----------
def _is_egg(name: str) -> bool:
    return name.lower().endswith("egg")


def _is_heal(info: dict) -> bool:
    d = (info.get("desc") or "").lower()
    return any(k in d for k in C.HEAL_KEYWORDS)


def petal_role(info: dict) -> str:
    """v1.3 装配定位：heal / dps / egg / utility（见 config.LOADOUT_DPS_NAMES、DAMAGE_KEYWORDS）"""
    name = (info.get("name") or "").strip()
    if _is_egg(name):
        return "egg"
    if _is_heal(info):
        return "heal"
    d = (info.get("desc") or "").lower()
    if any(k in d for k in C.DAMAGE_KEYWORDS):
        return "dps"
    low = name.lower()
    if any(low == n.lower() or low == n.lower() + "s" or low.rstrip("s") == n.lower().rstrip("s") for n in C.LOADOUT_DPS_NAMES):
        return "dps"
    return "utility"


def _rrank(rarity: str) -> int:
    try:
        return C.RARITY_ORDER.index(rarity)
    except ValueError:
        return -1


def _scan_inventory(page):
    """滚轮滚动 + 悬停 tooltip，读背包卡片。v1.3.1：只遍历最高的前 INVENTORY_SCAN_TIERS 个稀有度档
    （例如最高是 Epic → 读 Epic / Rare / Unusual，滚到 Common 就停）。返回 ([{idx,name,rarity,desc}], DOM 卡片总数)。"""
    _scroll_top(page, INV_CONTSEL)
    by_idx = {}
    n = 0
    prev = _current_key(page)
    top_rank = None
    tiers = max(1, int(getattr(C, "INVENTORY_SCAN_TIERS", 3)))
    stopped = False
    for _ in range(30):
        g = page.evaluate(GRID_JS, [INV_CONTSEL, ".petal2"])
        if not g:
            break
        n = g["n"]
        for (x, y, idx) in g["cards"]:
            if idx in by_idx:
                continue
            info = cursor_info(page, x, y, prev_key=prev)
            if not (info and info.get("name")):
                page.mouse.move(x + 2, y + 2)
                info = cursor_info(page, x, y, prev_key=prev, timeout=0.45)
            if info and info.get("name"):
                rr = _rrank(info["rarity"])
                if top_rank is None or rr > top_rank:
                    top_rank = rr
                if top_rank is not None and top_rank >= 0 and rr >= 0 and rr <= top_rank - tiers:
                    stopped = True       # 已经进入第 4 档（如最高 Epic 时的 Common）→ 后面的不用看了
                    break
                by_idx[idx] = {"idx": idx, "name": info["name"], "rarity": info["rarity"], "desc": info.get("desc", "")}
                prev = _key(info)
        if stopped:
            break
        if g["st"] >= g["maxst"] - 1:
            break
        g2 = _wheel(page, INV_CONTSEL, ".petal2", 160)
        if not g2 or g2["st"] <= g["st"]:
            if g2 and g2["st"] >= g2["maxst"] - 1:
                break
            break
    if stopped:
        LOG.info("[scan] 只扫前 %d 档稀有度（最高 %s）→ 遇到 %s 停", tiers,
                 C.RARITY_ORDER[top_rank] if top_rank is not None and 0 <= top_rank < len(C.RARITY_ORDER) else "-", info.get("rarity") if info else "-")
    _scroll_top(page, INV_CONTSEL)
    return [by_idx[i] for i in sorted(by_idx)], n


def _pref(name: str) -> int:
    """同稀有度内的优先顺序（config.LOADOUT_PREFER）；容错单复数（Pea / Peas 都认）与大小写；不认识的排最后。"""
    n = (name or "").strip().lower()
    for i, p in enumerate(C.LOADOUT_PREFER):
        pl = p.lower()
        if n == pl or n == pl + "s" or n.rstrip("s") == pl.rstrip("s"):
            return i
    return 99


def read_slots(page, fallback=None) -> int:
    """v1.1：读 build 区实际的槽位数（槽位数随等级解锁会变，DOM 里就是 .petal.slot 的个数）。
    读不到 → 退回 fallback / config.LOADOUT_SLOTS；上限 LOADOUT_SLOTS_MAX 保护。"""
    try:
        n = int((page.evaluate(BUILD_JS) or {}).get("n", 0))
    except Exception:
        n = 0
    if n <= 0:
        n = C.LOADOUT_SLOTS if fallback is None else fallback
    return max(1, min(int(n), C.LOADOUT_SLOTS_MAX))


def craft_min_src(held_max: int) -> int:
    """v1.1：持有最高稀有度 rank a → 不用 rank ≤ a-2 的花瓣合成 → 允许的来源最低 rank = a-1。"""
    return max(0, held_max - (C.OWNED_SKIP_BELOW - 1))


def _pick_next(infos, equipped, slots=None, floor=None):
    """按策略从当前背包信息里选出下一张要装的卡（None=不再装）

    equipped: 已装的 info dict 列表 [{name,rarity,desc}, ...]
    slots: 实际槽位数（v1.1 自适应，读 DOM；None → config.LOADOUT_SLOTS）
    0) 持有高稀有度剪枝：持有最高稀有度 k → 不再装配 rank < k-1 的花瓣（持 Epic 不装 Unusual，持 Legendary 不装 Rare…）
       （例外：若允许档位里没有任何回血花瓣，而低档位有，则仍装一个低档回血花瓣——满足「至少 1 个回血」）
    1) 还没有回血/护盾花瓣 → 先装一个
    2) v1.3 按定位：dps（输出）优先 → 宠物蛋（最多 1 个）→ 其余；
       utility（加速/视野/减速等功能类）最多 LOADOUT_UTILITY_CAP 个，满了以后其他槽只给 dps / heal；
       同组内按 稀有度从高到低 → 尽量不重复（已装过的名字排后面）→ LOADOUT_PREFER 排序
    3) 宠物蛋最多 1 个；LOADOUT_AVOID 永不主动装（Pollen 毒雾伤自己）
    """
    infos = [i for i in infos if i["name"] not in C.LOADOUT_AVOID]
    n_slots = C.LOADOUT_SLOTS if slots is None else slots
    slots_left = n_slots - len(equipped)
    if slots_left <= 0:
        return None
    if floor is None:                              # v1.3：调用方可传入按「整理开始时整包」算好的下限（取卡过程中不放松）
        held_max = max((_rrank(i["rarity"]) for i in infos), default=-1)
        floor = held_max - 1          # 允许装配的最低稀有度 rank
    allowed = [i for i in infos if _rrank(i["rarity"]) >= floor]
    eq_names = {e["name"] for e in equipped}
    eg_count = sum(1 for e in equipped if _is_egg(e["name"]))
    have_heal = any(_is_heal(e) for e in equipped)

    def key(i):
        dup = 1 if i["name"] in eq_names else 0
        return (-_rrank(i["rarity"]), dup, _pref(i["name"]))

    if not have_heal:
        heal = [i for i in allowed if _is_heal(i)]
        if not heal and floor > 0:
            heal = [i for i in infos if _is_heal(i)]   # 例外：低档位回血花瓣
        if heal:
            return sorted(heal, key=key)[0]
    cand = [i for i in allowed if not (_is_egg(i["name"]) and eg_count >= 1)]
    if not cand:
        return None
    # v1.3 定位优先：dps 还没凑够「一半的槽位」前只挑 dps
    dps_need = max(1, n_slots // 2)
    n_dps = sum(1 for e in equipped if petal_role(e) == "dps")
    if n_dps < dps_need:
        dps = [i for i in cand if petal_role(i) == "dps"]
        if dps:
            return sorted(dps, key=key)[0]
    # 功能类有上限：满了之后其余槽只给 dps / heal（宠物蛋按 1 个上限排在 heal 后）
    n_util = sum(1 for e in equipped if petal_role(e) == "utility")
    if n_util >= C.LOADOUT_UTILITY_CAP:
        others = [i for i in cand if petal_role(i) != "utility"]
        if others:
            cand = others
    # 同组顺序：dps → egg → heal → utility（组内按 rarity → 不重复 → PREFER）
    grp = {"dps": 0, "egg": 1, "heal": 2, "utility": 3}
    return sorted(cand, key=lambda i: (grp.get(petal_role(i), 3),) + key(i))[0]


def _click_inv_index(page, idx):
    """把第 idx 张背包卡滚到可见并点击；返回 True/False"""
    for _ in range(4):
        r = page.evaluate(CARD_AT_JS, [INV_CONTSEL, ".petal2", idx])
        if not r:
            return False
        time.sleep(0.12)
        if r[2]:
            page.mouse.click(r[0], r[1])
            return True
        r = page.evaluate(CARD_AT_JS, [INV_CONTSEL, ".petal2", idx])
        if r and r[2]:
            page.mouse.click(r[0], r[1])
            return True
    return False


def equip_by_policy(page, infos=None) -> dict:
    """逐张点选装配（点击卡片 = 装到下一个空槽）。

    用 DOM index 定位卡片（点击前 scrollIntoView 滚到可见），点击后按 DOM 卡片数量同步索引：
      · 数量不变 → 同一摞还有剩余，索引不变
      · 少 1 张  → 该摞被拿完，后面的索引 -1
      · 其他     → 全量重扫
    """
    out = {"scanned": 0, "equipped": [], "filled": 0, "heal": [], "slots": 0}
    if not dialog_open(page, ".dialog.inventory"):
        c = _center(page, ".inventory-btn")
        if not c:
            return out
        page.mouse.click(*c)
        time.sleep(0.8)
    if infos is None:
        _t = time.time()
        infos, n = _scan_inventory(page)
        LOG.info("[equip] 扫描 %d/%d 张卡片用时 %.1fs", len(infos), n, time.time() - _t)
    out["scanned"] = len(infos)
    slots = read_slots(page)            # v1.1：槽位数自适应（等级变高会多槽）→ 直接读页面 build 区
    held_floor = max((_rrank(i["rarity"]) for i in infos), default=-1) - 1   # v1.3：整包最高稀有度-1（取卡过程中不放松）
    out["slots"] = slots
    LOG.info("[equip] 当前槽位数 = %d", slots)
    by_index = {i["idx"]: i for i in infos}
    n_dom = page.evaluate(COUNT_JS, INV_CONTSEL)
    eq_items = []
    for _ in range(slots + 4):
        if len(eq_items) >= slots:
            break
        pool = [by_index[k] for k in sorted(by_index)]
        info = _pick_next(pool, eq_items, slots, floor=held_floor)
        if info is None:
            break
        t_it = time.time()
        idx = info["idx"]
        # 先把鼠标移开（收掉上一张卡的 tooltip），再滚到目标卡悬停核对（防鼠标刚好停在同一位置读旧 tooltip）
        try:
            page.mouse.move(*_PARK)
            time.sleep(0.05)
        except Exception:
            pass
        # 点击前悬停核对这张卡确实是目标（防索引错位）
        r = page.evaluate(CARD_AT_JS, [INV_CONTSEL, ".petal2", idx])
        verify = None
        if r and r[2]:
            time.sleep(0.15)
            verify = cursor_info(page, r[0], r[1], prev_key=_current_key(page))
            if not verify or verify.get("name") != info["name"] or verify.get("rarity") != info["rarity"]:
                time.sleep(0.1)
                verify = cursor_info(page, r[0], r[1], prev_key=_current_key(page), timeout=0.4)
        if not verify or verify.get("name") != info["name"] or verify.get("rarity") != info["rarity"]:
            LOG.info("[equip] 校验不符：期望 %s:%s @%s，实际 %s → 重扫", info["rarity"], info["name"], idx,
                     None if not verify else f'{verify.get("rarity")}:{verify.get("name")}')
            how = "重扫"
            infos, _ = _scan_inventory(page)
            by_index = {i["idx"]: i for i in infos}
            n_dom = page.evaluate(COUNT_JS, INV_CONTSEL)
            out["scanned"] = max(out["scanned"], len(infos))
            info2 = _pick_next([by_index[k] for k in sorted(by_index)], eq_items, slots, floor=held_floor)
            if info2 is None:
                break
            info = info2
            idx = info["idx"]
        if not _click_inv_index(page, idx):
            LOG.warning("[equip] 找不到索引 %s 的卡片（%s:%s）", idx, info["rarity"], info["name"])
            break
        time.sleep(0.35)
        eq_items.append({"name": info["name"], "rarity": info["rarity"], "desc": info.get("desc", "")})
        out["equipped"] = [f'{e["rarity"]}:{e["name"]}' for e in eq_items]
        n_new = page.evaluate(COUNT_JS, INV_CONTSEL)
        if n_new == n_dom:
            how = "同摞"
        elif n_new == n_dom - 1:
            how = "前移"
            nb = {}
            for k, v in by_index.items():
                if k == idx:
                    continue
                nk = k if k < idx else k - 1
                v2 = dict(v)
                v2["idx"] = nk          # 同步卡片 dict 里的 idx（之前漏了这步 → 后续按旧 idx 点错卡）
                nb[nk] = v2
            by_index = nb
        else:
            how = "重扫"
            infos, _ = _scan_inventory(page)
            by_index = {i["idx"]: i for i in infos}
            out["scanned"] = max(out["scanned"], len(infos))
        n_dom = n_new
        LOG.info("[equip] 点击 %s 后 %s（DOM %d 张）用时 %.1fs", out["equipped"][-1], how, n_dom, time.time() - t_it)
    out["filled"] = page.evaluate(BUILD_JS).get("filled", 0)
    out["heal"] = [f'{e["rarity"]}:{e["name"]}' for e in eq_items if _is_heal(e)]
    return out


# ---------- 状态持久化（给 brain 算威胁豁免） ----------
def save_state(data: dict):
    try:
        state_path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        LOG.warning("[loadout] 写状态失败：%s", repr(e)[:120])


def load_state() -> dict:
    try:
        p = state_path()
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


# ---------- 总流程 ----------
def manage_loadout(page, craft: bool = True) -> dict:
    """Clear 卸下全部 → 滚动扫描背包一次 → 合成（任意同种 ≥5）→ 按策略装配。"""
    res = {}
    try:
        res["cleared"] = unequip_all(page)
        LOG.info("[loadout] Clear 后 build filled=%s", page.evaluate(BUILD_JS).get("filled"))
        if not dialog_open(page, ".dialog.inventory"):
            ib = _center(page, ".inventory-btn")
            if ib:
                page.mouse.click(*ib)
                time.sleep(0.8)
        infos0 = None
        if dialog_open(page, ".dialog.inventory"):
            infos0, n0 = _scan_inventory(page)
            LOG.info("[loadout] 背包扫描：%d/%d 张卡片", len(infos0), n0)
            close_dialog(page, ".dialog.inventory")
        attempts = 0
        res["held_max"] = None
        res["slots"] = page.evaluate(BUILD_JS).get("n", 0)      # v1.1：槽位数随等级变 → 每次整理时记下/打印
        LOG.info("[loadout] 当前 build 槽位数=%s", res["slots"])
        if craft and infos0:
            # v1.1 稀有度剪枝：持有最高稀有度 a → 不用 rank ≤ a-2 的花瓣合成（来源 rank 需 ≥ a-1）；原来是 ≥ a-2
            held_max = max((_rrank(i["rarity"]) for i in infos0), default=0)
            min_src = craft_min_src(held_max)
            cands = [i for i in infos0 if _rrank(i["rarity"]) >= min_src and i["name"] not in C.LOADOUT_AVOID]
            max_src = max((_rrank(r) for r in C.CRAFT_SOURCES), default=2)
            res["held_max"] = C.RARITY_ORDER[held_max] if 0 <= held_max < len(C.RARITY_ORDER) else None
            LOG.info("[craft] 持有最高稀有度=%s → 来源允许 rank %d..%d（不捡/不用 ≤%s 的）；候选 %d 张",
                     res["held_max"] or held_max, min_src, max_src,
                     C.RARITY_ORDER[held_max - C.OWNED_SKIP_BELOW] if 0 <= held_max - C.OWNED_SKIP_BELOW < len(C.RARITY_ORDER) else "-",
                     len(cands))
            res["craft"] = craft_all(page, min_src_rank=min_src, max_src_rank=max_src)
            attempts = res["craft"].get("attempts", 0)
            close_dialog(page, ".dialog.absorb")
        if attempts > 0 or infos0 is None:
            res["equip"] = equip_by_policy(page)
        else:
            res["equip"] = equip_by_policy(page, infos0)
        if res["slots"] in (0, None):
            res["slots"] = res.get("equip", {}).get("slots", 0)
        close_dialog(page, ".dialog.inventory")
    except Exception as e:
        LOG.warning("[loadout] 异常：%s", repr(e)[:160])
        res["error"] = repr(e)[:160]
    try:
        save_state({
            "ts": time.time(),
            "equipped": res.get("equip", {}).get("equipped", []),
            "heal": res.get("equip", {}).get("heal", []),
            "slots": res.get("slots", 0),
            "held_max": res.get("held_max"),
            "craft": res.get("craft", {}),
        })
    except Exception:
        pass
    return res