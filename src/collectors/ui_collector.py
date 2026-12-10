from __future__ import annotations

import ctypes
import re
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

import pyperclip
import uiautomation as auto
import win32con
import win32gui
import win32process
from PIL import Image, ImageChops, ImageGrab

from src.collectors.base_adapter import BaseChatAdapter, CollectorTarget
from src.collectors.win_ocr import (
    OcrLineBox,
    check_page_against_window,
    compute_teaching_window,
    format_ocr_chat_transcript,
    parse_divider_datetime,
    run_windows_ocr_single,
)
from src.models.chat_schema import MessageType, RawChatMessage, SenderRole, SourcePlatform


def _enable_high_dpi_awareness() -> None:
    """开启 Windows Per-Monitor DPI 感知，确保截取的数理公式图片 100% 原生清晰无偏移"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_enable_high_dpi_awareness()

HTML_IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_folder_name(raw_name: str) -> str:
    """净化 Windows 文件夹/文件名，剔除冒号、Emoji 等非法路径字符"""
    bmp = "".join(ch for ch in (raw_name or "") if ord(ch) <= 0xFFFF)
    cleaned = INVALID_PATH_CHARS_RE.sub("_", bmp).strip(" ._")
    return cleaned or "unnamed_student"


def sanitize_search_query(group_name: str, student_name: str = "") -> str:
    """提取群名中最具辨识度且不含非 BMP Emoji 的核心检索词"""
    bmp_only = "".join(ch for ch in group_name if ord(ch) <= 0xFFFF).strip()
    if student_name and student_name in bmp_only and student_name != group_name:
        idx = bmp_only.index(student_name)
        tail = bmp_only[idx:].strip()
        if len(tail) >= len(student_name):
            return tail
    for sep in ("）", ")", "】", "]"):
        if sep in bmp_only:
            after = bmp_only.split(sep, 1)[1].strip()
            if len(after) >= 2:
                return after
    cleaned = re.sub(r"^\d{1,2}[:：]\d{2}\s*[（(\[【]?", "", bmp_only).strip()
    return cleaned or bmp_only or group_name


def build_group_match_tokens(group_name: str, student_name: str = "") -> list[str]:
    """生成用于 OCR 视觉匹配群标题/左侧会话项的候选关键词列表（从最精确到核心词）"""
    tokens: list[str] = []
    core = sanitize_search_query(group_name, student_name)
    if core:
        tokens.append(core)
    if student_name and student_name not in INVALID_PATH_CHARS_RE.sub("", group_name) and len(student_name) >= 2:
        tokens.append(student_name)
    elif student_name and len(student_name) >= 2 and ":" not in student_name:
        tokens.append(student_name)
    # 提取群名中的连续汉字片段（长度 >= 2）作为 OCR 容错匹配词
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", group_name):
        if seg not in ("专属陪伴群", "陪伴群", "外部群") and seg not in tokens:
            tokens.append(seg)
    return tokens


def extract_local_images_from_cf_html(html_text: str) -> list[Path]:
    """从剪贴板 CF_HTML 富文本中提取本地高清缓存原图路径"""
    paths: list[Path] = []
    for raw_src in HTML_IMG_SRC_RE.findall(html_text or ""):
        src = raw_src.strip()
        if src.startswith("file://"):
            parsed = urlparse(src)
            local_str = unquote(parsed.path or "")
            if local_str.startswith("/") and len(local_str) > 2 and local_str[2] == ":":
                local_str = local_str[1:]
            p = Path(local_str)
        else:
            p = Path(unquote(src))
        if p.exists() and p.is_file():
            paths.append(p)
    return paths


def images_nearly_identical(img_a: Image.Image, img_b: Image.Image, threshold: float = 1.8) -> bool:
    """计算两张截图平均像素差异，用于检测聊天滚轮是否已滚动到顶"""
    if img_a.size != img_b.size:
        return False
    small_a = img_a.convert("L").resize((160, 120))
    small_b = img_b.convert("L").resize((160, 120))
    diff = ImageChops.difference(small_a, small_b)
    hist = diff.histogram()
    total_pixels = 160 * 120
    mean_diff = sum(i * count for i, count in enumerate(hist)) / float(total_pixels)
    return mean_diff <= threshold


def _ocr_grab_region(bbox: tuple[int, int, int, int]) -> list[OcrLineBox]:
    """截取屏幕指定区域并立即使用 Windows 原生离线 OCR 返回文字与相对该区域的坐标"""
    snap = ImageGrab.grab(bbox=bbox, all_screens=True)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        snap.save(tmp_path, format="PNG")
        return run_windows_ocr_single(tmp_path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _get_process_exe_name(pid: int) -> str:
    if pid <= 0:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = ctypes.c_ulong(512)
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _is_same_app_family(pid_a: int, pid_b: int) -> bool:
    if pid_a == pid_b and pid_a > 0:
        return True
    exe_a = _get_process_exe_name(pid_a).lower()
    exe_b = _get_process_exe_name(pid_b).lower()
    if not exe_a or not exe_b:
        return False
    for prefix in ("wxwork", "weixin", "wechat"):
        if exe_a.startswith(prefix) and exe_b.startswith(prefix):
            return True
    return exe_a == exe_b


def _find_top_windows(
    keywords: list[str],
    class_hints: list[str],
    exe_names: Optional[list[str]] = None,
    exclude_keywords: Optional[list[str]] = None,
) -> list[tuple[int, str, str]]:
    matches: list[tuple[int, str, str]] = []
    exe_lower = {e.lower() for e in (exe_names or [])}
    excl_kw = [k.lower() for k in (exclude_keywords or [])]

    def _enum_cb(hwnd: int, _: object) -> bool:
        try:
            if not win32gui.IsWindow(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            cls_name = win32gui.GetClassName(hwnd) or ""

            if any(bad in title.lower() for bad in excl_kw):
                return True

            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc_name = _get_process_exe_name(pid).lower() if exe_lower else ""

            if exe_lower:
                if proc_name not in exe_lower:
                    return True
                matched = True
            else:
                matched = any(c.lower() in cls_name.lower() for c in class_hints) or any(
                    k.lower() in title.lower() for k in keywords
                )

            if matched:
                rect = win32gui.GetWindowRect(hwnd)
                w, h = rect[2] - rect[0], rect[3] - rect[1]
                cls_low = cls_name.lower()
                is_aux = any(tag in cls_low for tag in ("shadow", "tooltip", "tray", "menu", "popup"))
                if not is_aux and ((w >= 320 and h >= 320) or win32gui.IsIconic(hwnd)):
                    matches.append((hwnd, title, cls_name))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        pass
    return matches


def _activate_window_strict(hwnd: int, keep_topmost: bool = False) -> tuple[int, int, int, int]:
    """安全唤醒主聊天窗口并收起残留搜索子窗，绝不触碰群名标题区"""
    if not win32gui.IsWindowVisible(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        time.sleep(0.3)
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.45)

    VK_MENU = 0x12
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002

    try:
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
        )
        ctypes.windll.user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
        try:
            win32gui.SetForegroundWindow(hwnd)
            ctypes.windll.user32.SwitchToThisWindow(hwnd, True)
        finally:
            ctypes.windll.user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)

        try:
            auto.ControlFromHandle(hwnd).SetFocus()
        except Exception:
            pass
        time.sleep(0.25)
    except Exception:
        pass

    fg_hwnd = win32gui.GetForegroundWindow()
    _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd) if fg_hwnd else (0, 0)
    _, target_pid = win32process.GetWindowThreadProcessId(hwnd)

    # 若前台是独立搜索弹窗（如 WXWorkWeb），按 Esc 将其关闭切回主聊天窗
    if fg_hwnd and fg_hwnd != hwnd and _is_same_app_family(fg_pid, target_pid):
        auto.SendKeys("{Esc}{Esc}", waitTime=0.25)
        fg_hwnd = win32gui.GetForegroundWindow()

    if fg_hwnd != hwnd:
        rect = win32gui.GetWindowRect(hwnd)
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        if w > 300 and h > 300:
            auto.Click(rect[0] + 12, rect[1] + int(h * 0.78), waitTime=0.25)

    if not keep_topmost:
        try:
            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
        except Exception:
            pass

    return win32gui.GetWindowRect(hwnd)


def _dump_uia_tree(ctrl: auto.Control, depth: int = 0, max_depth: int = 6) -> dict:
    rect = ctrl.BoundingRectangle
    node = {
        "control_type": ctrl.ControlTypeName,
        "class_name": ctrl.ClassName or "",
        "name": (ctrl.Name or "")[:120],
        "automation_id": ctrl.AutomationId or "",
        "rect": [rect.left, rect.top, rect.right, rect.bottom] if rect else [],
        "children": [],
    }
    if depth >= max_depth:
        return node
    try:
        children = ctrl.GetChildren()
    except Exception:
        children = []
    for child in children[:45]:
        node["children"].append(_dump_uia_tree(child, depth + 1, max_depth))
    return node


class DesktopUIChatAdapter(BaseChatAdapter):
    """
    Windows 原生离线 OCR 视觉导航 + 全天时间线自适应上滚采集引擎：
      1. 视觉识别左侧会话列表并直接点进目标群（无需依赖易遮挡的独立全局搜索窗，且绝不触碰右侧群标题！）
      2. 进群后 OCR 核验右侧顶部群标题，100% 确保截的就是该群对话
      3. 从最新消息自动逐屏上滚（每屏保留重叠区防裁切题图），实时 OCR 检测时间分割线，直到出现“昨天/往日日期”为止，完整覆盖今天全部内容！
    """

    window_keywords: list[str] = []
    window_classes: list[str] = []
    process_exes: list[str] = []
    exclude_keywords: list[str] = []
    search_shortcut: str = "{Ctrl}f"

    def _locate_best_hwnd(self, match_tokens: Optional[list[str]] = None) -> tuple[Optional[int], bool]:
        """
        返回 (窗口句柄, 是否为该群的独立单聊/群聊小窗)。
        若老师已将该群“在独立窗口中打开”，直接命中独立窗口，连切群都不需要！
        """
        wins = _find_top_windows(
            self.window_keywords,
            self.window_classes,
            exe_names=self.process_exes,
            exclude_keywords=self.exclude_keywords,
        )
        if not wins:
            return None, False

        if match_tokens:
            for h, title, _ in wins:
                if title and any(tok in title for tok in match_tokens):
                    return h, True

        def _score(item: tuple[int, str, str]) -> tuple[int, int, int]:
            h, t, _ = item
            r = win32gui.GetWindowRect(h)
            area = max(0, r[2] - r[0]) * max(0, r[3] - r[1])
            title_hit = int(any(k.lower() in t.lower() for k in self.window_keywords))
            return (int(win32gui.IsWindowVisible(h)), title_hit, area)

        wins.sort(key=_score, reverse=True)
        return wins[0][0], False

    def is_client_available(self) -> bool:
        hwnd, _ = self._locate_best_hwnd()
        return hwnd is not None

    def inspect_window_structure(self, max_depth: int = 5) -> dict:
        hwnd, _ = self._locate_best_hwnd()
        if hwnd is None:
            return {
                "platform": self.platform.value,
                "available": False,
                "hint": f"未检测到正在运行的进程窗口 (exes={self.process_exes})",
            }
        rect = win32gui.GetWindowRect(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        root_ctrl = auto.ControlFromHandle(hwnd)
        return {
            "platform": self.platform.value,
            "available": True,
            "hwnd": hwnd,
            "pid": pid,
            "process_exe": _get_process_exe_name(pid),
            "window_title": win32gui.GetWindowText(hwnd),
            "window_class": win32gui.GetClassName(hwnd),
            "window_rect": list(rect),
            "uia_tree": _dump_uia_tree(root_ctrl, depth=0, max_depth=max_depth),
        }

    def _check_header_matches(self, win_rect: tuple[int, int, int, int], match_tokens: list[str]) -> tuple[bool, str]:
        """OCR 读取右侧聊天区顶部标题栏（只读不点），确认当前打开的是不是目标群"""
        wl, wt, wr, _ = win_rect
        w = wr - wl
        header_box = (wl + int(w * 0.28), wt + 4, wl + int(w * 0.85), wt + 72)
        lines = _ocr_grab_region(header_box)
        header_text = " ".join(b.text for b in lines).strip()
        matched = any(tok in header_text for tok in match_tokens)
        return matched, header_text

    def _switch_to_group_visually(
        self,
        hwnd: int,
        win_rect: tuple[int, int, int, int],
        group_name: str,
        student_name: str,
        match_tokens: list[str],
        sidebar_tokens: Optional[list[str]] = None,
    ) -> None:
        """
        纯只读视觉安全切群法（绝对禁止修改群名、绝对禁止任何键盘输入）：
        1. 先看右侧顶部标题：若当前已在该群，直接放行（0 操作）
        2. 仅在左侧会话列表安全区内（y >= wt + 75 且 x 在 6%~27%w 内）逐屏 OCR 查找目标群并左键点击；
           支持用 sidebar_tokens 识别被企微截断显示省略号的左侧群名，但点击后必须通过顶部完整标题核验！
        3. 若翻阅左侧会话列表仍未识别到目标群，或点击后顶部标题栏核验未通过：
           立即抛出 RuntimeError 停手并明确告知用户，绝不瞎点、绝不硬抓！
        """
        already_in, header_txt = self._check_header_matches(win_rect, match_tokens)
        if already_in:
            print(f"  👀 视觉核验：当前已在目标群聊内 ({header_txt})")
            return

        wl, wt, wr, wb = win_rect
        w, h = wr - wl, wb - wt
        # 严格物理安全锁：顶部避开前 75px，左右严格限制在企微左侧会话栏 (6%..27% 宽度) 内，绝不触碰右侧群标题栏
        session_col_left = wl + max(56, int(w * 0.06))
        session_col_top = wt + 75
        session_col_right = min(wr, wl + int(w * 0.27))
        session_col_bottom = wb - 20

        if session_col_right <= session_col_left + 40:
            raise RuntimeError(
                f"企微主窗口过窄（宽度 {w}px），无法安全定位左侧会话列表，已安全中止【{student_name}】采集。"
            )

        left_search_tokens = list(dict.fromkeys((sidebar_tokens or []) + match_tokens))

        # 在左侧会话列表列中视觉查找并点击（最多滚轮翻找 12 屏，全程零键盘输入）
        auto.MoveTo(session_col_left + int((session_col_right - session_col_left) * 0.5), wt + int(h * 0.45), waitTime=0.15)
        auto.WheelUp(wheelTimes=15, interval=0.02, waitTime=0.3)

        last_col_texts: list[str] = []
        for scroll_idx in range(12):
            col_lines = _ocr_grab_region((session_col_left, session_col_top, session_col_right, session_col_bottom))
            cur_texts = [b.text for b in col_lines]
            for box in col_lines:
                if any(tok in box.text for tok in left_search_tokens):
                    click_x = session_col_left + box.center_x
                    click_y = session_col_top + box.center_y
                    # 严格物理边界锁：横坐标绝不越过左侧会话栏，纵坐标绝不碰顶部标题栏
                    if session_col_left <= click_x <= session_col_right and click_y >= session_col_top:
                        print(f"  🎯 在左侧会话列表识别到【{box.text}】，正在安全切入...")
                        auto.Click(click_x, click_y, waitTime=0.6)
                        ok, new_hdr = self._check_header_matches(win32gui.GetWindowRect(hwnd), match_tokens)
                        if ok:
                            print(f"  ✅ 顶部标题核验通过，已确认进入群聊：{new_hdr}")
                            return
                        print(f"  ⚠️ 点击后顶部标题为【{new_hdr}】，与目标【{student_name}】不匹配，继续核对...")

            if scroll_idx > 0 and cur_texts == last_col_texts:
                break
            last_col_texts = cur_texts
            auto.WheelDown(wheelTimes=5, interval=0.03, waitTime=0.35)

        raise RuntimeError(
            f"未能在左侧会话列表中准确识别到【{student_name}】（左栏匹配词：{left_search_tokens}，顶部核验词：{match_tokens}）。"
            f"为绝对保护群名安全，已禁止搜索输入并安全跳过该学生。"
        )

    def _capture_full_today_stream(
        self,
        hwnd: int,
        win_rect: tuple[int, int, int, int],
        target: CollectorTarget,
        save_media_dir: Path,
        date_str: str,
        is_standalone_chat_win: bool = False,
    ) -> list[RawChatMessage]:
        """
        全天完整对话覆盖引擎（零点击纯悬停滚轮 + 实时时间戳检测）：
        1. 先滚至最底部（今天最新一条消息）
        2. 逐屏向上滚动截取高清图 + 本地离线 OCR 提取文字，直到：
           - OCR 识别到“昨天 / 星期X / 非今日日期”分割线（说明今天全部内容已 100% 截完），或
           - 滚至群聊最顶部画面不再变化，或达到安全上限 max_scroll_pages
        """
        save_media_dir.mkdir(parents=True, exist_ok=True)
        wl, wt, wr, wb = win_rect
        w, h = wr - wl, wb - wt

        # 独立群聊窗口没有左侧会话列表栏，左边界从 wl+12 开始；主窗口精准切在左侧会话栏与白底聊天区分界线 (wl+28.8%w)
        chat_left = (wl + 12) if is_standalone_chat_win else (wl + int(w * 0.288))
        chat_top = wt + 82
        chat_right = wr - 10
        chat_bottom = wb - 140

        # 鼠标悬停在聊天消息流中轴位置（避开右侧群成员侧栏，且全程绝不点击！）
        hover_x = wl + int(w * 0.45)
        hover_y = wt + int(h * 0.50)

        now = datetime.now()
        explicit_d = (
            datetime.strptime(target.teaching_date, "%Y-%m-%d").date()
            if target.teaching_date
            else None
        )
        win_start, win_end = compute_teaching_window(
            reference_now=now,
            cutoff_hour=target.cutoff_hour,
            explicit_teaching_date=explicit_d,
            days=target.days,
        )
        print(
            f"  🕒 采集时间窗（近 {target.days} 天）：{win_start.strftime('%Y-%m-%d %H:%M')}  -->  {win_end.strftime('%Y-%m-%d %H:%M')}"
        )

        _activate_window_strict(hwnd, keep_topmost=True)
        auto.MoveTo(hover_x, hover_y, waitTime=0.2)
        # 确保先滚到最新消息最底部
        auto.WheelDown(wheelTimes=25, interval=0.02, waitTime=0.45)

        raw_pages: list[tuple[Image.Image, str]] = []
        last_seen_snap: Optional[Image.Image] = None
        max_pages = max(1, target.max_scroll_pages)
        stagnant_retries = 0

        for page_idx in range(max_pages):
            snap = ImageGrab.grab(bbox=(chat_left, chat_top, chat_right, chat_bottom), all_screens=True)
            if last_seen_snap is not None and images_nearly_identical(last_seen_snap, snap):
                if stagnant_retries < 2:
                    # 防止企微拉取云端历史消息短暂卡顿误判到顶，额外上滚等待重试
                    stagnant_retries += 1
                    print(f"  ⏳ 画面暂未滚动，等待历史消息加载重试 ({stagnant_retries}/2)...")
                    auto.WheelUp(wheelTimes=8, interval=0.03, waitTime=1.1)
                    continue
                print(f"  ⏹️ 第 {page_idx + 1} 屏画面已到群聊顶部，停止上滚。")
                break
            stagnant_retries = 0
            last_seen_snap = snap

            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_p = Path(tmp.name)
            try:
                snap.save(tmp_p, format="PNG")
                ocr_lines = run_windows_ocr_single(tmp_p)
            finally:
                tmp_p.unlink(missing_ok=True)

            if target.stop_at_yesterday:
                hit_before, divider_label, only_after_end = check_page_against_window(
                    lines=ocr_lines,
                    image_width=snap.width,
                    window_start=win_start,
                    window_end=win_end,
                    reference_now=now,
                )
                if only_after_end and not raw_pages:
                    print(f"  ⏭️ 当前屏消息晚于收盘点 ({win_end.strftime('%H:%M')})，继续上翻进入本周期...")
                    if page_idx + 1 < max_pages:
                        auto.WheelUp(wheelTimes=6, interval=0.03, waitTime=0.45)
                    continue

                if hit_before:
                    # 检查该早于 01:00 的分割线是否位于屏幕最底端 (y > 80% 高度)：
                    # 若在最底端，说明该屏上方整屏均早于 01:00，无需收录本屏直接停止；否则保留本屏下半部有效内容后停止
                    earliest_bottom_only = False
                    for b in ocr_lines:
                        dt_b = parse_divider_datetime(b.text, reference_now=now)
                        if dt_b is not None and dt_b < win_start and b.center_y > snap.height * 0.80:
                            earliest_bottom_only = True
                            break

                    if not earliest_bottom_only:
                        transcript = format_ocr_chat_transcript(ocr_lines, snap.width, student_name=target.student_name)
                        raw_pages.append((snap, transcript))
                        print(f"  📸 已采集边界屏 (识别文本 {len(ocr_lines)} 行)...")
                    print(
                        f"  🎯 检测到早于起始线 ({win_start.strftime('%m-%d %H:%M')}) 的时间标记【{divider_label}】，本周期内容已精准收齐！"
                    )
                    break

            transcript = format_ocr_chat_transcript(ocr_lines, snap.width, student_name=target.student_name)
            raw_pages.append((snap, transcript))
            print(f"  📸 已采集倒数第 {len(raw_pages)} 屏 (识别文本 {len(ocr_lines)} 行)...")

            if page_idx + 1 < max_pages:
                # 每次上滚 6 格（保留约 20%~25% 上下重叠区，防止跨屏的大张数理题图被拦腰截断）
                auto.WheelUp(wheelTimes=6, interval=0.03, waitTime=0.45)

        # 反转为从早到晚的时间正序（第 01 张 = 今日最早，第 NN 张 = 今日最新）
        raw_pages.reverse()
        stamp = datetime.now().strftime("%H%M%S")
        messages: list[RawChatMessage] = []

        for seq, (snap_img, page_transcript) in enumerate(raw_pages, 1):
            vp_path = save_media_dir / f"chat_page_{stamp}_{seq:03d}.png"
            snap_img.save(vp_path, format="PNG")
            desc_text = (
                f"[群聊分屏 #{seq}/{len(raw_pages)}]\n{page_transcript}"
                if page_transcript
                else f"[群聊分屏 #{seq}/{len(raw_pages)}]"
            )
            messages.append(
                RawChatMessage(
                    msg_id=f"{self.platform.value}_page_{stamp}_{seq:03d}",
                    timestamp=f"{date_str} {datetime.now().strftime('%H:%M:%S')}",
                    sender_name=target.student_name,
                    sender_role=SenderRole.UNKNOWN,
                    msg_type=MessageType.IMAGE,
                    text_content=desc_text,
                    media_path=str(vp_path),
                    raw_control_desc="OCRGuidedFullDayViewport",
                )
            )

        return messages

    def collect_group_today(
        self,
        target: CollectorTarget,
        media_root: Path,
    ) -> list[RawChatMessage]:
        match_tokens = build_group_match_tokens(target.chat_group_name, target.student_name)
        hwnd, is_standalone = self._locate_best_hwnd(match_tokens=match_tokens)
        if hwnd is None:
            raise RuntimeError(
                f"未找到正在运行的客户端进程 ({', '.join(self.process_exes)})，请先登录打开桌面端软件。"
            )

        caller_hwnd = win32gui.GetForegroundWindow()

        try:
            win_rect = _activate_window_strict(hwnd, keep_topmost=True)
            explicit_d = (
                datetime.strptime(target.teaching_date, "%Y-%m-%d").date()
                if target.teaching_date
                else None
            )
            win_start, win_end = compute_teaching_window(
                cutoff_hour=target.cutoff_hour,
                explicit_teaching_date=explicit_d,
                days=target.days,
            )
            date_str = (
                f"{win_start.strftime('%Y-%m-%d')}_to_{(win_end - timedelta(days=1)).strftime('%Y-%m-%d')}"
                if target.days > 1
                else win_start.strftime("%Y-%m-%d")
            )
            if target.output_dir is not None:
                save_media_dir = Path(target.output_dir)
            else:
                clean_student_dir = safe_folder_name(target.student_name)
                save_media_dir = media_root / clean_student_dir / date_str

            if not is_standalone:
                self._switch_to_group_visually(
                    hwnd=hwnd,
                    win_rect=win_rect,
                    group_name=target.chat_group_name,
                    student_name=target.student_name,
                    match_tokens=match_tokens,
                    sidebar_tokens=target.sidebar_hints,
                )
                # 切群后可能打开了新的窗口或留在主窗口，重新激活并获取最新矩形
                hwnd_after, is_standalone_after = self._locate_best_hwnd(match_tokens=match_tokens)
                if hwnd_after:
                    hwnd = hwnd_after
                    is_standalone = is_standalone_after
                win_rect = _activate_window_strict(hwnd, keep_topmost=True)
                # 终极核验门禁：开截前必须再次确认顶部群标题匹配目标学生，绝不盲抓错群
                if not is_standalone:
                    final_ok, final_hdr = self._check_header_matches(win_rect, match_tokens)
                    if not final_ok:
                        raise RuntimeError(
                            f"最终群标题核验未通过：当前窗口顶部为【{final_hdr}】，与目标学生【{target.student_name}】不匹配，已安全中止采集。"
                        )

            return self._capture_full_today_stream(
                hwnd=hwnd,
                win_rect=win_rect,
                target=target,
                save_media_dir=save_media_dir,
                date_str=date_str,
                is_standalone_chat_win=is_standalone,
            )
        finally:
            try:
                win32gui.SetWindowPos(
                    hwnd,
                    win32con.HWND_NOTOPMOST,
                    0,
                    0,
                    0,
                    0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
                )
            except Exception:
                pass
            if caller_hwnd and caller_hwnd != hwnd and win32gui.IsWindow(caller_hwnd):
                try:
                    ctypes.windll.user32.SwitchToThisWindow(caller_hwnd, True)
                except Exception:
                    pass


class WeComUIAdapter(DesktopUIChatAdapter):
    """主力引擎：Windows 电脑端企业微信 (5.0.x 视觉导航 + 全天自适应上滚采集)"""

    platform = SourcePlatform.WECOM_UI
    window_keywords = ["企业微信", "WXWork"]
    window_classes = ["WeWorkWindow"]
    process_exes = ["WXWork.exe"]
    exclude_keywords = []
    search_shortcut = "{Ctrl}{Alt}f"


class WeChatUIAdapter(DesktopUIChatAdapter):
    """应急备用引擎：Windows 电脑端个人微信 (3.9.x / 4.2.x 视觉导航 + 全天自适应上滚采集)"""

    platform = SourcePlatform.WECHAT_UI
    window_keywords = ["微信", "Weixin", "WeChat"]
    window_classes = ["mmui::MainWindow", "WeChatMainWndForPC", "Qt51514QWindowIcon"]
    process_exes = ["Weixin.exe", "WeChat.exe"]
    exclude_keywords = ["企业微信"]
    search_shortcut = "{Ctrl}f"
