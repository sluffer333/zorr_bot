"""决策层：有限状态机。输入 GameView → 输出鼠标目标点 + 是否按住攻击。

状态：
  dead     死亡（由主循环处理复活）
  avoid    有危险怪贴脸 → 立即反向脱离
  retreat  HP 过低 → 远离周围怪群
  attack   目标在攻击距离内 → 绕圈 + 按住攻击
  chase    目标在追击距离内 → 逼近（够近就按住攻击）
  loot     锁定的目标这一帧没看到 → 去最后位置找；或附近有掉落 → 过去捡
  roam     没有目标 → 游走找怪（带避墙/避障）
  unstick  追击卡住 → 侧向挪开

攻击规则（2026-12-24）：
  A. 锁定：一旦选定目标就一直打同一只，只有它消失超过 LOCK_LOST_GRACE 才换下一只；
     选新目标时「优先打等级 a+1 的怪，其次 a 的怪」。
  B. 若装配了 ≥ HIGH_EQUIP_NEED 个同稀有度 a 的花瓣：
       忽略 rank ≤ a-1 的怪（不打、不当危险源）
       可打 rank == a 的怪；优先打 rank == a+1 的怪
       逃离 rank ≥ a+2 的怪（当危险源排斥/紧急规避）
     否则退回旧豁免阶梯（装 1 个 Unusual→Unusual 不再是危险；装 3 个→Rare 不再是危险…）。
  C. HP < LOW_HP 时仍然只把 Common/Unusual 当可打，其余都当危险源等回血。
"""
import math
import random
from collections import Counter
from dataclasses import dataclass
from typing import Optional

import config as C
from vision import Mob, View


@dataclass
class Action:
    state: str
    mx: int
    my: int
    attack: bool
    target: Optional[Mob] = None
    note: str = ""


_RANK = {r: i for i, r in enumerate(C.RARITY_ORDER)}


def allowed_rarities(equipped_rarities):
    """旧威胁豁免阶梯（未触发 5 个同稀有度规则时用）：
    装 1 个 Unusual（或更高）→ Unusual 不再是危险；
    装 3 个 >=Unusual        → Rare 不再是危险；
    装 3 个 >=Rare           → Epic 不再是危险；以此类推。
    """
    ranks = sorted((_RANK.get(r, -1) for r in equipped_rarities if _RANK.get(r, -1) >= 0), reverse=True)
    allowed = {"Common"}
    for lvl in range(1, len(C.RARITY_ORDER)):
        prev = lvl - 1
        need = C.SAFE_NEED_FIRST if lvl == 1 else C.SAFE_NEED_NEXT
        cnt = sum(1 for rk in ranks if rk >= prev)
        if cnt >= need:
            allowed.add(C.RARITY_ORDER[lvl])
        else:
            break
    return allowed


def equip_rule(equipped_rarities):
    """新分档规则：装配了 ≥ HIGH_EQUIP_NEED 个同稀有度 a 的花瓣 → 返回规则 dict，否则 None。"""
    ranks = [_RANK[r] for r in equipped_rarities if r in _RANK]
    if not ranks:
        return None
    cnt = Counter(ranks)
    cand = [rk for rk, n in cnt.items() if n >= C.HIGH_EQUIP_NEED]
    if not cand:
        return None
    a = max(cand)
    n_rar = len(C.RARITY_ORDER)
    ignore = {C.RARITY_ORDER[i] for i in range(0, a)}
    farm = {C.RARITY_ORDER[i] for i in (a, a + 1) if i < n_rar}
    priority = C.RARITY_ORDER[a + 1] if a + 1 < n_rar else None
    # v1.3：a+2 也打（除洞穴类 / Wasp，见 _in_farm）；a+3 及以上才是真危险源
    extra = C.RARITY_ORDER[a + 2] if a + 2 < n_rar else None
    return {"a": a, "ignore": ignore, "farm": farm, "priority": priority, "extra": extra}


class Brain:
    def __init__(self, farm_rarities=None):
        self.base_farm = set(C.FARM_RARITIES if farm_rarities is None else farm_rarities)
        self.farm = set(self.base_farm)          # 当前动态可打集合（装配变化后由 set_equipped 更新）
        self.ignore = set()                      # 忽略集合（不打、不当危险源）
        self.priority = None                     # 优先打的稀有度（a+1）
        self.rank_a = None                       # 触发 5 个同稀有度规则的档位 a
        self.gear_rarities = []
        self.target = None            # dict: x,y,rarity,last_seen,best,best_t  —— 锁定目标
        self.blocked = []             # [[x,y,until], ...]
        self.avoid_until = 0.0
        self.avoid_dir = (1.0, 0.0)
        self.retreat_dir = None
        self.retreat_recheck = 0.0
        self.retreating = False
        self.retreat_start = None          # 这次「低血硬躲」开始的时间
        self.retreat_hp0 = None            # 硬躲开始时的血量（用来判断躲着有没有回升）
        self.retreat_giveup_until = 0.0    # 躲太久没回血 → 放弃硬躲到该时间为止
        self.retreat_giveups = 0           # 累计「放弃硬躲」次数（日志用）
        _ang0 = random.uniform(0, 2 * math.pi)
        self.deep_dir = (math.cos(_ang0), math.sin(_ang0))   # 初始随便朝一个方向推进；看到 Rare+ 怪后会被校正
        ang = random.uniform(0, 2 * math.pi)
        self.roam_dir = (math.cos(ang), math.sin(ang))
        self.roam_next = 0.0
        self.nav = None              # 小地图导航（v1.7）: {"dir": (ux,uy)|None, "t": ts, "arrived": bool, ...}
        self.roam_why = ""            # v1.8.3：roam 方向是怎么来的（keep/nav/sweep/free-r/free-s/esc，日志用）
        self.detour_until = 0.0        # v1.8.3：绕行方向承诺到该时间为止（期间只有被堵才重选）
        self.wall_hits = []          # 撞墙重选方向的时间戳（6s 内 3 次 → 判定在死角打转 → 转 90° deep_dir）
        self.orbit_sign = 1
        self.orbit_next = 0.0
        # ---- v1.1：绕着打（自适应绕怪半径 / 命中 & 受击反馈）+ 掉落稀有度下限 ----
        self.standoff = None          # 当前目标的绕怪半径(px)：锁定时按目标稀有度初始化，之后自适应
        self.standoff_base = C.ORBIT_RADIUS
        self.orbit_hit_t = 0.0        # 上一次看到「目标掉血（=打到了）」的时间
        self.orbit_flip_t = 0.0       # 上一次换绕行方向的时间
        self._tgt_hp = None           # 上一帧锁定的目标的血条比例（None=满血）
        self._prev_hp = None          # 上一帧自己的血量（判「被怪打到」）
        self.hit_events = 0           # 绕怪时被怪打到的次数（日志用）
        self.hold_max_rank = -1       # 持有（装配+背包）最高稀有度 rank
        self.loot_min_rank = 0        # 掉落下限：rank < 该值的掉落不捡（持有 a → 不捡 ≤a-2）
        # ---- v1.8：深入地图 > 打怪 / 卡住自救 ----
        self.main_rarity = None      # 主装备稀有度（5 个同稀有度规则里的 a；否则装配里出现最多的稀有度）
        self.depth_latched = True    # True=「还在往深处赶路」阶段（要卡打怪门槛）；到达最深处 → False
        self.slide_sign = random.choice((1, -1))   # 沿墙绕行时优先转的那一侧（固定住，避免左右来回抖）
        self.escape_until = 0.0      # 卡住后「挑最空方向逃」的截止时间
        self._pos_ref = None         # (npos, t)：最近一次「有进展」的位置
        self.stuck_events = 0        # 判定卡住的次数（日志用）
        self.last_stuck_note = ""
        self.loot_tgt = None         # v1.3：当前锁定的掉落点 {x,y,t,seen}（一堆掉落时防止来回换目标）
        self.extra_rarity = None     # v1.3：a+2 稀有度（也打，除洞穴/Wasp）
        self.npos = None             # 最近一次小地图里的自己位置（归一化）+ 时间
        self.mob_mem = None          # v1.3：记住的怪绝对位置 {"map": (mx,my) 归一化, "rarity":..., "t":...}
        self.rush_goal = False       # v1.3：死后直接赶回 mob_mem 位置（不考虑别的）

    # ---------- 装配 → 攻击/威胁集合 ----------
    def set_equipped(self, equipped, held_max=None):
        """equipped: ['Unusual:Basic', ...] 或 ['Unusual', ...]；空列表 → 只打基础稀有度。
        held_max（可选）: 背包+装配里持有的最高稀有度名（来自 loadout 整理结果）；
        持有最高稀有度 a → 不捡 rank ≤ a-2 的掉落（self.loot_min_rank = a-1）。"""
        rars = []
        for e in equipped or []:
            rars.append(e.split(":", 1)[0] if isinstance(e, str) and ":" in e else e)
        self.gear_rarities = [r for r in rars if r in _RANK]
        held = max((_RANK[r] for r in self.gear_rarities), default=-1)
        if held_max in _RANK:
            held = max(held, _RANK[held_max])
        self.hold_max_rank = held
        self.loot_min_rank = max(0, held - (C.OWNED_SKIP_BELOW - 1)) if held >= C.OWNED_SKIP_BELOW else 0
        rule = equip_rule(self.gear_rarities)
        if rule:
            self.rank_a = rule["a"]
            self.main_rarity = C.RARITY_ORDER[rule["a"]]
            self.ignore = set(rule["ignore"])
            self.priority = rule["priority"]
            self.farm = set(rule["farm"])
            self.extra_rarity = rule.get("extra")
        else:
            self.rank_a = None
            self.ignore = set()
            self.priority = None
            self.farm = self.base_farm | allowed_rarities(self.gear_rarities)
            self.extra_rarity = None
            cnt = Counter(self.gear_rarities)
            self.main_rarity = (max(cnt.items(), key=lambda kv: (kv[1], _RANK[kv[0]]))[0] if cnt else None)
        return self.farm

    # ---------- v1.3：可打集合（含 a+2 例外） ----------
    @staticmethod
    def _species_forbidden(sp: str) -> bool:
        sp = (sp or "").lower()
        return any(k in sp for k in C.EXTRA_AVOID_SPECIES) if sp else False

    def _in_farm(self, m: Mob, farm) -> bool:
        if m.rarity in farm:
            if m.rarity == self.extra_rarity and self._species_forbidden(getattr(m, "species", "")):
                return False
            return True
        return False

    def effective_sets(self, view: View):
        """返回 (可打集合, 忽略集合)。血量 < LOW_HP：只留 Common/Unusual 可打，其余全部当危险源。
        v1.3：可打集合额外包含 a+2（实际判断用 _in_farm，洞穴类/Wasp 除外）。"""
        if view.player_hp < C.LOW_HP:
            return set(C.LOW_HP_FARM), set()
        s = set(self.farm)
        if self.extra_rarity:
            s.add(self.extra_rarity)
        return s, set(self.ignore)

    def effective_farm(self, view: View):
        return self.effective_sets(view)[0]

    # ---------- 工具 ----------
    @staticmethod
    def _aim(dx, dy, mag=1.0):
        n = math.hypot(dx, dy)
        if n < 1e-6:
            return C.CX, C.CY
        mx = C.CX + dx / n * mag * C.MOVE_RADIUS
        my = C.CY + dy / n * mag * C.MOVE_RADIUS
        x0, y0, x1, y1 = C.CLAMP
        return int(min(max(mx, x0), x1)), int(min(max(my, y0), y1))

    @staticmethod
    def _dist(x0, y0, x1, y1):
        return math.hypot(x1 - x0, y1 - y0)

    @staticmethod
    def hazard_radius(m: Mob) -> float:
        return C.RARITY_AVOID_RADIUS.get(m.rarity, C.HAZARD_RADIUS_UNKNOWN)

    def _is_hazard(self, m: Mob, farm, ignore) -> bool:
        """不可打（含 a+2 中被排除的洞穴/Wasp、unknown 稀有度）且不在忽略集合 → 危险源。"""
        return (not self._in_farm(m, farm)) and (m.rarity not in ignore)

    def _is_blocked(self, m: Mob, now: float):
        self.blocked = [b for b in self.blocked if b[2] > now]
        return any(abs(m.x - b[0]) < 45 and abs(m.y - b[1]) < 45 for b in self.blocked)

    def _wall_ahead(self, view: View, dx, dy, dist=120):
        grid = view.wall_grid
        if grid is None:
            return False
        H, W = grid.shape
        for k in (0.8, 1.4, 2.0):
            px = C.CX + dx * dist * k
            py = C.CY + dy * dist * k
            c = int(px / C.W * W)
            r = int(py / C.H * H)
            if 0 <= r < H and 0 <= c < W and grid[r, c] > 0.42:
                return True
        return False

    def _free_random_dir(self, view: View, dist=220, tries=16):
        """随便找个前方没墙的方向（全向随机）。"""
        for _ in range(tries):
            ang = random.uniform(-math.pi, math.pi)
            dx, dy = math.cos(ang), math.sin(ang)
            if not self._wall_ahead(view, dx, dy, dist=dist):
                return (dx, dy)
        ang = random.uniform(-math.pi, math.pi)
        return (math.cos(ang), math.sin(ang))

    def _repulse(self, view: View, dx, dy, tgt=None, farm=None, ignore=None):
        """危险怪（不在可打/忽略集合里的）按其危险半径 → 叠加排斥向量。"""
        farm = self.farm if farm is None else farm
        ignore = self.ignore if ignore is None else ignore
        for m in view.mobs:
            if self._in_farm(m, farm):
                continue
            if m.rarity in ignore:
                # v1.2：忽略的小怪不打也不当真威胁，但不该迎面撞上去挨打 → 贴脸时轻微让开
                d = self._dist(C.CX, C.CY, m.x, m.y)
                if d < C.IGNORE_KEEP_OUT and d > 1:
                    w = (1.0 - d / C.IGNORE_KEEP_OUT) * 1.8
                    dx += (C.CX - m.x) / d * w
                    dy += (C.CY - m.y) / d * w
                continue
            if tgt is not None and m is tgt:
                continue
            d = self._dist(C.CX, C.CY, m.x, m.y)
            rad = self.hazard_radius(m)
            if d < rad and d > 1:
                w = (1.0 - d / rad) * 3.2
                dx += (C.CX - m.x) / d * w
                dy += (C.CY - m.y) / d * w
        return dx, dy

    def reset(self):
        self.target = None
        self.avoid_until = 0.0
        self.retreating = False
        self.retreat_dir = None
        self.retreat_start = None
        self.retreat_hp0 = None
        self.retreat_recheck = 0.0
        self.nav = None
        self.depth_latched = True
        self._pos_ref = None
        self.escape_until = 0.0
        self.roam_next = 0.0
        self.detour_until = 0.0
        self.standoff = None
        self._tgt_hp = None
        self._prev_hp = None
        self.loot_tgt = None

    # ---------- v1.1：掉落稀有度下限 / 自适应绕怪 ----------
    @staticmethod
    def _drop_rank(dr) -> int:
        """掉落卡的稀有度 rank（bubble 按 Common=0 算；未知种类返回 -1）。"""
        if getattr(dr, "kind", "") == "bubble":
            return 0
        return _RANK.get(getattr(dr, "kind", ""), -1)

    def _drop_ok(self, dr) -> bool:
        """持有最高稀有度 a → 不捡 rank ≤ a-2 的掉落；未知种类（如小写 kind）不滤；绿色气泡按 Common 算。"""
        if self.loot_min_rank <= 0:
            return True
        rk = self._drop_rank(dr)
        if rk < 0:
            return True
        return rk >= self.loot_min_rank

    def _remember_mob(self, tgt, now):
        """v1.3：把当前锁定目标换算成小地图归一化绝对位置记下来（自己位置锚点 + 屏幕偏移/缩放）。"""
        if self.npos is None:
            return
        (nx, ny), t = self.npos
        if now - t > 12.0:
            return
        span = 218.0 * C.MAP_PX_SCALE
        mx = nx + (tgt.x - C.CX) / span
        my = ny + (tgt.y - C.CY) / span
        self.mob_mem = {"map": (mx, my), "rarity": tgt.rarity, "species": getattr(tgt, "species", ""), "t": now}

    def start_rush(self, now):
        """v1.3：死后调用——若记住了怪的位置且还新鲜 → 直接赶过去（不考虑别的）。返回目标归一化坐标或 None。"""
        m = self.mob_mem
        if not m or now - m["t"] > C.MOB_MEM_TTL:
            self.mob_mem = None
            return None
        self.rush_goal = True
        self.depth_latched = True
        self.target = None
        self.loot_tgt = None
        return m["map"]

    @staticmethod
    def _orbit_base(rarity: str) -> float:
        return float(C.ORBIT_RADIUS + C.ORBIT_RADIUS_EXTRA.get(rarity, C.ORBIT_RADIUS_EXTRA.get("unknown", 0)))

    def _start_orbit(self, view, tgt, now):
        """锁定新目标：初始化自适应绕怪半径 + 固定绕行方向（挑切向更空的一侧，之后只有被墙堵/被打到才换边）。"""
        self.standoff_base = self._orbit_base(tgt.rarity)
        self.standoff = self.standoff_base
        self.orbit_hit_t = now
        self._tgt_hp = tgt.hp
        self.orbit_flip_t = now
        d = self._dist(C.CX, C.CY, tgt.x, tgt.y) or 1.0
        ux, uy = (tgt.x - C.CX) / d, (tgt.y - C.CY) / d
        tx, ty = -uy, ux
        fr_p = self._free_dist(view, tx, ty, max_dist=float(C.ORBIT_WALL_CHECK), n=6)
        fr_m = self._free_dist(view, -tx, -ty, max_dist=float(C.ORBIT_WALL_CHECK), n=6)
        self.orbit_sign = 1 if fr_p >= fr_m else -1

    # ---------- 小地图导航（v1.7） ----------
    def set_nav(self, dirv, now, arrived=False, depth=0.0, dist_px=-1):
        """run_bot 读小地图后写入：dirv=单位方向(屏幕坐标 x右 y下)；
        arrived=True（dirv 可为 None）= 已经到地图深处，游走不再硬朝深处。"""
        self.nav = {"dir": dirv, "t": now, "arrived": bool(arrived), "depth": float(depth), "dist_px": int(dist_px)}
        # v1.8：还在往深处赶路（有方向）→ 打怪要过门槛；到达最深处 → 解除，按正常农场规则打
        if arrived:
            self.depth_latched = False
            self.rush_goal = False      # v1.3：赶回旧位置到了 → 恢复正常
        elif dirv is not None:
            self.depth_latched = True

    def clear_nav(self):
        self.nav = None
        self.depth_latched = True

    def nav_valid(self, now):
        return C.NAV_ENABLED and self.nav is not None and (now - self.nav["t"]) <= C.NAV_TTL

    def report_nav_pos(self, npos, now):
        """run_bot 每次读到小地图后调用（npos = 归一化自己位置）。
        位置在 STUCK_POS_WINDOW 秒内没动（< STUCK_POS_PX 个小地图像素）→ 判定卡住：
        换绕行侧（slide_sign 取反）+ 接下来 UNSTICK_DETOUR_TIME 秒挑最空的方向逃。返回 True 表示这次判定了卡住。"""
        if npos is None:
            return False
        self.npos = (npos, now)       # v1.3：锚点（记住怪绝对位置 / 死后赶回去用）
        if self._pos_ref is None:
            self._pos_ref = (npos, now)
            return False
        (rx, ry), rt = self._pos_ref
        moved = math.hypot(npos[0] - rx, npos[1] - ry) * 218.0
        if moved >= C.STUCK_POS_PX:
            self._pos_ref = (npos, now)
            return False
        if now - rt < C.STUCK_POS_WINDOW:
            return False
        # 卡住：左右换边 + 进入 escape
        self.slide_sign = -self.slide_sign
        self.escape_until = now + C.UNSTICK_DETOUR_TIME
        self.roam_next = 0.0
        self._pos_ref = (npos, now)
        self.stuck_events += 1
        self.last_stuck_note = "位置 %.1fs 没动 → 判定卡住 #%d：换绕行侧(%+d) + escape %.1fs" % (
            C.STUCK_POS_WINDOW, self.stuck_events, self.slide_sign, C.UNSTICK_DETOUR_TIME)
        return True

    # ---------- 主逻辑 ----------
    def step(self, view: View, now: float) -> Action:
        cx, cy = C.CX, C.CY
        if view.dead:
            self.target = None
            return Action("dead", cx, cy, False)

        prev_hp = self._prev_hp        # v1.1：上一帧血量（这一帧掉血 = 被怪打到）
        self._prev_hp = view.player_hp

        mobs = view.mobs
        farm, ignore = self.effective_sets(view)
        if view.player_hp >= C.LOW_HP:
            self._update_deep_dir(mobs)

        # 1) 紧急规避：危险怪进入其危险半径的 60%
        hz_score, hz_m = 0.0, None
        for m in mobs:
            if not self._is_hazard(m, farm, ignore):
                continue
            d = self._dist(cx, cy, m.x, m.y)
            rad = self.hazard_radius(m)
            if d < rad * 0.6:
                s = 1.0 - d / rad
                if s > hz_score:
                    hz_score, hz_m = s, m
        if hz_m is not None:
            dx, dy = cx - hz_m.x, cy - hz_m.y
            n = math.hypot(dx, dy) or 1
            self.avoid_dir = (dx / n, dy / n)
            self.avoid_until = now + 0.75
            # 危险源压在锁定目标身上 → 放弃目标；否则保留锁定（躲开后继续打它）
            if self.target is not None and self._dist(hz_m.x, hz_m.y, self.target["x"], self.target["y"]) < self.hazard_radius(hz_m) * 0.9:
                self.target = None
        if now < self.avoid_until:
            return Action("avoid", *self._aim(*self.avoid_dir, 1.0), False)

        # 2) 低血撤退（带滞回）
        #    v1.8.2：修「一直 retreat 卡死在同一个位置」——
        #      ① 撤退方向也要过「能走」检查：被墙堵住 → 扇扫换能走的方向（以前只在 _wall_ahead 的 3 个采样点上判，
        #         没怪时方向恒等于 -roam_dir，roam_dir 在 retreat 期间又不会变 → 永远朝同一面墙推，鼠标一动不动）；
        #      ② 硬躲超过 RETREAT_MAX_TIME 秒血量还没回升 → 说明原地躲根本回不了血 → 放弃硬躲 RETREAT_GIVEUP_TIME 秒，
        #         回去正常行动（低血时本来就只打 Common/Unusual、其余当危险源；真撑不住就死→复活回满血）。
        if view.player_hp < C.RETREAT_HP and now >= self.retreat_giveup_until:
            if not self.retreating:
                self.retreat_start = now
                self.retreat_hp0 = view.player_hp
            self.retreating = True
        elif view.player_hp > C.RETREAT_HP + C.RETREAT_HYSTERESIS:
            self.retreating = False
        if not self.retreating:
            self.retreat_dir = None
            self.retreat_start = None
        if self.retreating:
            if (self.retreat_start is not None and now - self.retreat_start > C.RETREAT_MAX_TIME
                    and view.player_hp <= self.retreat_hp0 + C.RETREAT_HP_EPS):
                # 躲了这么久血还没涨 → 放弃硬躲一段时间
                self.retreating = False
                self.retreat_dir = None
                self.retreat_start = None
                self.retreat_giveup_until = now + C.RETREAT_GIVEUP_TIME
                self.retreat_giveups += 1
            else:
                blocked = (self.retreat_dir is None or
                           self._free_dist(view, self.retreat_dir[0], self.retreat_dir[1],
                                           max_dist=C.ROAM_FREE_MIN, n=10) < C.ROAM_FREE_MIN)
                if blocked or now > self.retreat_recheck:
                    dx = dy = 0.0
                    for m in mobs:
                        d = self._dist(cx, cy, m.x, m.y)
                        if d < 340 and d > 1:
                            w = (1.0 - d / 340.0) + 0.3
                            dx += (cx - m.x) / d * w
                            dy += (cy - m.y) / d * w
                    if abs(dx) + abs(dy) < 1e-3:
                        dx, dy = -self.roam_dir[0], -self.roam_dir[1]
                    n = math.hypot(dx, dy) or 1
                    want = (dx / n, dy / n)
                    d = self._free_dir(view, want)                 # 期望方向能走就直走，被堵就扇扫绕
                    if d is None:
                        d = self._free_dir(view, None, escape=True)   # 全堵死 → 24 方向挑最空的
                    self.retreat_dir = d or want
                    self.retreat_recheck = now + 1.1
                self.target = None
                return Action("retreat", *self._aim(*self.retreat_dir, 1.0), False,
                              note="rdir=(%.2f,%.2f) hp0=%.2f giveup=%d" % (
                                  self.retreat_dir[0], self.retreat_dir[1], self.retreat_hp0 or 0.0, self.retreat_giveups))

        # 3) 锁定目标 / 选新目标
        #    v1.8「深入地图 > 打怪」：还在往深处赶路（depth_latched）且血量正常时，
        #    只有「附近（FIGHT_NEAR_RADIUS 内）所有怪都和主装备稀有度一样」才停下来打；
        #    否则当赶路：不选新目标、放弃旧锁定，直接去捡近处掉落 / 朝深处走。
        #    到达最深处（arrived → depth_latched=False）或血量 < LOW_HP 时解除门槛，回到正常农场规则。
        if self.rush_goal:
            depth_mode = True          # v1.3：死后直接赶回记住的怪位置，不考虑别的
            self.target = None
            self.loot_tgt = None
        else:
            depth_mode = bool(C.DEPTH_FIRST and self.depth_latched and view.player_hp >= C.LOW_HP)
        allow_fight = True
        if depth_mode:
            # v1.3.2：赶路阶段（depth_latched）附近（FIGHT_NEAR_RADIUS 内）至少要凑够 DEPTH_MIN_PRIORITY 只
            #         a+1（priority）怪才停下来打；不够就一直往地图深处走。
            #         这阶段不打 <= a 的怪（只打 a+1 / a+2；a+2 的洞穴类/Wasp 由 _in_farm 排除），
            #         附近有 a+3 及以上危险怪也不开打。
            near = [m for m in mobs if self._dist(cx, cy, m.x, m.y) <= C.FIGHT_NEAR_RADIUS and m.rarity not in self.ignore]
            prio_near = [m for m in near if self.priority and m.rarity == self.priority and self._in_farm(m, farm)]
            allow_fight = ((not self.rush_goal) and self.main_rarity is not None and self.main_rarity in farm
                           and len(prio_near) >= C.DEPTH_MIN_PRIORITY
                           and all(self._in_farm(m, farm) for m in near))
            a_rank = _RANK.get(self.main_rarity, -1)
            if not allow_fight:
                self.target = None
            elif self.target is not None and _RANK.get(self.target.get("rarity"), -1) <= a_rank:
                self.target = None          # 赶路阶段不锁 <= a 的怪
        else:
            a_rank = -1
        cands = []
        if allow_fight:
            for m in mobs:
                if not self._in_farm(m, farm):
                    continue
                if depth_mode and _RANK.get(m.rarity, -1) <= a_rank:
                    continue                # v1.3.2：赶路（赶往高级区）途中不打 <= a 的怪，只打 a+1 / a+2
                if self._is_blocked(m, now):
                    continue
                d = self._dist(cx, cy, m.x, m.y)
                if d > C.MAX_TARGET_DIST:
                    continue
                danger_near = any(self._is_hazard(mm, farm, ignore) and self._dist(mm.x, mm.y, m.x, m.y) < self.hazard_radius(mm) * 0.85 for mm in mobs)
                tier = 0 if (self.priority and m.rarity == self.priority) else (1 if (self.extra_rarity and m.rarity == self.extra_rarity) else 2)
                score = (tier, d / 100.0 + (0.0 if m.rarity == "Common" else 0.9) + (3.0 if danger_near else 0.0))
                cands.append((score, m))
        cands.sort(key=lambda t: t[0])

        tgt = None
        if self.target is not None:
            # 锁定：在视野里找「同一只」（同稀有度 + 离上一帧位置最近）；不因别的怪更近/更高级而换目标
            lock_r = self.target["rarity"]
            best = None
            for m in mobs:
                if m.rarity != lock_r:
                    continue
                dd = self._dist(m.x, m.y, self.target["x"], self.target["y"])
                if dd <= C.LOCK_MATCH_RADIUS and (best is None or dd < best[0]):
                    best = (dd, m)
            if best is not None:
                tgt = best[1]
            elif self._dist(cx, cy, self.target["x"], self.target["y"]) > C.LOCK_GIVEUP_DIST:
                self.target = None
        if tgt is None and self.target is None and cands:
            tgt = cands[0][1]

        if tgt is not None:
            d = self._dist(cx, cy, tgt.x, tgt.y)
            if self.target is None:
                self.target = {"x": tgt.x, "y": tgt.y, "rarity": tgt.rarity, "last_seen": now, "best": d, "best_t": now}
                self._start_orbit(view, tgt, now)      # v1.1：新目标 → 初始化绕怪半径 + 绕行方向
            else:
                self.target.update(x=tgt.x, y=tgt.y, last_seen=now)
                # 目标掉血 = 打到了 → 记时间（自适应半径的「命中」信号）
                if tgt.hp is not None and (self._tgt_hp is None or tgt.hp < self._tgt_hp - 0.02):
                    self.orbit_hit_t = now
                self._tgt_hp = tgt.hp
                if d < self.target["best"] - 6:
                    self.target["best"] = d
                    self.target["best_t"] = now
                elif now - self.target["best_t"] > C.STUCK_TIME and d > max(C.ATTACK_RANGE, (self.standoff or C.ORBIT_RADIUS) + 25):
                    # 卡住：封禁该位置 5 秒并侧向挪开
                    self.blocked.append([tgt.x, tgt.y, now + 5.0])
                    self.target = None
                    self.standoff = None
                    px, py = -(tgt.y - cy), (tgt.x - cx)
                    n = math.hypot(px, py) or 1
                    sgn = 1 if random.random() < 0.5 else -1
                    self.avoid_dir = (px / n * sgn, py / n * sgn)
                    self.avoid_until = now + 0.7
                    return Action("unstick", *self._aim(*self.avoid_dir, 1.0), False)

            self._remember_mob(tgt, now)   # v1.3：记住怪的绝对位置（死后赶回去继续打）
            ux, uy = (tgt.x - cx) / (d or 1), (tgt.y - cy) / (d or 1)
            if self.standoff is None:
                self._start_orbit(view, tgt, now)
            enter_r = max(C.ATTACK_RANGE, self.standoff + C.ORBIT_ENTER_MARGIN)
            # ---- v1.1：绕着打（能打到怪、怪打不到自己） ----
            # ① 自己被怪打到（这一帧掉血）→ 绕怪半径立刻加大（先退开一点）+ 换绕行方向
            if prev_hp is not None and view.player_hp < prev_hp - C.ORBIT_HURT_DROP and d <= enter_r + 40:
                self.standoff = min(self.standoff_base + C.ORBIT_BACKOFF_MAX, self.standoff + C.ORBIT_BACKOFF_STEP)
                self.orbit_hit_t = now          # 刚挨打：先别再收紧，给新半径一点时间生效
                self.hit_events += 1
                if now - self.orbit_flip_t > C.ORBIT_FLIP_COOLDOWN:
                    self.orbit_sign = -self.orbit_sign
                    self.orbit_flip_t = now
            if d <= enter_r:
                # ② 一段时间没看到目标掉血（打不到）→ 半径慢慢收紧，直到刚够得着
                if now - self.orbit_hit_t > C.ORBIT_TIGHTEN_AFTER:
                    self.standoff = max(C.ORBIT_RADIUS_MIN, self.standoff - C.ORBIT_TIGHTEN_STEP)
                    self.orbit_hit_t = now - C.ORBIT_TIGHTEN_AFTER * 0.5   # 收紧一次后给它点时间验命中
                # ③ 切向方向被墙堵 → 换另一侧绕（有冷却，不左右乱翻）
                tx_, ty_ = -uy * self.orbit_sign, ux * self.orbit_sign
                if (now - self.orbit_flip_t > C.ORBIT_FLIP_COOLDOWN and
                        self._free_dist(view, tx_, ty_, max_dist=float(C.ORBIT_WALL_CHECK), n=6) < C.ORBIT_WALL_CHECK * 0.5):
                    self.orbit_sign = -self.orbit_sign
                    self.orbit_flip_t = now
                    tx_, ty_ = -uy * self.orbit_sign, ux * self.orbit_sign
                # ④ 切向绕圈 + 径向把距离拉回 standoff；距离太近（<0.8×standoff）优先往外退
                radial = max(-1.3, min(1.0, (d - self.standoff) / C.ORBIT_RADIAL_GAIN))
                if d < self.standoff * 0.8:
                    radial = -1.4
                dx, dy = tx_ * C.ORBIT_TANGENT + ux * radial * C.ORBIT_RADIAL, ty_ * C.ORBIT_TANGENT + uy * radial * C.ORBIT_RADIAL
                dx, dy = self._repulse(view, dx, dy, tgt, farm, ignore)
                return Action("attack", *self._aim(dx, dy, 1.0), True, tgt,
                              note="orb r%.0f(%+.0f) %s d%d hp%.2f hit%d" % (
                                  self.standoff, self.standoff - self.standoff_base,
                                  "cw" if self.orbit_sign > 0 else "ccw", int(d), view.player_hp, self.hit_events))
            # 追怪：带切向分量的螺旋靠近（不正面冲），到 enter_r 自然接上绕圈
            mag = min(1.0, 0.4 + d / 400.0)
            sw = C.ORBIT_CHASE_TANGENT if d < C.APPROACH_ATTACK_RANGE * 1.6 else C.ORBIT_CHASE_TANGENT * 0.4
            tx_, ty_ = -uy * self.orbit_sign, ux * self.orbit_sign
            dx, dy = ux * mag + tx_ * sw * mag, uy * mag + ty_ * sw * mag
            dx, dy = self._repulse(view, dx, dy, tgt, farm, ignore)
            return Action("chase", *self._aim(dx, dy, 1.0), d < C.APPROACH_ATTACK_RANGE, tgt)

        # 4) 锁定的目标这一帧没看见 → 去最后看到的位置找它；超过 LOCK_LOST_GRACE 秒 → 认为已打死，解锁换下一个
        if self.target is not None:
            gone = now - self.target["last_seen"]
            if gone <= C.LOCK_LOST_GRACE:
                d = self._dist(cx, cy, self.target["x"], self.target["y"])
                if d > 35:
                    dx, dy = (self.target["x"] - cx) / d, (self.target["y"] - cy) / d
                    dx, dy = self._repulse(view, dx, dy, farm=farm, ignore=ignore)
                    return Action("loot", *self._aim(dx, dy, min(1.0, 0.45 + d / 400.0)), False)
            else:
                self.target = None

        # 5) 附近有掉落气泡/掉落卡 → 过去捡（深入赶路阶段只捡近处 LOOT_RADIUS_DEEP 内的，远的不管继续赶路）
        #    v1.1：持有最高稀有度 a → rank ≤ a-2 的掉落直接不捡（_drop_ok 过滤）
        #    v1.3 修「面对一堆掉落物乱动」：
        #      ① 锁定一个掉落点（LOOT_LOCK_TIME 内不换；丢检一两帧也先过去），不再每帧重选「最近的那个」
        #         → 一堆掉落位置微微抖动/被遮挡时不会左右横跳；捡到（消失）才换下一个；
        #      ② 已经站在掉落堆里（剩下的都在脚边 LOOT_REACH 内）→ 原地站住等自动吸走，
        #         不再「掉落 <=22px 就落回 roam 往前赶路 → 下一帧又回头捡」来回抽。
        if self.rush_goal:
            drops = []
        elif depth_mode:
            # v1.3.2：赶往高级区途中不刻意捡 <= a-1 的掉落（只捡 >= a 的；a = 主装备稀有度）
            ar = _RANK.get(self.main_rarity, -1)
            drops = [dr for dr in view.drops if self._drop_ok(dr)
                     and (ar < 0 or self._drop_rank(dr) < 0 or self._drop_rank(dr) >= ar)
                     and self._dist(cx, cy, dr.x, dr.y) <= C.LOOT_RADIUS_DEEP]
        else:
            drops = [dr for dr in view.drops if self._drop_ok(dr)]
        if drops:
            pick = None
            lt = self.loot_tgt
            if lt is not None and now - lt["t"] > C.LOOT_LOCK_TIME:
                self.loot_tgt = None
                lt = None
            if lt is not None:
                cand = [dr for dr in drops if self._dist(dr.x, dr.y, lt["x"], lt["y"]) <= C.LOOT_MATCH_RADIUS]
                if cand:
                    best = min(cand, key=lambda dr: self._dist(dr.x, dr.y, lt["x"], lt["y"]))
                    lt["x"], lt["y"], lt["seen"] = best.x, best.y, now
                    pick = (lt["x"], lt["y"])
                elif now - lt.get("seen", lt["t"]) <= C.LOOT_GRACE:
                    pick = (lt["x"], lt["y"])                  # 这一两帧被挡/闪了一下：先走过去
                else:
                    self.loot_tgt = None                        # 锁定的那个已经捡走了
            if pick is None and self.loot_tgt is None:
                near = min(drops, key=lambda dr: self._dist(cx, cy, dr.x, dr.y))
                if self._dist(cx, cy, near.x, near.y) > C.LOOT_REACH:
                    self.loot_tgt = {"x": near.x, "y": near.y, "t": now, "seen": now}
                    pick = (near.x, near.y)
            if pick is not None:
                d = self._dist(cx, cy, pick[0], pick[1])
                if d > C.LOOT_REACH:
                    dx, dy = (pick[0] - cx) / d, (pick[1] - cy) / d
                    dx, dy = self._repulse(view, dx, dy, farm=farm, ignore=ignore)
                    return Action("loot", *self._aim(dx, dy, min(1.0, 0.45 + d / 400.0)), False,
                                  note="pick(%d,%d) d%d %s" % (pick[0], pick[1], d, "lock" if lt is not None else "new"))
            else:
                dn = min(self._dist(cx, cy, dr.x, dr.y) for dr in drops)
                if dn <= C.LOOT_REACH:
                    return Action("loot", cx, cy, False, note="hold d%d n%d" % (dn, len(drops)))
        else:
            self.loot_tgt = None

        # 6) 游走（HP > LOW_HP 时朝地图深处走：优先用小地图导航方向）
        #    v1.8：方向不再「随机试偏角 / 随机翻 ±90°」——改成扇扫挑「最自由」的方向，绕墙固定在一侧
        #    （slide_sign），撞墙/选不出就往那一侧多拐一点，不再左右来回抖；卡住由 report_nav_pos 判定后 escape。
        nav_ok = C.NAV_ENABLED and self.nav is not None and (now - self.nav["t"]) <= C.NAV_TTL
        nav_vec = self.nav["dir"] if nav_ok else None
        escaping = now < self.escape_until
        if escaping:
            if now >= self.roam_next or self._free_dist(view, self.roam_dir[0], self.roam_dir[1],
                                                         max_dist=120.0, n=8) < 90.0:
                self._pick_roam(view, now, push=False, nav=None, escape=True)
        else:
            if nav_ok and self.nav.get("arrived"):
                push = False              # 已到地图深处：附近自由游走找怪
            else:
                push = C.DEEP_PUSH and view.player_hp >= C.LOW_HP and (nav_vec is not None or self.deep_dir is not None)
            # 和 _free_dir 用同一把尺：当前方向走不通 ROAM_FREE_MIN → 重选
            blocked = self._free_dist(view, self.roam_dir[0], self.roam_dir[1],
                                      max_dist=C.ROAM_FREE_MIN, n=10) < C.ROAM_FREE_MIN
            if now > self.roam_next or blocked:
                self._pick_roam(view, now, push=push, nav=(nav_vec if push else None))
                # 重选之后还是走不通（真被围死在死角）→ 记一次撞墙；3 秒内 5 次 → 换绕行侧
                if self._free_dist(view, self.roam_dir[0], self.roam_dir[1],
                                   max_dist=C.ROAM_FREE_MIN, n=10) < C.ROAM_FREE_MIN:
                    self.wall_hits.append(now)
                    self.wall_hits = [t for t in self.wall_hits if now - t < 3.0]
                    if len(self.wall_hits) >= 5:
                        self.wall_hits.clear()
                        self.slide_sign = -self.slide_sign
        dx, dy = self.roam_dir
        dx, dy = self._repulse(view, dx, dy, farm=farm, ignore=ignore)
        tags = ("[deep]" if (depth_mode and not escaping) else "") + ("[esc]" if escaping else "")
        return Action("roam", *self._aim(dx, dy, 0.9), False,
                      note="roam=(%.2f,%.2f)%s[%s]" % (self.roam_dir[0], self.roam_dir[1], tags, self.roam_why))

    def _update_deep_dir(self, mobs):
        """看得到 Rare 及以上的怪 → 那群怪所在方向 ≈ 地图深处，朝那边走（指数平滑）。"""
        cx, cy = C.CX, C.CY
        hx = hy = 0.0
        for m in mobs:
            rk = _RANK.get(m.rarity, -1)
            if rk < 2:          # 只把 Rare / Epic / Legendary… 当"深处"线索
                continue
            d = self._dist(cx, cy, m.x, m.y)
            if d < 20:
                continue
            w = min(rk, 6)
            hx += (m.x - cx) / d * w
            hy += (m.y - cy) / d * w
        n = math.hypot(hx, hy)
        if n < 0.5:
            return
        hx, hy = hx / n, hy / n
        if self.deep_dir is None:
            self.deep_dir = (hx, hy)
            return
        ax, ay = self.deep_dir[0] * 0.92 + hx * 0.08, self.deep_dir[1] * 0.92 + hy * 0.08
        an = math.hypot(ax, ay) or 1
        self.deep_dir = (ax / an, ay / an)

    # ---------- v1.8：扇扫避墙 / 卡住自救 ----------
    @staticmethod
    def _rot(base, ang):
        ca, sa = math.cos(ang), math.sin(ang)
        dx = base[0] * ca - base[1] * sa
        dy = base[0] * sa + base[1] * ca
        n = math.hypot(dx, dy) or 1.0
        return dx / n, dy / n

    def _free_dist(self, view: View, dx: float, dy: float, max_dist: float = 300.0, n: int = 10) -> float:
        """从屏幕中心沿 (dx,dy) 方向等距抽样看墙：返回「一路畅通的像素距离」(0..max_dist)。
        用 wall_grid（16 行 x 20 列，每格 64x50 px，值=格内墙体占比，>0.42 视为墙）。"""
        grid = getattr(view, "wall_grid", None)
        if grid is None:
            return max_dist
        rows, cols = grid.shape
        cw, ch = C.W / cols, C.H / rows
        step = max_dist / n
        last = 0.0
        for i in range(1, n + 1):
            d = step * i
            c = int((C.CX + dx * d) / cw)
            r = int((C.CY + dy * d) / ch)
            if c < 0 or c >= cols or r < 0 or r >= rows or grid[r, c] > 0.42:
                break
            last = d
        return last

    def _free_dir(self, view: View, base, escape: bool = False, prev=None):
        """挑一个能走的方向（打分式扇扫）。
        escape=True（卡住了）：24 个方向里挑「自由距离最大」的（完全不管 base；并列时靠 prev 保持连续）。
        否则以 base 为基准，扫 0°, ±15°, ±30° … ±180°（每一档先看 slide_sign 那一侧）：
          偏角 ≤90° 的方向要求自由距离 ≥ ROAM_FREE_MIN（≥90° 的放宽到 0.6×）才合格；
          合格的方向按「自由距离（封顶300）− 0.9×偏角 + 0.3（本侧加分）+ 0.6×和 prev 的夹角余弦」打分取最高：
            → 正前方能走 300px 就直走；前方 190px 就是墙、但偏 15° 能走 300px → 选偏 15° 那个（提前离墙）；
            → 同样好的方向里优先固定的一侧（slide_sign），并且优先和 prev（当前方向）同侧
              —— v1.8.3 加：否则开阔地里左右两边自由距离都是 300 时，墙网格一点点像素噪声就会让两侧轮流胜出 → 原地左右横跳。
          一个合格方向都没有 → 取 24 方向里自由距离最大的（真正被堵死兜底）。"""
        if base is None and not escape:
            return None
        cand = [(math.cos(a), math.sin(a)) for a in (i * (2 * math.pi / 24) for i in range(24))]
        if escape:
            scored = [(self._free_dist(view, v[0], v[1], max_dist=300.0, n=10), v) for v in cand]
            mx = max(s[0] for s in scored)
            good = [v for fr, v in scored if fr >= mx - 12.0]
            if prev is not None and good:
                return max(good, key=lambda v: v[0] * prev[0] + v[1] * prev[1])
            return good[0]
        # ① 正前方（目标方向本身）就能走通 ROAM_FREE_MIN → 直接走它。
        #    v1.8.1：不走「打分」——否则岔路/门口方向能走 180px、而旁边沿墙能走 300px 时会被拉去沿墙兜圈，永远不进岔路。
        if self._free_dist(view, base[0], base[1], max_dist=300.0, n=10) >= C.ROAM_FREE_MIN:
            return base
        # ② 前方确实被堵（<ROAM_FREE_MIN）：才在两侧偏角里挑
        #    v1.8.3：先只看 slide_sign 那一侧（偏 15°、30°…），这一侧有合格方向就只在里面挑；
        #    这一侧全不合格才看另一侧 —— 否则「左边能走 300、右边能走 170」时两侧轮流胜出 → 左右来回横跳。
        best = None      # (score, dir)
        for side in (self.slide_sign, -self.slide_sign):
            for k in range(1, 13):
                deg = side * k * 15.0
                d = self._rot(base, math.radians(deg))
                fr = self._free_dist(view, d[0], d[1], max_dist=300.0, n=10)
                need = C.ROAM_FREE_MIN if abs(deg) <= 90 else C.ROAM_FREE_MIN * 0.6
                if fr < need:
                    continue
                score = fr - 0.9 * abs(deg)
                if prev is not None:
                    score += 0.6 * (d[0] * prev[0] + d[1] * prev[1])
                if best is None or score > best[0]:
                    best = (score, d)
            if best is not None:
                return best[1]
        scored = [(self._free_dist(view, v[0], v[1], max_dist=300.0, n=10), v) for v in cand]
        mx = max(s[0] for s in scored)
        good = [v for fr, v in scored if fr >= mx - 12.0]
        if prev is not None and good:
            return max(good, key=lambda v: v[0] * prev[0] + v[1] * prev[1])
        return good[0]

    def _pick_roam(self, view: View, now: float, push: bool = False, nav=None, escape: bool = False):
        """选游走方向（v1.8）。nav=小地图导航方向（赶路时优先）；否则 deep_dir；都没有=自由游走。"""
        if escape:
            self.roam_dir = self._free_dir(view, None, escape=True, prev=self.roam_dir) or self.roam_dir
            self.roam_why = "esc"
            self.roam_next = now + 0.45
            return
        if push and nav is not None:
            base, change = nav, C.NAV_ROAM_CHANGE
        elif push and self.deep_dir is not None:
            base, change = self.deep_dir, C.ROAM_CHANGE
        else:
            base, change = None, C.ROAM_CHANGE
        if base is not None:
            prev = self.roam_dir
            # v1.8.3：当前方向还能走，并且「和导航方向夹角 ≤60° 或还在绕行承诺时间内」→ 保持不动，不因为定时器到期就重选
            #（以前每 0.7s 重选一次，开阔地里左右两侧自由距离都是 300 时会轮流胜出 → 左右横跳原地不动）
            if (self._free_dist(view, prev[0], prev[1], max_dist=C.ROAM_FREE_MIN, n=10) >= C.ROAM_FREE_MIN
                    and (now < self.detour_until or prev[0] * base[0] + prev[1] * base[1] >= 0.5)):
                self.roam_why = "keep"
                self.roam_next = now + change + random.uniform(-0.2, 0.3)
                return
            d = self._free_dir(view, base, prev=prev)
            self.roam_why = "nav" if d is not None and d is base else "sweep"
            if d is None:
                d = self._free_dir(view, self.roam_dir, prev=prev)
                self.roam_why = "sweep2"
            if d is not None:
                self.roam_dir = d
            if self.roam_why != "nav":
                self.detour_until = now + C.DETOUR_COMMIT_TIME     # 绕行方向承诺走这么久，不来回翻
            self.roam_next = now + change + random.uniform(-0.2, 0.3)
            return
        # 自由游走（到达深处 / 低血等回血）：当前方向附近随机偏一点，且要能走得通
        for _ in range(12):
            d = self._rot(self.roam_dir, random.uniform(-0.9, 0.9))
            if self._free_dist(view, d[0], d[1], max_dist=C.ROAM_FREE_MIN, n=8) >= C.ROAM_FREE_MIN:
                self.roam_dir = d
                self.roam_why = "free-r"
                break
        else:
            d = self._free_dir(view, self.roam_dir)
            if d is not None:
                self.roam_dir = d
            self.roam_why = "free-s"
        self.roam_next = now + C.ROAM_CHANGE + random.uniform(-0.5, 0.8)