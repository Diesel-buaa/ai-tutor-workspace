from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

from src.agents.daily_review_agent import DailyReviewAgent
from src.agents.playbook_engine import PlaybookEngine
from src.collectors.base_adapter import CollectorTarget
from src.collectors.inbox_watcher import InboxWatcher
from src.collectors.ui_collector import WeChatUIAdapter, WeComUIAdapter, safe_folder_name
from src.collectors.win_ocr import compute_teaching_window
from src.llm.zhipu_client import ZhipuTutorLLM
from src.models.chat_schema import DailyCollectionBatch, SourcePlatform
from src.models.student_schema import StudentStatus
from src.parsers.session_slicer import SessionSlicer
from src.storage.playbook_store import PlaybookStore
from src.storage.student_store import StudentStore


class SchedulerConfig(BaseModel):
    enabled: bool = Field(default=False, description="是否开启每日凌晨无人值守定时巡检")
    cron_hour: int = Field(default=1, ge=0, le=23, description="定时触发小时 (0-23)，默认凌晨 01 点")
    cron_minute: int = Field(default=5, ge=0, le=59, description="定时触发分钟 (0-59)，默认 05 分")
    platform: str = Field(default="wecom", description="主力采集客户端: wecom | wechat")
    auto_fallback_wechat: bool = Field(default=True, description="企微巡检失败时是否自动尝试个人微信备用轨")
    watch_inbox: bool = Field(default=True, description="是否后台热监听 data/inbox 目录自动切片入库")


class NightlySchedulerService:
    """
    里程碑 M5 — 夜间定时无人值守串联与在读生批量巡检调度器：
    1. 基于 APScheduler CronTrigger 在每日凌晨（默认 01:05）自动依次巡检全部已绑定群聊的在读学生；
    2. 支持工作台顶栏或系统托盘右键菜单一键触发【全部在读生批量连跑】；
    3. 集成 InboxWatcher 后台目录热监听，拖入导出文件即自动完成会话切片归档；
    4. 批处理完成后通过回调触发 Windows 系统托盘气泡通知。
    """

    JOB_ID = "nightly_all_students_review"

    def __init__(
        self,
        data_root: Path,
        student_store: StudentStore,
        playbook_store: PlaybookStore,
        llm_factory: Callable[[], Optional[ZhipuTutorLLM]],
        on_notify: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.data_root = data_root
        self.student_store = student_store
        self.playbook_store = playbook_store
        self.llm_factory = llm_factory
        self.on_notify = on_notify

        self.config_path = data_root / "scheduler_config.json"
        self.last_run_path = data_root / "scheduler_last_run.json"

        self._run_lock = threading.Lock()
        self.is_running: bool = False
        self.current_student: str = ""
        self.config: SchedulerConfig = self._load_config()
        self.last_run: dict[str, Any] = self._load_last_run()

        self._scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self._scheduler_started = False
        self._inbox_watcher: Optional[InboxWatcher] = None

    def _load_config(self) -> SchedulerConfig:
        if self.config_path.exists():
            try:
                return SchedulerConfig.model_validate_json(
                    self.config_path.read_text(encoding="utf-8")
                )
            except Exception:
                pass
        return SchedulerConfig()

    def _save_config(self) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(self.config.model_dump_json(indent=2), encoding="utf-8")

    def _load_last_run(self) -> dict[str, Any]:
        if self.last_run_path.exists():
            try:
                return json.loads(self.last_run_path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save_last_run(self, summary: dict[str, Any]) -> None:
        self.last_run = summary
        self.last_run_path.parent.mkdir(parents=True, exist_ok=True)
        self.last_run_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def start(self) -> None:
        if not self._scheduler_started:
            self._scheduler.start()
            self._scheduler_started = True
        self._apply_schedule()
        self._sync_inbox_watcher()

    def stop(self) -> None:
        if self._inbox_watcher is not None:
            try:
                self._inbox_watcher.stop()
            except Exception:
                pass
            self._inbox_watcher = None
        if self._scheduler_started:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler_started = False

    def update_config(self, new_cfg: SchedulerConfig) -> dict[str, Any]:
        self.config = new_cfg
        self._save_config()
        if self._scheduler_started:
            self._apply_schedule()
            self._sync_inbox_watcher()
        return self.get_status()

    def _apply_schedule(self) -> None:
        if self._scheduler.get_job(self.JOB_ID):
            self._scheduler.remove_job(self.JOB_ID)
        if self.config.enabled:
            trigger = CronTrigger(hour=self.config.cron_hour, minute=self.config.cron_minute)
            self._scheduler.add_job(
                self.run_all_active_students,
                trigger=trigger,
                id=self.JOB_ID,
                kwargs={"trigger_source": "nightly_cron"},
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )

    def _sync_inbox_watcher(self) -> None:
        if self.config.watch_inbox:
            if self._inbox_watcher is None:
                inbox_dir = self.data_root / "inbox"
                self._inbox_watcher = InboxWatcher(
                    inbox_dir=inbox_dir,
                    on_file_ready=self._handle_inbox_file,
                )
                self._inbox_watcher.start_background()
        else:
            if self._inbox_watcher is not None:
                self._inbox_watcher.stop()
                self._inbox_watcher = None

    def _handle_inbox_file(self, path: Path) -> None:
        """当 data/inbox/ 出现新导出聊天文件时自动解析切片并归档至 raw_dumps"""
        try:
            slicer = SessionSlicer(episode_gap_minutes=25)
            matched_student = "未命名学生"
            matched_group = path.stem
            teacher_aliases = ["我", "老师"]

            for stu in self.student_store.list_students():
                if stu.student_name in path.name:
                    matched_student = stu.student_name
                    matched_group = stu.chat_group_name or f"{stu.student_name}伴学群"
                    teacher_aliases = stu.teacher_aliases or teacher_aliases
                    break

            batch = slicer.parse_file(
                path,
                student_name=matched_student,
                chat_group_name=matched_group,
                teacher_aliases=teacher_aliases,
            )
            raw_dumps_dir = self.data_root / "raw_dumps"
            raw_dumps_dir.mkdir(parents=True, exist_ok=True)
            out_file = raw_dumps_dir / f"{safe_folder_name(batch.batch_id)}.json"
            out_file.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
            if self._inbox_watcher is not None:
                self._inbox_watcher.archive_processed_file(path)
        except Exception:
            pass

    def get_status(self) -> dict[str, Any]:
        next_run_str: Optional[str] = None
        if self._scheduler_started:
            job = self._scheduler.get_job(self.JOB_ID)
            if job and job.next_run_time:
                next_run_str = job.next_run_time.strftime("%Y-%m-%d %H:%M:%S")

        return {
            "config": self.config.model_dump(),
            "is_running": self.is_running,
            "current_student": self.current_student,
            "next_run_time": next_run_str,
            "last_run": self.last_run,
        }

    def trigger_async_batch(
        self,
        trigger_source: str = "manual_batch",
        use_existing_batches: bool = False,
        teaching_date: Optional[str] = None,
    ) -> bool:
        if self.is_running:
            return False
        t = threading.Thread(
            target=self.run_all_active_students,
            kwargs={
                "trigger_source": trigger_source,
                "use_existing_batches": use_existing_batches,
                "teaching_date": teaching_date,
            },
            daemon=True,
        )
        t.start()
        return True

    def run_all_active_students(
        self,
        trigger_source: str = "manual_batch",
        use_existing_batches: bool = False,
        teaching_date: Optional[str] = None,
    ) -> dict[str, Any]:
        """串行巡检所有在读学生并生成每日复盘草案"""
        if not self._run_lock.acquire(blocking=False):
            return {"ok": False, "reason": "already_running", **self.get_status()}

        started_at = datetime.now()
        self.is_running = True
        self.current_student = ""
        results: list[dict[str, Any]] = []

        try:
            active_students = self.student_store.list_students(status=StudentStatus.ACTIVE)
            win_start, _ = compute_teaching_window(started_at)
            t_date = teaching_date or win_start.strftime("%Y-%m-%d")

            llm = self.llm_factory()
            raw_dumps_dir = self.data_root / "raw_dumps"
            raw_dumps_dir.mkdir(parents=True, exist_ok=True)

            for stu in active_students:
                t0 = time.time()
                self.current_student = stu.student_name

                try:
                    batch: Optional[DailyCollectionBatch] = None
                    if use_existing_batches:
                        safe_stu = safe_folder_name(stu.student_name)
                        candidates = sorted(
                            raw_dumps_dir.glob(f"batch_{safe_stu}_*.json"),
                            key=lambda p: p.stat().st_mtime,
                            reverse=True,
                        )
                        if not candidates:
                            results.append(
                                {
                                    "slug": stu.slug,
                                    "student_name": stu.student_name,
                                    "status": "skipped",
                                    "reason": "无本地历史采集批次",
                                    "elapsed_sec": round(time.time() - t0, 2),
                                }
                            )
                            continue
                        batch = DailyCollectionBatch.model_validate_json(
                            candidates[0].read_text(encoding="utf-8")
                        )
                    else:
                        if not stu.chat_group_name.strip():
                            results.append(
                                {
                                    "slug": stu.slug,
                                    "student_name": stu.student_name,
                                    "status": "skipped",
                                    "reason": "尚未绑定伴学群名称",
                                    "elapsed_sec": round(time.time() - t0, 2),
                                }
                            )
                            continue

                        batch = self._collect_single_student_ui(stu, raw_dumps_dir)

                    if llm is None:
                        results.append(
                            {
                                "slug": stu.slug,
                                "student_name": stu.student_name,
                                "status": "collected_only",
                                "teaching_date": t_date,
                                "raw_message_count": batch.raw_message_count,
                                "reason": "未配置在线大模型密钥，仅保存采集批次",
                                "elapsed_sec": round(time.time() - t0, 2),
                            }
                        )
                        continue

                    pb_engine = PlaybookEngine(store=self.playbook_store, llm=llm)
                    agent = DailyReviewAgent(
                        llm=llm,
                        store=self.student_store,
                        playbook_engine=pb_engine,
                    )
                    report = agent.generate_daily_review_draft(
                        student_slug_or_name=stu.slug,
                        batch=batch,
                        teaching_date=t_date,
                    )
                    results.append(
                        {
                            "slug": stu.slug,
                            "student_name": stu.student_name,
                            "status": "success",
                            "teaching_date": report.teaching_date,
                            "alignment_status": report.goal_alignment.alignment_status.value,
                            "mistake_count": len(report.mistake_diagnoses),
                            "variant_count": len(report.variant_problems),
                            "elapsed_sec": round(time.time() - t0, 2),
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "slug": stu.slug,
                            "student_name": stu.student_name,
                            "status": "error",
                            "reason": str(exc),
                            "elapsed_sec": round(time.time() - t0, 2),
                        }
                    )

            ok_count = sum(1 for r in results if r["status"] in ("success", "collected_only"))
            skip_count = sum(1 for r in results if r["status"] == "skipped")
            err_count = sum(1 for r in results if r["status"] == "error")

            summary = {
                "ok": True,
                "trigger_source": trigger_source,
                "teaching_date": t_date,
                "started_at": started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "total_active": len(active_students),
                "success_count": ok_count,
                "skipped_count": skip_count,
                "error_count": err_count,
                "results": results,
            }
            self._save_last_run(summary)

            if self.on_notify is not None:
                title = "数理伴学私教 AI 工作台 · 批量复盘完成"
                body = f"教学日 {t_date}：成功生成 {ok_count} 份草案"
                if skip_count:
                    body += f"，跳过 {skip_count} 人"
                if err_count:
                    body += f"，异常 {err_count} 人"
                try:
                    self.on_notify(title, body)
                except Exception:
                    pass

            return summary
        finally:
            self.current_student = ""
            self.is_running = False
            self._run_lock.release()

    def _collect_single_student_ui(
        self,
        stu: Any,
        raw_dumps_dir: Path,
    ) -> DailyCollectionBatch:
        primary_plat = self.config.platform if self.config.platform in ("wecom", "wechat") else "wecom"
        platforms_to_try = [primary_plat]
        if primary_plat == "wecom" and self.config.auto_fallback_wechat:
            platforms_to_try.append("wechat")

        last_err: Optional[Exception] = None
        for plat in platforms_to_try:
            try:
                adapter = WeComUIAdapter() if plat == "wecom" else WeChatUIAdapter()
                plat_enum = SourcePlatform.WECOM_UI if plat == "wecom" else SourcePlatform.WECHAT_UI
                target = CollectorTarget(
                    student_name=stu.student_name,
                    chat_group_name=stu.chat_group_name,
                    platform=plat_enum,
                    teacher_aliases=stu.teacher_aliases or ["我", "老师"],
                    auto_transcribe_voice=True,
                    capture_images=True,
                )
                raw_msgs = adapter.collect_group_today(target, media_root=self.data_root / "media")
                slicer = SessionSlicer(episode_gap_minutes=25)
                batch = slicer.build_batch(
                    messages=raw_msgs,
                    student_name=stu.student_name,
                    chat_group_name=stu.chat_group_name,
                    source_platform=plat_enum,
                )
                batch_file = raw_dumps_dir / f"{safe_folder_name(batch.batch_id)}.json"
                batch_file.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
                return batch
            except Exception as exc:
                last_err = exc
                continue
        raise RuntimeError(f"桌面群聊巡检失败: {last_err}")
