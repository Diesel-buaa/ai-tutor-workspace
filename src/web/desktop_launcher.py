"""
独立桌面应用核心启动器 (desktop_launcher.py)

支持三种运行模式：
1. 系统托盘常驻模式 (--pin --tray，桌面 .exe 默认模式)：
   - 全程无黑色命令行窗口，右下角系统托盘驻留极简图标；
   - 关闭工作台主窗口后保持托盘低功耗待命，支持每日凌晨 01:05 定时无人值守批量巡检；
   - 双击托盘图标或再次双击桌面图标均可在 0.1 秒内唤醒工作台窗口；右键托盘可随时「彻底退出后台服务」。
2. 开机自启静默驻留模式 (--tray --no-window)：仅启动后台服务与托盘图标，不主动弹窗打扰。
3. 单次即关模式 (--auto-exit-on-close)：关闭主窗口后立即退出后台进程。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

LOG_FILE = PROJECT_ROOT / "data" / "desktop_launcher.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

_IS_WINDOWLESS_PYTHONW = sys.stdout is None or sys.stderr is None
if _IS_WINDOWLESS_PYTHONW:
    _log_stream = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    sys.stdout = _log_stream
    sys.stderr = _log_stream
else:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

import uvicorn

from src.web.app import app
from src.web.tray_app import WorkspaceTrayController
from src.web.window_pin import (
    APP_WINDOW_TITLE_KEYWORD,
    find_workspace_hwnds,
    set_workspace_window_topmost,
)


def _log(msg: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        pass
    if not _IS_WINDOWLESS_PYTHONW:
        try:
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def find_edge_executable() -> Optional[Path]:
    """查找 Windows 本机 Microsoft Edge 可执行文件路径，用于开启原生无边框独立桌面 App 窗口"""
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
    ]
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    which_edge = shutil.which("msedge") or shutil.which("msedge.exe")
    return Path(which_edge) if which_edge else None


def is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.15)
        return s.connect_ex((host, port)) == 0


def is_our_workspace_running(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/api/health"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1.0) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                return bool(data.get("ok")) and "工作台" in str(data.get("app", ""))
    except Exception:
        return False
    return False


def wait_for_server_ready(url: str, timeout_sec: float = 20.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with opener.open(url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.22)
    return False


def launch_standalone_desktop_window(app_url: str, auto_pin: bool = False) -> Optional[subprocess.Popen]:
    existing = find_workspace_hwnds(APP_WINDOW_TITLE_KEYWORD)
    if existing:
        set_workspace_window_topmost(auto_pin, APP_WINDOW_TITLE_KEYWORD, activate=True)
        _log("检测到已打开的工作台窗口，已直接唤至前台。")
        return None

    edge_exe = find_edge_executable()
    profile_dir = PROJECT_ROOT / "data" / ".desktop_window_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    proc: Optional[subprocess.Popen] = None

    if edge_exe is not None:
        cmd = [
            str(edge_exe),
            f"--app={app_url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1480,920",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
            "--proxy-server=direct://",
        ]
        _log(f"正在唤起独立桌面工作台窗口: {edge_exe.name} --app={app_url}")
        proc = subprocess.Popen(cmd)
    else:
        _log(f"未检测到 msedge.exe，回退使用系统默认浏览器打开: {app_url}")
        webbrowser.open(app_url)

    for _ in range(20):
        time.sleep(0.4)
        res = set_workspace_window_topmost(auto_pin, APP_WINDOW_TITLE_KEYWORD, activate=True)
        if int(res.get("matched_count", 0)) > 0:
            _log(f"已激活桌面工作台窗口 (置顶={auto_pin})")
            break

    return proc


def main() -> None:
    parser = argparse.ArgumentParser(description="启动【数理伴学私教 AI 工作台】独立桌面端")
    parser.add_argument("--host", default="127.0.0.1", help="本地监听地址 (默认 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18765, help="本地首选监听端口 (默认 18765)")
    parser.add_argument("--no-window", action="store_true", help="仅启动后台服务，不自动弹出独立桌面窗口")
    parser.add_argument("--pin", action="store_true", help="启动后自动将工作台窗口设为置顶贴靠状态")
    parser.add_argument("--tray", action="store_true", help="启用 Windows 右下角系统托盘常驻与通知图标")
    parser.add_argument(
        "--auto-exit-on-close",
        action="store_true",
        help="无托盘单次模式：当用户关闭工作台窗口后自动关闭后台服务进程",
    )
    args = parser.parse_args()

    if is_port_in_use(args.host, args.port) and is_our_workspace_running(args.host, args.port):
        app_url = f"http://{args.host}:{args.port}"
        _log(f"检测到本地服务已在 {app_url} 运行，直接唤醒桌面窗口...")
        if not args.no_window:
            launch_standalone_desktop_window(app_url, auto_pin=args.pin)
        return

    chosen_port = args.port
    if is_port_in_use(args.host, chosen_port):
        for candidate in range(args.port + 1, args.port + 15):
            if not is_port_in_use(args.host, candidate):
                chosen_port = candidate
                break

    app_url = f"http://{args.host}:{chosen_port}"
    health_url = f"{app_url}/api/health"

    _log(f"正在启动【{APP_WINDOW_TITLE_KEYWORD}】本地服务: {app_url}")

    config = uvicorn.Config(
        app,
        host=args.host,
        port=chosen_port,
        log_level="warning" if _IS_WINDOWLESS_PYTHONW else "info",
        log_config=None if _IS_WINDOWLESS_PYTHONW else uvicorn.config.LOGGING_CONFIG,
    )
    server = uvicorn.Server(config)
    tray_ctrl: Optional[WorkspaceTrayController] = None

    if args.tray:
        scheduler_svc = app.state.scheduler_service
        tray_ctrl = WorkspaceTrayController(
            project_root=PROJECT_ROOT,
            scheduler=scheduler_svc,
            on_open_window=lambda: threading.Thread(
                target=launch_standalone_desktop_window,
                args=(app_url, args.pin),
                daemon=True,
            ).start(),
            on_quit_app=lambda: setattr(server, "should_exit", True),
        )
        tray_ctrl.start_background()
        _log("已挂载 Windows 右下角系统托盘常驻图标。")

    if not args.no_window:
        def _window_and_lifecycle_worker() -> None:
            if not wait_for_server_ready(health_url, timeout_sec=22.0):
                _log("等待本地服务就绪超时。")
                if args.auto_exit_on_close and not args.tray:
                    server.should_exit = True
                return

            launch_standalone_desktop_window(app_url, auto_pin=args.pin)

            if args.auto_exit_on_close and not args.tray:
                appeared = False
                for _ in range(30):
                    if find_workspace_hwnds(APP_WINDOW_TITLE_KEYWORD):
                        appeared = True
                        break
                    time.sleep(0.5)

                if appeared:
                    missing_ticks = 0
                    while not server.should_exit:
                        time.sleep(1.5)
                        if find_workspace_hwnds(APP_WINDOW_TITLE_KEYWORD):
                            missing_ticks = 0
                        else:
                            missing_ticks += 1
                            if missing_ticks >= 2:
                                _log("检测到工作台窗口已关闭，正在自动停止本地后台服务...")
                                server.should_exit = True
                                break

        threading.Thread(target=_window_and_lifecycle_worker, daemon=True).start()

    try:
        server.run()
    finally:
        if tray_ctrl is not None:
            tray_ctrl.stop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err_txt = traceback.format_exc()
        _log("启动发生异常:\n" + err_txt)
        sys.exit(1)
