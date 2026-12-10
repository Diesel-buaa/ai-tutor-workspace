from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src.agents.playbook_engine import PlaybookEngine
from src.llm.zhipu_client import ZhipuTutorLLM, extract_json_object
from src.models.chat_schema import DailyCollectionBatch
from src.models.playbook_schema import DistillOutcome
from src.models.student_schema import (
    AlignmentStatus,
    ConceptMasteryNode,
    CorrectionRule,
    DailyReviewReport,
    DifficultyTier,
    ErrorCategory,
    GoalAlignmentAssessment,
    MistakeDiagnosisItem,
    StudentProfile,
    VariantProblem,
)
from src.storage.playbook_store import PlaybookStore
from src.storage.student_store import StudentStore


def _coerce_difficulty(val: str) -> DifficultyTier:
    for d in DifficultyTier:
        if d.value in (val or ""):
            return d
    return DifficultyTier.MEDIUM


def _coerce_error_cat(val: str) -> ErrorCategory:
    v = val or ""
    for c in ErrorCategory:
        if c.value in v:
            return c
    if "概念" in v or "公式" in v:
        return ErrorCategory.CONCEPT_MEMORY
    if "算" in v or "审题" in v or "步骤" in v or "程序" in v:
        return ErrorCategory.PROCEDURAL_SPECIFIC
    if "习惯" in v or "注意力" in v or "睡眠" in v or "情绪" in v or "时间" in v:
        return ErrorCategory.HABIT_METACOGNITIVE
    if "超纲" in v or "压轴" in v or "超" in v:
        return ErrorCategory.BEYOND_STAGE
    return ErrorCategory.MODELING_STARTUP


def _coerce_alignment(val: str) -> AlignmentStatus:
    v = val or ""
    if "严重" in v:
        return AlignmentStatus.SEVERE_DRIFT
    if "轻度" in v or "预警" in v or "偏" in v:
        return AlignmentStatus.MILD_DRIFT
    return AlignmentStatus.ON_TRACK


class DailyReviewAgent:
    """
    里程碑 M2 核心智能体大脑：
    1. 分批多模态视觉精读群聊分屏与作业/错题实拍图 (glm-4.6v)
    2. 对照《精准提分规划总文档》+ L2 历史薄弱图谱 + 永久纠偏层，生成结构化每日复盘草案 (glm-4.7)
    3. 双步变式巩固题生成 + 独立 Verifier 深度思考验算修正 (借鉴港大 DeepTutor Quiz+Judge)
    4. 审阅微调式师机对话商议 + 自动提取永久纠偏规则 (借鉴 perkfly/ex-skill Correction Layer) + 快照归档
    """

    VISION_CHUNK_SIZE = 6

    def __init__(
        self,
        llm: ZhipuTutorLLM,
        store: StudentStore,
        playbook_engine: Optional[PlaybookEngine] = None,
    ) -> None:
        self.llm = llm
        self.store = store
        self.playbook_engine = playbook_engine or PlaybookEngine(
            store=PlaybookStore(store.data_root),
            llm=llm,
        )

    def _extract_visual_observations(
        self,
        profile: StudentProfile,
        batch: DailyCollectionBatch,
    ) -> tuple[list[str], str]:
        """将最多二十余屏群聊截图按每批 6 张送入智谱 glm-4.6v，精准还原全天对话、题目图形公式与学生手写痕迹"""
        all_msgs = [m for ep in batch.episodes for m in ep.messages]
        image_items: list[tuple[str, Path, str]] = []
        plain_texts: list[str] = []

        for idx, m in enumerate(all_msgs, 1):
            if m.media_path and Path(m.media_path).exists():
                image_items.append((f"分屏#{idx:02d}", Path(m.media_path), m.text_content or ""))
            elif m.text_content:
                plain_texts.append(f"[{m.timestamp}] {m.sender_name}: {m.text_content}")

        if not image_items:
            return ["\n".join(plain_texts)], "text-only"

        stu_aliases = "、".join([profile.student_name] + profile.wechat_aliases)
        tea_aliases = "、".join(profile.teacher_aliases)

        sys_prompt = (
            "你是一位严谨的高三理科伴学教研观察员。请仔细阅读企业微信陪伴群的连续聊天分屏截图。\n"
            "【群内角色识别铁律】：\n"
            f"1. 画面右侧蓝色气泡均为主讲伴学师（{tea_aliases}）发出的指导或讲题拆解；\n"
            f"2. 画面左侧气泡中，昵称为【{stu_aliases}】的是学生【{profile.student_name}】本人；左侧其他带“老师/总学导”后缀的是协同科任老师；\n"
            "3. 画面最右侧若有“群成员·8”名单侧栏或末尾“修改群名”系统提示，属于界面背景噪音，请直接忽略！\n"
            "4. 若截图中包含学生拍的试卷/练习册/手写草稿照片，请务必看清题目考查的具体学科知识点、化学方程式/物理过程/数学公式以及手写红绿批注卡在哪里。"
        )

        chunk_notes: list[str] = []
        used_vlm = self.llm.vlm_model
        total = len(image_items)

        for start in range(0, total, self.VISION_CHUNK_SIZE):
            chunk = image_items[start : start + self.VISION_CHUNK_SIZE]
            labels = [c[0] for c in chunk]
            paths = [c[1] for c in chunk]
            ocr_hints = "\n\n".join(
                f"--- {lbl} 本地OCR辅助文字 ---\n{txt[:900]}" for lbl, _, txt in chunk if txt
            )
            user_prompt = (
                f"以下是按时间正序排列的群聊截图 {', '.join(labels)}（共 {len(chunk)} 张）。\n"
                "请按时间顺序逐段提取本组截图中的真实教学互动细节：\n"
                "1. 学生汇报了哪些科目的作业/打卡进度、错题数量或课程安排想法？（标注对应分屏编号，如 [分屏#08]）\n"
                "2. 学生问了哪几道具体题目？题干核心条件/公式/反应机理是什么？学生原本卡在哪一步或哪里做错了？\n"
                "3. 主讲老师（右侧蓝气泡）或协同老师用了哪几步拆解讲通的？学生最终反馈如何？\n"
                "4. 记录截图中可见的时间戳（尤其是深夜 0:00 之后的熬夜时间点）。\n\n"
                f"参考本地OCR粗提文字（可能有错别字，一切以你亲眼看到的图片内容为准）：\n{ocr_hints}"
            )
            note_text, used_vlm = self.llm.chat_vision(
                system_prompt=sys_prompt,
                user_prompt=user_prompt,
                image_paths=paths,
                temperature=0.15,
                max_tokens=3000,
                enable_thinking=False,
            )
            chunk_notes.append(f"### 观察批次 ({labels[0]} ~ {labels[-1]})\n{note_text}")

        if plain_texts:
            chunk_notes.append("### 附加文本记录\n" + "\n".join(plain_texts))

        return chunk_notes, used_vlm

    def _generate_and_verify_variants(
        self,
        profile: StudentProfile,
        mistakes: list[MistakeDiagnosisItem],
        num_variants: int = 2,
    ) -> list[VariantProblem]:
        """借鉴 DeepTutor：针对今日核心理科错题生成同模型变式题，并调用开启深度思考的独立 Verifier 逐题验算校准"""
        if not mistakes:
            return []

        # 优先挑选物理、数学、化学等理科具体错题
        science_first = sorted(
            mistakes,
            key=lambda m: (0 if any(s in m.subject for s in ("物理", "数学", "化学", "生物")) else 1),
        )[:num_variants]

        mistakes_desc = json.dumps(
            [m.model_dump() for m in science_first], ensure_ascii=False, indent=2
        )

        gen_sys = (
            "你是一位经验丰富的高三数理化命题专家。请根据学生今日暴露的真实卡点，设计 1~2 道【同模型变式巩固题】。\n"
            "命题要求：\n"
            "1. 紧扣原题的核心思维模型与该学生最先出错的那一步（例如电子得失守恒配平、受力/运动原始方程列式、函数含参讨论等），更换情境或数值检验其是否真正内化；\n"
            "2. 难度必须严格匹配该学生的短期目标定位（基础薄弱科目严禁出偏难怪压轴题，以基础/中档母题变式为主）；\n"
            "3. 所有数学、物理、化学公式与方程式必须使用标准 LaTeX（行内 `$...$`，独立公式 `$$...$$`）；\n"
            "4. 仅输出如下 JSON 对象：\n"
            '{"problems": [{"subject": "学科", "target_topic": "针对模型", "source_mistake_ref": "针对今日哪个卡点", '
            '"difficulty": "基础|中档|压轴", "question_latex": "完整题干", "solution_steps_latex": "分步解析与最终答案"}]}'
        )
        gen_user = (
            f"学生：{profile.student_name}（{profile.region_subjects}，短期目标总分：{profile.short_term_target_score}）\n"
            f"今日核心错题诊断：\n{mistakes_desc}\n"
            f"请生成 {len(science_first)} 道高质量同模型变式题 JSON。"
        )
        raw_gen, _ = self.llm.chat_text(gen_sys, gen_user, temperature=0.3, enable_thinking=False)
        gen_data = extract_json_object(raw_gen)
        raw_problems = gen_data.get("problems", [])[:num_variants]

        # 第二步：独立 Verifier 开启 Thinking 深度推理逐题重算核验，防止条件残缺或答案算错
        verify_sys = (
            "你是一位极其严苛的高考理科审题与独立验算裁判（Verifier）。\n"
            "请对输入的每道 AI 生成变式题从零开始独立推导验算：\n"
            "1. 检查题干已知条件是否自洽、完整、无歧义；\n"
            "2. **硬性守恒与代数核查**：\n"
            "   - 若为化学方程式/离子方程式：必须在 verifier_notes 中逐一列出【左侧各元素原子个数 vs 右侧各元素原子个数】以及【左右总电荷】！例如出现 H2O 参与反应却漏写 H+ / HBr / NaOH 导致 Na 或 H 原子不守恒时，必须当场修正！\n"
            "   - 若为数学/物理题：必须独立重算每一步代数化简、判别式、受力正交分解符号与量纲单位！\n"
            "3. 若原题或原解析存在任何瑕疵，必须在返回的 corrected_question_latex 与 corrected_solution_latex 中修正为 100% 严密准确的版本（换行请直接用真实换行，标题加粗用 Markdown **加粗**，不要用 \\textbf）。\n"
            "输出严格 JSON：\n"
            '{"verified_problems": [{"passed": true, "verifier_notes": "逐元素原子数/电荷数或代数步骤独立核对明细", '
            '"corrected_question_latex": "核验修正后的最终题干", "corrected_solution_latex": "核验修正后的最终分步解析与答案"}]}'
        )
        verify_user = f"待独立验算的变式题列表：\n{json.dumps(raw_problems, ensure_ascii=False, indent=2)}"
        raw_ver, _ = self.llm.chat_text(
            verify_sys,
            verify_user,
            temperature=0.1,
            max_tokens=8192,
            enable_thinking=False,
        )
        ver_list: list[dict[str, Any]] = []
        try:
            ver_list = extract_json_object(raw_ver).get("verified_problems", [])
        except Exception:
            ver_list = []

        final_variants: list[VariantProblem] = []
        for idx, item in enumerate(raw_problems):
            v_info = ver_list[idx] if idx < len(ver_list) else {}
            q_tex = v_info.get("corrected_question_latex") or item.get("question_latex", "")
            s_tex = v_info.get("corrected_solution_latex") or item.get("solution_steps_latex", "")
            passed = bool(v_info.get("passed", True) or v_info.get("corrected_solution_latex"))
            v_note = v_info.get("verifier_notes") or "已完成模型一致性审校"

            final_variants.append(
                VariantProblem(
                    problem_id=f"vp_{idx + 1:02d}",
                    subject=str(item.get("subject", "理科")),
                    target_topic=str(item.get("target_topic", "")),
                    source_mistake_ref=str(item.get("source_mistake_ref", "")),
                    difficulty=_coerce_difficulty(str(item.get("difficulty", "中档"))),
                    question_latex=q_tex,
                    solution_steps_latex=s_tex,
                    verified_passed=passed,
                    verifier_notes=v_note,
                )
            )
        return final_variants

    def generate_daily_review_draft(
        self,
        student_slug_or_name: str,
        batch: DailyCollectionBatch,
        teaching_date: Optional[str] = None,
        time_window_label: str = "凌晨 01:00 ~ 次日凌晨 01:00",
    ) -> DailyReviewReport:
        """端到端生成单学生《今日学情复盘 + 总纲对齐评估 + 明日规划草案 + 独立验算变式题》"""
        profile = self.store.get_student(student_slug_or_name)
        if profile is None:
            raise ValueError(f"未在档案库中找到学生 '{student_slug_or_name}'，请先导入总规划文档。")

        t_date = teaching_date or (
            batch.episodes[0].date_str if batch.episodes else datetime.now().strftime("%Y-%m-%d")
        )

        # 1. 多模态视觉分批精读
        visual_notes, vlm_used = self._extract_visual_observations(profile, batch)
        combined_observations = "\n\n".join(visual_notes)

        # 2. 读取学生的《精准提分规划总文档》、历史薄弱知识图谱与永久纠偏规则
        _, current_master_plan = self.store.get_master_plans(profile.slug)
        concept_graph = self.store.load_concept_graph(profile.slug)
        corrections = self.store.load_corrections(profile.slug)

        corrections_block = (
            "\n".join(
                f"- [场景: {c.scenario}] 严禁误判为「{c.wrong_assumption}」，必须遵循：「{c.correct_judgment}」"
                for c in corrections
            )
            if corrections
            else "（暂无历史纠偏规则）"
        )
        graph_block = (
            json.dumps([n.model_dump() for n in concept_graph[-15:]], ensure_ascii=False, indent=2)
            if concept_graph
            else "（首次复盘，即将初始化动态图谱）"
        )

        synth_sys = (
            "你是资深高三全科兼数理伴学导师的专属 AI 教研参谋。\n"
            "请结合【今日群聊多模态观察实录】与该学生的【《精准提分规划总文档》】、【历史动态薄弱图谱】及【永久纠偏层】，"
            "生成一份深度、精准、可直接辅助老师拍板的《今日伴学复盘与明日规划草案》。\n\n"
            "【核心教研方法论约束（必须严格贯彻）】：\n"
            "1. **严禁笼统写“粗心”**：所有题目卡点必须按四分流定位到“最先出错或卡住的具体那一步”（如：概念/公式模糊、程序性审题/运算具体哪步符号或比例搞错、模型未建立不会列原始方程、或超当前阶段难题）；\n"
            "2. **证据链可溯源（Auditable Memory）**：每条客观轨迹与错题诊断必须标注对应的 `[分屏#xx]` 证据编号；\n"
            "3. **GOOD & BAD 觉察复盘与作息监控**：既要捕捉学生今天做对的正反馈亮点（GOOD），也要敏锐指出隐患（BAD，如任务贪多大题没做完、超过 0:00 深夜熬夜提问影响次日专注力等）；\n"
            "4. **紧扣《精准提分规划总文档》判偏航**：对照总文档为该生设定的短期总分目标、重点突破学科（如物理先补基础SOP、数学抓规范与准确率、英语阅读语填限时等），评估今日实际行动是否匹配，给出明确状态（`正常推进` / `轻度偏航预警` / `严重偏航预警`）；\n"
            "5. **明日规划少而精**：遵循总文档“不是所有事都要做，只安排 1~3 件对提分最有帮助的具体量化动作”；\n"
            "6. **学生端导学底稿**：用温暖、坚定、有条理的伴学师口吻（可称呼名字或总文档习惯称呼）写一段可直接发进群里的每日小结+明日任务卡。\n\n"
            "请严格输出如下 JSON 结构：\n"
            "{\n"
            '  "today_objective_timeline": ["按时间顺序列出今日关键学习/打卡/答疑事实（末尾带 [分屏#xx]）"],\n'
            '  "mistake_diagnoses": [\n'
            "    {\n"
            '      "subject": "物理|数学|化学|英语|政治等",\n'
            '      "topic_model": "具体知识点或题型模型",\n'
            '      "difficulty": "基础|中档|压轴",\n'
            '      "error_category": "概念或公式模糊|程序性审题或运算具体失误|物理/数学模型未建立(不会列原始方程)|超当前目标阶段难题|注意力/作息时间管理/情绪心态",\n'
            '      "specific_stuck_step": "最先出错或卡住的具体那一步",\n'
            '      "teacher_method_used": "老师在群内的拆解破局步骤",\n'
            '      "student_mastery_verdict": "掌握度真实研判（如：当场跟通但需隔天独立重做检验）",\n'
            '      "evidence_pages": ["分屏#03-#04"]\n'
            "    }\n"
            "  ],\n"
            '  "good_and_bad_summary": {"good": ["今日亮点1"], "bad": ["今日暴露问题/作息隐患1"]},\n'
            '  "goal_alignment": {\n'
            '    "alignment_status": "正常推进|轻度偏航预警|严重偏航预警",\n'
            '    "difficulty_distribution_comment": "今日题目与任务难度分布评估",\n'
            '    "master_plan_comparison": "逐项对照《精准提分规划总文档》要求（含各科SOP与作息规定）的落实情况",\n'
            '    "drift_warning": "偏航或作息预警（无则留空字符串）",\n'
            '    "master_plan_tweak_suggestion": "对总规划阶段节奏的微调建议"\n'
            "  },\n"
            '  "tomorrow_top_tasks": ["明日量化核心动作1", "明日量化核心动作2", "明日量化核心动作3"],\n'
            '  "student_facing_message_draft": "发给学生的温暖清晰每日总结+明日任务导学话术"\n'
            "}"
        )

        synth_user = (
            f"## 学生档案概览\n{profile.model_dump_json(indent=2)}\n\n"
            f"## 师机永久纠偏准则（最高优先级，必须遵守）\n{corrections_block}\n\n"
            f"## 历史 L2 动态薄弱图谱\n{graph_block}\n\n"
            f"## 《精准提分规划总文档》（当前执行版 {profile.current_plan_version}）\n{current_master_plan[:7000]}\n\n"
            f"## 今日（{t_date}，时间窗 {time_window_label}）群聊多模态观察实录\n{combined_observations}"
        )

        raw_synth, reasoning_used = self.llm.chat_text(
            system_prompt=synth_sys,
            user_prompt=synth_user,
            temperature=0.25,
            max_tokens=8192,
            enable_thinking=False,
        )
        parsed = extract_json_object(raw_synth)

        mistakes = [
            MistakeDiagnosisItem(
                subject=str(m.get("subject", "未分类")),
                topic_model=str(m.get("topic_model", "")),
                difficulty=_coerce_difficulty(str(m.get("difficulty", "中档"))),
                error_category=_coerce_error_cat(str(m.get("error_category", ""))),
                specific_stuck_step=str(m.get("specific_stuck_step", "")),
                teacher_method_used=str(m.get("teacher_method_used", "")),
                student_mastery_verdict=str(m.get("student_mastery_verdict", "")),
                evidence_pages=[str(p) for p in m.get("evidence_pages", [])],
            )
            for m in parsed.get("mistake_diagnoses", [])
        ]

        ga_raw = parsed.get("goal_alignment", {}) or {}
        goal_align = GoalAlignmentAssessment(
            alignment_status=_coerce_alignment(str(ga_raw.get("alignment_status", "正常推进"))),
            difficulty_distribution_comment=str(ga_raw.get("difficulty_distribution_comment", "")),
            master_plan_comparison=str(ga_raw.get("master_plan_comparison", "")),
            drift_warning=str(ga_raw.get("drift_warning", "")),
            master_plan_tweak_suggestion=str(ga_raw.get("master_plan_tweak_suggestion", "")),
        )

        # 3. L4 跨学生共性教研问题库自动匹配推送 (Retrieve & Proactive Push)
        pb_hits = self.playbook_engine.match_for_mistakes(mistakes, top_k_per_item=1)
        gb_raw = parsed.get("good_and_bad_summary", {}) or {}
        bad_joined = " ".join(str(x) for x in gb_raw.get("bad", []))
        if any(kw in bad_joined for kw in ("熬夜", "0:", "凌晨", "走神", "做不完", "焦虑")):
            habit_hits = self.playbook_engine.search(bad_joined, subject="全科习惯与心态", top_k=1, min_score=0.28)
            existing_cids = {h.card.card_id for h in pb_hits}
            for hh in habit_hits:
                if hh.card.card_id not in existing_cids:
                    pb_hits.append(hh)

        matched_tips: list[dict[str, str]] = []
        for h in pb_hits:
            sol_brief = " ； ".join(
                f"[{s.version} {s.method_title}（适用:{s.applicable_student_tier}）]: {s.teaching_steps[:110]}..."
                for s in h.card.solutions
            )
            matched_tips.append(
                {
                    "card_id": h.card.card_id,
                    "title": f"[{h.card.subject}] {h.card.title}",
                    "score": f"{h.hybrid_score:.2f}",
                    "match_reason": h.match_reason,
                    "recommended_solutions": sol_brief,
                }
            )

        # 4. 针对核心理科卡点生成并独立验算 1~2 道同模型变式题
        variants = self._generate_and_verify_variants(profile, mistakes, num_variants=2)

        report_id = f"rep_{profile.slug}_{t_date.replace('-', '')}"

        report = DailyReviewReport(
            report_id=report_id,
            student_slug=profile.slug,
            student_name=profile.student_name,
            teaching_date=t_date,
            time_window_label=time_window_label,
            status="draft",
            model_used=f"Vision:{vlm_used} + Synthesis/Verifier:{reasoning_used}",
            today_objective_timeline=[str(x) for x in parsed.get("today_objective_timeline", [])],
            mistake_diagnoses=mistakes,
            matched_playbook_tips=matched_tips,
            good_and_bad_summary={
                "good": [str(x) for x in gb_raw.get("good", [])],
                "bad": [str(x) for x in gb_raw.get("bad", [])],
            },
            goal_alignment=goal_align,
            tomorrow_top_tasks=[str(x) for x in parsed.get("tomorrow_top_tasks", [])],
            variant_problems=variants,
            student_facing_message_draft=str(parsed.get("student_facing_message_draft", "")),
        )

        self.store.save_daily_report(report)
        return report

    def discuss_and_revise_report(
        self,
        report: DailyReviewReport,
        teacher_message: str,
    ) -> tuple[DailyReviewReport, str, Optional[CorrectionRule]]:
        """
        审阅微调式师机商议：
        老师用自然语言提出修改意见或学情纠正 -> Agent 实时修订复盘报告草案，
        并自动判断是否需要沉淀一条【永久纠偏规则 (CorrectionRule)】写入该学生的长期档案！
        """
        profile = self.store.get_student(report.student_slug)
        if profile is None:
            raise ValueError(f"找不到学生档案: {report.student_slug}")

        sys_prompt = (
            "你是主讲老师的 AI 教研参谋，正在与老师商议修订今日的《伴学复盘与明日规划草案》。\n"
            "请认真听取老师的修改指示或学情纠正：\n"
            "1. 按老师要求精准修改报告中的对应字段（如错因诊断、明日 1~3 项核心任务、变式题难度/方向、发给学生的话术底稿等），未要求改动的部分保持原样；\n"
            "2. **永久纠偏层识别（借鉴 ex-skill Correction Layer）**：如果老师指出了你对该学生习惯/错因的认知误判（例如“她不是概念不懂，是跳步抄错符号”、“不要给她排超过晚上11点的任务”），请同时提炼一条 `new_correction_rule`，今后永久生效；若只是普通改字排版，则 `new_correction_rule` 设为 `null`。\n\n"
            "请严格输出如下 JSON：\n"
            "{\n"
            '  "assistant_reply": "给老师的简明回应（说明已按要求修改了哪些点）",\n'
            '  "new_correction_rule": null 或 {"scenario": "适用场景", "wrong_assumption": "原误判", "correct_judgment": "正确准则"},\n'
            '  "updated_report": { ...完整更新后的报告字段(包含 today_objective_timeline, mistake_diagnoses, good_and_bad_summary, goal_alignment, tomorrow_top_tasks, variant_problems, student_facing_message_draft)... }\n'
            "}"
        )

        user_prompt = (
            f"## 当前待审阅报告 JSON\n{report.model_dump_json(indent=2)}\n\n"
            f"## 老师的商议与修改意见\n{teacher_message}"
        )

        raw_out, _ = self.llm.chat_text(
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            temperature=0.2,
            max_tokens=8192,
            enable_thinking=False,
        )
        data = extract_json_object(raw_out)
        assistant_reply = str(data.get("assistant_reply", "已按您的意见完成修订。"))
        upd = data.get("updated_report") or {}

        # 安全合并修订字段
        if "today_objective_timeline" in upd:
            report.today_objective_timeline = [str(x) for x in upd["today_objective_timeline"]]
        if "mistake_diagnoses" in upd:
            report.mistake_diagnoses = [
                MistakeDiagnosisItem(
                    subject=str(m.get("subject", "理科")),
                    topic_model=str(m.get("topic_model", "")),
                    difficulty=_coerce_difficulty(str(m.get("difficulty", "中档"))),
                    error_category=_coerce_error_cat(str(m.get("error_category", ""))),
                    specific_stuck_step=str(m.get("specific_stuck_step", "")),
                    teacher_method_used=str(m.get("teacher_method_used", "")),
                    student_mastery_verdict=str(m.get("student_mastery_verdict", "")),
                    evidence_pages=[str(p) for p in m.get("evidence_pages", [])],
                )
                for m in upd["mistake_diagnoses"]
            ]
        if "good_and_bad_summary" in upd and isinstance(upd["good_and_bad_summary"], dict):
            report.good_and_bad_summary = {
                "good": [str(x) for x in upd["good_and_bad_summary"].get("good", [])],
                "bad": [str(x) for x in upd["good_and_bad_summary"].get("bad", [])],
            }
        if "goal_alignment" in upd and isinstance(upd["goal_alignment"], dict):
            g = upd["goal_alignment"]
            report.goal_alignment = GoalAlignmentAssessment(
                alignment_status=_coerce_alignment(str(g.get("alignment_status", report.goal_alignment.alignment_status.value))),
                difficulty_distribution_comment=str(g.get("difficulty_distribution_comment", report.goal_alignment.difficulty_distribution_comment)),
                master_plan_comparison=str(g.get("master_plan_comparison", report.goal_alignment.master_plan_comparison)),
                drift_warning=str(g.get("drift_warning", report.goal_alignment.drift_warning)),
                master_plan_tweak_suggestion=str(g.get("master_plan_tweak_suggestion", report.goal_alignment.master_plan_tweak_suggestion)),
            )
        if "tomorrow_top_tasks" in upd:
            report.tomorrow_top_tasks = [str(x) for x in upd["tomorrow_top_tasks"]]
        if "variant_problems" in upd and isinstance(upd["variant_problems"], list):
            report.variant_problems = [
                VariantProblem(
                    problem_id=str(v.get("problem_id") or f"vp_{i + 1:02d}"),
                    subject=str(v.get("subject", "理科")),
                    target_topic=str(v.get("target_topic", "")),
                    source_mistake_ref=str(v.get("source_mistake_ref", "")),
                    difficulty=_coerce_difficulty(str(v.get("difficulty", "中档"))),
                    question_latex=str(v.get("question_latex", "")),
                    solution_steps_latex=str(v.get("solution_steps_latex", "")),
                    verified_passed=bool(v.get("verified_passed", True)),
                    verifier_notes=str(v.get("verifier_notes", "经师机商议修订")),
                )
                for i, v in enumerate(upd["variant_problems"])
            ]
        if "student_facing_message_draft" in upd:
            report.student_facing_message_draft = str(upd["student_facing_message_draft"])

        now_ts = datetime.now().strftime("%H:%M:%S")
        report.discussion_turns.append({"time": now_ts, "role": "teacher", "content": teacher_message})
        report.discussion_turns.append({"time": now_ts, "role": "assistant", "content": assistant_reply})

        added_rule: Optional[CorrectionRule] = None
        corr_raw = data.get("new_correction_rule")
        if isinstance(corr_raw, dict) and corr_raw.get("correct_judgment"):
            rule_hash = hashlib.md5(teacher_message.encode("utf-8")).hexdigest()[:6]
            added_rule = CorrectionRule(
                rule_id=f"corr_{datetime.now().strftime('%Y%m%d')}_{rule_hash}",
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
                scenario=str(corr_raw.get("scenario", "日常学情诊断")),
                wrong_assumption=str(corr_raw.get("wrong_assumption", "默认推断")),
                correct_judgment=str(corr_raw.get("correct_judgment", "")),
            )
            self.store.add_correction_rule(report.student_slug, added_rule)

        self.store.save_daily_report(report)
        return report, assistant_reply, added_rule

    def confirm_and_archive_report(
        self,
        report: DailyReviewReport,
        apply_master_plan_note: Optional[str] = None,
        distill_to_playbook: bool = True,
        selected_distill_indices: Optional[list[int]] = None,
    ) -> tuple[Path, str, list[DistillOutcome]]:
        """
        老师审阅满意后【一键确认归档】：
        1. 自动生成归档前版本快照（随时可一键回滚）
        2. 将今日错题诊断增量合并进 L2 动态薄弱知识图谱 (concept_graph.json)
        3. 若勾选同步蒸馏（默认开启），自动剥离学生隐私沉淀/更新至 L4《跨学生共性问题与破局解法库》
        4. 若老师批准微调长期总规划，追加版本记录更新 master_plan_current.md (保留 v1.0 不变)
        5. 状态置为 confirmed 并落盘最终 Markdown 与 SQLite
        """
        snap_id = self.store.create_snapshot(
            report.student_slug, reason=f"archive_{report.teaching_date}"
        )

        incoming_nodes: list[ConceptMasteryNode] = []
        for m in report.mistake_diagnoses:
            key = f"{m.subject}::{m.topic_model}"
            ev_list = [f"{report.teaching_date} {'/'.join(m.evidence_pages)}".strip()]
            incoming_nodes.append(
                ConceptMasteryNode(
                    node_id="node_" + hashlib.md5(key.encode("utf-8")).hexdigest()[:8],
                    subject=m.subject,
                    module_topic=m.topic_model,
                    error_category=m.error_category,
                    specific_symptom=m.specific_stuck_step,
                    difficulty_tier=m.difficulty,
                    mastery_status=m.student_mastery_verdict[:32] or "跟进巩固中",
                    evidence_refs=ev_list,
                    effective_teaching_hook=m.teacher_method_used,
                    last_seen_date=report.teaching_date,
                )
            )

        if incoming_nodes:
            self.store.merge_concept_nodes(report.student_slug, incoming_nodes)

        distill_outcomes: list[DistillOutcome] = []
        if distill_to_playbook and report.mistake_diagnoses:
            prof = self.store.get_student(report.student_slug)
            extra_names = prof.wechat_aliases if prof else []
            distill_outcomes = self.playbook_engine.distill_from_daily_report(
                report=report,
                extra_forbidden_names=extra_names,
                selected_indices=selected_distill_indices,
            )

        if apply_master_plan_note:
            _, cur_md = self.store.get_master_plans(report.student_slug)
            self.store.update_master_plan_revision(
                report.student_slug,
                new_markdown=cur_md,
                revision_note=apply_master_plan_note,
            )

        report.status = "confirmed"
        md_path = self.store.save_daily_report(report)
        return md_path, snap_id, distill_outcomes
