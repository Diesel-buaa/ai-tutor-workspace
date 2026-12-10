from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

from src.models.chat_schema import (
    DailyCollectionBatch,
    MessageType,
    QAEpisode,
    RawChatMessage,
    SenderRole,
    SourcePlatform,
)

# 纯寒暄/水词精确匹配集（仅当无附加图片且整句完全属于此类寒暄时过滤）
PURE_NOISE_SET = {
    "收到",
    "收到老师",
    "好的",
    "好的老师",
    "好哒",
    "嗯",
    "嗯嗯",
    "哦哦",
    "谢谢",
    "谢谢老师",
    "辛苦老师",
    "老师辛苦了",
    "ok",
    "OK",
    "1",
    "111",
    "[表情]",
    "[动画表情]",
    "[微笑]",
    "[强]",
    "[玫瑰]",
    "[抱拳]",
}

PURE_NOISE_RE = re.compile(
    r"^(收到|好的|好滴|嗯+|哦+|谢谢|辛苦了?|明白|知道了|老师好|再见|[👌👍🙏🌹😊]+)[！!。.~～老师]*$",
    re.IGNORECASE,
)

TXT_MSG_HEADER_RE = re.compile(
    r"^(?P<time>\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?[\s\d:]*|\d{1,2}:\d{2}(?::\d{2})?)\s+(?P<sender>.+?)[:：]\s*(?P<content>.*)$"
)

DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y年%m月%d日 %H:%M",
    "%H:%M:%S",
    "%H:%M",
)


def parse_flexible_datetime(ts_str: str, fallback_date: Optional[str] = None) -> Optional[datetime]:
    s = (ts_str or "").strip()
    if not s:
        return None
    for fmt in DATETIME_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            if fmt.startswith("%H") and fallback_date:
                base = datetime.strptime(fallback_date, "%Y-%m-%d")
                dt = dt.replace(year=base.year, month=base.month, day=base.day)
            return dt
        except ValueError:
            continue
    return None


def is_noise_message(msg: RawChatMessage) -> bool:
    """判断是否为无学术价值的纯寒暄噪音（保留一切含图片、公式、数字推理或语音内容的发言）"""
    if msg.media_path:
        return False
    if msg.msg_type in (MessageType.IMAGE, MessageType.FILE):
        return False
    text = (msg.text_content or "").strip()
    if not text:
        return True
    if text in ("[撤回了一条消息]", "撤回了一条消息", "以下为新消息"):
        return True
    if text in PURE_NOISE_SET:
        return True
    if len(text) <= 12 and PURE_NOISE_RE.match(text):
        return True
    return False


class _BilateralWeChatHTMLParser(HTMLParser):
    """增强自 ex-skill 的双边 HTML 聊天记录解析器（同时保留师生双方发言与图片引用）"""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict] = []
        self._sender = ""
        self._time = ""
        self._content: list[str] = []
        self._img_src: Optional[str] = None
        self._in_sender = False
        self._in_content = False
        self._in_time = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        d = dict(attrs)
        cls = d.get("class") or ""
        if "sender" in cls:
            self._in_sender = True
        elif "content" in cls or "message-text" in cls:
            self._in_content = True
        elif "time" in cls or "timestamp" in cls:
            self._in_time = True
        elif tag == "img" and self._in_content:
            self._img_src = d.get("src")

    def handle_endtag(self, tag: str) -> None:
        if self._in_sender:
            self._in_sender = False
        elif self._in_time:
            self._in_time = False
        elif self._in_content:
            self._in_content = False
            text = "".join(self._content).strip()
            if text or self._img_src:
                self.rows.append(
                    {
                        "sender": self._sender,
                        "timestamp": self._time,
                        "content": text,
                        "media_path": self._img_src,
                    }
                )
            self._content = []
            self._img_src = None

    def handle_data(self, data: str) -> None:
        if self._in_sender:
            self._sender = data.strip()
        elif self._in_time:
            self._time = data.strip()
        elif self._in_content:
            self._content.append(data)


class SessionSlicer:
    """
    多源聊天记录标准化解析 + 单题答疑事件包切片器（融合升级自 perkfly/ex-skill）
    支持：
      - WorkBuddy 标准导出 JSON / Markdown
      - 个人微信导出 TXT / CSV / HTML
      - UIAutomation 实时抓取的 RawChatMessage 列表
    """

    def __init__(self, episode_gap_minutes: int = 25) -> None:
        self.episode_gap_minutes = episode_gap_minutes

    @staticmethod
    def resolve_role(
        sender_name: str,
        student_name: str,
        teacher_aliases: list[str],
    ) -> SenderRole:
        s = (sender_name or "").strip()
        if any(alias and alias in s for alias in teacher_aliases):
            return SenderRole.TEACHER
        if student_name and student_name in s:
            return SenderRole.STUDENT
        return SenderRole.UNKNOWN

    def parse_file(
        self,
        file_path: Path,
        student_name: str = "未命名学生",
        chat_group_name: Optional[str] = None,
        teacher_aliases: Optional[list[str]] = None,
    ) -> DailyCollectionBatch:
        teacher_aliases = teacher_aliases or ["我", "老师"]
        suffix = file_path.suffix.lower()
        platform = SourcePlatform.EXPORT_FILE
        raw_msgs: list[RawChatMessage] = []

        if suffix == ".json":
            data = json.loads(file_path.read_text(encoding="utf-8"))
            platform_val = data.get("source_platform", "workbuddy")
            platform = (
                SourcePlatform(platform_val)
                if platform_val in {e.value for e in SourcePlatform}
                else SourcePlatform.WORKBUDDY
            )
            student_name = data.get("student_name") or student_name
            chat_group_name = data.get("chat_group_name") or chat_group_name or file_path.stem
            t_names = data.get("teacher_names") or teacher_aliases
            for idx, item in enumerate(data.get("messages", [])):
                sender = item.get("sender_name") or item.get("sender") or ""
                role_str = item.get("sender_role")
                role = (
                    SenderRole(role_str)
                    if role_str in {r.value for r in SenderRole}
                    else self.resolve_role(sender, student_name, t_names)
                )
                mtype_str = item.get("msg_type", "text")
                mtype = (
                    MessageType(mtype_str)
                    if mtype_str in {m.value for m in MessageType}
                    else MessageType.TEXT
                )
                raw_msgs.append(
                    RawChatMessage(
                        msg_id=item.get("msg_id") or f"json_{idx:04d}",
                        timestamp=item.get("timestamp", ""),
                        sender_name=sender,
                        sender_role=role,
                        msg_type=mtype,
                        text_content=item.get("text_content") or item.get("content") or "",
                        media_path=item.get("media_path") or None,
                    )
                )
        elif suffix == ".csv":
            with file_path.open("r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for idx, row in enumerate(reader):
                    sender = (
                        row.get("sender")
                        or row.get("发送人")
                        or row.get("NickName")
                        or row.get("from")
                        or ""
                    )
                    content = (
                        row.get("content")
                        or row.get("内容")
                        or row.get("Message")
                        or row.get("message")
                        or ""
                    )
                    ts = (
                        row.get("timestamp")
                        or row.get("时间")
                        or row.get("StrTime")
                        or row.get("time")
                        or ""
                    )
                    media = row.get("media_path") or row.get("图片路径") or None
                    role = self.resolve_role(sender, student_name, teacher_aliases)
                    mtype = MessageType.IMAGE if media else MessageType.TEXT
                    raw_msgs.append(
                        RawChatMessage(
                            msg_id=f"csv_{idx:04d}",
                            timestamp=ts,
                            sender_name=sender,
                            sender_role=role,
                            msg_type=mtype,
                            text_content=content,
                            media_path=media,
                        )
                    )
        elif suffix in {".html", ".htm"}:
            parser = _BilateralWeChatHTMLParser()
            parser.feed(file_path.read_text(encoding="utf-8"))
            for idx, r in enumerate(parser.rows):
                role = self.resolve_role(r["sender"], student_name, teacher_aliases)
                mtype = MessageType.IMAGE if r["media_path"] else MessageType.TEXT
                raw_msgs.append(
                    RawChatMessage(
                        msg_id=f"html_{idx:04d}",
                        timestamp=r["timestamp"],
                        sender_name=r["sender"],
                        sender_role=role,
                        msg_type=mtype,
                        text_content=r["content"],
                        media_path=r["media_path"],
                    )
                )
        else:
            # TXT / Markdown 格式（兼容 WorkBuddy 自由导出与微信合并转发文本）
            if file_path.name.startswith("wb_"):
                platform = SourcePlatform.WORKBUDDY
            raw_msgs = self._parse_plain_text(
                file_path.read_text(encoding="utf-8"),
                student_name=student_name,
                teacher_aliases=teacher_aliases,
            )

        return self.build_batch(
            messages=raw_msgs,
            student_name=student_name,
            chat_group_name=chat_group_name or file_path.stem,
            source_platform=platform,
        )

    def _parse_plain_text(
        self,
        text: str,
        student_name: str,
        teacher_aliases: list[str],
    ) -> list[RawChatMessage]:
        msgs: list[RawChatMessage] = []
        current: Optional[RawChatMessage] = None

        for idx, raw_line in enumerate(text.splitlines()):
            line = raw_line.rstrip()
            if not line.strip():
                continue
            m = TXT_MSG_HEADER_RE.match(line.strip())
            if m:
                if current is not None:
                    msgs.append(current)
                sender = m.group("sender").strip()
                content = m.group("content").strip()
                ts = m.group("time").strip()
                role = self.resolve_role(sender, student_name, teacher_aliases)
                mtype = MessageType.VOICE if "[语音转文字]" in content else MessageType.TEXT
                current = RawChatMessage(
                    msg_id=f"txt_{idx:04d}",
                    timestamp=ts,
                    sender_name=sender,
                    sender_role=role,
                    msg_type=mtype,
                    text_content=content,
                )
            elif current is not None:
                current.text_content += "\n" + line
            else:
                current = RawChatMessage(
                    msg_id=f"txt_{idx:04d}",
                    timestamp="",
                    sender_name="未知",
                    sender_role=SenderRole.UNKNOWN,
                    msg_type=MessageType.TEXT,
                    text_content=line.strip(),
                )
        if current is not None:
            msgs.append(current)
        return msgs

    def build_batch(
        self,
        messages: list[RawChatMessage],
        student_name: str,
        chat_group_name: str,
        source_platform: SourcePlatform,
        date_str: Optional[str] = None,
    ) -> DailyCollectionBatch:
        today = date_str or datetime.now().strftime("%Y-%m-%d")
        episodes: list[QAEpisode] = []

        current_msgs: list[RawChatMessage] = []
        current_images: list[str] = []
        current_noise_count = 0
        last_dt: Optional[datetime] = None

        def _flush_episode() -> None:
            nonlocal current_msgs, current_images, current_noise_count
            if not current_msgs:
                return
            ep_idx = len(episodes) + 1
            ep_hash = hashlib.md5(
                f"{student_name}:{today}:{ep_idx}:{current_msgs[0].msg_id}".encode("utf-8")
            ).hexdigest()[:8]
            episodes.append(
                QAEpisode(
                    episode_id=f"ep_{today.replace('-', '')}_{ep_idx:02d}_{ep_hash}",
                    student_name=student_name,
                    chat_group_name=chat_group_name,
                    date_str=today,
                    source_platform=source_platform,
                    start_time=current_msgs[0].timestamp,
                    end_time=current_msgs[-1].timestamp,
                    image_paths=list(dict.fromkeys(current_images)),
                    messages=current_msgs,
                    filtered_noise_count=current_noise_count,
                )
            )
            current_msgs = []
            current_images = []
            current_noise_count = 0

        for msg in messages:
            if is_noise_message(msg):
                current_noise_count += 1
                continue

            dt = msg.parsed_time or parse_flexible_datetime(msg.timestamp, fallback_date=today)
            msg.parsed_time = dt

            # 判断是否切分为新的“单题答疑事件包”：
            # 1) 距离上一条有效消息超过 episode_gap_minutes 分钟
            # 2) 当前事件包已经有完整师生问答（≥4条且上一条是老师总结），学生又发来一张全新题图
            should_split = False
            if current_msgs and dt and last_dt:
                gap_min = (dt - last_dt).total_seconds() / 60.0
                if gap_min >= self.episode_gap_minutes:
                    should_split = True

            if (
                not should_split
                and len(current_msgs) >= 4
                and msg.sender_role == SenderRole.STUDENT
                and msg.msg_type == MessageType.IMAGE
                and current_msgs[-1].sender_role == SenderRole.TEACHER
            ):
                should_split = True

            if should_split:
                _flush_episode()

            current_msgs.append(msg)
            if msg.media_path:
                current_images.append(msg.media_path)
            if dt:
                last_dt = dt

        _flush_episode()

        img_total = sum(len(ep.image_paths) for ep in episodes)
        voice_total = sum(
            1 for ep in episodes for m in ep.messages if m.msg_type == MessageType.VOICE
        )
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        batch_id = f"batch_{student_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

        return DailyCollectionBatch(
            batch_id=batch_id,
            collected_at=now_str,
            source_platform=source_platform,
            chat_group_name=chat_group_name,
            student_name=student_name,
            raw_message_count=len(messages),
            image_count=img_total,
            voice_transcribed_count=voice_total,
            episodes=episodes,
        )
