from __future__ import annotations

import win32con
import win32gui

APP_WINDOW_TITLE_KEYWORD = "数理伴学私教 AI 工作台"


def find_workspace_hwnds(title_keyword: str = APP_WINDOW_TITLE_KEYWORD) -> list[int]:
    """查找当前打开的工作台窗口句柄（含正常显示或最小化在任务栏的窗口）"""
    matched: list[int] = []

    def _enum_cb(hwnd: int, _: object) -> bool:
        if win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            title = win32gui.GetWindowText(hwnd) or ""
            if title_keyword in title:
                matched.append(hwnd)
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        return []
    return matched


def set_workspace_window_topmost(
    pinned: bool,
    title_keyword: str = APP_WINDOW_TITLE_KEYWORD,
    activate: bool = False,
) -> dict[str, object]:
    """查找独立桌面工作台窗口并切换 Windows 原生 HWND_TOPMOST 置顶状态（方便贴靠在企业微信旁对照）"""
    matched_hwnds = find_workspace_hwnds(title_keyword)

    flag = win32con.HWND_TOPMOST if pinned else win32con.HWND_NOTOPMOST
    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
    if not activate:
        flags |= win32con.SWP_NOACTIVATE

    updated = 0
    for h in matched_hwnds:
        try:
            if activate:
                if win32gui.IsIconic(h):
                    win32gui.ShowWindow(h, win32con.SW_RESTORE)
                else:
                    win32gui.ShowWindow(h, win32con.SW_SHOW)
            win32gui.SetWindowPos(h, flag, 0, 0, 0, 0, flags)
            if activate:
                try:
                    win32gui.SetForegroundWindow(h)
                except Exception:
                    pass
            updated += 1
        except Exception:
            continue

    return {
        "ok": True,
        "pinned": pinned,
        "matched_count": updated,
    }
