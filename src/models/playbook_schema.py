from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field

from src.models.student_schema import DifficultyTier, ErrorCategory


class SolutionBranch(BaseModel):
    """‘一坑多治’单条破局解法分支（支持 v1 -> v2 -> v3 持续追加进化，不覆盖历史讲法）"""

    version: str = Field(..., description="解法版本号，如 v1, v2")
    method_title: str = Field(..., description="破局招式短标题，如 红笔圈进出箭头+整体升降价法")
    applicable_student_tier: str = Field(
        default="通用（中档及基础薄弱生适用）",
        description="该讲法最适用的学生基础段或思维特征",
    )
    teaching_steps: str = Field(..., description="具体拆解步骤、类比模型或追问引导话术")
    verification_action: str = Field(
        default="", description="配套检验学生真懂还是假懂的落地动作/微变式提示"
    )
    hit_count: int = Field(default=1, description="该解法在实战中被采纳或命中的次数")
    created_at: str = Field(default="")
    anonymized_source: str = Field(
        default="日常答疑脱敏蒸馏", description="脱敏来源标签（严禁含学生真实姓名）"
    )


class PlaybookProblemCard(BaseModel):
    """L4 跨学生共性典型问题与破局解法卡（融合 LightRAG 低维实体 + 高维模型双层索引）"""

    card_id: str = Field(..., description="问题卡唯一ID，如 pb_chem_001")
    subject: str = Field(..., description="学科：数学 / 物理 / 化学 / 英语 / 政治 / 全科习惯与心态")
    title: str = Field(..., description="问题卡简明标题")
    low_level_entities: list[str] = Field(
        default_factory=list,
        description="LightRAG 低维实体层：具体公式、概念名词、图形/题干特征词",
    )
    high_level_concept: str = Field(
        default="",
        description="LightRAG 高维抽象层：高阶解题思维模型或元认知方法论",
    )
    error_category: ErrorCategory = Field(default=ErrorCategory.MODELING_STARTUP)
    difficulty_tier: DifficultyTier = Field(default=DifficultyTier.MEDIUM)
    typical_symptom: str = Field(
        ..., description="学生高频错误表象与第一卡点特征签名（供检索匹配）"
    )
    root_cause_diagnosis: str = Field(default="", description="深层认知或习惯根因剖析")
    solutions: list[SolutionBranch] = Field(
        default_factory=list, description="一坑多治解法分支列表 [v1, v2, ...]"
    )
    total_hits: int = Field(default=1, description="跨学生累计命中/复用总次数")
    created_at: str = Field(default="")
    updated_at: str = Field(default="")


class PlaybookMatchHit(BaseModel):
    """单次检索或智能推送命中的共性问题卡摘要"""

    card: PlaybookProblemCard
    hybrid_score: float = Field(..., description="向量语义 + 双层图谱实体综合匹配分 (0~1)")
    vector_score: float = 0.0
    graph_entity_score: float = 0.0
    match_reason: str = Field(default="", description="命中依据说明（如命中的共性实体与思维模型）")


class DistillOutcome(BaseModel):
    """单条答疑卡点蒸馏入库后的演化结果"""

    action: str = Field(..., description="created_new_card | appended_new_solution_branch | incremented_existing_hit")
    card_id: str
    card_title: str
    solution_version: str
    summary: str
