from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Iterable, Optional


@dataclass
class OcrLineBox:
    text: str
    x: float
    y: float
    width: float
    height: float

    @property
    def center_x(self) -> int:
        return int(self.x + self.width / 2.0)

    @property
    def center_y(self) -> int:
        return int(self.y + self.height / 2.0)


_PS_OCR_SCRIPT = r"""
param([string[]]$ImagePaths)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
$allResults = @{}

foreach ($p in $ImagePaths) {
    if (-not (Test-Path -LiteralPath $p)) {
        $allResults[$p] = @()
        continue
    }
    $absPath = (Resolve-Path -LiteralPath $p).Path
    $fs = [System.IO.File]::OpenRead($absPath)
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocrResult = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $stream.Dispose()
    $fs.Dispose()

    $linesOut = @()
    foreach ($line in $ocrResult.Lines) {
        $words = $line.Words
        if ($words.Count -eq 0) { continue }
        $minX = ($words | ForEach-Object { $_.BoundingRect.X } | Measure-Object -Minimum).Minimum
        $minY = ($words | ForEach-Object { $_.BoundingRect.Y } | Measure-Object -Minimum).Minimum
        $maxR = ($words | ForEach-Object { $_.BoundingRect.X + $_.BoundingRect.Width } | Measure-Object -Maximum).Maximum
        $maxB = ($words | ForEach-Object { $_.BoundingRect.Y + $_.BoundingRect.Height } | Measure-Object -Maximum).Maximum
        $cleanText = ($words | ForEach-Object { $_.Text }) -join ''
        $linesOut += @{
            text = $cleanText
            x = [math]::Round($minX, 1)
            y = [math]::Round($minY, 1)
            w = [math]::Round($maxR - $minX, 1)
            h = [math]::Round($maxB - $minY, 1)
        }
    }
    $allResults[$p] = $linesOut
}

$allResults | ConvertTo-Json -Depth 5 -Compress
"""


def run_windows_ocr_batch(image_paths: Iterable[Path]) -> dict[str, list[OcrLineBox]]:
    str_paths = [str(Path(p).resolve()) for p in image_paths]
    if not str_paths:
        return {}

    ps_inline = (
        "& {\n"
        + _PS_OCR_SCRIPT
        + "\n} -ImagePaths @("
        + ",".join("'" + p.replace("'", "''") + "'" for p in str_paths)
        + ")"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_inline],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=30,
    )
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        return {p: [] for p in str_paths}

    json_line = raw_out.splitlines()[-1].strip()
    try:
        parsed = json.loads(json_line)
    except json.JSONDecodeError:
        return {p: [] for p in str_paths}

    results: dict[str, list[OcrLineBox]] = {}
    for k, items in parsed.items():
        boxes: list[OcrLineBox] = []
        if isinstance(items, dict):
            items = [items]
        for it in items or []:
            boxes.append(
                OcrLineBox(
                    text=str(it.get("text", "")),
                    x=float(it.get("x", 0.0)),
                    y=float(it.get("y", 0.0)),
                    width=float(it.get("w", 0.0)),
                    height=float(it.get("h", 0.0)),
                )
            )
        results[k] = boxes
    return results


def run_windows_ocr_single(image_path: Path) -> list[OcrLineBox]:
    key = str(image_path.resolve())
    res = run_windows_ocr_batch([image_path])
    return res.get(key, [])


def compute_teaching_window(
    reference_now: Optional[datetime] = None,
    cutoff_hour: int = 1,
    explicit_teaching_date: Optional[date] = None,
    days: int = 1,
) -> tuple[datetime, datetime]:
    """
    计算【凌晨 01:00 -> 次日凌晨 01:00】的教学日时间窗 [window_start, window_end)：
    - days=1（默认）返回单个教学日 24 小时窗口；days=7 返回最近 7 个教学日窗口。
    - 若指定了 explicit_teaching_date (如 2026-12-03)，以该日作为窗口结束的教学日。
    - 若未指定：
      * 当天 06:00 ~ 23:59 运行（白天/晚间实时采集）：归属当日窗口 [今日 01:00, 明日 01:00)；
      * 凌晨 00:00 ~ 00:59 运行（尚未过凌晨 1 点分界线）：归属上一日窗口 [昨日 01:00, 今日 01:00)；
      * 凌晨 01:00 ~ 05:59 运行（刚过凌晨 1 点收盘线，定时任务或熬夜复盘刚结束的这一整个教学日）：
        默认归档刚刚收盘的完整周期 [昨日 01:00, 今日 01:00)！
    """
    now = reference_now or datetime.now()
    if explicit_teaching_date is not None:
        base_date = explicit_teaching_date
    elif now.hour < 6:
        base_date = (now - timedelta(days=1)).date()
    else:
        base_date = now.date()

    span_days = max(1, int(days))
    win_end = datetime.combine(base_date, dtime(hour=cutoff_hour, minute=0, second=0)) + timedelta(days=1)
    win_start = win_end - timedelta(days=span_days)
    return win_start, win_end


_CLOCK_RE = re.compile(r"(凌晨|上午|早上|中午|下午|晚上)?\s*(\d{1,2})\s*[:：]\s*(\d{2})")
_WEEKDAY_RE = re.compile(r"(前天|星期([一二三四五六日天])|周([一二三四五六日天]))")
_FULL_DATE_RE = re.compile(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})日?")
_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def _normalize_hour(period: Optional[str], hour: int) -> int:
    p = (period or "").strip()
    if p in ("下午", "晚上") and hour < 12:
        return hour + 12
    if p == "凌晨" and hour == 12:
        return 0
    if p == "中午" and hour < 11:
        return hour + 12
    return hour


def parse_divider_datetime(
    raw_text: str,
    reference_now: Optional[datetime] = None,
) -> Optional[datetime]:
    """
    将企业微信/微信聊天流中间的系统时间分割线解析为精确 datetime：
      - "0:41" / "22:30" / "晚上 10:15" -> reference_now 当天对应时刻
      - "昨天 0:10" / "昨天 23:45"       -> reference_now 前一天对应时刻
      - "前天 20:00"                     -> reference_now 前两天对应时刻
      - "星期三 23:47" / "周一 09:10"    -> 精确反推最近一次该星期几对应日期（若与今天同星期则视为 7 天前）
      - "12月3日 21:15" / "2026年11月30日 19:00" -> 精确日期时刻
    非时间分割线文本返回 None。
    """
    now = reference_now or datetime.now()
    txt = (raw_text or "").strip()
    if not txt or len(txt) > 22:
        return None

    # 必须不含明显长句标点或对话前缀
    if any(sym in txt for sym in ("。", "？", "！", "，", "@", "老师", "同学")):
        return None

    m_clock = _CLOCK_RE.search(txt)
    hh, mm = 0, 0
    has_clock = False
    if m_clock:
        hh = _normalize_hour(m_clock.group(1), int(m_clock.group(2)))
        mm = int(m_clock.group(3))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        has_clock = True

    # 1) 昨天 + 时钟 (整行仅由 "昨天" 与时钟构成，排除聊天对话正文)
    if "昨天" in txt:
        if not has_clock:
            return None
        stripped = _CLOCK_RE.sub("", txt).replace("昨天", "").strip(" -—~")
        if stripped:
            return None
        yest = (now - timedelta(days=1)).date()
        return datetime.combine(yest, dtime(hour=hh, minute=mm))

    # 2) 前天 / 星期X / 周X（整行仅由星期词与可选时钟构成，严防把"周日一起"等对话误判为分割线！）
    m_wd = _WEEKDAY_RE.search(txt)
    if m_wd:
        stripped = _CLOCK_RE.sub("", txt)
        stripped = _WEEKDAY_RE.sub("", stripped).strip(" -—~")
        if not stripped:
            if m_wd.group(1) == "前天":
                target_date = (now - timedelta(days=2)).date()
            else:
                wd_char = m_wd.group(2) or m_wd.group(3)
                target_wd = _WEEKDAY_MAP[wd_char]
                delta_days = (now.weekday() - target_wd) % 7
                if delta_days == 0:
                    delta_days = 7
                target_date = (now - timedelta(days=delta_days)).date()
            return datetime.combine(target_date, dtime(hour=hh, minute=mm))
        return None

    # 3) 具体年月日 (整行仅由日期与可选时钟构成，如 "12月3日 21:15", "2026-12-02 18:00")
    m_date = _FULL_DATE_RE.search(txt)
    if m_date:
        stripped = _CLOCK_RE.sub("", txt)
        stripped = _FULL_DATE_RE.sub("", stripped).strip(" -—~")
        if stripped:
            return None
        has_year = bool(m_date.group(1))
        year = int(m_date.group(1)) if has_year else now.year
        month = int(m_date.group(2))
        day = int(m_date.group(3))
        try:
            dt = datetime(year, month, day, hh if has_clock else 12, mm)
            if not has_year and dt > now + timedelta(days=1):
                dt = datetime(year - 1, month, day, hh if has_clock else 12, mm)
            return dt
        except ValueError:
            return None

    # 4) 纯当日时间分割线（整行仅由可选时段词 + HH:MM 构成，如 "0:41", "22:30"）
    if has_clock:
        stripped = _CLOCK_RE.sub("", txt).strip(" -—~")
        if not stripped:
            return datetime.combine(now.date(), dtime(hour=hh, minute=mm))

    return None


def check_page_against_window(
    lines: list[OcrLineBox],
    image_width: int,
    window_start: datetime,
    window_end: datetime,
    reference_now: Optional[datetime] = None,
) -> tuple[bool, str, bool]:
    """
    扫描单屏聊天截图中的所有时间分割线，对照 [window_start, window_end)（凌晨 01:00 ~ 次日凌晨 01:00）返回：
      (hit_before_start, hit_label, only_after_end)
      - hit_before_start: 是否出现了 < window_start 的时间分割线（例如本周期是 12-03 01:00 起，画面出现了“昨天 0:10”或“星期三 23:47”，应立即停止继续上滚！）
      - hit_label: 触发停止的时间文本（用于日志提示）
      - only_after_end: 该屏出现的所有时间戳是否全部 >= window_end（例如凌晨 01:30 跑归档时，最底部有 01:15 的新消息，属于下一周期，跳过不计入本周期但继续往上翻）
    """
    now = reference_now or datetime.now()
    # 剔除最右侧群成员栏 (x > 78%)，仅检测聊天主区域居中附近的时间戳（兼容有无群成员侧栏两种布局）
    chat_area_right = image_width * 0.80

    parsed_dividers: list[tuple[datetime, str]] = []
    for box in lines:
        if box.center_x < image_width * 0.12 or box.center_x > chat_area_right:
            continue
        dt = parse_divider_datetime(box.text, reference_now=now)
        if dt is not None:
            parsed_dividers.append((dt, box.text.strip()))

    hit_before = False
    hit_label = ""
    for dt, label in parsed_dividers:
        if dt < window_start:
            hit_before = True
            hit_label = label
            break

    only_after_end = bool(parsed_dividers) and all(dt >= window_end for dt, _ in parsed_dividers)
    return hit_before, hit_label, only_after_end


def contains_earlier_date_divider(
    lines: list[OcrLineBox],
    reference_now: Optional[datetime] = None,
    image_width: int = 1000,
    cutoff_hour: int = 1,
) -> tuple[bool, str]:
    """兼容快捷函数：基于 [凌晨 01:00 ~ 次日凌晨 01:00) 判断是否已触达周期起点之前"""
    win_start, win_end = compute_teaching_window(reference_now=reference_now, cutoff_hour=cutoff_hour)
    hit_before, label, _ = check_page_against_window(
        lines=lines,
        image_width=image_width,
        window_start=win_start,
        window_end=win_end,
        reference_now=reference_now,
    )
    return hit_before, label


def format_ocr_chat_transcript(lines: list[OcrLineBox], image_width: int, student_name: str = "学生") -> str:
    if not lines:
        return ""
    sorted_lines = sorted(lines, key=lambda b: (int(b.y // 14), b.x))
    out: list[str] = []
    effective_right = image_width * 0.78

    for b in sorted_lines:
        t = b.text.strip()
        if not t:
            continue
        if b.x > effective_right:
            continue

        rel_center = b.center_x / max(1.0, effective_right)
        if parse_divider_datetime(t) is not None and 0.20 <= rel_center <= 0.80:
            out.append(f"--- [时间 {t}] ---")
        elif rel_center >= 0.54:
            out.append(f"[老师侧]: {t}")
        else:
            out.append(f"[{student_name}/群左侧]: {t}")

    return "\n".join(out)
