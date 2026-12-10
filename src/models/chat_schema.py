from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class SourcePlatform(str, Enum):
    WECOM_UI = "wecom_ui"           # 主力B: 电脑端企业微信 UI 自动巡检
    WORKBUDDY = "workbuddy"         # 主力A: WorkBuddy 定时导出 / Skill 投递
    WECHAT_UI = "wechat_ui"         # 应急备用: 电脑端个人微信 UI 自动巡检
    EXPORT_FILE = "export_file"     # 应急备用: ex-skill 兼容导出包 (TXT/CSV/HTML/JSON/MD)


class SenderRole(str, Enum):
    STUDENT = "student"
    TEACHER = "teacher"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class MessageType(str, Enum):
    TEXT = "text"
    VOICE = "voice"
    IMAGE = "image"
    FILE = "file"
    SYSTEM = "system"


class RawChatMessage(BaseModel):
    """单条原始聊天消息（兼容文字、语音转文字、高清数理题图）"""

    msg_id: str = Field(..., description="消息唯一指纹或序号")
    timestamp: str = Field(default="", description="消息原始时间标记或采集时间")
    parsed_time: Optional[datetime] = Field(default=None, description="解析后的标准时间")
    sender_name: str = Field(default="", description="发送者昵称")
    sender_role: SenderRole = Field(default=SenderRole.UNKNOWN, description="角色: student / teacher")
    msg_type: MessageType = Field(default=MessageType.TEXT, description="消息类型")
    text_content: str = Field(default="", description="文本内容或语音转写结果")
    voice_duration_sec: Optional[int] = Field(default=None, description="语音时长(秒)")
    media_path: Optional[str] = Field(default=None, description="本地抓取保存的高清题图/附件相对路径")
    raw_control_desc: Optional[str] = Field(default=None, description="UI控件原始描述(供调试溯源)")


class QAEpisode(BaseModel):
    """单题答疑事件包（L1 原始轨迹层基本单元：聚合相近时间内的拍题图 + 语音提问 + 师生多轮追问）"""

    episode_id: str
    student_name: str
    chat_group_name: str
    date_str: str
    source_platform: SourcePlatform
    start_time: str = ""
    end_time: str = ""
    image_paths: list[str] = Field(default_factory=list, description="该题关联的所有题干图/手写批改图")
    messages: list[RawChatMessage] = Field(default_factory=list, description="按时间排序的完整师生对话")
    filtered_noise_count: int = Field(default=0, description="自动过滤掉的寒暄水词条数")


class DailyCollectionBatch(BaseModel):
    """单群单次自动采集批次输出（M1 探针标准产物）"""

    batch_id: str
    collected_at: str
    source_platform: SourcePlatform
    chat_group_name: str
    student_name: str
    raw_message_count: int
    image_count: int
    voice_transcribed_count: int
    episodes: list[QAEpisode] = Field(default_factory=list)
