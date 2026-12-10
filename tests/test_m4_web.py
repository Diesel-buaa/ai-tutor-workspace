from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.models.student_schema import (
    AlignmentStatus,
    DailyReviewReport,
    DifficultyTier,
    ErrorCategory,
    GoalAlignmentAssessment,
    MistakeDiagnosisItem,
    VariantProblem,
)
from src.storage.student_store import StudentStore
from src.web.app import PROJECT_ROOT, create_app


class TestM4DesktopWebWorkspace(unittest.TestCase):
    def test_isolated_full_lifecycle_endpoints(self) -> None:
        """在独立临时目录中完整测试新生成档、总纲 v1.0->v1.1 修订与回滚、成绩录入、报告确认蒸馏、共性库一坑多治及媒体安全锁"""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            data_dir = tmp_root / "data"
            env_file = tmp_root / ".env"
            env_file.write_text(
                "ZHIPU_API_KEY=1234567890abcdef.testsecret9876\n"
                "LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4/\n"
                "VLM_MODEL_NAME=glm-4.6v\n"
                "REASONING_MODEL_NAME=glm-4.7\n"
                "EMBEDDING_MODEL_NAME=embedding-3\n",
                encoding="utf-8",
            )

            test_app = create_app(data_root=data_dir, env_path=env_file, disable_llm=True)
            client = TestClient(test_app)

            # 1. 健康检查与前端/离线静态资源挂载检查
            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertTrue(r_health.json()["ok"])

            r_index = client.get("/")
            self.assertEqual(r_index.status_code, 200)
            self.assertIn("数理伴学私教 AI 工作台", r_index.text)

            r_katex = client.get("/vendor/katex/dist/katex.min.js")
            self.assertEqual(r_katex.status_code, 200)
            r_h2c = client.get("/vendor/html2canvas/dist/html2canvas.min.js")
            self.assertEqual(r_h2c.status_code, 200)

            # 2. 新生上传《精准提分规划》一键建档（锁定 v1.0 基线）
            sample_plan = (
                "# 陈子轩·精准提分规划（山东物化生）\n\n"
                "姓名：陈子轩\n"
                "赋分总分：485，短期目标：535分，长期目标：585分\n"
                "重点攻克学科：物理、数学\n"
                "核心思路：物理死磕原始方程四步SOP，严控23:30睡眠红线。\n"
            )
            r_onboard = client.post(
                "/api/students/onboard",
                files={"file": ("陈子轩·精准提分规划（山东物化生）.md", sample_plan.encode("utf-8"), "text/markdown")},
                data={"chat_group_name": "22:00陈子轩VIP专属陪伴群", "wechat_aliases": "子轩, ZX"},
            )
            self.assertEqual(r_onboard.status_code, 200)
            prof = r_onboard.json()["profile"]
            slug = prof["slug"]
            self.assertEqual(prof["student_name"], "陈子轩")
            self.assertEqual(prof["wechat_aliases"], ["子轩", "ZX"])
            self.assertEqual(prof["short_term_target_score"], 535.0)

            # 3. 录入周测/月考真实成绩硬锚点
            r_exam = client.post(
                f"/api/students/{slug}/exams",
                json={
                    "exam_date": "2026-12-06",
                    "exam_name": "12月高三月考",
                    "total_score": 512.5,
                    "subject_scores": {"物理": 64, "数学": 98},
                    "notes": "物理原始方程列式得分率显著提升",
                },
            )
            self.assertEqual(r_exam.status_code, 200)
            self.assertEqual(len(r_exam.json()["exam_milestones"]), 1)

            # 4. 演进修订当前执行版总规划 (v1.0 -> v1.1)，校验 v1.0 只读基线未受污染且支持快照回滚
            r_plan = client.post(
                f"/api/students/{slug}/master-plan",
                json={
                    "new_markdown": sample_plan + "\n## 12月阶段微调\n新增电磁感应板块每日1题限时训练。\n",
                    "revision_note": "12月月考突破510分后微调",
                },
            )
            self.assertEqual(r_plan.status_code, 200)
            self.assertEqual(r_plan.json()["new_version"], "v1.1")
            self.assertNotIn("12月阶段微调", r_plan.json()["master_plan_v1_0"])
            self.assertIn("12月阶段微调", r_plan.json()["master_plan_current"])
            snap_id = r_plan.json()["snapshots"][0]["snapshot_id"]

            r_rb = client.post(f"/api/students/{slug}/rollback", json={"snapshot_id": snap_id})
            self.assertEqual(r_rb.status_code, 200)
            self.assertEqual(r_rb.json()["detail"]["profile"]["current_plan_version"], "v1.0")

            # 5. 写入一份待审阅每日复盘草案，测试导学底稿微调与【一键确认归档 + 脱敏蒸馏入共性问题库】
            store = StudentStore(data_dir)
            draft_report = DailyReviewReport(
                report_id=f"rep_{slug}_20261207",
                student_slug=slug,
                student_name="陈子轩",
                teaching_date="2026-12-07",
                status="draft",
                model_used="unit-test",
                today_objective_timeline=["22:15 学生陈子轩提问物理板块相对滑动临界受力分析 [分屏#01]"],
                mistake_diagnoses=[
                    MistakeDiagnosisItem(
                        subject="物理",
                        topic_model="板块模型相对滑动静摩擦力临界判断",
                        difficulty=DifficultyTier.MEDIUM,
                        error_category=ErrorCategory.MODELING_STARTUP,
                        specific_stuck_step="陈子轩（子轩）直接假设两物块发生相对滑动，未先求共速临界加速度。",
                        teacher_method_used="先假设整体共速求所需静摩擦力，再与最大静摩擦力比大小的三步判定法。",
                        student_mastery_verdict="当场领悟，明日变式复验。",
                        evidence_pages=["分屏#01"],
                    )
                ],
                good_and_bad_summary={"good": ["主动标注卡点步骤"], "bad": []},
                goal_alignment=GoalAlignmentAssessment(
                    alignment_status=AlignmentStatus.ON_TRACK,
                    difficulty_distribution_comment="匹配535分目标段",
                    master_plan_comparison="物理原始方程SOP正常推进",
                ),
                tomorrow_top_tasks=["限时12分钟独立完成1道水平地面板块临界变式题"],
                variant_problems=[
                    VariantProblem(
                        problem_id="vp_01",
                        subject="物理",
                        target_topic="板块共速临界拉力",
                        source_mistake_ref="板块模型静摩擦力临界判断",
                        difficulty=DifficultyTier.MEDIUM,
                        question_latex="质量为 $M=2\\text{ kg}$ 的木板置于光滑水平面上...",
                        solution_steps_latex="临界加速度 $a_m = \\mu g = 2\\text{ m/s}^2$...",
                        verified_passed=True,
                        verifier_notes="牛顿第二定律受力与量纲独立核验无误",
                    )
                ],
                student_facing_message_draft="子轩今晚板块问题抓得很准！",
            )
            store.save_daily_report(draft_report)

            r_upd_draft = client.post(
                f"/api/students/{slug}/reports/2026-12-07/update-draft",
                json={"student_facing_message_draft": "子轩今晚板块临界问题抓得很准，明天按三步法做1道巩固！"},
            )
            self.assertEqual(r_upd_draft.status_code, 200)
            self.assertIn("三步法", r_upd_draft.json()["report"]["student_facing_message_draft"])

            r_confirm = client.post(
                f"/api/students/{slug}/reports/2026-12-07/confirm",
                json={"distill_to_playbook": True, "apply_master_plan_note": "板块模型已建立三步临界意识"},
            )
            self.assertEqual(r_confirm.status_code, 200)
            self.assertEqual(r_confirm.json()["report"]["status"], "confirmed")
            self.assertEqual(len(r_confirm.json()["distill_outcomes"]), 1)

            # 6. 校验共性问题库已彻底脱敏（无“陈子轩”或“子轩”字样），并支持追加“一坑多治”解法 v2
            r_pb = client.get("/api/playbook/cards")
            self.assertEqual(r_pb.status_code, 200)
            cards = r_pb.json()["cards"]
            self.assertEqual(len(cards), 1)
            card0 = cards[0]
            self.assertNotIn("陈子轩", card0["typical_symptom"])
            self.assertNotIn("子轩", card0["typical_symptom"])

            r_evolve = client.post(
                "/api/playbook/evolve",
                json={
                    "card_id": card0["card_id"],
                    "method_title": "陈子轩错题衍生的a-F图像斜率直观拆解法",
                    "applicable_student_tier": "图像思维较强的冲刺65+分段学生",
                    "teaching_steps": "针对子轩容易漏判临界点的问题，直接画 a-F 折线拐点图辅助判断。",
                    "verification_action": "画出双物块 a-F 图像并标出拐点横坐标",
                },
            )
            self.assertEqual(r_evolve.status_code, 200)
            self.assertEqual(r_evolve.json()["version"], "v2")
            evolved_card = r_evolve.json()["card"]
            self.assertEqual(len(evolved_card["solutions"]), 2)
            # 验证手动追加分支同样强制通过了隐私姓名脱敏锁
            self.assertNotIn("陈子轩", evolved_card["solutions"][1]["method_title"])
            self.assertNotIn("子轩", evolved_card["solutions"][1]["teaching_steps"])

            r_search = client.post(
                "/api/playbook/search",
                json={"query": "板块模型 静摩擦力 临界", "subject": "物理"},
            )
            self.assertEqual(r_search.status_code, 200)
            self.assertGreaterEqual(len(r_search.json()["hits"]), 1)

            # 7. 媒体目录越权访问拦截测试 + 设置脱敏回显测试 + 置顶接口测试
            r_forbidden = client.get("/api/media", params={"path": "../.env"})
            self.assertEqual(r_forbidden.status_code, 403)

            r_settings = client.get("/api/settings")
            self.assertEqual(r_settings.status_code, 200)
            self.assertTrue(r_settings.json()["has_api_key"])
            self.assertIn("****", r_settings.json()["zhipu_api_key_masked"])
            self.assertNotIn("testsecret", r_settings.json()["zhipu_api_key_masked"])

            r_pin = client.post("/api/window/topmost", json={"pinned": False})
            self.assertEqual(r_pin.status_code, 200)
            self.assertFalse(r_pin.json()["desired_pinned"])

    def test_real_workspace_data_smoke_check(self) -> None:
        """对当前工作区执行只读冒烟校验：若本地已初始化生产库，验证学生列表、既有复盘报告与媒体路由均可正常读取"""
        if not (PROJECT_ROOT / "data" / "tutor_workspace.db").exists():
            self.skipTest("本地生产库尚未初始化")

        prod_client = TestClient(create_app(disable_llm=True))
        r_stu = prod_client.get("/api/students")
        self.assertEqual(r_stu.status_code, 200)
        students = r_stu.json()["students"]
        self.assertGreaterEqual(len(students), 1)

        stu_with_report = next((s for s in students if s.get("latest_report_date")), None)
        if stu_with_report is not None:
            slug = stu_with_report["slug"]
            r_date = stu_with_report["latest_report_date"]
            r_rep = prod_client.get(f"/api/students/{slug}/reports/{r_date}")
            self.assertEqual(r_rep.status_code, 200)
            rep_payload = r_rep.json()
            if rep_payload["screenshots"]:
                first_media_url = rep_payload["screenshots"][0]["url"]
                r_img = prod_client.get(first_media_url)
                self.assertEqual(r_img.status_code, 200)
                self.assertTrue(r_img.headers["content-type"].startswith("image/"))

        r_pb = prod_client.get("/api/playbook/cards")
        self.assertEqual(r_pb.status_code, 200)
        self.assertIn("stats", r_pb.json())


if __name__ == "__main__":
    unittest.main()
