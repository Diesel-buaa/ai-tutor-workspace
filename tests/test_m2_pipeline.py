from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.llm.zhipu_client import extract_json_object
from src.models.student_schema import (
    ConceptMasteryNode,
    CorrectionRule,
    DailyReviewReport,
    DifficultyTier,
    ErrorCategory,
    StudentStatus,
)
from src.parsers.master_plan_parser import import_plan_directory
from src.storage.student_store import StudentStore


class TestM2StoreAndPlanBaseline(unittest.TestCase):
    def test_import_sample_plans_and_v1_immutability(self) -> None:
        plan_dir = Path(__file__).resolve().parent.parent / "examples" / "sample_plans"
        with tempfile.TemporaryDirectory() as tmp:
            store = StudentStore(Path(tmp))
            profiles = import_plan_directory(plan_dir, store)
            self.assertEqual(len(profiles), 3)

            lin = store.get_student("林知夏")
            self.assertIsNotNone(lin)
            assert lin is not None
            self.assertEqual(lin.status, StudentStatus.ACTIVE)
            self.assertEqual(lin.short_term_target_score, 570.0)
            self.assertEqual(lin.long_term_target_score, 650.0)

            v1_before, cur_before = store.get_master_plans(lin.slug)
            self.assertTrue(len(v1_before) > 300)
            self.assertEqual(v1_before, cur_before)

            # 微调当前总规划 -> 版本升为 v1.1，且原始 v1.0 基线纹丝不动
            new_ver = store.update_master_plan_revision(
                lin.slug,
                new_markdown=cur_before + "\n\n## 阶段补充：带电粒子运动3天突破",
                revision_note="物理先切换为2.5小时粒子运动专题课",
            )
            self.assertEqual(new_ver, "v1.1")
            v1_after, cur_after = store.get_master_plans(lin.slug)
            self.assertEqual(v1_before, v1_after)
            self.assertIn("版本演进记录 v1.1", cur_after)

            # 测试一键快照回滚：回滚至修改前的快照后，恢复 v1.0
            snaps = store.list_snapshots(lin.slug)
            self.assertEqual(len(snaps), 1)
            ok = store.rollback_to_snapshot(lin.slug, snaps[0]["snapshot_id"])
            self.assertTrue(ok)
            restored_prof = store.get_student("林知夏")
            assert restored_prof is not None
            self.assertEqual(restored_prof.current_plan_version, "v1.0")

    def test_incremental_concept_merge_and_correction_layer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StudentStore(Path(tmp))
            plan_dir = Path(__file__).resolve().parent.parent / "examples" / "sample_plans"
            import_plan_directory(plan_dir, store)
            zhou = store.get_student("周明远")
            assert zhou is not None

            n1 = ConceptMasteryNode(
                node_id="",
                subject="物理",
                module_topic="单杆切割磁感线动量守恒",
                error_category=ErrorCategory.MODELING_STARTUP,
                specific_symptom="不会判断安培力冲量与合外力是否为零",
                difficulty_tier=DifficultyTier.MEDIUM,
                evidence_refs=["2026-12-03 分屏#05"],
                last_seen_date="2026-12-03",
            )
            store.merge_concept_nodes(zhou.slug, [n1])

            n2 = ConceptMasteryNode(
                node_id="",
                subject="物理",
                module_topic="单杆切割磁感线动量守恒",
                error_category=ErrorCategory.MODELING_STARTUP,
                specific_symptom="漏写电荷量 q = Delta Phi / R",
                difficulty_tier=DifficultyTier.MEDIUM,
                evidence_refs=["2026-12-04 分屏#02"],
                last_seen_date="2026-12-04",
            )
            merged = store.merge_concept_nodes(zhou.slug, [n2])
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0].occurrence_count, 2)
            self.assertIn("安培力冲量", merged[0].specific_symptom)
            self.assertIn("电荷量", merged[0].specific_symptom)
            self.assertEqual(len(merged[0].evidence_refs), 2)

            rule = CorrectionRule(
                rule_id="corr_01",
                created_at="2026-12-04 23:00",
                scenario="数学圆锥曲线联立",
                wrong_assumption="不理解韦达定理概念",
                correct_judgment="概念清楚，是去分母通分时习惯心算跳步导致正负号抄错",
            )
            rules = store.add_correction_rule(zhou.slug, rule)
            self.assertEqual(len(rules), 1)

            rep = DailyReviewReport(
                report_id="rep_zhou_20261203",
                student_slug=zhou.slug,
                student_name=zhou.student_name,
                teaching_date="2026-12-03",
                today_objective_timeline=["完成物理电磁感应答疑 [分屏#05]"],
                tomorrow_top_tasks=["独立重做单杆含容母题1道"],
                student_facing_message_draft="今天问得很及时！明天先把这道母题合上答案重推一遍原始方程。",
            )
            md_p = store.save_daily_report(rep)
            self.assertTrue(md_p.exists())

    def test_extract_json_object_robustness(self) -> None:
        fenced = '思考完毕，输出如下：\n```json\n{"status": "ok", "count": 2}\n```'
        self.assertEqual(extract_json_object(fenced)["count"], 2)


if __name__ == "__main__":
    unittest.main()
