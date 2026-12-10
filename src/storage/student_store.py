from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

from src.models.student_schema import (
    ConceptMasteryNode,
    CorrectionRule,
    DailyReviewReport,
    StudentProfile,
    StudentStatus,
)

ARCHIVE_TRACKED_FILES = (
    "profile.json",
    "master_plan_current.md",
    "concept_graph.json",
    "corrections.json",
    "corrections.md",
)


def _clean_latex_markdown_block(raw: str) -> str:
    """将 JSON 中可能残留的转义 \\n 与 \\textbf{} 规范化为标准多行 Markdown + LaTeX"""
    import re as _re

    s = (raw or "").replace("\\n", "\n")
    s = _re.sub(r"\\textbf\{([^{}]*)\}", r"**\1**", s)
    return s.strip()


def render_daily_report_markdown(report: DailyReviewReport) -> str:
    """将结构化每日复盘报告渲染为老师可读性极佳的本地 Markdown 档案（含 LaTeX 公式与学生端底稿）"""
    lines: list[str] = [
        f"# {report.student_name} · 每日伴学复盘与明日规划 ({report.teaching_date})",
        "",
        f"- **报告状态**：`{report.status}` ｜ **采集周期**：`{report.time_window_label}` ｜ **诊断模型**：`{report.model_used}`",
        "",
        "---",
        "",
        "## 一、 今日答疑与学习轨迹（L1 证据链）",
    ]
    for item in report.today_objective_timeline:
        lines.append(f"- {item}")

    lines += ["", "## 二、 核心卡点与错因深挖（L2 四分流诊断，严禁笼统写粗心）"]
    if not report.mistake_diagnoses:
        lines.append("- 今日以进度打卡/常规跟进为主，无新增典型错题卡点。")
    for idx, m in enumerate(report.mistake_diagnoses, 1):
        ev = f" （证据：{', '.join(m.evidence_pages)}）" if m.evidence_pages else ""
        lines.extend(
            [
                f"### {idx}. 【{m.subject} · {m.difficulty.value}】{m.topic_model}{ev}",
                f"- **错因分类**：`{m.error_category.value}`",
                f"- **最先卡住/出错步骤**：{m.specific_stuck_step}",
                f"- **老师破局讲法**：{m.teacher_method_used}",
                f"- **掌握度研判**：{m.student_mastery_verdict}",
                "",
            ]
        )

    if report.matched_playbook_tips:
        lines += ["## 💡 命中《跨学生共性问题与破局解法库》智能推送"]
        for tip in report.matched_playbook_tips:
            lines.extend(
                [
                    f"- **【{tip.get('card_id', '')} · {tip.get('title', '')}】**（综合匹配度：`{tip.get('score', '')}` ｜ {tip.get('match_reason', '')}）",
                    f"  - **推荐复用破局招式**：{tip.get('recommended_solutions', '')}",
                ]
            )
        lines.append("")

    lines += ["## 三、 GOOD & BAD 觉察复盘"]
    lines.append("- **🌟 GOOD（今日正反馈与做对的动作）**：")
    for g in report.good_and_bad_summary.get("good", []):
        lines.append(f"  - {g}")
    lines.append("- **⚠️ BAD（今日暴露风险与习惯/节奏问题）**：")
    for b in report.good_and_bad_summary.get("bad", []):
        lines.append(f"  - {b}")

    ga = report.goal_alignment
    lines += [
        "",
        f"## 四、 对照《精准提分规划总文档》对齐评估（L3 状态：【{ga.alignment_status.value}】）",
        f"- **难度与目标分数段匹配度**：{ga.difficulty_distribution_comment}",
        f"- **总纲 SOP 落实度对照**：{ga.master_plan_comparison}",
    ]
    if ga.drift_warning:
        lines.append(f"- **🚨 偏航预警**：{ga.drift_warning}")
    lines.append(f"- **长期总规划微调建议**：{ga.master_plan_tweak_suggestion}")

    lines += ["", "## 五、 明日核心推进规划（聚焦 1~3 件最高性价比任务）"]
    for idx, task in enumerate(report.tomorrow_top_tasks, 1):
        lines.append(f"{idx}. {task}")

    if report.variant_problems:
        lines += ["", "## 六、 AI 同模型变式巩固题（经独立 Verifier 推理验算）"]
        for idx, vp in enumerate(report.variant_problems, 1):
            badge = "✅ 独立验算通过" if vp.verified_passed else "⚠️ 待人工复核"
            lines.extend(
                [
                    f"### 变式题 {idx}：【{vp.subject} · {vp.difficulty.value}】{vp.target_topic} （{badge}）",
                    f"> 针对原卡点：{vp.source_mistake_ref}",
                    "",
                    "**【题干】**",
                    _clean_latex_markdown_block(vp.question_latex),
                    "",
                    "**【标准分步解答与答案】**",
                    _clean_latex_markdown_block(vp.solution_steps_latex),
                    "",
                    f"*验算备注：{vp.verifier_notes}*",
                    "",
                ]
            )

    lines += [
        "---",
        "",
        "## 七、 发给学生的明日导学底稿（可直接复制微调发至企微群）",
        "",
        "```text",
        report.student_facing_message_draft.strip(),
        "```",
        "",
    ]
    return "\n".join(lines)


class StudentStore:
    """
    混合存储管理器（SQLite 索引库 + 本地透明可读 Markdown/JSON 档案夹）：
    - 锁定《精准提分规划总文档》v1.0 原始基线，同时维护可微调的 master_plan_current.md
    - L2 动态薄弱知识图谱增量合并（Incremental Merge）
    - 永久纠偏规则层（Correction Layer）
    - 借鉴 ex-skill 的档案版本快照与一键回滚（Snapshot & Rollback）
    """

    def __init__(self, data_root: Path) -> None:
        self.data_root = data_root
        self.students_dir = data_root / "students"
        self.db_path = data_root / "tutor_workspace.db"
        self.students_dir.mkdir(parents=True, exist_ok=True)
        self._init_sqlite()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_sqlite(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS students (
                    slug TEXT PRIMARY KEY,
                    student_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    region_subjects TEXT,
                    chat_group_name TEXT,
                    baseline_total_score REAL,
                    short_term_target_score REAL,
                    long_term_target_score REAL,
                    current_plan_version TEXT,
                    profile_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS exam_milestones (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_slug TEXT NOT NULL,
                    exam_date TEXT NOT NULL,
                    exam_name TEXT NOT NULL,
                    total_score REAL NOT NULL,
                    subject_scores_json TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_reports (
                    report_id TEXT PRIMARY KEY,
                    student_slug TEXT NOT NULL,
                    teaching_date TEXT NOT NULL,
                    status TEXT NOT NULL,
                    alignment_status TEXT,
                    report_json TEXT NOT NULL,
                    markdown_path TEXT,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def student_folder(self, slug: str) -> Path:
        folder = self.students_dir / slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "reports").mkdir(exist_ok=True)
        (folder / "snapshots").mkdir(exist_ok=True)
        return folder

    def upsert_student(
        self,
        profile: StudentProfile,
        master_plan_markdown: Optional[str] = None,
        lock_as_v1_baseline: bool = False,
    ) -> Path:
        folder = self.student_folder(profile.slug)
        profile_path = folder / "profile.json"
        profile_path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")

        if master_plan_markdown is not None:
            v1_path = folder / "master_plan_v1_0.md"
            cur_path = folder / "master_plan_current.md"
            # v1.0 原始基线一旦锁定永不覆盖（除非显式首次导入且不存在）
            if lock_as_v1_baseline and not v1_path.exists():
                v1_path.write_text(master_plan_markdown, encoding="utf-8")
            if not cur_path.exists() or lock_as_v1_baseline:
                cur_path.write_text(master_plan_markdown, encoding="utf-8")

        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO students (
                    slug, student_name, status, region_subjects, chat_group_name,
                    baseline_total_score, short_term_target_score, long_term_target_score,
                    current_plan_version, profile_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    student_name=excluded.student_name,
                    status=excluded.status,
                    region_subjects=excluded.region_subjects,
                    chat_group_name=excluded.chat_group_name,
                    baseline_total_score=excluded.baseline_total_score,
                    short_term_target_score=excluded.short_term_target_score,
                    long_term_target_score=excluded.long_term_target_score,
                    current_plan_version=excluded.current_plan_version,
                    profile_json=excluded.profile_json,
                    updated_at=excluded.updated_at
                """,
                (
                    profile.slug,
                    profile.student_name,
                    profile.status.value,
                    profile.region_subjects,
                    profile.chat_group_name,
                    profile.baseline_total_score,
                    profile.short_term_target_score,
                    profile.long_term_target_score,
                    profile.current_plan_version,
                    profile.model_dump_json(),
                    now_iso,
                ),
            )
        return folder

    def get_student(self, slug_or_name: str) -> Optional[StudentProfile]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT profile_json FROM students WHERE slug = ? OR student_name = ? LIMIT 1",
                (slug_or_name, slug_or_name),
            ).fetchone()
        if not row:
            return None
        return StudentProfile.model_validate_json(row["profile_json"])

    def list_students(self, status: Optional[StudentStatus] = None) -> list[StudentProfile]:
        query = "SELECT profile_json FROM students"
        params: tuple = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status.value,)
        query += " ORDER BY status ASC, student_name ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [StudentProfile.model_validate_json(r["profile_json"]) for r in rows]

    def get_master_plans(self, slug: str) -> tuple[str, str]:
        """返回 (v1.0 原始锁定基线全文, 当前执行版 v1.x 全文)"""
        folder = self.student_folder(slug)
        v1 = (folder / "master_plan_v1_0.md").read_text(encoding="utf-8") if (folder / "master_plan_v1_0.md").exists() else ""
        cur = (folder / "master_plan_current.md").read_text(encoding="utf-8") if (folder / "master_plan_current.md").exists() else v1
        return v1, cur

    def update_master_plan_revision(self, slug: str, new_markdown: str, revision_note: str) -> str:
        """在保留 v1.0 基线不变的前提下演进更新当前总规划版本（如 v1.0 -> v1.1），并自动留存快照"""
        profile = self.get_student(slug)
        if not profile:
            raise ValueError(f"找不到学生档案: {slug}")
        self.create_snapshot(slug, reason=f"before_plan_update_{profile.current_plan_version}")

        parts = profile.current_plan_version.lstrip("v").split(".")
        minor = int(parts[1]) + 1 if len(parts) > 1 and parts[1].isdigit() else 1
        new_ver = f"v{parts[0]}.{minor}"

        header_log = (
            f"> **[版本演进记录 {new_ver} @ {datetime.now().strftime('%Y-%m-%d %H:%M')}]**：{revision_note}\n\n"
        )
        folder = self.student_folder(slug)
        (folder / "master_plan_current.md").write_text(header_log + new_markdown, encoding="utf-8")

        profile.current_plan_version = new_ver
        self.upsert_student(profile)
        return new_ver

    # ---------------- L2 动态薄弱知识图谱（增量融合，不覆盖旧结论） ----------------
    def load_concept_graph(self, slug: str) -> list[ConceptMasteryNode]:
        p = self.student_folder(slug) / "concept_graph.json"
        if not p.exists():
            return []
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [ConceptMasteryNode.model_validate(item) for item in raw]

    def merge_concept_nodes(self, slug: str, incoming_nodes: list[ConceptMasteryNode]) -> list[ConceptMasteryNode]:
        """借鉴 ex-skill 增量融合原则：同学科同知识点自动累加频次与证据链，绝不丢失过往错因记录"""
        existing = self.load_concept_graph(slug)
        by_key: dict[str, ConceptMasteryNode] = {
            f"{n.subject.strip()}::{n.module_topic.strip()}": n for n in existing
        }

        for inc in incoming_nodes:
            key = f"{inc.subject.strip()}::{inc.module_topic.strip()}"
            if key in by_key:
                cur = by_key[key]
                cur.occurrence_count += 1
                if inc.specific_symptom and inc.specific_symptom not in cur.specific_symptom:
                    cur.specific_symptom = f"{cur.specific_symptom}；{inc.specific_symptom}"
                for ref in inc.evidence_refs:
                    if ref not in cur.evidence_refs:
                        cur.evidence_refs.append(ref)
                if inc.effective_teaching_hook:
                    cur.effective_teaching_hook = inc.effective_teaching_hook
                cur.mastery_status = inc.mastery_status or cur.mastery_status
                cur.last_seen_date = inc.last_seen_date or cur.last_seen_date
            else:
                if not inc.node_id:
                    inc.node_id = "node_" + hashlib.md5(key.encode("utf-8")).hexdigest()[:8]
                by_key[key] = inc

        merged = list(by_key.values())
        out_path = self.student_folder(slug) / "concept_graph.json"
        out_path.write_text(
            json.dumps([m.model_dump() for m in merged], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return merged

    # ---------------- 师机永久纠偏层（Correction Layer） ----------------
    def load_corrections(self, slug: str) -> list[CorrectionRule]:
        p = self.student_folder(slug) / "corrections.json"
        if not p.exists():
            return []
        raw = json.loads(p.read_text(encoding="utf-8"))
        return [CorrectionRule.model_validate(item) for item in raw]

    def add_correction_rule(self, slug: str, rule: CorrectionRule) -> list[CorrectionRule]:
        rules = self.load_corrections(slug)
        rules.append(rule)
        # 遵循 ex-skill 上限策略，最多保留最新 50 条高价值纠偏准则
        rules = rules[-50:]
        folder = self.student_folder(slug)
        (folder / "corrections.json").write_text(
            json.dumps([r.model_dump() for r in rules], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        md_lines = [f"# 师机商议永久纠偏层 ({slug})", ""]
        for r in rules:
            md_lines.append(
                f"- **[{r.created_at} | 场景：{r.scenario}]** 不应误判为「{r.wrong_assumption}」，真实准则为：「{r.correct_judgment}」"
            )
        (folder / "corrections.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return rules

    # ---------------- 每日复盘报告保存与确认归档 ----------------
    def save_daily_report(self, report: DailyReviewReport) -> Path:
        folder = self.student_folder(report.student_slug)
        reports_dir = folder / "reports"
        json_path = reports_dir / f"{report.teaching_date}.json"
        md_path = reports_dir / f"{report.teaching_date}_复盘与明日规划.md"

        json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        md_content = render_daily_report_markdown(report)
        md_path.write_text(md_content, encoding="utf-8")

        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO daily_reports (
                    report_id, student_slug, teaching_date, status,
                    alignment_status, report_json, markdown_path, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(report_id) DO UPDATE SET
                    status=excluded.status,
                    alignment_status=excluded.alignment_status,
                    report_json=excluded.report_json,
                    markdown_path=excluded.markdown_path,
                    updated_at=excluded.updated_at
                """,
                (
                    report.report_id,
                    report.student_slug,
                    report.teaching_date,
                    report.status,
                    report.goal_alignment.alignment_status.value,
                    report.model_dump_json(),
                    str(md_path),
                    now_iso,
                ),
            )
        return md_path

    def load_daily_report(self, slug: str, teaching_date: str) -> Optional[DailyReviewReport]:
        json_path = self.student_folder(slug) / "reports" / f"{teaching_date}.json"
        if not json_path.exists():
            return None
        return DailyReviewReport.model_validate_json(json_path.read_text(encoding="utf-8"))

    def record_exam_score(
        self,
        slug: str,
        exam_date: str,
        exam_name: str,
        total_score: float,
        subject_scores: Optional[dict[str, float]] = None,
        notes: str = "",
    ) -> None:
        """双轨制硬锚点：学校周测/月考真实总分录入校准"""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO exam_milestones (
                    student_slug, exam_date, exam_name, total_score, subject_scores_json, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slug,
                    exam_date,
                    exam_name,
                    total_score,
                    json.dumps(subject_scores or {}, ensure_ascii=False),
                    notes,
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )

    # ---------------- 档案历史版本快照与一键回滚（借鉴 ex-skill version_manager） ----------------
    def create_snapshot(self, slug: str, reason: str = "daily_archive") -> str:
        folder = self.student_folder(slug)
        snap_root = folder / "snapshots"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_reason = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in reason)[:32]
        snap_id = f"snap_{stamp}_{safe_reason}"
        dest = snap_root / snap_id
        dest.mkdir(parents=True, exist_ok=True)

        for fname in ARCHIVE_TRACKED_FILES:
            src = folder / fname
            if src.exists():
                shutil.copy2(src, dest / fname)
        return snap_id

    def list_snapshots(self, slug: str) -> list[dict[str, str]]:
        snap_root = self.student_folder(slug) / "snapshots"
        out: list[dict[str, str]] = []
        for d in sorted(snap_root.iterdir()):
            if d.is_dir():
                mtime = datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                out.append({"snapshot_id": d.name, "created_at": mtime, "path": str(d)})
        return out

    def rollback_to_snapshot(self, slug: str, snapshot_id: str) -> bool:
        folder = self.student_folder(slug)
        target_dir = folder / "snapshots" / snapshot_id
        if not target_dir.exists():
            return False

        # 回滚前先对当前态做保护备份
        self.create_snapshot(slug, reason="auto_before_rollback")
        for fname in ARCHIVE_TRACKED_FILES:
            src = target_dir / fname
            if src.exists():
                shutil.copy2(src, folder / fname)

        # 同步恢复 SQLite 中的 profile 索引
        prof_path = folder / "profile.json"
        if prof_path.exists():
            prof = StudentProfile.model_validate_json(prof_path.read_text(encoding="utf-8"))
            self.upsert_student(prof)
        return True
