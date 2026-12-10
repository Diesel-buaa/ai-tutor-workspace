from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.models.chat_schema import (
    DailyCollectionBatch,
    MessageType,
    QAEpisode,
    RawChatMessage,
    SenderRole,
    SourcePlatform,
)
from src.models.student_schema import StudentProfile, StudentStatus
from src.storage.student_store import StudentStore
from src.web.app import create_app
from src.web.tray_app import load_tray_icon_image


class TestM5SchedulerAndTray(unittest.TestCase):
    def test_scheduler_config_cron_and_batch_runner(self) -> None:
        """验证 M5 定时调度器生命周期、Cron 下次运行时间计算、批量在读生串行巡检、完成通知回调与托盘图标加载"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            data_dir = tmp_root / "data"
            env_file = tmp_root / ".env"
            env_file.write_text("ZHIPU_API_KEY=\n", encoding="utf-8")

            store = StudentStore(data_dir)
            # 创建两位在读生：一位有本地采集批次，一位无批次（测试自动跳过与汇总统计）
            store.upsert_student(
                StudentProfile(
                    slug="demo_alice",
                    student_name="林同学",
                    status=StudentStatus.ACTIVE,
                    chat_group_name="22:00林同学伴学群",
                    short_term_target_score=560.0,
                ),
                master_plan_markdown="# 林同学提分规划\n短期目标：560分\n",
                lock_as_v1_baseline=True,
            )
            store.upsert_student(
                StudentProfile(
                    slug="demo_bob",
                    student_name="张同学",
                    status=StudentStatus.ACTIVE,
                    chat_group_name="",
                    short_term_target_score=590.0,
                ),
                master_plan_markdown="# 张同学提分规划\n短期目标：590分\n",
                lock_as_v1_baseline=True,
            )

            raw_dumps = data_dir / "raw_dumps"
            raw_dumps.mkdir(parents=True, exist_ok=True)
            sample_batch = DailyCollectionBatch(
                batch_id="batch_林同学_20261209_010500",
                collected_at="2026-12-09 01:05:00",
                source_platform=SourcePlatform.WECOM_UI,
                chat_group_name="22:00林同学伴学群",
                student_name="林同学",
                raw_message_count=1,
                image_count=0,
                voice_transcribed_count=0,
                episodes=[
                    QAEpisode(
                        episode_id="ep_01",
                        student_name="林同学",
                        chat_group_name="22:00林同学伴学群",
                        date_str="2026-12-08",
                        source_platform=SourcePlatform.WECOM_UI,
                        start_time="2026-12-08 22:10:00",
                        end_time="2026-12-08 22:20:00",
                        messages=[
                            RawChatMessage(
                                msg_id="m1",
                                sender_name="林同学",
                                sender_role=SenderRole.STUDENT,
                                timestamp="2026-12-08 22:10:00",
                                msg_type=MessageType.TEXT,
                                text_content="老师这道匀变速直线运动位移公式怎么列？",
                            )
                        ],
                    )
                ],
            )
            (raw_dumps / "batch_林同学_20261209_010500.json").write_text(
                sample_batch.model_dump_json(indent=2),
                encoding="utf-8",
            )

            app = create_app(data_root=data_dir, env_path=env_file, disable_llm=True)
            notifications: list[tuple[str, str]] = []
            app.state.scheduler_service.on_notify = lambda t, b: notifications.append((t, b))

            with TestClient(app) as client:
                # 1. 默认状态校验
                r_st = client.get("/api/scheduler/status")
                self.assertEqual(r_st.status_code, 200)
                self.assertFalse(r_st.json()["config"]["enabled"])
                self.assertIsNone(r_st.json()["next_run_time"])

                # 2. 开启每日 01:15 定时任务，校验 APScheduler 计算出真实的 next_run_time 并持久化
                r_cfg = client.post(
                    "/api/scheduler/config",
                    json={
                        "enabled": True,
                        "cron_hour": 1,
                        "cron_minute": 15,
                        "platform": "wecom",
                        "auto_fallback_wechat": True,
                        "watch_inbox": False,
                    },
                )
                self.assertEqual(r_cfg.status_code, 200)
                self.assertTrue(r_cfg.json()["config"]["enabled"])
                self.assertIsNotNone(r_cfg.json()["next_run_time"])
                self.assertTrue((data_dir / "scheduler_config.json").exists())

                # 3. 触发同步批量巡检（基于已有批次离线模式）
                r_run = client.post(
                    "/api/scheduler/run-all",
                    json={
                        "blocking": True,
                        "use_existing_batches": True,
                        "teaching_date": "2026-12-08",
                    },
                )
                self.assertEqual(r_run.status_code, 200)
                summary = r_run.json()
                self.assertTrue(summary["ok"])
                self.assertEqual(summary["total_active"], 2)
                self.assertEqual(summary["success_count"], 1)
                self.assertEqual(summary["skipped_count"], 1)
                self.assertEqual(len(notifications), 1)
                self.assertIn("2026-12-08", notifications[0][1])

                # 4. 测试 Inbox 文件自动接收入库钩子
                inbox_dir = data_dir / "inbox"
                inbox_dir.mkdir(parents=True, exist_ok=True)
                export_txt = inbox_dir / "林同学_群聊导出.txt"
                export_txt.write_text(
                    "2026-12-08 21:30:00 林同学: 老师今晚物理受力分析做完了\n"
                    "2026-12-08 21:32:00 老师: 把过程图拍一下发群里核对\n",
                    encoding="utf-8",
                )
                app.state.scheduler_service._inbox_watcher = None
                app.state.scheduler_service._handle_inbox_file(export_txt)
                dumps = list(raw_dumps.glob("*.json"))
                self.assertGreaterEqual(len(dumps), 2)

            # 5. 托盘图标渲染校验
            tray_img = load_tray_icon_image(tmp_root / "nonexistent.ico")
            self.assertEqual(tray_img.size, (64, 64))


if __name__ == "__main__":
    unittest.main()
