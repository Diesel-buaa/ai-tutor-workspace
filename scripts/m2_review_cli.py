"""
里程碑 M2 — 《提分规划总文档》基线管理 + 智谱多模态每日复盘与师机商议工具 (m2_review_cli.py)

支持命令行自动化与中文交互式菜单（双击 启动M2每日复盘商议.bat 即可使用）：
  [1] 批量同步 plan_v0 目录下的《精准提分规划》总文档并查看学生基线列表
  [2] 对已有采集批次运行【智谱多模态学情诊断 + 总纲对齐 + 独立验算变式题】
  [3] 一键全自动串联：【企微真机自动采集 (01:00~次日01:00) -> 智谱 AI 诊断出稿】
  [4] 进入【审阅微调式师机商议 & 一键确认归档】（支持实时自然语言改稿与沉淀永久纠偏准则）
  [5] 档案版本快照列表与一键回滚（Rollback）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.m1_probe import run_ui_collect
from src.agents.daily_review_agent import DailyReviewAgent
from src.llm.zhipu_client import ZhipuTutorLLM
from src.models.chat_schema import DailyCollectionBatch
from src.models.student_schema import DailyReviewReport
from src.parsers.master_plan_parser import import_plan_directory
from src.storage.student_store import StudentStore


def print_report_overview(report: DailyReviewReport, md_path: Path) -> None:
    print("\n" + "=" * 72)
    print(f"📋 【{report.student_name}】每日伴学复盘与明日规划草案 ({report.teaching_date})  [状态: {report.status}]")
    print(f"📄 完整排版文档 (含 LaTeX 公式): {md_path}")
    print("-" * 72)
    print("【一、今日轨迹摘要】")
    for item in report.today_objective_timeline[:6]:
        print(f"  • {item}")
    print("\n【二、核心卡点诊断 (四分流)】")
    for idx, m in enumerate(report.mistake_diagnoses, 1):
        ev = f" ({','.join(m.evidence_pages)})" if m.evidence_pages else ""
        print(f"  {idx}. [{m.subject}·{m.difficulty.value}] {m.topic_model}{ev}")
        print(f"     错因: {m.error_category.value} | 卡点: {m.specific_stuck_step}")
    print(f"\n【三、总规划对齐状态】: {report.goal_alignment.alignment_status.value}")
    if report.goal_alignment.drift_warning:
        print(f"  🚨 偏航/作息预警: {report.goal_alignment.drift_warning}")
    print(f"  📌 总纲对照: {report.goal_alignment.master_plan_comparison[:140]}...")
    print("\n【四、明日核心任务 (Top 1~3)】")
    for idx, t in enumerate(report.tomorrow_top_tasks, 1):
        print(f"  {idx}. {t}")
    print(f"\n【五、独立验算变式巩固题】: 共生成 {len(report.variant_problems)} 道 "
          f"(验算通过 {sum(1 for v in report.variant_problems if v.verified_passed)} 道)")
    for idx, v in enumerate(report.variant_problems, 1):
        print(f"  - 变式 {idx} [{v.subject}·{v.difficulty.value}] {v.target_topic} | 验算备注: {v.verifier_notes[:70]}")
    print("=" * 72 + "\n")


def run_analyze_batch(
    store: StudentStore,
    student_name: str,
    batch_json_path: Path,
    teaching_date: Optional[str] = None,
    skip_head_pages: int = 0,
) -> tuple[DailyReviewReport, Path]:
    batch = DailyCollectionBatch.model_validate_json(batch_json_path.read_text(encoding="utf-8"))
    if skip_head_pages > 0 and batch.episodes:
        for ep in batch.episodes:
            if len(ep.messages) > skip_head_pages:
                ep.messages = ep.messages[skip_head_pages:]
                ep.image_paths = ep.image_paths[skip_head_pages:]

    llm = ZhipuTutorLLM(env_path=PROJECT_ROOT / ".env")
    agent = DailyReviewAgent(llm=llm, store=store)

    print(f"\n🧠 正在调用智谱多模态大模型 ({llm.vlm_model} + {llm.reasoning_model}) 分析【{student_name}】的群聊实录...")
    print("   (包含：分批视觉识图 -> 对照《精准提分规划》诊断 -> 生成变式题 -> 独立 Verifier 深度验算，约需 35~60 秒)")
    report = agent.generate_daily_review_draft(
        student_slug_or_name=student_name,
        batch=batch,
        teaching_date=teaching_date,
    )
    md_path = store.student_folder(report.student_slug) / "reports" / f"{report.teaching_date}_复盘与明日规划.md"
    print_report_overview(report, md_path)
    return report, md_path


def interactive_discussion_loop(store: StudentStore, report: DailyReviewReport) -> None:
    llm = ZhipuTutorLLM(env_path=PROJECT_ROOT / ".env")
    agent = DailyReviewAgent(llm=llm, store=store)
    md_path = store.student_folder(report.student_slug) / "reports" / f"{report.teaching_date}_复盘与明日规划.md"

    while True:
        print("💬 【师机商议微调台】")
        print("  - 直接输入修改意见或学情纠正（如：‘她化学不是没看懂图，是升降价没看整体；明天任务减为2项’），AI 将实时改稿并沉淀永久纠偏规则")
        print("  - 输入 'y' 一键确认归档（自动生成版本快照 + 更新 L2 薄弱知识图谱）")
        print("  - 输入 'q' 暂存草案退出")
        user_in = input("\n请输入商议意见或指令 [y/q/修改意见]: ").strip()
        if not user_in or user_in.lower() == "q":
            print(f"已暂存草案：{md_path}")
            break
        if user_in.lower() == "y":
            tweak = input("是否需要将本次调整同步记录到《精准提分规划总文档》演进日志？(直接回车跳过，输入说明则升级为 v1.x): ").strip()
            distill_ans = input("☑ 是否同步将今日典型卡点脱敏蒸馏至《跨学生共性问题库》？[默认回车=收录 / 输入 n=跳过]: ").strip().lower()
            do_distill = distill_ans not in ("n", "no", "0")
            final_md, snap_id, outcomes = agent.confirm_and_archive_report(
                report,
                apply_master_plan_note=tweak or None,
                distill_to_playbook=do_distill,
            )
            print(f"\n🎉 已确认归档！\n  • 终稿路径: {final_md}\n  • 保护快照: {snap_id} (可随时一键回滚)")
            for oc in outcomes:
                print(f"  • 📚 共性教研库演化: {oc.summary}")
            print()
            break

        print("\n⏳ Agent 正在根据您的意见修订草案并检查永久纠偏规则...")
        report, reply, new_rule = agent.discuss_and_revise_report(report, user_in)
        print(f"\n🤖 教研参谋回复：{reply}")
        if new_rule:
            print(
                f"📌 已自动提取并写入【永久纠偏层】：[场景: {new_rule.scenario}] "
                f"避免误判「{new_rule.wrong_assumption}」 -> 遵循「{new_rule.correct_judgment}」"
            )
        print_report_overview(report, md_path)


def interactive_menu(store: StudentStore) -> None:
    plan_dir = PROJECT_ROOT / "plan_v0"
    if plan_dir.exists() and not store.list_students():
        import_plan_directory(plan_dir, store)

    print("=" * 68)
    print("   数理伴学私教 AI 工作台 — 里程碑 M2 总纲建档与复盘商议中心")
    print("=" * 68)
    print("  [1] 同步/查看 plan_v0 学生《精准提分规划》基线档案列表")
    print("  [2] 选择现有采集数据包 -> 运行智谱 AI 诊断 + 变式题 + 师机商议")
    print("  [3] 一键全自动连跑：企微自动抓群 (01:00~次日01:00) -> 智谱 AI 复盘商议")
    print("  [4] 打开已有复盘报告继续【师机商议微调 / 确认归档】")
    print("  [5] 查看学生档案历史快照 / 一键回滚 (Rollback)")
    print("  [0] 退出")
    print("=" * 68)

    choice = input("请输入功能序号 [默认 2]: ").strip() or "2"

    if choice == "1":
        if plan_dir.exists():
            import_plan_directory(plan_dir, store)
        students = store.list_students()
        print("\n--- 已建档学生基线列表 ---")
        for s in students:
            print(
                f"  [{s.status.value:8s}] {s.student_name} ({s.region_subjects}) | "
                f"总分: {s.baseline_total_score or '?'} -> 短期 {s.short_term_target_score or '?'} -> 长期 {s.long_term_target_score or '?'} | "
                f"重点: {','.join(s.focus_subjects)} | 总纲版本: {s.current_plan_version}"
            )
    elif choice == "2":
        dumps = sorted((PROJECT_ROOT / "data" / "raw_dumps").glob("batch_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not dumps:
            print("❌ data/raw_dumps 下暂无采集批次文件，请先使用功能 [3] 或运行 M1 采集。")
            return
        print("\n最近采集的数据包：")
        for idx, p in enumerate(dumps[:8], 1):
            print(f"  [{idx}] {p.name}")
        pick = int(input("请选择数据包序号 [默认 1]: ").strip() or "1") - 1
        chosen = dumps[max(0, min(pick, len(dumps) - 1))]
        b_preview = DailyCollectionBatch.model_validate_json(chosen.read_text(encoding="utf-8"))
        stu = input(f"关联学生真名 [默认 '{b_preview.student_name}']: ").strip() or b_preview.student_name
        t_date = input("归属教学日 YYYY-MM-DD [直接回车自动推断]: ").strip() or None
        report, _ = run_analyze_batch(store, stu, chosen, teaching_date=t_date)
        interactive_discussion_loop(store, report)
    elif choice == "3":
        stu = input("请输入要自动巡检并复盘的学生姓名 [默认 '林知夏']: ").strip() or "林知夏"
        prof = store.get_student(stu)
        default_grp = prof.chat_group_name if prof and prof.chat_group_name else stu
        grp = input(f"请输入企微群名称 [默认 '{default_grp}']: ").strip() or default_grp
        batch_path = run_ui_collect(group_name=grp, student_name=stu, platform_choice="wecom")
        report, _ = run_analyze_batch(store, stu, batch_path)
        interactive_discussion_loop(store, report)
    elif choice == "4":
        stu = input("请输入学生姓名 [默认 '林知夏']: ").strip() or "林知夏"
        prof = store.get_student(stu)
        if not prof:
            print("❌ 未找到该学生档案。")
            return
        rep_files = sorted((store.student_folder(prof.slug) / "reports").glob("*.json"), reverse=True)
        if not rep_files:
            print("❌ 该学生暂无复盘报告。")
            return
        for idx, rf in enumerate(rep_files, 1):
            print(f"  [{idx}] {rf.stem}")
        pick = int(input("请选择报告序号 [默认 1]: ").strip() or "1") - 1
        rep = DailyReviewReport.model_validate_json(rep_files[pick].read_text(encoding="utf-8"))
        md_p = store.student_folder(prof.slug) / "reports" / f"{rep.teaching_date}_复盘与明日规划.md"
        print_report_overview(rep, md_p)
        interactive_discussion_loop(store, rep)
    elif choice == "5":
        stu = input("请输入学生姓名 [默认 '林知夏']: ").strip() or "林知夏"
        prof = store.get_student(stu)
        if not prof:
            print("❌ 未找到该学生档案。")
            return
        snaps = store.list_snapshots(prof.slug)
        if not snaps:
            print("暂无历史快照。")
            return
        for idx, s in enumerate(snaps, 1):
            print(f"  [{idx}] {s['snapshot_id']}  ({s['created_at']})")
        rb = input("输入要回滚的快照序号（直接回车取消）: ").strip()
        if rb.isdigit() and 1 <= int(rb) <= len(snaps):
            target_snap = snaps[int(rb) - 1]["snapshot_id"]
            if store.rollback_to_snapshot(prof.slug, target_snap):
                print(f"✅ 已成功回滚至快照: {target_snap}")


def main() -> None:
    parser = argparse.ArgumentParser(description="里程碑 M2 每日复盘诊断与师机商议工具")
    parser.add_argument("--import-plans", action="store_true", help="批量导入 plan_v0 总文档")
    parser.add_argument("--analyze", action="store_true", help="对指定采集批次执行智谱多模态复盘诊断")
    parser.add_argument("--student", type=str, default="林知夏", help="学生姓名")
    parser.add_argument("--batch", type=str, default="", help="batch JSON 路径")
    parser.add_argument("--teaching-date", type=str, default="", help="指定归属教学日 YYYY-MM-DD")
    parser.add_argument("--skip-head-pages", type=int, default=0, help="跳过开头早于01:00的旧分屏页数")
    parser.add_argument("--discuss", type=str, default="", help="对指定日期报告发送一句老师商议修改意见")
    parser.add_argument("--confirm", action="store_true", help="确认归档指定日期报告")

    args = parser.parse_args()
    store = StudentStore(PROJECT_ROOT / "data")

    if args.import_plans:
        profiles = import_plan_directory(PROJECT_ROOT / "plan_v0", store)
        print(f"✅ 已导入 {len(profiles)} 份总规划文档。")
        return

    if args.analyze:
        if not args.batch:
            parser.error("--analyze 需配合 --batch <json路径>")
        run_analyze_batch(
            store=store,
            student_name=args.student,
            batch_json_path=Path(args.batch),
            teaching_date=args.teaching_date or None,
            skip_head_pages=args.skip_head_pages,
        )
        return

    if args.discuss:
        prof = store.get_student(args.student)
        if not prof or not args.teaching_date:
            parser.error("--discuss 需指定有效的 --student 与 --teaching-date")
        rep = store.load_daily_report(prof.slug, args.teaching_date)
        if not rep:
            raise FileNotFoundError(f"未找到 {args.student} 在 {args.teaching_date} 的报告")
        llm = ZhipuTutorLLM(env_path=PROJECT_ROOT / ".env")
        agent = DailyReviewAgent(llm=llm, store=store)
        rep, reply, rule = agent.discuss_and_revise_report(rep, args.discuss)
        print(f"🤖 参谋回复: {reply}")
        if rule:
            print(f"📌 新增永久纠偏规则: {rule.model_dump_json()}")
        return

    if args.confirm:
        prof = store.get_student(args.student)
        if not prof or not args.teaching_date:
            parser.error("--confirm 需指定有效的 --student 与 --teaching-date")
        rep = store.load_daily_report(prof.slug, args.teaching_date)
        if not rep:
            raise FileNotFoundError(f"未找到 {args.student} 在 {args.teaching_date} 的报告")
        llm = ZhipuTutorLLM(env_path=PROJECT_ROOT / ".env")
        agent = DailyReviewAgent(llm=llm, store=store)
        md_p, snap, outcomes = agent.confirm_and_archive_report(rep)
        print(f"✅ 已归档: {md_p} (快照: {snap})")
        for oc in outcomes:
            print(f"  📚 共性库演化: {oc.summary}")
        return

    interactive_menu(store)


if __name__ == "__main__":
    main()
