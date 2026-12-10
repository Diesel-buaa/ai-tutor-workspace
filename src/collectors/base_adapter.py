from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.models.chat_schema import RawChatMessage, SourcePlatform


@dataclass
class CollectorTarget:
    """单个待巡检的学生答疑群配置"""

    student_name: str
    chat_group_name: str
    platform: SourcePlatform = SourcePlatform.WECOM_UI
    teacher_aliases: list[str] = field(default_factory=lambda: ["我", "老师", "伴学老师"])
    cutoff_hour: int = 1  # 教学日分界点：默认凌晨 01:00 至次日凌晨 01:00
    teaching_date: str = ""  # 可选显式指定归属教学日 YYYY-MM-DD，留空则按当前时间自动推算
    days: int = 1  # 采集最近 N 个教学日（默认 1 天；一周导出设为 7）
    max_scroll_pages: int = 25
    stop_at_yesterday: bool = True
    auto_transcribe_voice: bool = True
    capture_images: bool = True
    output_dir: Optional[Path] = None  # 可选：显式指定截图保存目录（跳过默认的 media_root/student/date 层级）
    sidebar_hints: list[str] = field(default_factory=list)  # 可选：左侧会话栏被截断时的视觉辅助匹配词（如时间/日期前缀）


class BaseChatAdapter(ABC):
    """聊天软件自动采集统一适配器接口（解耦企业微信与个人微信）"""

    platform: SourcePlatform

    @abstractmethod
    def is_client_available(self) -> bool:
        """检测目标桌面客户端窗口是否已登录并存在"""

    @abstractmethod
    def inspect_window_structure(self, max_depth: int = 6) -> dict:
        """输出当前客户端窗口 UIAutomation 控件树结构诊断报告"""

    @abstractmethod
    def collect_group_today(
        self,
        target: CollectorTarget,
        media_root: Path,
    ) -> list[RawChatMessage]:
        """自动切入指定小群，提取今日消息、触发语音转文字并抓取高清数理题图"""
