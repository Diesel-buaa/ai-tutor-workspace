"""
里程碑 M3 — 跨学生《共性问题与破局解法自进化库》管理与检索台 (m3_playbook_cli.py)

支持命令行与交互式菜单（双击 启动M3共性教研问题库.bat）：
  [1] 冷启动灌库：提炼 plan_v0 团队归档核心 SOP + 脱敏蒸馏已有的每日复盘错题入库
  [2] 关键词/错因症状检索：按学科、知识点或学生典型错误表象智能检索历史破局招式
  [3] 以图搜教研库：输入任意新题图/错题照片路径 -> 智谱 glm-4.6v 识图 -> 检索同类历史问题卡
  [4] “一坑多治”新解法迭代录入：针对某个老卡点录入你的新创讲法，自动追加为 v2 / v3 分支
  [5] 浏览当前全部共性问题卡片总目录
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.playbook_engine import PlaybookEngine
from src.llm.zhipu_client import ZhipuTutorLLM
from src.models.student_schema import DifficultyTier, ErrorCategory, MistakeDiagnosisItem
from src.storage.playbook_store import PlaybookStore
from src.storage.student_store import StudentStore


def print_hits(query_desc: str, hits: list) -> None:
    print("\n" + "=" * 72)
    print(f"🔍 检索条件：{query_desc}")
    print(f"🎯 共命中 {len(hits)} 张跨学生共性教研卡：")
    print("-" * 72)
    if not hits:
        print("  （暂未找到匹配度达标的共性问题卡）")
    for idx, h in enumerate(hits, 1):
        c = h.card
        print(
            f"  {idx}. 【{c.subject}】{c.title} ({c.card_id}) | 综合匹配分: {h.hybrid_score:.2f} "
            f"(向量:{h.vector_score:.2f} / 图谱:{h.graph_entity_score:.2f})"
        )
        print(f"     匹配依据: {h.match_reason}")
        print(f"     典型卡点: {c.typical_symptom[:100]}")
        for s in c.solutions:
            print(f"     🛠️ 解法 [{s.version}] {s.method_title} (适用: {s.applicable_student_tier} | 复用 {s.hit_count} 次)")
            first_line = s.teaching_steps.replace("\n", " ")[:120]
            print(f"        步骤摘要: {first_line}...")
        print()
    print("=" * 72 + "\n")


def run_seed_and_distill_existing(engine: PlaybookEngine, stu_store: StudentStore) -> None:
    print("\n🌱 [1/2] 正在从 plan_v0 团队总纲提炼核心伴学 SOP 种子卡并生成智谱 embedding-3 向量...")
    seeds = engine.seed_core_methodology_from_plan_v0()
    print(f"  -> 核心方法论种子库就绪（基础 SOP 卡 {len(seeds)} 张）。")

    print("\n🧪 [2/2] 正在扫描已有学生复盘报告，自动脱敏蒸馏实战学科错题卡...")
    for stu in stu_store.list_students():
        rep_files = sorted((stu_store.student_folder(stu.slug) / "reports").glob("*.json"), reverse=True)
        for rf in rep_files[:1]:
            rep = stu_store.load_daily_report(stu.slug, rf.stem)
            if rep and rep.mistake_diagnoses:
                outcomes = engine.distill_from_daily_report(
                    report=rep,
                    extra_forbidden_names=stu.wechat_aliases,
                )
                for oc in outcomes:
                    print(f"  -> {oc.summary}")

    idx_path = engine.store.playbook_dir / "PLAYBOOK_INDEX.md"
    print(f"\n✅ 共性问题库初始化/蒸馏完毕！总目录请查看: {idx_path}\n")


def interactive_menu(engine: PlaybookEngine, stu_store: StudentStore) -> None:
    print("=" * 70)
    print("   数理伴学私教 AI 工作台 — 里程碑 M3 跨学生共性教研问题与解法库")
    print("=" * 70)
    print("  [1] 一键初始化/更新：导入 plan_v0 团队核心 SOP + 脱敏蒸馏最新复盘错题")
    print("  [2] 智能检索：输入知识点、公式或学生卡点现象 -> 秒查过往破局讲法")
    print("  [3] 以图搜库：输入新题截图路径 -> 视觉识别模型并检索历史同类解法卡")
    print("  [4] 一坑多治迭代：为已有卡点录入新创破局讲法（自动演化 v1 -> v2）")
    print("  [5] 列出当前全部共性问题卡片清单")
    print("  [0] 退出")
    print("=" * 70)

    choice = input("请输入序号选择功能 [默认 5]: ").strip() or "5"
    if choice == "1":
        run_seed_and_distill_existing(engine, stu_store)
    elif choice == "2":
        q = input("请输入要检索的问题特征/卡点描述（如：循环机理图配平不会找比例 / 物理不会列原始方程）: ").strip()
        subj = input("限定学科（可选，直接回车搜全科）: ").strip() or None
        if q:
            hits = engine.search(q, subject=subj, top_k=3)
            print_hits(q, hits)
    elif choice == "3":
        img_str = input("请输入题目图片路径: ").strip().strip('"')
        p = Path(img_str)
        if not p.exists():
            print(f"❌ 找不到图片: {p}")
            return
        feat, hits = engine.search_by_image(p, top_k=3)
        print_hits(f"[图像特征提取] {feat}", hits)
    elif choice == "4":
        subj = input("学科（如 化学 / 物理 / 数学）: ").strip() or "化学"
        topic = input("针对的题型或卡点模型名称: ").strip()
        stuck = input("学生典型卡住的步骤描述: ").strip()
        new_sol = input("你新摸索出的有效破局讲法步骤: ").strip()
        tier = input("该新讲法适用的学生类型（如 冲高分提速型 / 基础极弱直观型）: ").strip()
        if topic and new_sol:
            m = MistakeDiagnosisItem(
                subject=subj,
                topic_model=topic,
                difficulty=DifficultyTier.MEDIUM,
                error_category=ErrorCategory.MODELING_STARTUP,
                specific_stuck_step=stuck or topic,
                teacher_method_used=new_sol,
            )
            oc = engine.distill_mistake_item(
                mistake=m,
                teacher_override_solution=new_sol,
                applicable_tier_hint=tier,
            )
            print(f"\n🎉 演化完成：{oc.summary}\n")
    elif choice == "5":
        cards = engine.store.list_cards()
        print(f"\n📚 当前共性问题库共 {len(cards)} 张卡片 (总索引: {engine.store.playbook_dir / 'PLAYBOOK_INDEX.md'})：")
        for c in cards:
            vers = "/".join(f"{s.version}:{s.method_title}" for s in c.solutions)
            print(f"  • [{c.card_id}] 【{c.subject}】{c.title} | 累计命中:{c.total_hits} | 解法({len(c.solutions)}): {vers}")
        print()


def main() -> None:
    parser = argparse.ArgumentParser(description="里程碑 M3 跨学生共性问题与破局解法库工具")
    parser.add_argument("--seed", action="store_true", help="冷启动导入团队SOP并蒸馏既有复盘错题")
    parser.add_argument("--search", type=str, default="", help="按文本/症状检索共性问题库")
    parser.add_argument("--subject", type=str, default="", help="学科过滤")
    parser.add_argument("--search-image", type=str, default="", help="以图搜共性问题库")
    parser.add_argument("--evolve-demo", action="store_true", help="运行跨学生同类卡点智能推送与 v1->v2 解法进化实测")

    args = parser.parse_args()
    data_root = PROJECT_ROOT / "data"
    pb_store = PlaybookStore(data_root)
    stu_store = StudentStore(data_root)
    llm = ZhipuTutorLLM(env_path=PROJECT_ROOT / ".env")
    engine = PlaybookEngine(store=pb_store, llm=llm)

    if args.seed:
        run_seed_and_distill_existing(engine, stu_store)
        return

    if args.search:
        hits = engine.search(args.search, subject=args.subject or None, top_k=3)
        print_hits(args.search, hits)
        return

    if args.search_image:
        feat, hits = engine.search_by_image(Path(args.search_image), top_k=3)
        print_hits(f"[以图搜库] {feat}", hits)
        return

    if args.evolve_demo:
        print("\n=== 🧪 实测场景：新学生【周明远】遇到同类化学循环机理配平卡点 ===")
        demo_query = "化学催化循环流程图里中间产物太多看花眼，不知道怎么找反应物和生成物以及氧化剂还原剂物质的量比例"
        hits = engine.search(demo_query, subject="化学", top_k=2)
        print_hits(f"新学生提问智能匹配 -> {demo_query}", hits)

        print("=== 🚀 实测一坑多治进化：老师对代数基础稍好的学生采用全新【分步半反应加合消去中间体法】讲通，归档入库 ===")
        new_mistake = MistakeDiagnosisItem(
            subject="化学",
            topic_model="氧化还原反应方程式配平（催化循环机理图总反应推导）",
            difficulty=DifficultyTier.MEDIUM,
            error_category=ErrorCategory.MODELING_STARTUP,
            specific_stuck_step="周明远在看催化循环机理环时容易把催化剂和中间体混进总反应，找不准NOx与NH3计量比",
            teacher_method_used=(
                "分步机理叠加消去法（适合已懂分步反应但看花眼的学生）：先顺着循环箭头写出每一步分反应式，"
                "把箭头一进一出的循环中间体像代数方程加减消元一样左右划掉，剩下的净进物质与净出物质直接按电子转移守恒配平系数。"
            ),
            student_mastery_verdict="用代数加减消去中间体后立刻独立配平成功",
        )
        oc = engine.distill_mistake_item(
            mistake=new_mistake,
            forbidden_names=["周明远", "林知夏", "青梧"],
            applicable_tier_hint="化学60~78分、代数消元思维较强但看机理环易漏物质的学生",
            source_date="2026-12-08",
        )
        print(f"✅ 演化结果：{oc.summary}")
        updated_card = pb_store.get_card(oc.card_id)
        if updated_card:
            print(f"📄 更新后的卡片现拥有 {len(updated_card.solutions)} 套破局方案：")
            for s in updated_card.solutions:
                print(f"   - [{s.version}] {s.method_title}（适用：{s.applicable_student_tier}）")
        return

    interactive_menu(engine, stu_store)


if __name__ == "__main__":
    main()
