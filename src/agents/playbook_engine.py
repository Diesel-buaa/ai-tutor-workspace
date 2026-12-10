from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from src.llm.zhipu_client import ZhipuTutorLLM, extract_json_object
from src.models.playbook_schema import (
    DistillOutcome,
    PlaybookMatchHit,
    PlaybookProblemCard,
    SolutionBranch,
)
from src.models.student_schema import (
    DailyReviewReport,
    DifficultyTier,
    ErrorCategory,
    MistakeDiagnosisItem,
)
from src.storage.playbook_store import PlaybookStore


def _scrub_privacy_names(text: str, forbidden_names: list[str]) -> str:
    """硬性隐私脱敏锁：确保沉淀入共性教研库的文本绝不残留具体学生真名或微信网名"""
    out = text or ""
    for name in forbidden_names:
        n = (name or "").strip()
        if len(n) >= 2:
            out = out.replace(n, "某学生")
    return out


def _map_subj_prefix(subject: str) -> str:
    mapping = {
        "物理": "phys",
        "数学": "math",
        "化学": "chem",
        "生物": "bio",
        "英语": "eng",
        "语文": "chn",
        "政治": "pol",
    }
    for k, v in mapping.items():
        if k in (subject or ""):
            return v
    return "gen"


class PlaybookEngine:
    """
    L4 跨学生《共性问题与破局解法》自进化引擎 (CBR: Retrieve -> Reuse -> Revise -> Retain)：
      1. 主动检索（按知识点/错因症状检索，或拍一张新题图以图搜库）
      2. 每日复盘时自动匹配推送历史有效讲法
      3. 归档时脱敏蒸馏新问题卡，或识别同源老问题追加‘解法 v2/v3’（一坑多治，越教越厚）
      4. 从 plan_v0 历史归档总文档一键冷启动团队核心方法论卡片
    """

    def __init__(self, store: PlaybookStore, llm: Optional[ZhipuTutorLLM] = None) -> None:
        self.store = store
        self.llm = llm

    def _embed_one(self, text: str) -> Optional[list[float]]:
        if self.llm is None:
            return None
        try:
            vecs = self.llm.embed_texts([text])
            return vecs[0] if vecs else None
        except Exception:
            return None

    def search(
        self,
        query: str,
        subject: Optional[str] = None,
        top_k: int = 3,
        min_score: float = 0.24,
    ) -> list[PlaybookMatchHit]:
        q_vec = self._embed_one(query)
        return self.store.hybrid_search(
            query_text=query,
            query_embedding=q_vec,
            subject_hint=subject,
            top_k=top_k,
            min_score=min_score,
        )

    def search_by_image(self, image_path: Path, top_k: int = 3) -> tuple[str, list[PlaybookMatchHit]]:
        """以图搜教研库：上传一道新题图/错题图 -> glm-4.6v 提取考查模型与易错特征 -> 混合检索匹配历史破局卡"""
        if self.llm is None:
            raise RuntimeError("以图搜库需要配置智谱多模态 API。")
        sys_p = "你是高三理科教研检索助手。请用 100 字以内提炼图中题目的【所属学科、核心知识点实体、解题模型与学生最易卡住的第一步】。"
        feature_text, _ = self.llm.chat_vision(
            system_prompt=sys_p,
            user_prompt="请提取这道题的学科、关键实体名词与常见卡点特征用于检索共性问题库：",
            image_paths=[image_path],
            temperature=0.1,
            max_tokens=400,
            enable_thinking=False,
        )
        hits = self.search(feature_text, top_k=top_k, min_score=0.20)
        return feature_text, hits

    def match_for_mistakes(
        self,
        mistakes: list[MistakeDiagnosisItem],
        top_k_per_item: int = 1,
    ) -> list[PlaybookMatchHit]:
        """针对学生今日暴露的多条错题诊断，批量去共性问题库匹配历史妙招（去重返回）"""
        seen_ids: set[str] = set()
        results: list[PlaybookMatchHit] = []
        for m in mistakes:
            q = f"{m.subject} {m.topic_model} {m.specific_stuck_step}"
            hits = self.search(q, subject=m.subject, top_k=top_k_per_item, min_score=0.30)
            for h in hits:
                if h.card.card_id not in seen_ids:
                    seen_ids.add(h.card.card_id)
                    results.append(h)
        return results

    def distill_mistake_item(
        self,
        mistake: MistakeDiagnosisItem,
        forbidden_names: Optional[list[str]] = None,
        teacher_override_solution: str = "",
        applicable_tier_hint: str = "",
        source_date: str = "",
    ) -> DistillOutcome:
        """
        将单条有共性价值的答疑错题脱敏蒸馏入库（CBR Retain & Revise）：
        - 先检索 Top-3 候选同源卡片；
        - 调用大模型判断是【全新共性问题】、【同源老问题的差异化新解法 (追加 v2/v3)】还是【已有解法的再次命中验证】！
        """
        forbidden = forbidden_names or []
        now_date = source_date or datetime.now().strftime("%Y-%m-%d")
        effective_method = teacher_override_solution.strip() or mistake.teacher_method_used.strip()

        query_sig = f"{mistake.subject} {mistake.topic_model} {mistake.specific_stuck_step}"
        candidates = self.search(query_sig, subject=mistake.subject, top_k=3, min_score=0.25)

        if self.llm is None:
            # 离线确定性模式（供无网单测使用）
            return self._distill_deterministic(
                mistake=mistake,
                candidates=candidates,
                effective_method=effective_method,
                applicable_tier_hint=applicable_tier_hint,
                forbidden=forbidden,
                now_date=now_date,
            )

        cand_summary = json.dumps(
            [
                {
                    "card_id": h.card.card_id,
                    "subject": h.card.subject,
                    "title": h.card.title,
                    "high_level_concept": h.card.high_level_concept,
                    "typical_symptom": h.card.typical_symptom,
                    "existing_solutions": [
                        {"version": s.version, "method_title": s.method_title, "steps": s.teaching_steps}
                        for s in h.card.solutions
                    ],
                }
                for h in candidates
            ],
            ensure_ascii=False,
            indent=2,
        )

        sys_p = (
            "你是高三名师工作室的教研资产蒸馏专家。请将本次个体答疑卡点【彻底脱敏（严禁出现任何学生姓名）】后，"
            "与现有《共性问题库》中的候选卡片对比，执行 CBR 案例演化决策：\n"
            "1. `decision` 只能取以下三者之一：\n"
            "   - `new_card`：候选库中没有本质相同的卡点问题，需新建一张共性问题卡（生成解法 v1）；\n"
            "   - `new_solution_branch`：与某张候选卡属于**同一个本质卡点**，但本次老师采用了**明显不同的破局切入角度/类比/计算招式，或针对不同基础段学生的差异化讲法**，应作为新分支（如 v2）追加到该卡下（一坑多治）；\n"
            "   - `hit_existing`：与某张候选卡本质相同，且本次讲法与该卡现有某条解法核心一致，仅需累加实战命中次数。\n"
            "2. 提取 3~6 个具体的 `low_level_entities`（公式、化学物种、题型特征词）和 1 个精炼的 `high_level_concept`（高阶解题思维模型）。\n\n"
            "严格输出如下 JSON：\n"
            "{\n"
            '  "decision": "new_card | new_solution_branch | hit_existing",\n'
            '  "matched_card_id": "若非 new_card 则填命中的 card_id，否则填 null",\n'
            '  "matched_solution_version": "仅当 hit_existing 时填命中的 v1/v2，否则 null",\n'
            '  "title": "脱敏共性问题短标题（18字内）",\n'
            '  "high_level_concept": "高阶解题思维模型名称",\n'
            '  "low_level_entities": ["实体1", "实体2", "实体3"],\n'
            '  "typical_symptom": "脱敏后的学生普遍卡点表象描述",\n'
            '  "root_cause_diagnosis": "深层认知根因",\n'
            '  "solution": {\n'
            '    "method_title": "破局招式短名称",\n'
            '    "applicable_student_tier": "适用分数段与学生特征",\n'
            '    "teaching_steps": "清晰可复用的分步讲法与追问话术",\n'
            '    "verification_action": "隔天检验真懂的落地动作"\n'
            "  }\n"
            "}"
        )
        user_p = (
            f"## 待蒸馏个体答疑卡点\n"
            f"- 学科：{mistake.subject}（难度：{mistake.difficulty.value}，错因：{mistake.error_category.value}）\n"
            f"- 知识点/模型：{mistake.topic_model}\n"
            f"- 具体卡点步骤：{_scrub_privacy_names(mistake.specific_stuck_step, forbidden)}\n"
            f"- 本次有效破局讲法：{_scrub_privacy_names(effective_method, forbidden)}\n"
            f"- 补充适用人群说明：{applicable_tier_hint or '默认中档及基础巩固段'}\n\n"
            f"## 现有问题库 Top-3 候选卡片\n{cand_summary}"
        )

        try:
            raw_resp, _ = self.llm.chat_text(sys_p, user_p, temperature=0.2, enable_thinking=False)
            parsed = extract_json_object(raw_resp)
        except Exception:
            return self._distill_deterministic(
                mistake=mistake,
                candidates=candidates,
                effective_method=effective_method,
                applicable_tier_hint=applicable_tier_hint,
                forbidden=forbidden,
                now_date=now_date,
            )
        decision = str(parsed.get("decision", "new_card"))
        matched_cid = parsed.get("matched_card_id")
        sol_raw = parsed.get("solution") or {}

        if decision in ("new_solution_branch", "hit_existing") and matched_cid:
            existing_card = self.store.get_card(str(matched_cid))
            if existing_card is not None:
                existing_card.total_hits += 1
                for ent in parsed.get("low_level_entities", []):
                    e_clean = str(ent).strip()
                    if e_clean and e_clean not in existing_card.low_level_entities:
                        existing_card.low_level_entities.append(e_clean)

                if decision == "hit_existing":
                    ver_hit = str(parsed.get("matched_solution_version") or "v1")
                    for s in existing_card.solutions:
                        if s.version == ver_hit:
                            s.hit_count += 1
                            break
                    emb = self._embed_one(self.store.build_embedding_text(existing_card))
                    self.store.upsert_card(existing_card, embedding=emb)
                    return DistillOutcome(
                        action="incremented_existing_hit",
                        card_id=existing_card.card_id,
                        card_title=existing_card.title,
                        solution_version=ver_hit,
                        summary=f"命中既有共性卡 `{existing_card.card_id}`，解法 `{ver_hit}` 实战复用次数 +1（累计 {existing_card.total_hits} 次）",
                    )

                # 追加一坑多治新解法分支 v{N+1}
                next_ver = f"v{len(existing_card.solutions) + 1}"
                new_branch = SolutionBranch(
                    version=next_ver,
                    method_title=_scrub_privacy_names(str(sol_raw.get("method_title", "进阶破局讲法")), forbidden),
                    applicable_student_tier=applicable_tier_hint or str(sol_raw.get("applicable_student_tier", "差异化适用")),
                    teaching_steps=_scrub_privacy_names(str(sol_raw.get("teaching_steps", effective_method)), forbidden),
                    verification_action=_scrub_privacy_names(str(sol_raw.get("verification_action", "")), forbidden),
                    hit_count=1,
                    created_at=now_date,
                    anonymized_source=f"实战答疑演化 ({now_date})",
                )
                existing_card.solutions.append(new_branch)
                emb = self._embed_one(self.store.build_embedding_text(existing_card))
                self.store.upsert_card(existing_card, embedding=emb)
                return DistillOutcome(
                    action="appended_new_solution_branch",
                    card_id=existing_card.card_id,
                    card_title=existing_card.title,
                    solution_version=next_ver,
                    summary=f"同源问题进化！已在 `{existing_card.card_id}`《{existing_card.title}》下追加新解法 `{next_ver}：{new_branch.method_title}`",
                )

        # 创建全新共性问题卡
        prefix = _map_subj_prefix(mistake.subject)
        short_hash = hashlib.md5(f"{mistake.subject}:{parsed.get('title', mistake.topic_model)}".encode("utf-8")).hexdigest()[:6]
        new_id = f"pb_{prefix}_{short_hash}"

        v1_branch = SolutionBranch(
            version="v1",
            method_title=_scrub_privacy_names(str(sol_raw.get("method_title", f"{mistake.topic_model}破局法")), forbidden),
            applicable_student_tier=applicable_tier_hint or str(sol_raw.get("applicable_student_tier", "通用基础与中档段")),
            teaching_steps=_scrub_privacy_names(str(sol_raw.get("teaching_steps", effective_method)), forbidden),
            verification_action=_scrub_privacy_names(str(sol_raw.get("verification_action", mistake.student_mastery_verdict)), forbidden),
            hit_count=1,
            created_at=now_date,
            anonymized_source=f"日常答疑脱敏蒸馏 ({now_date})",
        )
        new_card = PlaybookProblemCard(
            card_id=new_id,
            subject=mistake.subject,
            title=_scrub_privacy_names(str(parsed.get("title", mistake.topic_model)), forbidden),
            low_level_entities=[str(x).strip() for x in parsed.get("low_level_entities", []) if str(x).strip()],
            high_level_concept=_scrub_privacy_names(str(parsed.get("high_level_concept", mistake.topic_model)), forbidden),
            error_category=mistake.error_category,
            difficulty_tier=mistake.difficulty,
            typical_symptom=_scrub_privacy_names(str(parsed.get("typical_symptom", mistake.specific_stuck_step)), forbidden),
            root_cause_diagnosis=_scrub_privacy_names(str(parsed.get("root_cause_diagnosis", "")), forbidden),
            solutions=[v1_branch],
            total_hits=1,
        )
        emb = self._embed_one(self.store.build_embedding_text(new_card))
        self.store.upsert_card(new_card, embedding=emb)
        return DistillOutcome(
            action="created_new_card",
            card_id=new_card.card_id,
            card_title=new_card.title,
            solution_version="v1",
            summary=f"新建共性问题卡 `{new_card.card_id}`《{new_card.title}》（收录首发解法 `v1：{v1_branch.method_title}`）",
        )

    def _distill_deterministic(
        self,
        mistake: MistakeDiagnosisItem,
        candidates: list[PlaybookMatchHit],
        effective_method: str,
        applicable_tier_hint: str,
        forbidden: list[str],
        now_date: str,
    ) -> DistillOutcome:
        """无网络单测环境下的确定性同源合并与分支追加逻辑"""
        top_hit = candidates[0] if (candidates and candidates[0].hybrid_score >= 0.48) else None
        clean_method = _scrub_privacy_names(effective_method, forbidden)

        if top_hit is not None:
            card = top_hit.card
            card.total_hits += 1
            for s in card.solutions:
                if clean_method[:16] in s.teaching_steps or s.teaching_steps[:16] in clean_method:
                    s.hit_count += 1
                    self.store.upsert_card(card)
                    return DistillOutcome(
                        action="incremented_existing_hit",
                        card_id=card.card_id,
                        card_title=card.title,
                        solution_version=s.version,
                        summary=f"命中既有解法 {s.version}",
                    )
            next_v = f"v{len(card.solutions) + 1}"
            card.solutions.append(
                SolutionBranch(
                    version=next_v,
                    method_title=f"差异化破局方案 {next_v}",
                    applicable_student_tier=applicable_tier_hint or "差异化学生群体",
                    teaching_steps=clean_method,
                    created_at=now_date,
                )
            )
            self.store.upsert_card(card)
            return DistillOutcome(
                action="appended_new_solution_branch",
                card_id=card.card_id,
                card_title=card.title,
                solution_version=next_v,
                summary=f"已追加新解法 {next_v}",
            )

        prefix = _map_subj_prefix(mistake.subject)
        cid = f"pb_{prefix}_" + hashlib.md5(mistake.topic_model.encode("utf-8")).hexdigest()[:6]
        tokens = [t for t in re.split(r"[·、，,\s（）()]+", mistake.topic_model) if len(t) >= 2]
        new_card = PlaybookProblemCard(
            card_id=cid,
            subject=mistake.subject,
            title=_scrub_privacy_names(mistake.topic_model, forbidden),
            low_level_entities=tokens,
            high_level_concept=mistake.error_category.value,
            error_category=mistake.error_category,
            difficulty_tier=mistake.difficulty,
            typical_symptom=_scrub_privacy_names(mistake.specific_stuck_step, forbidden),
            solutions=[
                SolutionBranch(
                    version="v1",
                    method_title=f"{mistake.topic_model}标准拆解法",
                    applicable_student_tier=applicable_tier_hint or "通用",
                    teaching_steps=clean_method,
                    created_at=now_date,
                )
            ],
        )
        self.store.upsert_card(new_card)
        return DistillOutcome(
            action="created_new_card",
            card_id=new_card.card_id,
            card_title=new_card.title,
            solution_version="v1",
            summary=f"新建卡片 {cid}",
        )

    def distill_from_daily_report(
        self,
        report: DailyReviewReport,
        extra_forbidden_names: Optional[list[str]] = None,
        selected_indices: Optional[list[int]] = None,
    ) -> list[DistillOutcome]:
        """将某位学生已确认的每日复盘报告中的代表性错题批量脱敏蒸馏至共性教研库"""
        forbidden = [report.student_name] + (extra_forbidden_names or [])
        outcomes: list[DistillOutcome] = []
        for idx, m in enumerate(report.mistake_diagnoses):
            if selected_indices is not None and idx not in selected_indices:
                continue
            out = self.distill_mistake_item(
                mistake=m,
                forbidden_names=forbidden,
                source_date=report.teaching_date,
            )
            outcomes.append(out)
        return outcomes

    def seed_core_methodology_from_plan_v0(self) -> list[PlaybookProblemCard]:
        """
        将 plan_v0 中五份总文档（含三位历史归档生）沉淀的团队独家高三伴学破局 SOP 一键冷启动入库并向量化！
        """
        now_d = datetime.now().strftime("%Y-%m-%d")
        seed_cards = [
            PlaybookProblemCard(
                card_id="pb_phys_sop001",
                subject="物理",
                title="物理大题不会启动、看不懂复杂过程怎么列原始方程",
                low_level_entities=["原始方程", "物理过程拆分", "研究对象", "受力分析", "临界条件", "牛顿运动定律"],
                high_level_concept="物理四步过程翻译与原始方程SOP",
                error_category=ErrorCategory.MODELING_STARTUP,
                difficulty_tier=DifficultyTier.MEDIUM,
                typical_symptom="上课听老师讲能跟上，自己做题面对复杂物理情境大脑空白，不知道第一步选谁做研究对象、不知道怎么把文字条件翻译成原始物理方程。",
                root_cause_diagnosis="把背二级结论当成学物理，缺少‘文字条件->物理过程示意图->分阶段原始方程’的程序化启动脚手架。",
                solutions=[
                    SolutionBranch(
                        version="v1",
                        method_title="翻译条件-画过程图-列原始方程四步SOP + 合书A4纸闪回法",
                        applicable_student_tier="物理40~68分基础薄弱、大题启动困难的高二/高三学生",
                        teaching_steps=(
                            "1. 输入端先看《教材帮》基础概念与公式适用条件，随后**合上书在空白A4纸上自问自答闪回**（讲了什么？核心公式哪几个？什么条件下能用？第一步先看什么？）；\n"
                            "2. 解题严格执行四步手部SOP：①圈出题干临界词翻译成物理量 -> ②画简图拆分运动阶段与研究对象 -> ③只列课本最根本的原始方程（不强凑二级结论） -> ④联立求解；\n"
                            "3. 提问规范：允许不完整，拍图+标出自己卡在哪一句话或哪一个过程，对比老师为什么选该模型。"
                        ),
                        verification_action="合上解析，在空白纸上只画过程草图并独立默写出前两步原始方程（不求算完最终数，先验启动列式）。",
                        hit_count=3,
                        created_at=now_d,
                        anonymized_source="plan_v0 团队归档总纲SOP提炼",
                    )
                ],
                total_hits=3,
            ),
            PlaybookProblemCard(
                card_id="pb_math_sop001",
                subject="数学",
                title="数学平时会做考试总丢分（假性粗心、步骤跳步与卡题超时）",
                low_level_entities=["计算出错", "漏看条件", "定义域", "分类讨论", "草稿纸分区", "正负号", "时间分配"],
                high_level_concept="数学错题四分流与草稿纸分区防失误SOP",
                error_category=ErrorCategory.PROCEDURAL_SPECIFIC,
                difficulty_tier=DifficultyTier.MEDIUM,
                typical_symptom="学生总把丢分笼统归咎于‘粗心’或‘考试状态不好’，表现为移项正负号抄错、漏定义域、联立化简卡死、一道题死磕太久挤占后面基础题时间。",
                root_cause_diagnosis="程序性动作未自动化，概念边界模糊伪装成计算粗心，草稿纸混乱导致跳步心算出错且缺乏固定复查清单。",
                solutions=[
                    SolutionBranch(
                        version="v1",
                        method_title="禁写粗心·错题四分流法 + 草稿纸分区尺子对齐SOP",
                        applicable_student_tier="数学60~105分非知识性失分多、大题发挥不稳定的学生",
                        teaching_steps=(
                            "1. **严禁在改错本只写‘粗心’二字**！强制按四类分流定位第一个出错步骤：①概念公式遗忘（只补条件配小例）；②审题或计算失误（在原卷红笔圈出**第一个出错步骤**如漏定义域/移项变号错，蓝笔写一条下次检查动作）；③真正不会启动（双向奔赴：从条件和设问两头凑）；④超当前能力难题（果断战略留后）；\n"
                            "2. **手部硬动作**：审题圈关键条件；草稿纸折叠分区按题号对齐书写，减少心算跳步；\n"
                            "3. **专项建立‘粗心易错页’**：每周固定回顾正负号、开闭区间、斜率不存在等高频坑点。"
                        ),
                        verification_action="挑3道同类型中档大题限时完成，连同分区草稿纸一并拍照发群检查书写规范与第一步圈画痕迹。",
                        hit_count=4,
                        created_at=now_d,
                        anonymized_source="plan_v0 团队归档总纲SOP提炼",
                    )
                ],
                total_hits=4,
            ),
            PlaybookProblemCard(
                card_id="pb_eng_sop001",
                subject="英语",
                title="英语只刷题打卡不消化：语法填空靠语感、阅读定位偏差",
                low_level_entities=["语法填空", "阅读理解定位", "长难句", "非谓语动词", "时态语态", "同义替换"],
                high_level_concept="语法填空有顺序判断SOP与结构化证据阅读法",
                error_category=ErrorCategory.PROCEDURAL_SPECIFIC,
                difficulty_tier=DifficultyTier.MEDIUM,
                typical_symptom="每天背单词打卡、刷阅读篇数不少，但放进文章里仍读不懂长难句；语法填空全凭语感乱填动词形式；阅读二选一主观脑补想太多。",
                root_cause_diagnosis="输入未转化为结构化判断流程，缺少对句法成分（谓语vs非谓语）的按序排查及原文同义证据核对。",
                solutions=[
                    SolutionBranch(
                        version="v1",
                        method_title="语填四步有顺序判断法 + 阅读原文同义证据锚定SOP",
                        applicable_student_tier="英语85~125分需突破准确率瓶颈与稳定性的学生",
                        teaching_steps=(
                            "1. **语法填空戒掉语感，按固定顺序判**：①先看空格在句中充当什么成分；②有提示词先判词性转换，若为动词，**先找句中是否缺谓语**（缺谓语查时态/语态/主谓一致，已有谓语则判 to do/doing/done 非谓语）；③无提示词按句式与逻辑查连词、冠词、介词；\n"
                            "2. **阅读理解**：读设问 -> 定位原文对应句 -> 核对正确选项同义替换，并明确说出**错项到底篡改了原文哪个范围词或逻辑关系**。"
                        ),
                        verification_action="每周3篇语填限时训练，错题必须在旁边标出‘谓语/非谓语判断链条’而非仅抄答案。",
                        hit_count=3,
                        created_at=now_d,
                        anonymized_source="plan_v0 团队归档总纲SOP提炼",
                    )
                ],
                total_hits=3,
            ),
            PlaybookProblemCard(
                card_id="pb_gen_habit001",
                subject="全科习惯与心态",
                title="任务贪多熬夜透支、因同辈比较焦虑内耗导致白天走神恶性循环",
                low_level_entities=["熬夜刷题", "注意力走神", "同辈比较焦虑", "任务做不完", "番茄钟", "睡眠不足"],
                high_level_concept="心脑系统（事实-感受-下一步三分离）与少而精减法复盘",
                error_category=ErrorCategory.HABIT_METACOGNITIVE,
                difficulty_tier=DifficultyTier.BASIC,
                typical_symptom="把做题数量当成努力成果，每天排满任务做不完就熬夜到零点以后硬撑，导致次日课堂走神、计算频频低级失误；看到同学进步或单日没学好就自我怀疑甚至摆烂断层。",
                root_cause_diagnosis="缺乏任务优先级减法思维，且将客观失分事实与自我否定情绪混为一谈，用睡眠透支制造虚假勤奋感。",
                solutions=[
                    SolutionBranch(
                        version="v1",
                        method_title="23:30睡眠红线减法管控 + 事实/感受/下一步三分离 + 番茄钟",
                        applicable_student_tier="全学段高压力、易走神或熬夜低效努力型学生",
                        teaching_steps=(
                            "1. **强制做减法与睡眠红线**：明确‘不是所有事都要今天做完，优先做对提分最有帮助的1~3件事’，划定晚间停止答疑与入睡硬红线，严禁深夜刷新题补白天效率；\n"
                            "2. **心脑解耦（事实-感受-下一步三分离）**：引导学生把‘我脑子笨/赶不上了’拆成：①事实（哪道题哪一步卡住）；②感受（允许失落着急）；③下一步可执行最小动作（先完成再完美，杜绝单日断层）；\n"
                            "3. **专注力训练**：启用 25min+5min 番茄钟，单时段只做单科一事，杂念随手记纸上不跟着想。"
                        ),
                        verification_action="每晚5分钟输出 GOOD & BAD 觉察复盘，只定次日最重要的 1~3 个量化小目标并按时熄灯打卡。",
                        hit_count=5,
                        created_at=now_d,
                        anonymized_source="plan_v0 团队归档总纲SOP提炼",
                    )
                ],
                total_hits=5,
            ),
        ]

        texts_to_embed = [self.store.build_embedding_text(c) for c in seed_cards]
        vectors: list[list[float]] = []
        if self.llm is not None:
            try:
                vectors = self.llm.embed_texts(texts_to_embed)
            except Exception:
                vectors = []

        for idx, card in enumerate(seed_cards):
            existing = self.store.get_card(card.card_id)
            if existing is not None:
                continue
            emb = vectors[idx] if idx < len(vectors) else None
            self.store.upsert_card(card, embedding=emb)

        return seed_cards
