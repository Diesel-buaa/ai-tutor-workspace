from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from dotenv import dotenv_values
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.agents.daily_review_agent import DailyReviewAgent
from src.agents.playbook_engine import PlaybookEngine, _map_subj_prefix, _scrub_privacy_names
from src.collectors.base_adapter import CollectorTarget
from src.collectors.ui_collector import WeChatUIAdapter, WeComUIAdapter, safe_folder_name
from src.collectors.win_ocr import compute_teaching_window
from src.llm.zhipu_client import ZhipuTutorLLM
from src.models.chat_schema import (
    DailyCollectionBatch,
    MessageType,
    QAEpisode,
    RawChatMessage,
    SenderRole,
    SourcePlatform,
)
from src.models.playbook_schema import PlaybookProblemCard, SolutionBranch
from src.models.student_schema import (
    DailyReviewReport,
    DifficultyTier,
    ErrorCategory,
    MistakeDiagnosisItem,
    StudentStatus,
)
from src.parsers.master_plan_parser import import_plan_directory, parse_master_plan_file
from src.parsers.session_slicer import SessionSlicer
from src.storage.playbook_store import PlaybookStore
from src.storage.student_store import StudentStore, render_daily_report_markdown
from src.web.scheduler_service import NightlySchedulerService, SchedulerConfig
from src.web.window_pin import APP_WINDOW_TITLE_KEYWORD, set_workspace_window_topmost

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
STATIC_DIR = PROJECT_ROOT / "src" / "web" / "static"
VENDOR_DIR = PROJECT_ROOT / "src" / "web" / "vendor" / "node_modules"


# ==================== Pydantic Request Schemas ====================


class StudentPatchRequest(BaseModel):
    chat_group_name: Optional[str] = None
    wechat_aliases: Optional[list[str]] = None
    teacher_aliases: Optional[list[str]] = None
    baseline_total_score: Optional[float] = None
    short_term_target_score: Optional[float] = None
    long_term_target_score: Optional[float] = None
    focus_subjects: Optional[list[str]] = None
    core_strategy: Optional[str] = None
    status: Optional[str] = None


class ExamRecordRequest(BaseModel):
    exam_date: str
    exam_name: str
    total_score: float
    subject_scores: dict[str, float] = Field(default_factory=dict)
    notes: str = ""


class MasterPlanUpdateRequest(BaseModel):
    new_markdown: str
    revision_note: str = "教师手动审阅修订总规划"


class RollbackRequest(BaseModel):
    snapshot_id: str


class CollectAnalyzeRequest(BaseModel):
    mode: str = "ui_collect"  # "ui_collect" | "existing_batch"
    platform: str = "wecom"  # "wecom" | "wechat"
    batch_filename: Optional[str] = None
    teaching_date: Optional[str] = None


class DiscussReportRequest(BaseModel):
    message: str


class UpdateDraftRequest(BaseModel):
    student_facing_message_draft: Optional[str] = None
    tomorrow_top_tasks: Optional[list[str]] = None


class ConfirmReportRequest(BaseModel):
    distill_to_playbook: bool = True
    apply_master_plan_note: Optional[str] = None
    selected_distill_indices: Optional[list[int]] = None


class PlaybookSearchRequest(BaseModel):
    query: str
    subject: Optional[str] = None
    top_k: int = 6


class PlaybookEvolveRequest(BaseModel):
    card_id: Optional[str] = None
    subject: str = "物理"
    title: str = ""
    high_level_concept: str = ""
    low_level_entities: list[str] = Field(default_factory=list)
    error_category: str = "解题模型不会启动"
    difficulty_tier: str = "中档"
    typical_symptom: str = ""
    root_cause_diagnosis: str = ""
    method_title: str
    applicable_student_tier: str = "中档及基础巩固段学生"
    teaching_steps: str
    verification_action: str = ""


class WindowPinRequest(BaseModel):
    pinned: bool


class SettingsUpdateRequest(BaseModel):
    zhipu_api_key: Optional[str] = None
    llm_base_url: str = "https://open.bigmodel.cn/api/paas/v4/"
    vlm_model_name: str = "glm-4.6v"
    reasoning_model_name: str = "glm-4.7"
    embedding_model_name: str = "embedding-3"


class BatchRunAllRequest(BaseModel):
    blocking: bool = False
    use_existing_batches: bool = False
    teaching_date: Optional[str] = None


# ==================== Helper Utilities ====================


def _mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return k[:2] + "****" + k[-2:]
    return f"{k[:6]}****{k[-4:]}"


def _resolve_evidence_screenshots(
    data_root: Path,
    student_name: str,
    teaching_date: str,
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """
    将报告中的 `[分屏#01]` ~ `[分屏#NN]` 自动映射到本地采集截屏 URL：
    1. 优先从 data/raw_dumps/ 中查找对应学生与教学日（或次日凌晨采集）的 batch JSON；
    2. 兜底扫描 data/media/<student_name>/<date>/ 目录下的最新一批 chat_page_*.png。
    """
    evidence_map: dict[str, str] = {}
    all_screenshots: list[dict[str, str]] = []

    next_day = ""
    try:
        dt = datetime.strptime(teaching_date, "%Y-%m-%d")
        next_day = (dt + timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        pass

    candidate_paths: list[Path] = []
    raw_dumps_dir = data_root / "raw_dumps"
    safe_stu = safe_folder_name(student_name)

    if raw_dumps_dir.exists():
        batch_files = sorted(
            raw_dumps_dir.glob(f"batch_{safe_stu}_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        preferred: Optional[Path] = None
        date_compact_a = teaching_date.replace("-", "")
        date_compact_b = next_day.replace("-", "") if next_day else ""
        for bf in batch_files:
            if date_compact_a in bf.name or (date_compact_b and date_compact_b in bf.name):
                preferred = bf
                break
        chosen = preferred or (batch_files[0] if batch_files else None)
        if chosen is not None:
            try:
                batch = DailyCollectionBatch.model_validate_json(chosen.read_text(encoding="utf-8"))
                for ep in batch.episodes:
                    for m in ep.messages:
                        if m.media_path:
                            mp = Path(m.media_path)
                            if not mp.is_absolute():
                                mp = (PROJECT_ROOT / mp).resolve()
                            if mp.exists():
                                candidate_paths.append(mp)
            except Exception:
                candidate_paths = []

    if not candidate_paths:
        media_stu_dir = data_root / "media" / safe_stu
        search_dirs = [media_stu_dir / d for d in (teaching_date, next_day) if d]
        for sdir in search_dirs:
            if sdir.exists():
                pages = sorted(sdir.glob("chat_page_*.png"))
                if pages:
                    # 取同批次前缀的最新一组（如 chat_page_011550_01..23.png）
                    groups: dict[str, list[Path]] = {}
                    for p in pages:
                        m = re.match(r"^(chat_page_\d+)_\d+\.png$", p.name)
                        prefix = m.group(1) if m else "default"
                        groups.setdefault(prefix, []).append(p)
                    latest_prefix = sorted(groups.keys())[-1]
                    candidate_paths = sorted(groups[latest_prefix])
                    break

    data_resolved = data_root.resolve()
    for idx, img_p in enumerate(candidate_paths, 1):
        resolved = img_p.resolve()
        try:
            rel_str = resolved.relative_to(data_resolved).as_posix()
        except ValueError:
            continue
        label = f"分屏#{idx:02d}"
        url = f"/api/media?path={rel_str}"
        evidence_map[label] = url
        evidence_map[f"#{idx:02d}"] = url
        all_screenshots.append(
            {
                "index": str(idx),
                "label": label,
                "filename": resolved.name,
                "url": url,
            }
        )

    return evidence_map, all_screenshots


def _coerce_difficulty_tier(val: str) -> DifficultyTier:
    for d in DifficultyTier:
        if d.value in (val or ""):
            return d
    return DifficultyTier.MEDIUM


def _coerce_error_category(val: str) -> ErrorCategory:
    for c in ErrorCategory:
        if c.value in (val or ""):
            return c
    return ErrorCategory.MODELING_STARTUP


# ==================== Application Factory ====================


def create_app(
    data_root: Optional[Path] = None,
    env_path: Optional[Path] = None,
    disable_llm: bool = False,
) -> FastAPI:
    active_data_root = (data_root or (PROJECT_ROOT / "data")).resolve()
    active_data_root.mkdir(parents=True, exist_ok=True)
    active_env_path = (env_path or (PROJECT_ROOT / ".env")).resolve()

    student_store = StudentStore(active_data_root)
    playbook_store = PlaybookStore(active_data_root)

    # 若默认生产库首次启动为空，优先导入本地 plan_v0，若不存在则自动加载 examples/sample_plans 开源脱敏示例
    if data_root is None and not student_store.list_students():
        plan_v0_dir = PROJECT_ROOT / "plan_v0"
        sample_dir = PROJECT_ROOT / "examples" / "sample_plans"
        if plan_v0_dir.exists():
            import_plan_directory(plan_v0_dir, student_store)
        elif sample_dir.exists():
            import_plan_directory(sample_dir, student_store)

    window_state: dict[str, bool] = {"pinned": False}

    def _get_optional_llm() -> Optional[ZhipuTutorLLM]:
        if disable_llm:
            return None
        try:
            return ZhipuTutorLLM(env_path=active_env_path)
        except Exception:
            return None

    def _require_llm() -> ZhipuTutorLLM:
        try:
            return ZhipuTutorLLM(env_path=active_env_path)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"智谱大模型初始化失败，请先在右上角【设置】检查 ZHIPU_API_KEY：{exc}",
            ) from exc

    def _query_exam_milestones(slug: str) -> list[dict[str, Any]]:
        with student_store._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, exam_date, exam_name, total_score, subject_scores_json, notes, created_at
                FROM exam_milestones
                WHERE student_slug = ?
                ORDER BY exam_date ASC, id ASC
                """,
                (slug,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            subj = {}
            if r["subject_scores_json"]:
                try:
                    subj = json.loads(r["subject_scores_json"])
                except Exception:
                    subj = {}
            out.append(
                {
                    "id": r["id"],
                    "exam_date": r["exam_date"],
                    "exam_name": r["exam_name"],
                    "total_score": r["total_score"],
                    "subject_scores": subj,
                    "notes": r["notes"] or "",
                    "created_at": r["created_at"],
                }
            )
        return out

    def _list_student_reports_summary(slug: str) -> list[dict[str, Any]]:
        reports_dir = student_store.student_folder(slug) / "reports"
        items: list[dict[str, Any]] = []
        for jf in sorted(reports_dir.glob("*.json"), reverse=True):
            try:
                rep = DailyReviewReport.model_validate_json(jf.read_text(encoding="utf-8"))
                items.append(
                    {
                        "report_id": rep.report_id,
                        "teaching_date": rep.teaching_date,
                        "status": rep.status,
                        "alignment_status": rep.goal_alignment.alignment_status.value,
                        "mistake_count": len(rep.mistake_diagnoses),
                        "variant_count": len(rep.variant_problems),
                        "task_count": len(rep.tomorrow_top_tasks),
                    }
                )
            except Exception:
                continue
        return items

    scheduler_service = NightlySchedulerService(
        data_root=active_data_root,
        student_store=student_store,
        playbook_store=playbook_store,
        llm_factory=_get_optional_llm,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        scheduler_service.start()
        try:
            yield
        finally:
            scheduler_service.stop()

    app = FastAPI(
        title=APP_WINDOW_TITLE_KEYWORD,
        description="高中数理伴学私教本地 AI 复盘与共性教研自进化桌面工作台",
        version="1.0.0",
        lifespan=_lifespan,
    )
    app.state.scheduler_service = scheduler_service

    if VENDOR_DIR.exists():
        app.mount("/vendor", StaticFiles(directory=str(VENDOR_DIR)), name="vendor")
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # -------------------- Root & Health --------------------

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>数理伴学私教 AI 工作台正在加载前端资源...</h1>", status_code=200)
        return HTMLResponse(
            content=index_file.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon() -> FileResponse:
        ico_file = STATIC_DIR / "favicon.ico"
        if not ico_file.exists():
            raise HTTPException(status_code=404, detail="favicon not found")
        return FileResponse(str(ico_file), media_type="image/x-icon")

    @app.get("/api/health")
    def health_check() -> dict[str, Any]:
        return {
            "ok": True,
            "app": APP_WINDOW_TITLE_KEYWORD,
            "student_count": len(student_store.list_students()),
            "playbook_card_count": len(playbook_store.list_cards()),
            "window_pinned": window_state["pinned"],
        }

    # -------------------- Students & Master Plan --------------------

    @app.get("/api/students")
    def api_list_students() -> dict[str, Any]:
        profiles = student_store.list_students()
        enriched: list[dict[str, Any]] = []
        for p in profiles:
            rep_summaries = _list_student_reports_summary(p.slug)
            latest = rep_summaries[0] if rep_summaries else None
            concepts = student_store.load_concept_graph(p.slug)
            exams = _query_exam_milestones(p.slug)
            latest_exam_score = exams[-1]["total_score"] if exams else p.baseline_total_score
            enriched.append(
                {
                    **p.model_dump(),
                    "report_count": len(rep_summaries),
                    "latest_report_date": latest["teaching_date"] if latest else None,
                    "latest_report_status": latest["status"] if latest else None,
                    "latest_alignment_status": latest["alignment_status"] if latest else None,
                    "concept_node_count": len(concepts),
                    "exam_count": len(exams),
                    "latest_total_score": latest_exam_score,
                }
            )
        return {"students": enriched}

    @app.post("/api/students/onboard")
    async def api_onboard_student(
        file: UploadFile = File(...),
        chat_group_name: str = Form(""),
        wechat_aliases: str = Form(""),
        status: str = Form("active"),
    ) -> dict[str, Any]:
        filename = file.filename or "master_plan.md"
        suffix = Path(filename).suffix.lower()
        if suffix not in {".md", ".txt", ".markdown", ".docx", ".pdf"}:
            raise HTTPException(status_code=400, detail=f"暂不支持的文档格式 {suffix}，请上传 .md/.docx/.pdf/.txt")

        uploads_dir = active_data_root / "students" / "_uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        saved_upload = uploads_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{Path(filename).name}"
        content_bytes = await file.read()
        saved_upload.write_bytes(content_bytes)

        profile, raw_md = parse_master_plan_file(saved_upload)
        if chat_group_name.strip():
            profile.chat_group_name = chat_group_name.strip()
        if wechat_aliases.strip():
            aliases = [a.strip() for a in re.split(r"[,，、;；\s]+", wechat_aliases) if a.strip()]
            profile.wechat_aliases = aliases
        if status in ("active", "archived"):
            profile.status = StudentStatus(status)

        student_store.upsert_student(profile, master_plan_markdown=raw_md, lock_as_v1_baseline=True)
        return {"ok": True, "profile": profile.model_dump()}

    @app.patch("/api/students/{slug}")
    def api_patch_student(slug: str, req: StudentPatchRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")

        if req.chat_group_name is not None:
            profile.chat_group_name = req.chat_group_name.strip()
        if req.wechat_aliases is not None:
            profile.wechat_aliases = [a.strip() for a in req.wechat_aliases if a.strip()]
        if req.teacher_aliases is not None:
            profile.teacher_aliases = [a.strip() for a in req.teacher_aliases if a.strip()]
        if req.baseline_total_score is not None:
            profile.baseline_total_score = req.baseline_total_score
        if req.short_term_target_score is not None:
            profile.short_term_target_score = req.short_term_target_score
        if req.long_term_target_score is not None:
            profile.long_term_target_score = req.long_term_target_score
        if req.focus_subjects is not None:
            profile.focus_subjects = [s.strip() for s in req.focus_subjects if s.strip()]
        if req.core_strategy is not None:
            profile.core_strategy = req.core_strategy.strip()
        if req.status in ("active", "archived"):
            profile.status = StudentStatus(req.status)

        student_store.upsert_student(profile)
        return {"ok": True, "profile": profile.model_dump()}

    @app.get("/api/students/{slug}")
    def api_get_student_detail(slug: str) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")

        v1_md, cur_md = student_store.get_master_plans(profile.slug)
        concepts = student_store.load_concept_graph(profile.slug)
        corrections = student_store.load_corrections(profile.slug)
        exams = _query_exam_milestones(profile.slug)
        reports = _list_student_reports_summary(profile.slug)
        snapshots = student_store.list_snapshots(profile.slug)

        raw_dumps_dir = active_data_root / "raw_dumps"
        safe_stu = safe_folder_name(profile.student_name)
        batches: list[dict[str, Any]] = []
        if raw_dumps_dir.exists():
            for bf in sorted(raw_dumps_dir.glob(f"batch_{safe_stu}_*.json"), reverse=True):
                batches.append(
                    {
                        "filename": bf.name,
                        "modified_at": datetime.fromtimestamp(bf.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )

        return {
            "profile": profile.model_dump(),
            "master_plan_v1_0": v1_md,
            "master_plan_current": cur_md,
            "concept_graph": [c.model_dump() for c in concepts],
            "corrections": [r.model_dump() for r in corrections],
            "exam_milestones": exams,
            "reports": reports,
            "snapshots": snapshots,
            "raw_batches": batches,
        }

    @app.post("/api/students/{slug}/exams")
    def api_record_exam(slug: str, req: ExamRecordRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        student_store.record_exam_score(
            slug=profile.slug,
            exam_date=req.exam_date,
            exam_name=req.exam_name,
            total_score=req.total_score,
            subject_scores=req.subject_scores,
            notes=req.notes,
        )
        return {"ok": True, "exam_milestones": _query_exam_milestones(profile.slug)}

    @app.post("/api/students/{slug}/master-plan")
    def api_update_master_plan(slug: str, req: MasterPlanUpdateRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        new_ver = student_store.update_master_plan_revision(
            slug=profile.slug,
            new_markdown=req.new_markdown,
            revision_note=req.revision_note,
        )
        v1_md, cur_md = student_store.get_master_plans(profile.slug)
        return {
            "ok": True,
            "new_version": new_ver,
            "master_plan_v1_0": v1_md,
            "master_plan_current": cur_md,
            "snapshots": student_store.list_snapshots(profile.slug),
        }

    @app.post("/api/students/{slug}/rollback")
    def api_rollback_student(slug: str, req: RollbackRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        ok = student_store.rollback_to_snapshot(profile.slug, req.snapshot_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"快照不存在: {req.snapshot_id}")
        return {"ok": True, "detail": api_get_student_detail(profile.slug)}

    # -------------------- Daily Reports, Collection & Copilot Discussion --------------------

    @app.get("/api/students/{slug}/reports/{teaching_date}")
    def api_get_daily_report(slug: str, teaching_date: str) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")

        report = student_store.load_daily_report(profile.slug, teaching_date)
        if report is None:
            raise HTTPException(status_code=404, detail=f"未找到 {teaching_date} 的每日复盘报告")

        # 若历史报告尚未挂载共性问题库匹配提示，则利用本地双层图谱/稀疏索引即时补充展示
        if not report.matched_playbook_tips and report.mistake_diagnoses and playbook_store.list_cards():
            offline_engine = PlaybookEngine(store=playbook_store, llm=None)
            hits = offline_engine.match_for_mistakes(report.mistake_diagnoses, top_k_per_item=1)
            report.matched_playbook_tips = [
                {
                    "card_id": h.card.card_id,
                    "subject": h.card.subject,
                    "title": h.card.title,
                    "score": f"{h.hybrid_score:.2f}",
                    "match_reason": h.match_reason,
                    "recommended_solutions": "；".join(
                        f"[{s.version} {s.method_title}] {s.teaching_steps[:160]}"
                        for s in h.card.solutions
                    ),
                }
                for h in hits
            ]

        evidence_map, all_screenshots = _resolve_evidence_screenshots(
            active_data_root, profile.student_name, teaching_date
        )
        return {
            "report": report.model_dump(),
            "markdown": render_daily_report_markdown(report),
            "evidence_map": evidence_map,
            "screenshots": all_screenshots,
        }

    @app.post("/api/students/{slug}/collect-and-analyze")
    def api_collect_and_analyze(slug: str, req: CollectAnalyzeRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")

        llm = _require_llm()
        pb_engine = PlaybookEngine(store=playbook_store, llm=llm)
        agent = DailyReviewAgent(llm=llm, store=student_store, playbook_engine=pb_engine)

        raw_dumps_dir = active_data_root / "raw_dumps"
        raw_dumps_dir.mkdir(parents=True, exist_ok=True)

        if req.mode == "existing_batch" or req.batch_filename:
            if not req.batch_filename:
                safe_stu = safe_folder_name(profile.student_name)
                candidates = sorted(raw_dumps_dir.glob(f"batch_{safe_stu}_*.json"), reverse=True)
                if not candidates:
                    raise HTTPException(status_code=404, detail="未找到该学生的本地历史采集批次 JSON")
                batch_path = candidates[0]
            else:
                batch_path = (raw_dumps_dir / Path(req.batch_filename).name).resolve()
                if not batch_path.exists():
                    raise HTTPException(status_code=404, detail=f"批次文件不存在: {req.batch_filename}")
            batch = DailyCollectionBatch.model_validate_json(batch_path.read_text(encoding="utf-8"))
        else:
            if not profile.chat_group_name:
                raise HTTPException(
                    status_code=400,
                    detail=f"学生【{profile.student_name}】尚未绑定群聊名称，请先在档案设置中填写企微/微信群全名。",
                )
            adapter = WeComUIAdapter() if req.platform == "wecom" else WeChatUIAdapter()
            plat_enum = SourcePlatform.WECOM_UI if req.platform == "wecom" else SourcePlatform.WECHAT_UI
            target = CollectorTarget(
                student_name=profile.student_name,
                chat_group_name=profile.chat_group_name,
                platform=plat_enum,
                teacher_aliases=profile.teacher_aliases or ["我", "老师"],
                auto_transcribe_voice=True,
                capture_images=True,
            )
            raw_msgs = adapter.collect_group_today(target, media_root=active_data_root / "media")
            slicer = SessionSlicer(episode_gap_minutes=25)
            batch = slicer.build_batch(
                messages=raw_msgs,
                student_name=profile.student_name,
                chat_group_name=profile.chat_group_name,
                source_platform=plat_enum,
            )
            batch_file = raw_dumps_dir / f"{safe_folder_name(batch.batch_id)}.json"
            batch_file.write_text(batch.model_dump_json(indent=2), encoding="utf-8")

        win_start, _ = compute_teaching_window(datetime.now())
        t_date = req.teaching_date or win_start.strftime("%Y-%m-%d")
        report = agent.generate_daily_review_draft(
            student_slug_or_name=profile.slug,
            batch=batch,
            teaching_date=t_date,
        )
        return api_get_daily_report(profile.slug, report.teaching_date)

    @app.post("/api/students/{slug}/inbox-upload")
    async def api_inbox_upload_and_analyze(
        slug: str,
        files: list[UploadFile] = File(...),
        teaching_date: str = Form(""),
    ) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        if not files:
            raise HTTPException(status_code=400, detail="请至少上传一个聊天导出文件或群聊题图")

        llm = _require_llm()
        pb_engine = PlaybookEngine(store=playbook_store, llm=llm)
        agent = DailyReviewAgent(llm=llm, store=student_store, playbook_engine=pb_engine)

        win_start, _ = compute_teaching_window(datetime.now())
        t_date = teaching_date.strip() or win_start.strftime("%Y-%m-%d")

        inbox_dir = active_data_root / "inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        image_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        doc_exts = {".json", ".txt", ".md", ".csv", ".html", ".htm"}

        saved_images: list[Path] = []
        parsed_batches: list[DailyCollectionBatch] = []
        slicer = SessionSlicer(episode_gap_minutes=25)

        stamp = datetime.now().strftime("%H%M%S")
        media_dest_dir = active_data_root / "media" / safe_folder_name(profile.student_name) / t_date
        media_dest_dir.mkdir(parents=True, exist_ok=True)

        for idx, up in enumerate(files, 1):
            fname = Path(up.filename or f"upload_{idx}").name
            ext = Path(fname).suffix.lower()
            raw_bytes = await up.read()
            if ext in image_exts:
                img_dest = media_dest_dir / f"chat_page_{stamp}_{idx:02d}{ext}"
                img_dest.write_bytes(raw_bytes)
                saved_images.append(img_dest)
            elif ext in doc_exts:
                doc_dest = inbox_dir / f"{stamp}_{fname}"
                doc_dest.write_bytes(raw_bytes)
                b = slicer.parse_file(
                    doc_dest,
                    student_name=profile.student_name,
                    chat_group_name=profile.chat_group_name or f"{profile.student_name}伴学群",
                    teacher_aliases=profile.teacher_aliases,
                )
                parsed_batches.append(b)
            else:
                raise HTTPException(status_code=400, detail=f"不支持的导入文件类型: {fname}")

        if parsed_batches and not saved_images:
            batch = parsed_batches[0]
            for extra_b in parsed_batches[1:]:
                batch.episodes.extend(extra_b.episodes)
                batch.raw_message_count += extra_b.raw_message_count
                batch.image_count += extra_b.image_count
        else:
            msgs: list[RawChatMessage] = []
            for p_b in parsed_batches:
                for ep in p_b.episodes:
                    msgs.extend(ep.messages)
            for idx, img_p in enumerate(saved_images, 1):
                msgs.append(
                    RawChatMessage(
                        msg_id=f"up_img_{stamp}_{idx:02d}",
                        sender_name=profile.student_name,
                        sender_role=SenderRole.STUDENT,
                        timestamp=f"{t_date} 22:00:00",
                        msg_type=MessageType.IMAGE,
                        text_content=f"[上传截图 #{idx:02d}: {img_p.name}]",
                        media_path=str(img_p),
                        source_platform=SourcePlatform.EXPORT_FILE,
                    )
                )
            grp_label = profile.chat_group_name or f"{profile.student_name}应急导入"
            batch = DailyCollectionBatch(
                batch_id=f"batch_{safe_folder_name(profile.student_name)}_{t_date.replace('-', '')}_{stamp}",
                collected_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                source_platform=SourcePlatform.EXPORT_FILE,
                chat_group_name=grp_label,
                student_name=profile.student_name,
                raw_message_count=len(msgs),
                image_count=len(saved_images),
                voice_transcribed_count=0,
                episodes=[
                    QAEpisode(
                        episode_id=f"ep_upload_{stamp}",
                        student_name=profile.student_name,
                        chat_group_name=grp_label,
                        date_str=t_date,
                        source_platform=SourcePlatform.EXPORT_FILE,
                        start_time=f"{t_date} 22:00:00",
                        end_time=f"{t_date} 22:30:00",
                        messages=msgs,
                        image_paths=[str(p) for p in saved_images],
                    )
                ],
            )

        raw_dumps_dir = active_data_root / "raw_dumps"
        raw_dumps_dir.mkdir(parents=True, exist_ok=True)
        (raw_dumps_dir / f"{safe_folder_name(batch.batch_id)}.json").write_text(
            batch.model_dump_json(indent=2), encoding="utf-8"
        )

        report = agent.generate_daily_review_draft(
            student_slug_or_name=profile.slug,
            batch=batch,
            teaching_date=t_date,
        )
        return api_get_daily_report(profile.slug, report.teaching_date)

    @app.post("/api/students/{slug}/reports/{teaching_date}/update-draft")
    def api_update_report_draft(slug: str, teaching_date: str, req: UpdateDraftRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        report = student_store.load_daily_report(profile.slug, teaching_date)
        if report is None:
            raise HTTPException(status_code=404, detail=f"未找到 {teaching_date} 的每日复盘报告")

        if req.student_facing_message_draft is not None:
            report.student_facing_message_draft = req.student_facing_message_draft
        if req.tomorrow_top_tasks is not None:
            report.tomorrow_top_tasks = [t.strip() for t in req.tomorrow_top_tasks if t.strip()]

        student_store.save_daily_report(report)
        return {
            "ok": True,
            "report": report.model_dump(),
            "markdown": render_daily_report_markdown(report),
        }

    @app.post("/api/students/{slug}/reports/{teaching_date}/discuss")
    def api_discuss_report(slug: str, teaching_date: str, req: DiscussReportRequest) -> dict[str, Any]:
        if not req.message.strip():
            raise HTTPException(status_code=400, detail="商议消息不能为空")
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        report = student_store.load_daily_report(profile.slug, teaching_date)
        if report is None:
            raise HTTPException(status_code=404, detail=f"未找到 {teaching_date} 的每日复盘报告")

        llm = _require_llm()
        pb_engine = PlaybookEngine(store=playbook_store, llm=llm)
        agent = DailyReviewAgent(llm=llm, store=student_store, playbook_engine=pb_engine)
        updated_report, assistant_reply, new_rule = agent.discuss_and_revise_report(
            report=report,
            teacher_message=req.message.strip(),
        )
        return {
            "ok": True,
            "assistant_reply": assistant_reply,
            "new_correction_rule": new_rule.model_dump() if new_rule else None,
            "report": updated_report.model_dump(),
            "markdown": render_daily_report_markdown(updated_report),
        }

    @app.post("/api/students/{slug}/reports/{teaching_date}/confirm")
    def api_confirm_report(slug: str, teaching_date: str, req: ConfirmReportRequest) -> dict[str, Any]:
        profile = student_store.get_student(slug)
        if profile is None:
            raise HTTPException(status_code=404, detail=f"未找到学生档案: {slug}")
        report = student_store.load_daily_report(profile.slug, teaching_date)
        if report is None:
            raise HTTPException(status_code=404, detail=f"未找到 {teaching_date} 的每日复盘报告")

        llm_opt = _get_optional_llm()
        pb_engine = PlaybookEngine(store=playbook_store, llm=llm_opt)
        # DailyReviewAgent.confirm_and_archive_report 本身无需强制在线 LLM（当 llm_opt 为 None 时自动走离线确定性蒸馏）
        agent = DailyReviewAgent(
            llm=llm_opt,  # type: ignore[arg-type]
            store=student_store,
            playbook_engine=pb_engine,
        )
        md_path, snap_id, outcomes = agent.confirm_and_archive_report(
            report=report,
            apply_master_plan_note=(req.apply_master_plan_note or "").strip() or None,
            distill_to_playbook=req.distill_to_playbook,
            selected_distill_indices=req.selected_distill_indices,
        )
        return {
            "ok": True,
            "snapshot_id": snap_id,
            "markdown_path": str(md_path),
            "distill_outcomes": [o.model_dump() for o in outcomes],
            "report": report.model_dump(),
            "markdown": render_daily_report_markdown(report),
        }

    # -------------------- Secure Local Media Serving --------------------

    @app.get("/api/media")
    def api_serve_media(path: str = Query(..., description="相对于 data 目录的媒体路径")) -> FileResponse:
        target = (active_data_root / path).resolve()
        if not target.is_relative_to(active_data_root):
            raise HTTPException(status_code=403, detail="禁止访问数据目录以外的文件")
        if not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail=f"未找到图像文件: {path}")
        return FileResponse(str(target))

    # -------------------- Cross-Student Playbook (L4) --------------------

    @app.get("/api/playbook/cards")
    def api_list_playbook_cards(subject: Optional[str] = None) -> dict[str, Any]:
        all_cards = playbook_store.list_cards()
        filtered = (
            [c for c in all_cards if c.subject == subject]
            if subject and subject != "全部"
            else all_cards
        )
        subjects_count: dict[str, int] = {}
        total_branches = 0
        total_hits = 0
        for c in all_cards:
            subjects_count[c.subject] = subjects_count.get(c.subject, 0) + 1
            total_branches += len(c.solutions)
            total_hits += c.total_hits

        return {
            "cards": [c.model_dump() for c in filtered],
            "stats": {
                "total_cards": len(all_cards),
                "total_branches": total_branches,
                "total_hits": total_hits,
                "subjects": subjects_count,
            },
        }

    @app.post("/api/playbook/search")
    def api_search_playbook(req: PlaybookSearchRequest) -> dict[str, Any]:
        q = req.query.strip()
        if not q:
            return api_list_playbook_cards(req.subject)
        engine = PlaybookEngine(store=playbook_store, llm=_get_optional_llm())
        subj = None if (not req.subject or req.subject == "全部") else req.subject
        hits = engine.search(query=q, subject=subj, top_k=req.top_k, min_score=0.18)
        return {
            "hits": [h.model_dump() for h in hits],
        }

    @app.post("/api/playbook/search-image")
    async def api_search_playbook_by_image(
        file: UploadFile = File(...),
        top_k: int = Form(4),
    ) -> dict[str, Any]:
        llm = _require_llm()
        engine = PlaybookEngine(store=playbook_store, llm=llm)

        tmp_dir = active_data_root / "inbox" / "_img_search"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fname = Path(file.filename or "query.png").name
        dest = tmp_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{fname}"
        dest.write_bytes(await file.read())

        feature_text, hits = engine.search_by_image(dest, top_k=top_k)
        return {
            "ok": True,
            "extracted_feature": feature_text,
            "hits": [h.model_dump() for h in hits],
        }

    @app.post("/api/playbook/evolve")
    def api_evolve_playbook(req: PlaybookEvolveRequest) -> dict[str, Any]:
        all_names: list[str] = []
        for s in student_store.list_students():
            all_names.append(s.student_name)
            all_names.extend(s.wechat_aliases)

        llm_opt = _get_optional_llm()
        engine = PlaybookEngine(store=playbook_store, llm=llm_opt)
        now_date = datetime.now().strftime("%Y-%m-%d")

        # 情况 A：老师在指定已有卡片上直接追加“一坑多治”新解法分支 v{N+1}
        if req.card_id:
            card = playbook_store.get_card(req.card_id)
            if card is None:
                raise HTTPException(status_code=404, detail=f"未找到共性问题卡: {req.card_id}")
            next_ver = f"v{len(card.solutions) + 1}"
            new_branch = SolutionBranch(
                version=next_ver,
                method_title=_scrub_privacy_names(req.method_title.strip(), all_names),
                applicable_student_tier=req.applicable_student_tier.strip() or "差异化适用",
                teaching_steps=_scrub_privacy_names(req.teaching_steps.strip(), all_names),
                verification_action=_scrub_privacy_names(req.verification_action.strip(), all_names),
                hit_count=1,
                created_at=now_date,
                anonymized_source=f"教师工作台手动沉淀 ({now_date})",
            )
            card.solutions.append(new_branch)
            card.total_hits += 1
            for ent in req.low_level_entities:
                clean_e = ent.strip()
                if clean_e and clean_e not in card.low_level_entities:
                    card.low_level_entities.append(clean_e)

            emb = engine._embed_one(playbook_store.build_embedding_text(card))
            playbook_store.upsert_card(card, embedding=emb)
            return {
                "ok": True,
                "action": "appended_new_solution",
                "card": card.model_dump(),
                "version": next_ver,
            }

        # 情况 B：新建一张脱敏共性问题卡
        if not req.title.strip() or not req.teaching_steps.strip():
            raise HTTPException(status_code=400, detail="新建共性问题卡需要填写问题标题与拆解讲法步骤")

        prefix = _map_subj_prefix(req.subject)
        short_hash = hashlib.md5(f"{req.subject}:{req.title}:{now_date}".encode("utf-8")).hexdigest()[:6]
        cid = f"pb_{prefix}_{short_hash}"
        entities = [e.strip() for e in req.low_level_entities if e.strip()] or [req.title.strip()[:12]]

        new_card = PlaybookProblemCard(
            card_id=cid,
            subject=req.subject.strip() or "理科",
            title=_scrub_privacy_names(req.title.strip(), all_names),
            low_level_entities=entities,
            high_level_concept=req.high_level_concept.strip() or req.error_category,
            error_category=_coerce_error_category(req.error_category),
            difficulty_tier=_coerce_difficulty_tier(req.difficulty_tier),
            typical_symptom=_scrub_privacy_names(req.typical_symptom.strip() or req.title.strip(), all_names),
            root_cause_diagnosis=_scrub_privacy_names(req.root_cause_diagnosis.strip(), all_names),
            solutions=[
                SolutionBranch(
                    version="v1",
                    method_title=_scrub_privacy_names(req.method_title.strip(), all_names),
                    applicable_student_tier=req.applicable_student_tier.strip() or "通用",
                    teaching_steps=_scrub_privacy_names(req.teaching_steps.strip(), all_names),
                    verification_action=_scrub_privacy_names(req.verification_action.strip(), all_names),
                    hit_count=1,
                    created_at=now_date,
                    anonymized_source=f"教师工作台手动沉淀 ({now_date})",
                )
            ],
            total_hits=1,
        )
        emb = engine._embed_one(playbook_store.build_embedding_text(new_card))
        playbook_store.upsert_card(new_card, embedding=emb)
        return {
            "ok": True,
            "action": "created_new_card",
            "card": new_card.model_dump(),
            "version": "v1",
        }

    @app.post("/api/playbook/seed")
    def api_seed_playbook() -> dict[str, Any]:
        engine = PlaybookEngine(store=playbook_store, llm=_get_optional_llm())
        seeded = engine.seed_core_methodology_from_plan_v0()
        return {"ok": True, "seeded_count": len(seeded), **api_list_playbook_cards()}

    # -------------------- Desktop Window Pin & System Settings --------------------

    @app.post("/api/window/topmost")
    def api_window_topmost(req: WindowPinRequest) -> dict[str, Any]:
        res = set_workspace_window_topmost(req.pinned)
        window_state["pinned"] = bool(req.pinned)
        return {**res, "desired_pinned": window_state["pinned"]}

    # -------------------- M5 Nightly Scheduler & Batch Runner --------------------

    @app.get("/api/scheduler/status")
    def api_scheduler_status() -> dict[str, Any]:
        return scheduler_service.get_status()

    @app.post("/api/scheduler/config")
    def api_scheduler_update_config(cfg: SchedulerConfig) -> dict[str, Any]:
        return {"ok": True, **scheduler_service.update_config(cfg)}

    @app.post("/api/scheduler/run-all")
    def api_scheduler_run_all(req: BatchRunAllRequest) -> dict[str, Any]:
        if req.blocking:
            return scheduler_service.run_all_active_students(
                trigger_source="api_blocking",
                use_existing_batches=req.use_existing_batches,
                teaching_date=req.teaching_date,
            )
        started = scheduler_service.trigger_async_batch(
            trigger_source="ui_batch_run",
            use_existing_batches=req.use_existing_batches,
            teaching_date=req.teaching_date,
        )
        if not started:
            raise HTTPException(status_code=409, detail="当前已有批量巡检任务正在运行中")
        return {"ok": True, "started_async": True, **scheduler_service.get_status()}

    @app.get("/api/system/clients")
    def api_inspect_clients() -> dict[str, Any]:
        wecom_info = WeComUIAdapter().inspect_window_structure(max_depth=2)
        wechat_info = WeChatUIAdapter().inspect_window_structure(max_depth=2)
        return {
            "wecom": {
                "available": bool(wecom_info.get("available")),
                "window_title": wecom_info.get("window_title", ""),
            },
            "wechat": {
                "available": bool(wechat_info.get("available")),
                "window_title": wechat_info.get("window_title", ""),
            },
        }

    @app.get("/api/settings")
    def api_get_settings() -> dict[str, Any]:
        vals = dotenv_values(active_env_path) if active_env_path.exists() else {}
        raw_key = str(vals.get("ZHIPU_API_KEY") or os.getenv("ZHIPU_API_KEY") or "")
        return {
            "has_api_key": bool(raw_key.strip()),
            "zhipu_api_key_masked": _mask_api_key(raw_key),
            "llm_base_url": str(vals.get("LLM_BASE_URL") or "https://open.bigmodel.cn/api/paas/v4/"),
            "vlm_model_name": str(vals.get("VLM_MODEL_NAME") or "glm-4.6v"),
            "reasoning_model_name": str(vals.get("REASONING_MODEL_NAME") or "glm-4.7"),
            "embedding_model_name": str(vals.get("EMBEDDING_MODEL_NAME") or "embedding-3"),
            "teaching_window_rule": "每日凌晨 01:00 ~ 次日凌晨 01:00",
        }

    @app.post("/api/settings")
    def api_save_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        vals = dotenv_values(active_env_path) if active_env_path.exists() else {}
        existing_key = str(vals.get("ZHIPU_API_KEY") or os.getenv("ZHIPU_API_KEY") or "").strip()

        new_key = existing_key
        if req.zhipu_api_key is not None:
            candidate = req.zhipu_api_key.strip()
            if candidate and "****" not in candidate:
                new_key = candidate

        lines = [
            "# 数理伴学私教 AI 工作台 — 智谱开放平台模型配置",
            f"ZHIPU_API_KEY={new_key}",
            "",
            f"LLM_BASE_URL={req.llm_base_url.strip()}",
            f"VLM_MODEL_NAME={req.vlm_model_name.strip()}",
            f"REASONING_MODEL_NAME={req.reasoning_model_name.strip()}",
            f"EMBEDDING_MODEL_NAME={req.embedding_model_name.strip()}",
            "",
        ]
        active_env_path.write_text("\n".join(lines), encoding="utf-8")
        return {"ok": True, **api_get_settings()}

    return app


app = create_app()
