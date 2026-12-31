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
    _ap, _ac = C.mem_info()
    if _ac is not None:
        print("系统可提交内存余量：%d MB（可用物理 %s MB）" % (_ac, _ap))
        if _ac < C.LOW_MEM_WARN_MB:
            print("  ⚠ 内存很紧张：浏览器窗口可能打不开 / 卡死（登录窗口比后台打怪更吃内存）。"
                  "建议先关掉一些程序，或把 Windows 虚拟内存调大后再开")
    print("正在打开浏览器窗口…")
    sys.stdout.flush()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        try:
            ctx = pw.chromium.launch_persistent_context(
                user_data_dir=str(C.PROFILE_DIR),
                headless=False,
                viewport={"width": C.W, "height": C.H},
                args=list(LAUNCH_ARGS),
            )
        except Exception as e:
            print("打开浏览器失败：%s" % repr(e)[:200])
            print("常见原因：① 内存不足（关些程序/调大虚拟内存）；② 该域名的机器人 run_bot.py 正在运行（先停掉它，同一个 profile 不能同时开两个浏览器）")
            return
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            # commit 只管把请求发出去（不用等整页资源，备用域名要几十秒才下完）；页面会在窗口里自己慢慢加载
            page.goto("https://%s/" % C.DOMAIN, wait_until="commit", timeout=45000)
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