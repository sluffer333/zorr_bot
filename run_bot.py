"""主程序：zorr.pro 野外自动打怪机器人（Playwright + 截图视觉识别）。

用法（在本文件夹里）：
    python run_bot.py --seconds 120
    python run_bot.py --seconds 0 --headless --domain 备用域名A
    python browser_share.py  然后  python run_bot.py --domain 备用域名B --cdp http://127.0.0.1:9222 --seconds 0

流程：开会话 → 进游戏 → 循环{ 引导处理 → 截图 → 视觉分析 → 状态机决策 → 合成鼠标 } → 退出。
"""
import argparse
import gc
import json
import logging
import sys
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as C
import loadout
import minimap
from brain import Brain
from session import GameSession
from vision import Vision

LOG = logging.getLogger("bot")

GEAR_CNT_PATH = Path(__file__).with_name("gear_progress.json")


def gear_cnt_path() -> Path:
    """死亡计数文件；非默认域名带后缀（gear_progress_xxx.json），多开互不影响。"""
    return Path(__file__).with_name("gear_progress%s.json" % C.SUFFIX)


def load_death_count() -> int:
    """死亡计数（跨进程持久化，整理完成后归零）：距离上次整理已经死了几次。"""
    p = gear_cnt_path()
    try:
        if p.exists():
            return int(json.loads(p.read_text(encoding="utf-8")).get("deaths_since_gear", 0))
    except Exception:
        pass
    return 0


def save_death_count(v: int):
    try:
        gear_cnt_path().write_text(json.dumps({"deaths_since_gear": int(v), "ts": time.time()}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

SLOT_BOX_JS = """(sel) => {
    const [i1, i2] = sel;
    const rows = document.querySelectorAll('.petal-rows .petals');
    const a = rows[0] && rows[0].querySelectorAll('.petal.slot')[i1];
    const b = rows[1] && rows[1].querySelectorAll('.petal.slot')[i2];
    const c = (e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; };
    return [a ? c(a) : null, b ? c(b) : null];
}"""

# 背包拖拽：返回 [第一个背包物品中心, 第一个空的 build 槽中心, 背包关闭按钮中心]
INV_DRAG_JS = """() => {
    const dlg = document.querySelector('.dialog.inventory');
    const box = (e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; };
    let item = null, close = null;
    if (dlg) {
        const r0 = dlg.getBoundingClientRect();
        if (r0.width > 10 && r0.x >= 0) {
            const el = dlg.querySelector('.inventory-petals .petal2');
            item = el ? box(el) : null;
            const cb = dlg.querySelector('.close-btn');
            close = cb ? box(cb) : null;
        }
    }
    const rows = document.querySelectorAll('.petal-rows .petals');
    let slot = null;
    if (rows[0]) {
        const empty = [...rows[0].querySelectorAll('.petal.slot')].find(s => s.children.length === 0);
        if (empty) slot = box(empty);
    }
    return { item, slot, close };
}"""


def setup_logging():
    LOG.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    LOG.addHandler(sh)
    fh = logging.FileHandler(C.LOG_DIR / "bot.log", encoding="utf-8")
    fh.setFormatter(fmt)
    LOG.addHandler(fh)


class TutorialHelper:
    """处理新手引导弹窗：能点 Next 就点；需要操作就代做。"""

    def __init__(self, sess: GameSession, brain: Brain = None):
        self.sess = sess
        self.brain = brain
        self.last_title = None
        self.last_action = 0.0

    def handle(self, ts, now) -> bool:
        if not ts:
            return False
        title = ts.get("title", "")
        desc = ts.get("desc", "")
        if title != self.last_title:
            LOG.info("[tutorial] %s :: %s (disabled=%s)", title, desc, ts.get("nextDisabled"))
            self.last_title = title
        if not ts.get("nextDisabled") and ts.get("nextBox"):
            x, y = ts["nextBox"]
            self.sess.page.mouse.click(x, y)
            time.sleep(0.25)
            return True
        # 需要执行动作（节流）
        if now - self.last_action < 0.4:
            return True
        self.last_action = now
        t = title.lower()
        d = desc.lower()
        if "attack" in t or "lmb" in d or "spacebar" in d:
            self.sess.mouse_move(C.CX + 60, C.CY - 40)
            self.sess.page.mouse.down()
            time.sleep(1.0)
            self.sess.page.mouse.up()
            self.sess._attack_down = False
        elif "defend" in t or "rmb" in d or "shift" in d:
            self.sess.page.mouse.down(button="right")
            time.sleep(1.0)
            self.sess.page.mouse.up(button="right")
        elif "swap" in t:
            try:
                a, b = self.sess.page.evaluate(SLOT_BOX_JS, [1, 0])
                if a:
                    self.sess.page.mouse.click(*a)
                    time.sleep(0.3)
                if b:
                    self.sess.page.mouse.click(*b)
                    time.sleep(0.3)
            except Exception:
                pass
        elif "move" in t:
            self.sess.page.mouse.move(C.CX + 140, C.CY + 40, steps=6)
            time.sleep(0.6)
            self.sess.page.mouse.move(C.CX - 140, C.CY - 40, steps=6)
            time.sleep(0.5)
        elif "craft" in t:
            # 第 8 步 Crafting：卸下全部 → 只合成 Common Basic ×5 → 按策略装配（优先 Unusual，蛋最多 1 个）
            LOG.info("[tutorial] 执行合成/装配流程…")
            res = loadout.manage_loadout(self.sess.page)
            if self.brain is not None:
                farm = self.brain.set_equipped(res.get("equip", {}).get("equipped", []), held_max=res.get("held_max"))
                LOG.info("[tutorial] 装配=%s（槽位 %s）→ 可打=%s 忽略=%s 优先=%s 掉落下限=%s",
                         res.get("equip", {}).get("equipped"), res.get("slots"), sorted(farm), sorted(self.brain.ignore),
                         self.brain.priority, C.RARITY_ORDER[self.brain.loot_min_rank] if self.brain.loot_min_rank > 0 else "-")
            save_death_count(0)
            time.sleep(0.6)
        elif "withdraw" in t:
            # 打开背包 → 把第一个物品拖进空的 build 槽 → 关背包
            try:
                pg = self.sess.page
                ib = pg.evaluate("""() => { const e = document.querySelector('.inventory-btn'); if(!e) return null; const r = e.getBoundingClientRect(); return [r.x + r.width/2, r.y + r.height/2]; }""")
                if ib:
                    pg.mouse.click(*ib)
                    time.sleep(0.7)
                    info = pg.evaluate(INV_DRAG_JS)
                    if info and info.get("item") and info.get("slot"):
                        sx, sy = info["item"]; dx, dy = info["slot"]
                        pg.mouse.move(sx, sy)
                        time.sleep(0.15)
                        pg.mouse.down()
                        time.sleep(0.15)
                        pg.mouse.move((sx + dx) / 2, (sy + dy) / 2 - 20, steps=14)
                        time.sleep(0.15)
                        pg.mouse.move(dx, dy, steps=14)
                        time.sleep(0.3)
                        pg.mouse.up()
                        time.sleep(0.8)
                        LOG.info("[tutorial] withdraw 拖拽完成 (%s → %s)", [int(sx), int(sy)], [int(dx), int(dy)])
                    if info and info.get("close"):
                        pg.mouse.click(*info["close"])
                        time.sleep(0.4)
            except Exception as e:
                LOG.warning("[tutorial] withdraw 处理失败：%s", repr(e)[:120])
        # 其余（Collect petals 等）交给打怪主循环
        return True


def do_gear(sess: GameSession, brain: Brain, why: str):
    """清空 → 合成（任意同种 ≥5）→ 按策略装配；更新 brain 的攻击/威胁集合；死亡计数归零。"""
    try:
        LOG.info("[gear] %s：清空 → 合成 → 按策略装配", why)
        res = loadout.manage_loadout(sess.page)
        eq = res.get("equip", {}).get("equipped", [])
        farm = brain.set_equipped(eq, held_max=res.get("held_max"))
        c = res.get("craft", {})
        LOG.info("[gear] craft attempts=%s colored=%s | slots=%s equipped=%s heal=%s → 可打=%s 忽略=%s 优先=%s a=%s 掉落下限=%s",
                 c.get("attempts"), c.get("colored"), res.get("slots"), eq,
                 res.get("equip", {}).get("heal"), sorted(farm), sorted(brain.ignore), brain.priority,
                 C.RARITY_ORDER[brain.rank_a] if brain.rank_a is not None else "-",
                 C.RARITY_ORDER[brain.loot_min_rank] if brain.loot_min_rank > 0 else "-")
        save_death_count(0)
        return res
    except Exception as e:
        LOG.warning("[gear] 失败：%s", repr(e)[:160])
        return {}


def read_minimap(sess: GameSession, nav: minimap.MinimapNav, brain: Brain, now: float, tag: str = ""):
    """悬停右上角小地图 → 截一张展开的大地图 → 解析出「往地图深处走」的方向 → 写给 brain。返回 info 或 None。"""
    try:
        sess.release_attack()
        hx, hy = C.NAV_HOVER
        sess.mouse_move(hx, hy)
        # 「瞄一眼」：悬停 → 等展开（轮询短等，最多 ~0.8s；等到地图方块边长 ≥205 才算展开完，
        # 动画中途的 160~190 帧坐标是晃的）→ 截一张 → 立刻把鼠标挪回来继续操作
        frame = None
        info = None
        rect = None
        for attempt in range(5):
            time.sleep(C.NAV_HOVER_WAIT if attempt == 0 else 0.15)
            frame = sess.screenshot()
            if frame is None:
                continue
            rect = minimap.find_rect(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            if rect is not None and (minimap.is_expanded(rect) or attempt == 4):
                info = nav.update(frame)
                break
        try:
            sess.mouse_move(C.CX, C.CY)     # 鼠标挪开 → 大地图收回小图
        except Exception:
            pass
        if frame is None:
            return None
        try:
            cv2.imwrite(str(C.DEBUG_DIR / "nav_last.png"), minimap.draw_debug(frame, info) if info else frame)
        except Exception:
            pass
        if info is None:
            if rect is None:
                nav.last_err = "no_rect（5 次轮询都没展开）"
            elif not minimap.is_expanded(rect):
                nav.last_err = "small（只展开到 %dx%d）" % (rect[2], rect[3])
            LOG.info("[nav] %s 小地图解析失败（%s）", tag, nav.last_err)
            try:
                cv2.imwrite(str(C.DEBUG_DIR / "nav_fail.png"), frame)
            except Exception:
                pass
            return None
        if info.get("suspicious"):
            LOG.info("[nav] %s 解析可疑（%s）→ 这一帧作废（自己=%s 出生点=%s depth=%.2f dist=%d）",
                     tag, info.get("why", "自己位置瞬移/矛盾"), info["player"], info.get("spawn"),
                     info["depth"], info["dist_px"])
            return info
        if brain.report_nav_pos(info.get("npos"), now):
            LOG.info("[nav] %s %s", tag, brain.last_stuck_note)
        if info.get("goal"):
            LOG.info("[nav] %s 赶回旧位置 目标=%s 距离=%d 步 自己=%s", tag, info["deep"], info["dist_px"], info["player"])
        if info.get("dir") is not None:
            brain.set_nav(info["dir"], now, arrived=False, depth=info["depth"], dist_px=info["dist_px"])
            LOG.info("[nav] %s dir=(%.2f,%.2f) depth=%.2f dist=%d 自己=%s 最深处=%s 出生点=%s",
                     tag, info["dir"][0], info["dir"][1], info["depth"], info["dist_px"],
                     info["player"], info["deep"], info.get("spawn"))
        elif info.get("arrived"):
            if info.get("goal"):
                nav.goal = None      # v1.3：赶回旧位置到了 → 恢复「往最深处」
            brain.set_nav(None, now, arrived=True, depth=info["depth"], dist_px=info["dist_px"])
            LOG.info("[nav] %s 已到%s（depth=%.2f dist=%d）→ 解除打怪门槛，附近自由游走", tag, "旧位置" if info.get("goal") else "地图深处", info["depth"], info["dist_px"])
        else:
            LOG.info("[nav] %s 无导航方向（depth=%.2f dist=%d）", tag, info["depth"], info["dist_px"])
        return info
    except Exception as e:
        LOG.warning("[nav] 读小地图失败：%s", repr(e)[:140])
        return None


def nav_line(brain: Brain, now: float) -> str:
    """状态日志里的小地图导航摘要：方向 + 深度 + 距最深处步数 + 是否过期"""
    nd = brain.nav
    if nd is None:
        return "-"
    age = now - nd["t"]
    if nd.get("arrived"):
        s = "ARR"
    elif nd.get("dir"):
        s = "(%.2f,%.2f)" % nd["dir"]
    else:
        s = "?"
    return "%s dep%.2f d%d%s" % (s, nd.get("depth", 0.0), nd.get("dist_px", -1), " 过期" if age > C.NAV_TTL else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120.0, help="运行时长（秒）")
    ap.add_argument("--nick", default=C.NICK)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--background", action="store_true",
                    help="挂后台：窗口挪到屏幕外（仍是有头真渲染，不抢焦点、不占屏幕；配 --headless 无效）")
    ap.add_argument("--debug-every", type=int, default=20, help="每 N 帧保存一张标注图")
    ap.add_argument("--gear-every-deaths", type=int, default=None,
                    help="每死 N 次回到主界面整理一次装备（0=关闭）；默认读 config.GEAR_EVERY_DEATHS")
    ap.add_argument("--gear-on-death", type=int, default=None,
                    help="（已废弃）0=关闭死亡整理；1=沿用 --gear-every-deaths / config.GEAR_EVERY_DEATHS")
    ap.add_argument("--gear-every", type=float, default=0.0, help="已废弃：现在只在死亡回主界面时合成/装配")
    ap.add_argument("--keep-open", action="store_true", help="结束后不关浏览器（调试用）")
    ap.add_argument("--domain", default=C.DOMAIN,
                    help="在哪个游戏域名上打（默认 zorr.pro）。不同域名账号互不相通，可用不同 --domain 并行多开")
    ap.add_argument("--cdp", default="", help="v1.3：连到共享浏览器（如 http://127.0.0.1:9222，先跑 browser_share.py）→ 多域名共用一个浏览器进程省内存")
    ap.add_argument("--map", default=C.MAP,
                    help="在主菜单点选哪张地图打（默认 Jungle）。空字符串 = 不切图，沿用 profile 上次选的")
    args = ap.parse_args()
    C.use_domain(args.domain)
    known_map = C.use_map(args.map)
    setup_logging()
    LOG.info("游戏域名：%s（profile=%s）", C.DOMAIN, C.PROFILE_DIR.name)
    LOG.info("目标地图：%s（视觉配色规则=%s%s）", C.MAP or "不切换", C.WALL_RULE,
             "" if (known_map or not C.MAP) else " ⚠ 这张图没适配过，用 Plains 配色兜底")
    gear_every = args.gear_every_deaths
    if gear_every is None:
        gear_every = 0 if args.gear_on_death == 0 else C.GEAR_EVERY_DEATHS
    LOG.info("死亡整理节奏：每死 %d 次整理一次（0=关闭）", gear_every)
    _ap, _ac = C.mem_info()
    if _ac is not None:
        LOG.info("系统内存：可用物理 %s MB，可提交(commit)余量 %d MB（每个浏览器实例约需 600~800MB）", _ap, _ac)
        if _ac < C.LOW_MEM_WARN_MB:
            LOG.warning("可提交内存余量只剩 %d MB → 浏览器可能起不来 / 帧率卡死 / 多开失败。"
                        "请关掉一些程序，或把 Windows 虚拟内存调大（系统属性→高级→性能设置→高级→虚拟内存→更改→勾选“自动管理所有驱动器的分页文件大小”）",
                        _ac)

    sess = GameSession(headed=not args.headless, nick=args.nick, background=args.background, cdp=(args.cdp or None))
    vision = Vision()
    brain = Brain()
    st = loadout.load_state()
    if st.get("equipped"):
        brain.set_equipped(st["equipped"], held_max=st.get("held_max"))
        LOG.info("从 loadout_state.json 恢复装备：%s → 可打=%s 忽略=%s 优先=%s a=%s 主装=%s 掉落下限=%s",
                 st["equipped"], sorted(brain.farm),
                 sorted(brain.ignore), brain.priority,
                 C.RARITY_ORDER[brain.rank_a] if brain.rank_a is not None else "-", brain.main_rarity,
                 C.RARITY_ORDER[brain.loot_min_rank] if brain.loot_min_rank > 0 else "-")
    tut = TutorialHelper(sess, brain)
    nav = minimap.MinimapNav()

    LOG.info("启动浏览器会话…")
    try:
        sess.start()
    except KeyboardInterrupt:
        LOG.info("启动阶段收到中断，退出…")
        try:
            sess.close()
        except Exception:
            pass
        return
    except Exception as e:
        LOG.error("启动失败：%s", e)
        try:
            sess.close()
        except Exception:
            pass
        return
    LOG.info("已进入游戏。开始运行 %.0f 秒（Ctrl+C 停止）", args.seconds)
    # v1.2：核对画面底色是不是目标地图（没切到 Jungle 还在 Plains 的话底色对不上 → 明确警告）
    if C.MAP:
        try:
            _f = sess.screenshot()
            if _f is not None:
                _sm = cv2.resize(_f, (160, 100), interpolation=cv2.INTER_AREA).astype(np.int32)
                _d = np.abs(_sm - np.array(C.BG[::-1], dtype=np.int32)).max(axis=2)
                _frac = float((_d < 24).mean())
                if _frac >= 0.15:
                    LOG.info("[map] 画面底色匹配 %s（%.0f%%）", C.MAP, _frac * 100)
                else:
                    LOG.warning("[map] 画面底色不像 %s（匹配度 %.0f%%）→ 可能没切到 %s 地图", C.MAP, _frac * 100, C.MAP)
        except Exception as e:
            LOG.warning("[map] 底色检查失败：%s", repr(e)[:100])

    t0 = time.time()
    frame_i = 0
    last_tut = 0.0
    last_status = 0.0
    last_nav_t = 0.0
    last_state = None
    hp_hist = deque(maxlen=3)
    stats = {"kills_marks": 0, "deaths": 0, "frames": 0, "attack": 0}
    bad_frames = 0
    try:
        while time.time() - t0 < args.seconds:
            loop_t = time.time()
            now = loop_t - t0

            # ---- 1) 新手引导 ----
            cur_tut = None
            if loop_t - last_tut > 0.6:
                last_tut = loop_t
                # 菜单误入（掉线/退出）→ 重新进游戏
                try:
                    if sess.in_menu():
                        LOG.info("检测到回到菜单，重新进入游戏…")
                        sess.ensure_map()      # v1.2：回菜单也确认一下还在 Jungle
                        sess.enter_game()
                        nav.reset()
                except Exception:
                    pass
                ts = sess.tutorial_state()
                cur_tut = ts
                if ts:
                    r = ts.get("rect")
                    vision.tutorial_rect = (int(r[0]) - 2, int(r[1]) - 2, int(r[2]) + 2, int(r[3]) + 2) if r else None
                    tut.handle(ts, loop_t)
                else:
                    vision.tutorial_rect = None

            # ---- 2) 死亡处理 ----
            try:
                dead = sess.is_dead()
            except Exception:
                dead = False
            if dead:
                sess.release_attack()
                brain.reset()
                nav.reset()          # 复活后出生点重新记（下次读小地图时把当时位置当出生点）
                stats["deaths"] += 1
                deaths_since = load_death_count() + 1
                save_death_count(deaths_since)
                want_gear = gear_every > 0 and deaths_since >= gear_every
                killer = sess.death_info()
                LOG.info("[death] 死亡(killer=%s) 累计死亡 %d/%s → 点击 Continue 复活",
                         killer, deaths_since, gear_every if gear_every > 0 else "关")
                sess.click_continue()
                # 等待死亡界面消失（最多 3 秒，期间重试点击）
                t_wait = time.time()
                while time.time() - t_wait < 3.0:
                    time.sleep(0.15)
                    try:
                        if not sess.is_dead():
                            break
                        sess.click_continue()
                    except Exception:
                        break
                time.sleep(0.4)
                # 回到主界面：每死 GEAR_EVERY_DEATHS 次整理一次（合成 + 重新装配，不在游玩中合成）
                try:
                    if sess.in_menu():
                        if want_gear:
                            LOG.info("[death] 回到主界面 → 累计死亡 %d 次到点 → 整理装备（合成 + 装配）", deaths_since)
                            do_gear(sess, brain, "死亡累计到点整理")
                        else:
                            LOG.info("[death] 回到主界面 → 死亡计数 %d/%s 未到点，不整理", deaths_since,
                                     gear_every if gear_every > 0 else "关")
                        LOG.info("[death] 点击 Play 重新进入")
                        sess.ensure_map()      # v1.2：确认菜单还选着 Jungle 再进
                        sess.enter_game()
                        if want_gear and not loadout.load_state().get("equipped"):
                            do_gear(sess, brain, "主界面无法整理 → 进场后补做")
                except Exception as e:
                    LOG.warning("[death] 整理/重进失败：%s", repr(e)[:160])
                hp_hist.clear()
                # v1.3：死后不考虑别的，直接赶回记住的怪位置继续打
                g = brain.start_rush(loop_t)
                if g is not None:
                    nav.set_goal(g)
                    LOG.info("[rush] 记住的怪位置=%s (%s) → 复活后直接赶过去", tuple(round(v, 3) for v in g), brain.mob_mem.get("rarity"))
                continue

            # ---- 3) 截图 + 视觉 ----
            try:
                frame = sess.screenshot()
                if frame is None:
                    bad_frames += 1
                    if bad_frames >= C.MAX_BAD_FRAMES:
                        raise RuntimeError("连续 %d 帧拿不到画面：通常是内存不够（可提交内存耗尽）导致截图/解码失败。"
                                           "关掉其他程序或调大虚拟内存后再试；单个实例也失败的话先单独跑一次看看" % bad_frames)
                    time.sleep(0.2)
                    continue
                view = vision.analyze(frame, dead_hint=dead)
                bad_frames = 0
            except RuntimeError:
                raise
            except Exception as e:   # 内存抖动/解码失败等：不让主循环崩，稍后重试
                bad_frames += 1
                LOG.warning("视觉帧处理失败（连续 %d 次），跳过：%s", bad_frames, repr(e)[:160])
                if bad_frames >= C.MAX_BAD_FRAMES:
                    raise RuntimeError("连续 %d 帧视觉处理失败：多半是内存不足（可提交内存耗尽）" % bad_frames)
                time.sleep(0.25)
                continue
            # HP 取最近 3 帧中位数，抗遮挡抖动
            hp_hist.append(view.player_hp_px)
            view.player_hp_px = int(sorted(hp_hist)[len(hp_hist) // 2])
            view.player_hp = min(1.0, view.player_hp_px / vision.player_hp_full_px)
            stats["frames"] += 1

            # ---- 3.5) 小地图导航（v1.7）：只在上一帧是 roam（没目标）且 HP>=LOW_HP 时「瞄一眼」小地图；
            #          刚读过且 nav 还没过期就不再读（悬停读图时鼠标在右上角，没法同时操作）
            if (C.NAV_ENABLED and last_state == "roam" and view.player_hp >= C.LOW_HP
                    and (not brain.nav_valid(loop_t) or loop_t - last_nav_t > C.NAV_EVERY)):
                last_nav_t = loop_t
                read_minimap(sess, nav, brain, loop_t, tag=f"t={now:.1f}s")   # 时间基准和 brain.step(loop_t) 一致

            # ---- 4) 决策 + 执行 ----
            act = brain.step(view, loop_t)
            last_state = act.state
            sess.mouse_move(act.mx, act.my)
            sess.set_attack(act.attack)
            if act.state == "attack":
                stats["attack"] += 1

            # ---- 5) 日志/调试图 ----
            if loop_t - last_status > 2.0:
                last_status = loop_t
                tg = f"{act.target.rarity}@({act.target.x},{act.target.y}) d={int(brain._dist(C.CX, C.CY, act.target.x, act.target.y))}" if act.target else "-"
                rule = " a=%s pri=%s ign=%s main=%s %s st%d" % (
                    C.RARITY_ORDER[brain.rank_a][:3] if brain.rank_a is not None else "-",
                    (brain.priority or "-")[:3],
                    ",".join(sorted(r[:3] for r in brain.ignore)) or "-",
                    (brain.main_rarity or "-")[:3],
                    "赶路" if brain.depth_latched else "已到",
                    brain.stuck_events)
                LOG.info("t=%5.1fs state=%-7s hp=%.2f(%dpx) mobs=%d[%s] drops=%d tgt=%s mouse=(%d,%d) atk=%s farm=%s%s nav=%s %s",
                         now, act.state, view.player_hp, view.player_hp_px, view.n_mobs,
                         ",".join(sorted((m.rarity or "?")[:3] for m in view.mobs)), len(view.drops), tg, act.mx, act.my, act.attack,
                         "LOW" if view.player_hp < C.LOW_HP else ",".join(sorted(r[:3] for r in brain.effective_farm(view))), rule,
                         nav_line(brain, loop_t), act.note)
            if args.debug_every > 0 and frame_i % args.debug_every == 0:
                ann = vision.draw(frame, view, extra_text=f"{act.state} atk={act.attack}")
                cv2.imwrite(str(C.DEBUG_DIR / f"frame_{frame_i:05d}.png"), ann)
                frame_i += 1
            frame_i += 1

            # ---- 6) 节奏控制 ----
            dt = time.time() - loop_t
            time.sleep(max(0.0, 1.0 / C.LOOP_HZ - dt))
            if frame_i % 300 == 0:      # 定期回收，防止长跑内存膨胀
                del frame, view, act
                gc.collect()
    except KeyboardInterrupt:
        LOG.info("收到中断，退出…")
    except Exception as e:
        LOG.error("运行中断：%s", e)
    finally:
        try:
            sess.release_attack()
        except Exception:
            pass
        LOG.info("结束：frames=%d deaths=%d attack=%d hit=%d 用时=%.0fs", stats["frames"], stats["deaths"],
                 stats["attack"], brain.hit_events, time.time() - t0)
        if not args.keep_open:
            sess.close()


if __name__ == "__main__":
    main()