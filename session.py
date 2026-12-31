"""会话层：管理 Playwright 浏览器、进游戏、读 DOM 状态、合成鼠标事件、截图。"""
import base64
import time
from typing import Optional

import cv2
import numpy as np
from playwright.sync_api import sync_playwright

import config as C

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--mute-audio",
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    # 内存收紧（本机可用内存紧张时 Chromium 容易 OOM）
    "--js-flags=--max-old-space-size=384",
    "--renderer-process-limit=2",
    "--disable-features=Translate,BackForwardCache,CalculateNativeWinOcclusion,MediaRouter",
]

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
        args = list(LAUNCH_ARGS) + (BACKGROUND_ARGS if (self.background and self.headed) else [])
        self.ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(C.PROFILE_DIR), headless=not self.headed,
            viewport={"width": C.W, "height": C.H}, args=args,
        )
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.goto("https://%s/" % C.DOMAIN, wait_until="domcontentloaded", timeout=60000)
        try:
            self.page.wait_for_selector(".loader", state="hidden", timeout=45000)
        except Exception:
            pass
        time.sleep(1.2)
        self.enter_game()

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