"""会话层：管理 Playwright 浏览器、进游戏、读 DOM 状态、合成鼠标事件、截图。"""
import base64
import logging
import time
from typing import Optional

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

import config as C

LOG = logging.getLogger("bot")

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--mute-audio",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    # 内存收紧（v1.2 方案1：实测 4 进程 ~530MB → 无头再加 HEADLESS_ARGS 的 --single-process 后 1 进程 ~430MB）
    "--js-flags=--max-old-space-size=128",
    "--renderer-process-limit=1",
    "--disable-gpu",
    "--disable-gpu-compositing",
    "--disable-software-rasterizer",
    "--process-per-site",
    "--disable-site-isolation-trials",
    "--disable-extensions",
    "--disable-sync",
    "--disable-translate",
    "--disable-component-update",
    "--disable-background-networking",
    "--disk-cache-size=33554432",
    "--disable-features=Translate,BackForwardCache,CalculateNativeWinOcclusion,MediaRouter",
]

# 无头（chrome-headless-shell）专用：把 gpu/utility/renderer 进程全部并进主进程 → 1 个进程 ≈430MB（实测截图 50ms、rAF 60fps 不受影响）。
# 有头模式不加（有头 Chrome 的 --single-process 在 Windows 上不稳）。
HEADLESS_ARGS = [
    "--single-process",
]

# v1.2：主菜单的地图/区域按钮（.servers 里两行 .btn：EU/US/AS 与 Plains/Desert/.../Jungle/...）。
# 传地图名（如 "Jungle"）→ 返回该按钮是否已选中 + 中心坐标 + 当前选中的按钮名 + localStorage.server（如 eu-jungle）
SERVER_BTN_JS = """(name) => {
  const btns = Array.from(document.querySelectorAll('.servers .btn'));
  const nm = (b) => ((b.querySelector('span') && b.querySelector('span').getAttribute('stroke')) || b.textContent || '').trim();
  const tgt = btns.find(b => nm(b).toLowerCase() === name.toLowerCase());
  const sel = btns.filter(b => b.classList.contains('selected')).map(nm);
  let srv = '';
  try { const e = Object.entries(localStorage).find(x => x[0] === 'server'); srv = e ? e[1] : ''; } catch (err) {}
  if (!tgt) return {found: false, selected: false, cur: sel, server: srv};
  const r = tgt.getBoundingClientRect();
  return {found: true, selected: tgt.classList.contains('selected'), x: r.x + r.width / 2, y: r.y + r.height / 2,
          cur: sel, server: srv};
}"""

# 「挂后台」：有头模式（真渲染，rAF 正常）但把窗口挪到屏幕外 → 不挡视线、不抢焦点，
# 被别的窗口盖住/最小化也不会被 Chrome 判定为遮挡而停渲染（配合上面 4 个防节流 flag）
BACKGROUND_ARGS = [
    "--window-position=-2400,-2400",
    "--window-size=1300,860",
]

TUT_JS = """() => {
  const t = document.querySelector('.tutorial');
  if (!t || !t.offsetWidth) return null;
  const g = (s) => { const e = t.querySelector(s); return e ? (e.getAttribute('stroke') || e.textContent || '') : ''; };
  const next = t.querySelector('.next-step');
  const r = t.getBoundingClientRect();
  let box = null;
  if (next) { const q = next.getBoundingClientRect(); box = [q.x + q.width / 2, q.y + q.height / 2]; }
  return { title: g('.tutorial-title'), desc: g('.tutorial-desc'),
           nextDisabled: next ? next.classList.contains('disabled') : true,
           nextBox: box, rect: [r.x, r.y, r.x + r.width, r.y + r.height] };
}"""

VIS_JS = """(sel) => {
  const q = document.querySelector(sel);
  if (!q) return null;
  const cs = getComputedStyle(q);
  if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return null;
  const r = q.getBoundingClientRect();
  if (r.width < 2 || r.height < 2) return null;
  return [r.x + r.width / 2, r.y + r.height / 2, r.x, r.y, r.width, r.height];
}"""

# v1.1.2：页面是否已经「能玩了」——文档解析完、Loading 遮罩消失、看得到 Play 按钮（或已经在游戏里）
GAME_READY_JS = """() => {
  const vis = (s) => { const e = document.querySelector(s); if (!e) return false;
     const cs = getComputedStyle(e);
     if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
     const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2; };
  if (document.readyState === 'loading') return false;
  if (vis('.loader')) return false;
  return vis('.play-btn') || document.querySelectorAll('.petal-rows .petals .petal').length > 0;
}"""


class GameSession:
    def __init__(self, headed: bool = True, nick: str = C.NICK, background: bool = False):
        self.headed = headed
        self.nick = nick
        self.background = background
        self._pw = None
        self.ctx = None
        self.page = None
        self._attack_down = False
        self._last_mouse = (C.CX, C.CY)
        self._cdp = None

    # ---------- 生命周期 ----------
    def start(self):
        self._pw = sync_playwright().start()
        args = list(LAUNCH_ARGS) + (HEADLESS_ARGS if not self.headed else (BACKGROUND_ARGS if self.background else []))
        _ap, _ac = C.mem_info()
        if _ac is not None:
            LOG.info("[start] 启动前可提交内存余量 %d MB（可用物理 %s MB）", _ac, _ap)
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(C.PROFILE_DIR), headless=not self.headed,
                viewport={"width": C.W, "height": C.H}, args=args,
            )
        except Exception as e:
            if isinstance(e, MemoryError) or "memory" in repr(e).lower() or "commit" in repr(e).lower():
                raise RuntimeError("启动浏览器失败：内存不足（%s）。请关掉其他程序，或把 Windows 虚拟内存调大（系统属性→高级→性能→虚拟内存→系统管理）后再多开"
                                   % repr(e)[:110])
            raise
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.open_game()
        self.ensure_map()                 # v1.2：只打 Jungle —— 主菜单里点选地图标签
        try:
            if not self.enter_game(timeout=C.STARTUP_ENTER_TIMEOUT):
                LOG.warning("[start] 等了 %.0fs 还没见到 Play 按钮 / 进游戏（页面可能还在加载）", C.STARTUP_ENTER_TIMEOUT)
        except Exception as e:
            LOG.warning("[start] enter_game 异常（不影响，主循环会再点）：%s", repr(e)[:120])

    def ensure_map(self, name: str = None, timeout: float = 20.0) -> bool:
        """v1.2：在主菜单点选地图标签（默认 C.MAP，如 Jungle）。点完服务器会切到该地图（localStorage['server'] 如 eu-jungle）。
        已经是选中的就直接返回；找不到标签 / 切换超时 → warning 并返回 False（不中断，按当前地图继续跑）。"""
        name = (C.MAP if name is None else name) or ""
        if not name:
            return True
        t0 = time.time()
        clicked_t = None
        while time.time() - t0 < timeout:
            try:
                st = self.page.evaluate(SERVER_BTN_JS, name)
            except Exception:
                st = None
            if st and st.get("found"):
                if st.get("selected"):
                    if clicked_t is None:
                        LOG.info("[map] 当前地图就是 %s（server=%s）", name, st.get("server") or "-")
                    else:
                        LOG.info("[map] 已切到 %s（server=%s），等它重连…", name, st.get("server") or "-")
                        time.sleep(1.5)
                    return True
                if clicked_t is None or time.time() - clicked_t > 6.0:
                    LOG.info("[map] 当前选的是 %s（server=%s）→ 点地图标签 %s", st.get("cur"), st.get("server") or "-", name)
                    self.page.mouse.click(st["x"], st["y"])
                    clicked_t = time.time()
            time.sleep(0.3)
        LOG.warning("[map] 切换地图 %s 超时/没找到标签（继续按当前地图跑）", name)
        return False

    def _game_ready(self) -> bool:
        try:
            return bool(self.page.evaluate(GAME_READY_JS))
        except Exception:
            return False

    def open_game(self, timeout: float = None):
        """打开游戏首页（v1.1.2 修「备用域名多开不了」）：
        - 原来的 goto(wait_until="domcontentloaded", timeout=60s) 在 Cloudflare 前置的备用域名上经常超时崩溃
          （实测 petalstudy.com 在 Chromium 里：13s 才开始收包、41s 才 readyState=complete）→ 改成 goto(commit) 只管发出请求，
          之后轮询 _game_ready() 直到能玩（总上限 STARTUP_TIMEOUT，默认 150s）；
        - 单次 goto 超时/报错或开始加载后 STARTUP_RENAV_AFTER 秒仍没就绪 → 自动重新导航（最多不限次数，受总超时约束）；
        - 总超时仍不行 → 抛 RuntimeError 并说明是域名太慢/被墙。"""
        timeout = C.STARTUP_TIMEOUT if timeout is None else timeout
        url = "https://%s/" % C.DOMAIN
        t0 = time.time()
        tries = 0
        last_nav = 0.0
        need_nav = True
        while time.time() - t0 < timeout:
            if need_nav:
                tries += 1
                need_nav = False
                last_nav = time.time()
                try:
                    self.page.goto(url, wait_until="commit", timeout=int(C.STARTUP_GOTO_TIMEOUT * 1000))
                    LOG.info("[start] 正在加载 %s（第 %d 次）…", url, tries)
                except Exception as e:
                    LOG.warning("[start] 打开 %s 失败/超时（第 %d 次，%.0fs）：%s", url, tries, time.time() - t0, repr(e)[:110])
                    time.sleep(1.0)
                    need_nav = True
                    continue
            if self._game_ready():
                LOG.info("[start] 页面就绪，用时 %.1fs（第 %d 次加载）", time.time() - t0, tries)
                time.sleep(0.8)
                return True
            if time.time() - last_nav > C.STARTUP_RENAV_AFTER:
                LOG.warning("[start] 已经 %.0fs 还没加载完（备用域名较慢或卡住）→ 重新导航", time.time() - last_nav)
                need_nav = True
            time.sleep(0.4)
        raise RuntimeError("打开 https://%s/ 超时（%.0fs）：这个域名太慢或被墙，换一个备用域名 / 稍后再试"
                           % (C.DOMAIN, timeout))

    def enter_game(self, timeout: float = 25.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            vis = self.page.evaluate(VIS_JS, ".play-btn")
            if vis:
                inp = self.page.query_selector(".nickname-input")
                if inp:
                    try:
                        if not inp.input_value().strip():
                            self.page.fill(".nickname-input", self.nick)
                    except Exception:
                        pass
                self.click_dom(".play-btn")
                time.sleep(0.5)
                continue
            # 等待连接完成（.connecting 不可见 & .menu 不可见）
            conn = self.page.evaluate(VIS_JS, ".connecting")
            menu = self.page.evaluate(VIS_JS, ".menu")
            if conn is None and menu is None:
                time.sleep(0.3)
                return True
            time.sleep(0.4)
        return False

    def close(self):
        try:
            if self.ctx:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

    # ---------- DOM 状态 ----------
    def _js_center(self, sel):
        try:
            return self.page.evaluate(VIS_JS, sel)
        except Exception:
            return None

    def click_dom(self, sel) -> bool:
        c = self._js_center(sel)
        if not c:
            return False
        self.page.mouse.click(c[0], c[1])
        self._last_mouse = (c[0], c[1])
        return True

    def is_dead(self) -> bool:
        try:
            return self.page.evaluate(VIS_JS, ".death .continue-btn") is not None
        except Exception:
            return False

    def death_info(self) -> str:
        try:
            return self.page.evaluate("""() => {
                const k = document.querySelector('.death .killer');
                const w = document.querySelector('.death .death-wave');
                const g = (e) => e ? (e.getAttribute('stroke') || e.innerText || '') : '';
                return g(k) + '|' + g(w);
            }""")
        except Exception:
            return ""

    def click_continue(self) -> bool:
        c = self._js_center(".death .continue-btn")
        if c:
            self.page.mouse.click(c[0], c[1])
            return True
        try:
            self.page.keyboard.press("Escape")
            return True
        except Exception:
            return False

    def tutorial_state(self) -> Optional[dict]:
        try:
            return self.page.evaluate(TUT_JS)
        except Exception:
            return None

    def in_menu(self) -> bool:
        return self.page.evaluate(VIS_JS, ".play-btn") is not None

    # ---------- 输入 ----------
    def mouse_move(self, x, y):
        x = int(round(min(max(x, 0), C.W - 1)))
        y = int(round(min(max(y, 0), C.H - 1)))
        if (x, y) == self._last_mouse:
            return
        self._last_mouse = (x, y)
        try:
            self.page.mouse.move(x, y)
        except Exception:
            pass

    def set_attack(self, on: bool):
        if on == self._attack_down:
            return
        try:
            if on:
                self.page.mouse.down()
            else:
                self.page.mouse.up()
            self._attack_down = on
        except Exception:
            self._attack_down = False

    def release_attack(self):
        self.set_attack(False)

    def press(self, key: str):
        try:
            self.page.keyboard.press(key)
        except Exception:
            pass

    # ---------- 画面 ----------
    def screenshot(self) -> Optional[np.ndarray]:
        """CDP 直出 JPEG（比 page.screenshot 快 ~30%），失败回退。"""
        try:
            if self._cdp is None:
                self._cdp = self.ctx.new_cdp_session(self.page)
            res = self._cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": 80, "optimizeForSpeed": True,
            })
            arr = np.frombuffer(base64.b64decode(res["data"]), dtype=np.uint8)
            return cv2.imdecode(arr, cv2.IMREAD_COLOR)
        except Exception:
            pass
        try:
            raw = self.page.screenshot(type="jpeg", quality=80)
            arr = np.frombuffer(raw, dtype=np.uint8)
            return cv2.imdecode(arr, cv2.IMREAD_COLOR)
        except Exception:
            return None