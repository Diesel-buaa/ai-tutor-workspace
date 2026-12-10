from __future__ import annotations

from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field


class StudentStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class DifficultyTier(str, Enum):
    BASIC = "基础"
    MEDIUM = "中档"
    HARD = "压轴"


class ErrorCategory(str, Enum):
    """融合伴学团队错题四分流 SOP 与港大 DeepTutor 四维错因模型（严禁笼统归因于‘粗心’）"""

    CONCEPT_MEMORY = "概念或公式模糊"
    PROCEDURAL_SPECIFIC = "程序性审题或运算具体失误"
    MODELING_STARTUP = "物理/数学模型未建立(不会列原始方程)"
    BEYOND_STAGE = "超当前目标阶段难题"
    HABIT_METACOGNITIVE = "注意力/作息时间管理/情绪心态"


class AlignmentStatus(str, Enum):
    ON_TRACK = "正常推进"
    MILD_DRIFT = "轻度偏航预警"
    SEVERE_DRIFT = "严重偏航预警"


class StudentProfile(BaseModel):
    """学生基础画像与总分里程碑锚点"""

    slug: str = Field(..., description="学生目录唯一标识，如 lin_zhixia")
    student_name: str = Field(..., description="学生真实姓名，如 林知夏")
    status: StudentStatus = Field(default=StudentStatus.ACTIVE)
    region_subjects: str = Field(default="", description="省份年级与选科，如 山东高三物化生")
    chat_group_name: str = Field(default="", description="绑定企业微信/微信群名")
    wechat_aliases: list[str] = Field(default_factory=list, description="学生在群内的微信昵称，如 ['青梧']")
    teacher_aliases: list[str] = Field(
        default_factory=lambda: ["主讲伴学师", "伴学老师", "我", "老师"],
        description="主讲伴学师在群内的昵称",
    )
    baseline_total_score: Optional[float] = Field(default=None, description="近期基准总分")
    short_term_target_score: Optional[float] = Field(default=None, description="短期阶段目标总分")
    long_term_target_score: Optional[float] = Field(default=None, description="高考长期目标总分")
    subject_benchmarks: dict[str, str] = Field(default_factory=dict, description="分科基准与目标描述")
    focus_subjects: list[str] = Field(default_factory=list, description="重点突破科目")
    core_strategy: str = Field(default="", description="总规划核心提分思路一句话总纲")
    key_weaknesses_from_plan: list[str] = Field(default_factory=list, description="初始总文档识别的核心痛点")
    current_plan_version: str = Field(default="v1.0", description="当前提分总规划版本号")


class ConceptMasteryNode(BaseModel):
    """L2 动态薄弱知识与学习习惯图谱节点（增量演化，不覆盖历史）"""

    node_id: str
    subject: str = Field(..., description="学科，如 物理 / 数学 / 化学 / 英语")
    module_topic: str = Field(..., description="具体知识点或解题模型，如 氧化还原电子得失配平")
    error_category: ErrorCategory = Field(default=ErrorCategory.MODELING_STARTUP)
    specific_symptom: str = Field(..., description="具体错误步骤或卡点表象（禁止只写粗心）")
    difficulty_tier: DifficultyTier = Field(default=DifficultyTier.MEDIUM)
    mastery_status: str = Field(default="薄弱待巩固", description="薄弱待巩固 / 跟进练习中 / 已突破")
    occurrence_count: int = Field(default=1)
    evidence_refs: list[str] = Field(default_factory=list, description="证据溯源引用，如 ['2026-12-03 分屏#21-#23']")
    effective_teaching_hook: str = Field(default="", description="当时讲通该学生的有效切入点或SOP动作")
    last_seen_date: str = Field(default="")


class CorrectionRule(BaseModel):
    """借鉴 perkfly/ex-skill 的师机永久纠偏规则层"""

    rule_id: str
    created_at: str
    scenario: str = Field(..., description="适用场景或题型背景")
    wrong_assumption: str = Field(..., description="AI 原先的误判倾向")
    correct_judgment: str = Field(..., description="老师纠正后的真实学情准则")


class VariantProblem(BaseModel):
    """借鉴港大 DeepTutor (Quiz + Verifier) 的双步验算同模型变式巩固题"""

    problem_id: str
    subject: str
    target_topic: str
    source_mistake_ref: str = Field(default="", description="针对今日哪道原题卡点设计")
    difficulty: DifficultyTier = Field(default=DifficultyTier.MEDIUM)
    question_latex: str = Field(..., description="题干内容（数学物理公式使用标准 LaTeX $...$ 包裹）")
    solution_steps_latex: str = Field(..., description="标准分步解析与最终答案（含原始方程列式步骤）")
    verified_passed: bool = Field(default=False, description="是否通过独立 Verifier 推理验算")
    verifier_notes: str = Field(default="", description="独立验算器的核验过程与修正说明")


class MistakeDiagnosisItem(BaseModel):
    """单日复盘中的单题/单任务深度诊断条目"""

    subject: str
    topic_model: str
    difficulty: DifficultyTier = DifficultyTier.MEDIUM
    error_category: ErrorCategory = ErrorCategory.MODELING_STARTUP
    specific_stuck_step: str = Field(..., description="最先卡住或出错的具体那一步（严禁只写粗心）")
    teacher_method_used: str = Field(default="", description="群内老师采用的讲解策略或拆解步骤")
    student_mastery_verdict: str = Field(default="", description="学生当前是真的懂了、半懂需重做、还是仅口头说懂")
    evidence_pages: list[str] = Field(default_factory=list, description="对应聊天分屏编号，如 ['分屏#03-#04']")


class GoalAlignmentAssessment(BaseModel):
    """L3 双轨制总分与《精准提分规划总文档》对齐评估"""

    alignment_status: AlignmentStatus = AlignmentStatus.ON_TRACK
    difficulty_distribution_comment: str = Field(
        default="", description="今日答疑难度配比与学生当前目标分数段的匹配度分析"
    )
    master_plan_comparison: str = Field(
        default="", description="对照《精准提分规划总文档》各科SOP与每日规定动作的落实评估"
    )
    drift_warning: str = Field(default="", description="若存在偏航（如盲目啃压轴、熬夜透支、漏做核心科）给出明确预警")
    master_plan_tweak_suggestion: str = Field(
        default="", description="对长期《提分规划总文档》的阶段微调建议（无需微调则写保持当前v1.0节奏）"
    )


class DailyReviewReport(BaseModel):
    """单日完整复盘、明日规划与变式题草案（支持师机多轮商议修订）"""

    report_id: str
    student_slug: str
    student_name: str
    teaching_date: str
    time_window_label: str = ""
    status: str = Field(default="draft", description="draft 待审阅商议 / confirmed 已确认归档")
    model_used: str = ""

    today_objective_timeline: list[str] = Field(
        default_factory=list, description="按时间线梳理的今日群内答疑、打卡与任务互动事实"
    )
    mistake_diagnoses: list[MistakeDiagnosisItem] = Field(default_factory=list)
    matched_playbook_tips: list[dict[str, str]] = Field(
        default_factory=list,
        description="L4 跨学生共性问题库自动匹配推送的历史有效破局讲法列表",
    )
    good_and_bad_summary: dict[str, list[str]] = Field(
        default_factory=lambda: {"good": [], "bad": []},
        description="对齐伴学体系的 GOOD(正反馈亮点) & BAD(暴露问题与习惯情绪)",
    )
    goal_alignment: GoalAlignmentAssessment = Field(default_factory=GoalAlignmentAssessment)
    tomorrow_top_tasks: list[str] = Field(
        default_factory=list,
        description="明日最重要的 1~3 件核心执行动作（具体可量化，不列虚浮长清单）",
    )
    variant_problems: list[VariantProblem] = Field(default_factory=list)
    student_facing_message_draft: str = Field(
        default="", description="供老师复制微调后发回企微群的学生端每日总结与明日任务指引底稿"
    )
    discussion_turns: list[dict[str, str]] = Field(default_factory=list, description="老师与 Agent 的商议微调对话记录")
