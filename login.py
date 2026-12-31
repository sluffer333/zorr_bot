# -*- coding: utf-8 -*-
"""手动登录已有账号（只负责打开浏览器 + 载入对应域名的 profile，登录操作完全由你自己在窗口里做）

用法：
    python login.py                       # 默认 zorr.pro
    python login.py --domain 备用域名A     # 在备用域名 A 上登录（另一个账号）

登录完成后直接关掉浏览器窗口（或在命令行里按回车），账号信息就保存在该域名的 profile 目录里；
之后 `python run_bot.py --domain 同一个域名` 打怪时用的就是这个已登录的账号。
"""
import argparse
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import config as C
from session import LAUNCH_ARGS


def main():
    ap = argparse.ArgumentParser(description="打开浏览器并用指定域名的 profile 手动登录 zorr 账号")
    ap.add_argument("--domain", default=C.DOMAIN,
                    help="在哪个域名上登录（默认 zorr.pro）。要和 run_bot.py 的 --domain 一致才会共用 profile")
    args = ap.parse_args()
    C.use_domain(args.domain)

    print("游戏域名：%s" % C.DOMAIN)
    print("profile 目录：%s" % C.PROFILE_DIR)
    print("正在打开浏览器窗口…")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(C.PROFILE_DIR),
            headless=False,
            viewport={"width": C.W, "height": C.H},
            args=list(LAUNCH_ARGS),
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto("https://%s/" % C.DOMAIN, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print("打开页面失败（不影响登录，可在窗口里自己刷新/重新打开）：%s" % repr(e)[:120])

        print("")
        print("请在浏览器窗口里自己完成登录。登录完成后：")
        print("  · 直接关掉浏览器窗口，或")
        print("  · 回到这里按回车")
        sys.stdout.flush()

        try:
            while True:
                try:
                    if not ctx.pages:
                        break                      # 用户把浏览器窗口关了
                except Exception:
                    break                          # context 已销毁
                try:
                    import msvcrt                   # Windows：终端按回车提前结束
                    if msvcrt.kbhit():
                        ch = msvcrt.getwch()
                        if ch in ("\r", "\n"):
                            break
                except ImportError:
                    pass
                time.sleep(0.3)
        except KeyboardInterrupt:
            pass

        try:
            ctx.close()
        except Exception:
            pass

    print("")
    print("已结束。之后用 `python run_bot.py --domain %s` 打怪，用的就是这个账号/存档。" % C.DOMAIN)


if __name__ == "__main__":
    main()