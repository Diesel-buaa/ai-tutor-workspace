from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.agents.playbook_engine import PlaybookEngine
from src.models.student_schema import DifficultyTier, ErrorCategory, MistakeDiagnosisItem
from src.storage.playbook_store import PlaybookStore


class TestM3PlaybookEvolution(unittest.TestCase):
    def test_seed_retrieval_privacy_and_v1_to_v2_branching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pb_store = PlaybookStore(Path(tmp))
            engine = PlaybookEngine(store=pb_store, llm=None)

            # 1. 冷启动灌入团队核心方法论卡片
            seeds = engine.seed_core_methodology_from_plan_v0()
            self.assertEqual(len(seeds), 4)
            self.assertTrue((Path(tmp) / "playbook" / "PLAYBOOK_INDEX.md").exists())

            # 2. 检索物理原始方程卡点 -> 命中 pb_phys_sop001
            hits = engine.search("学生遇到复杂物理大题不知道选谁做研究对象，不会把条件翻译成原始方程", subject="物理")
            self.assertGreaterEqual(len(hits), 1)
            self.assertEqual(hits[0].card.card_id, "pb_phys_sop001")

            # 3. 脱敏蒸馏新问题卡（确认学生真名与微信昵称被彻底剥离）
            m1 = MistakeDiagnosisItem(
                subject="化学",
                topic_model="催化循环机理图氧化还原配平",
                difficulty=DifficultyTier.MEDIUM,
                error_category=ErrorCategory.MODELING_STARTUP,
                specific_stuck_step="林知夏(青梧)看不清循环机理图里的进出箭头，找不准NO与NH3比例",
                teacher_method_used="让林知夏先用红笔圈净反应物生成物，再算整体升降价",
            )
            oc1 = engine.distill_mistake_item(
                m1,
                forbidden_names=["林知夏", "青梧"],
                source_date="2026-12-03",
            )
            self.assertEqual(oc1.action, "created_new_card")
            saved_card = pb_store.get_card(oc1.card_id)
            assert saved_card is not None
            self.assertNotIn("林知夏", saved_card.typical_symptom)
            self.assertNotIn("青梧", saved_card.typical_symptom)
            self.assertNotIn("林知夏", saved_card.solutions[0].teaching_steps)
            self.assertEqual(len(saved_card.solutions), 1)

            # 4. 第二位学生遇到同类卡点，老师用差异化新招式突破 -> 自动进化追加 v2 分支（一坑多治）
            m2 = MistakeDiagnosisItem(
                subject="化学",
                topic_model="催化循环机理图氧化还原配平",
                difficulty=DifficultyTier.MEDIUM,
                error_category=ErrorCategory.MODELING_STARTUP,
                specific_stuck_step="周明远看不清循环机理图里的进出箭头，把催化剂混入总反应",
                teacher_method_used="分步反应代数加减消元法：写出各步分反应后左右划去循环中间体",
            )
            oc2 = engine.distill_mistake_item(
                m2,
                forbidden_names=["周明远"],
                applicable_tier_hint="代数运算基础较好学生",
                source_date="2026-12-08",
            )
            self.assertEqual(oc2.action, "appended_new_solution_branch")
            self.assertEqual(oc2.solution_version, "v2")

            evolved = pb_store.get_card(oc1.card_id)
            assert evolved is not None
            self.assertEqual(len(evolved.solutions), 2)
            self.assertEqual(evolved.total_hits, 2)
            self.assertNotIn("周明远", evolved.solutions[1].teaching_steps)


if __name__ == "__main__":
    unittest.main()
