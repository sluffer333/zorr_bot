"""browser_share.py — v1.3 方案2：多域名共用一个浏览器（省内存）

用法：
    python browser_share.py                 # 默认端口 9222，无头单进程（最省内存）
    python browser_share.py --port 9333
然后在其它命令行窗口跑机器人时加 --cdp http://127.0.0.1:9222：
    python run_bot.py --domain zorr.pro       --cdp http://127.0.0.1:9222 --seconds 0
    python run_bot.py --domain 备用域名A       --cdp http://127.0.0.1:9222 --seconds 0
所有 --cdp 的机器人共用这一个浏览器进程（多个浏览器上下文/页面，各自独立的 cookies/localStorage：
账号存档在各机器人目录下的 share_state_<域名>.json，退出时自动保存；第一次会从旧 profile_<域名> 自动导出）。
Ctrl+C 关闭浏览器。
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session as S
import config as C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--window", action="store_true", help="有头窗口模式（默认无头单进程最省内存）")
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    args_list = list(S.LAUNCH_ARGS) + ([] if args.window else S.HEADLESS_ARGS) + ["--remote-debugging-port=%d" % args.port]
    browser = pw.chromium.launch(headless=not args.window, args=args_list)
    print("共享浏览器已启动：http://127.0.0.1:%d" % args.port, flush=True)
    print("其它窗口用：python run_bot.py --domain 域名 --cdp http://127.0.0.1:%d" % args.port, flush=True)
    print("按 Ctrl+C 关闭", flush=True)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
