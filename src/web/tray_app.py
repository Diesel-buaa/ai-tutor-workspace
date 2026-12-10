from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw

from src.web.scheduler_service import NightlySchedulerService, SchedulerConfig
from src.web.window_pin import APP_WINDOW_TITLE_KEYWORD

STARTUP_SHORTCUT_NAME = "数理伴学私教AI工作台_托盘常驻.lnk"


def _startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / STARTUP_SHORTCUT_NAME
    )


def is_autostart_enabled() -> bool:
    try:
        return _startup_shortcut_path().exists()
    except Exception:
        return False


def set_autostart_enabled(enabled: bool, exe_path: Path, working_dir: Path, icon_path: Path) -> bool:
    lnk = _startup_shortcut_path()
    try:
        if not enabled:
            if lnk.exists():
                lnk.unlink()
            return True
        if not exe_path.exists():
            return False
        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk))
        shortcut.TargetPath = str(exe_path)
        shortcut.Arguments = "--tray-silent"
        shortcut.WorkingDirectory = str(working_dir)
        if icon_path.exists():
            shortcut.IconLocation = f"{icon_path},0"
        shortcut.Description = f"{APP_WINDOW_TITLE_KEYWORD} 后台常驻服务"
        shortcut.Save()
        return True
    except Exception:
        return False


def load_tray_icon_image(icon_path: Path) -> Image.Image:
    if icon_path.exists():
        try:
            img = Image.open(icon_path)
            return img.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(31, 31, 36, 255))
    d.polygon([(32, 16), (48, 24), (32, 32), (16, 24)], outline=(242, 242, 240, 255), width=2)
    d.line([(16, 33), (32, 41), (48, 33)], fill=(180, 180, 188, 255), width=2)
    return img


class WorkspaceTrayController:
    """
    里程碑 M5 — Windows 右下角系统托盘常驻与通知控制器 (pystray)：
    - 双击或点「打开伴学工作台」随时秒开独立桌面窗口；
    - 支持在托盘直接触发「立即批量巡检全部在读生」或开关「夜间定时自动巡检」；
    - 夜间批处理完成后自动弹出 Windows 系统桌面通知气泡提醒晨起审阅；
    - 点「彻底退出后台服务」平滑关闭 Uvicorn 与托盘进程。
    """

    def __init__(
        self,
        project_root: Path,
        scheduler: NightlySchedulerService,
        on_open_window: Callable[[], None],
        on_quit_app: Callable[[], None],
    ) -> None:
        self.project_root = project_root
        self.scheduler = scheduler
        self.on_open_window = on_open_window
        self.on_quit_app = on_quit_app

        self.icon_path = project_root / "src" / "web" / "static" / "favicon.ico"
        self.exe_path = project_root / "数理伴学私教AI工作台.exe"
        self._tray_icon: Optional[object] = None

        # 将定时调度器的完成通知回调绑定到系统托盘气泡
        self.scheduler.on_notify = self.notify

    def notify(self, title: str, message: str) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.notify(message, title)  # type: ignore[attr-defined]
            except Exception:
                pass

    def start_background(self) -> None:
        import pystray

        image = load_tray_icon_image(self.icon_path)

        def _open_action(_icon: object, _item: object) -> None:
            self.on_open_window()

        def _batch_run_action(_icon: object, _item: object) -> None:
            started = self.scheduler.trigger_async_batch(trigger_source="tray_menu")
            if started:
                self.notify(
                    APP_WINDOW_TITLE_KEYWORD,
                    "已启动全部在读生批量巡检，桌面翻页期间请暂勿移动鼠标。",
                )
            else:
                self.notify(APP_WINDOW_TITLE_KEYWORD, "当前已有批量巡检任务正在执行中。")

        def _toggle_nightly(_icon: object, _item: object) -> None:
            cur = self.scheduler.config
            next_enabled = not cur.enabled
            updated = cur.model_copy(update={"enabled": next_enabled})
            self.scheduler.update_config(updated)
            time_lbl = f"{updated.cron_hour:02d}:{updated.cron_minute:02d}"
            self.notify(
                APP_WINDOW_TITLE_KEYWORD,
                f"已{'开启' if next_enabled else '关闭'}每日凌晨 {time_lbl} 无人值守自动巡检。",
            )

        def _toggle_autostart(_icon: object, _item: object) -> None:
            target = not is_autostart_enabled()
            ok = set_autostart_enabled(target, self.exe_path, self.project_root, self.icon_path)
            if ok:
                self.notify(
                    APP_WINDOW_TITLE_KEYWORD,
                    f"已{'开启' if target else '取消'} Windows 开机自动驻留系统托盘。",
                )

        def _quit_action(icon_obj: object, _item: object) -> None:
            try:
                icon_obj.stop()  # type: ignore[attr-defined]
            except Exception:
                pass
            self.on_quit_app()

        menu = pystray.Menu(
            pystray.MenuItem("打开伴学工作台", _open_action, default=True),
            pystray.MenuItem("立即批量巡检全部在读生", _batch_run_action),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                lambda _item: (
                    f"夜间定时巡检 ({self.scheduler.config.cron_hour:02d}:{self.scheduler.config.cron_minute:02d})"
                ),
                _toggle_nightly,
                checked=lambda _item: self.scheduler.config.enabled,
            ),
            pystray.MenuItem(
                "开机自动驻留托盘",
                _toggle_autostart,
                checked=lambda _item: is_autostart_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("彻底退出后台服务", _quit_action),
        )

        icon = pystray.Icon(
            "tutor_ai_workspace",
            image,
            APP_WINDOW_TITLE_KEYWORD,
            menu,
        )
        self._tray_icon = icon
        threading.Thread(target=icon.run, daemon=True).start()

    def stop(self) -> None:
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._tray_icon = None
