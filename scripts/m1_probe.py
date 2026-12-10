"""
里程碑 M1 — 自动采集探针与真机破冰工具 (m1_probe.py)

支持三种模式：
1. 本机三端窗口与 WorkBuddy 技能体检 (--inspect)
2. 企微主力 / 个微备用 真机全自动抓取探针 (--collect --group <群名> --student <学生名>)
3. 本地 data/inbox 目录扫描解析测试 (--scan-inbox)
无参数直接运行时进入中文交互菜单（支持双击 .bat 一键启动）。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.install_workbuddy_skill import install_skill
from src.collectors.base_adapter import CollectorTarget
from src.collectors.inbox_watcher import InboxWatcher
from src.collectors.ui_collector import (
    WeChatUIAdapter,
    WeComUIAdapter,
    _find_top_windows,
    safe_folder_name,
)
from src.models.chat_schema import DailyCollectionBatch, SourcePlatform
from src.parsers.session_slicer import SessionSlicer


def save_batch_result(batch: DailyCollectionBatch) -> Path:
    out_dir = PROJECT_ROOT / "data" / "raw_dumps"
    out_dir.mkdir(parents=True, exist_ok=True)
    clean_id = safe_folder_name(batch.batch_id)
    out_file = out_dir / f"{clean_id}.json"
    out_file.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    return out_file


def print_batch_summary(batch: DailyCollectionBatch, saved_path: Path) -> None:
    print("\n" + "=" * 64)
    print(f"✅ 自动采集与切片完成！结果已保存至:\n   {saved_path}")
    print("-" * 64)
    print(f"  来源平台   : {batch.source_platform.value}")
    print(f"  群聊名称   : {batch.chat_group_name}")
    print(f"  学生姓名   : {batch.student_name}")
    print(f"  原始消息数 : {batch.raw_message_count} 条")
    print(f"  抓取题图数 : {batch.image_count} 张")
    print(f"  语音转写数 : {batch.voice_transcribed_count} 条")
    print(f"  答疑事件包 : {len(batch.episodes)} 个")
    print("-" * 64)
    for i, ep in enumerate(batch.episodes, 1):
        print(f"  [事件包 #{i}] ({ep.start_time} ~ {ep.end_time}) | 消息 {len(ep.messages)} 条 | 题图 {len(ep.image_paths)} 张 | 过滤寒暄 {ep.filtered_noise_count} 条")
        for m in ep.messages[:5]:
            preview = (m.text_content or "").replace("\n", " ")[:60]
            img_tag = f" [图:{Path(m.media_path).name}]" if m.media_path else ""
            print(f"     - [{m.sender_role.value}] {m.sender_name}: {preview}{img_tag}")
        if len(ep.messages) > 5:
            print(f"     ... (其余 {len(ep.messages) - 5} 条已存入 JSON)")
    print("=" * 64 + "\n")


def run_inspect() -> Path:
    print("\n[1/2] 正在同步安装 WorkBuddy 导出技能包 (workbuddy-wecom-exporter)...")
    skill_paths = install_skill()
    for p in skill_paths:
        print(f"  -> 已部署至: {p}")

    print("\n[2/2] 正在探测桌面端【企业微信】、【WorkBuddy】与【个人微信】窗口状态...")
    wecom = WeComUIAdapter()
    wechat = WeChatUIAdapter()
    wb_wins = _find_top_windows(
        ["WorkBuddy", "CodeBuddy"],
        ["Chrome_WidgetWin"],
        exe_names=["WorkBuddy.exe", "CodeBuddy.exe"],
    )

    report = {
        "inspected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "workbuddy_skill_paths": [str(p) for p in skill_paths],
        "workbuddy_windows": [
            {"hwnd": h, "title": t, "class": c}
            for h, t, c in wb_wins
        ],
        "wecom": wecom.inspect_window_structure(max_depth=4),
        "wechat": wechat.inspect_window_structure(max_depth=4),
    }

    out_dir = PROJECT_ROOT / "data" / "raw_dumps"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "ui_tree_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n--- 客户端在线状态摘要 ---")
    print(f"  企业微信 (主力B) : {'🟢 已检测到窗口 (' + report['wecom'].get('window_title', '') + ')' if report['wecom']['available'] else '⚪ 未检测到打开的窗口'}")
    print(f"  WorkBuddy (主力A): {'🟢 已检测到窗口' if report['workbuddy_windows'] else '⚪ 未检测到前台窗口 (技能已安装就绪)'}")
    print(f"  个人微信 (备用轨): {'🟢 已检测到窗口 (' + report['wechat'].get('window_title', '') + ')' if report['wechat']['available'] else '⚪ 未检测到打开的窗口'}")
    print(f"\n📄 详细窗口控件树报告已生成: {report_path}\n")
    return report_path


def run_ui_collect(
    group_name: str,
    student_name: str,
    platform_choice: str = "wecom",
    teacher_alias: str = "老师",
) -> Path:
    adapter = WeComUIAdapter() if platform_choice == "wecom" else WeChatUIAdapter()
    plat_enum = SourcePlatform.WECOM_UI if platform_choice == "wecom" else SourcePlatform.WECHAT_UI

    print(f"\n🚀 即将开始自动巡检 [{platform_choice.upper()}] 群聊: 【{group_name}】")
    print("⚠️ 请在接下来约 5~15 秒内暂时不要移动鼠标或敲击键盘...")

    target = CollectorTarget(
        student_name=student_name,
        chat_group_name=group_name,
        platform=plat_enum,
        teacher_aliases=["我", teacher_alias],
        auto_transcribe_voice=True,
        capture_images=True,
    )
    media_root = PROJECT_ROOT / "data" / "media"
    raw_msgs = adapter.collect_group_today(target, media_root=media_root)

    slicer = SessionSlicer(episode_gap_minutes=25)
    batch = slicer.build_batch(
        messages=raw_msgs,
        student_name=student_name,
        chat_group_name=group_name,
        source_platform=plat_enum,
    )
    saved = save_batch_result(batch)
    print_batch_summary(batch, saved)
    return saved


def run_scan_inbox(student_name: str = "测试学生") -> list[Path]:
    inbox_dir = PROJECT_ROOT / "data" / "inbox"
    slicer = SessionSlicer()
    saved_files: list[Path] = []

    def _on_file(path: Path) -> None:
        print(f"📥 发现待导入文件: {path.name}")
        batch = slicer.parse_file(path, student_name=student_name)
        out = save_batch_result(batch)
        watcher.archive_processed_file(path)
        print_batch_summary(batch, out)
        saved_files.append(out)

    watcher = InboxWatcher(inbox_dir=inbox_dir, on_file_ready=_on_file)
    found = watcher.scan_existing()
    if not found:
        print(f"\n📭 当前 {inbox_dir} 中暂无待处理文件。")
        print("   (你可以让 WorkBuddy 将群聊导出到该目录，或拖入微信导出的 .txt/.csv/.html/.json 文件)\n")
    return saved_files


def interactive_menu() -> None:
    print("=" * 64)
    print("   数理私教 AI 工作台 — 里程碑 M1 真机自动采集探针")
    print("=" * 64)
    print("  [1] 一键体检：安装 WorkBuddy 导出技能 + 探测本机企微/个微窗口结构")
    print("  [2] 企微主力抓取测试：自动打开指定【企业微信】群抓取文字+语音转写+题图")
    print("  [3] 个微备用抓取测试：自动打开指定【个人微信】群/好友抓取文字+语音转写+题图")
    print("  [4] 扫描本地 Inbox 目录：解析 WorkBuddy 投递文件或 ex-skill 导出文件")
    print("  [0] 退出")
    print("=" * 64)

    choice = input("请输入序号选择功能 [默认 1]: ").strip() or "1"
    if choice == "1":
        run_inspect()
    elif choice in ("2", "3"):
        plat = "wecom" if choice == "2" else "wechat"
        plat_cn = "企业微信" if choice == "2" else "个人微信"
        group = input(f"请输入要在【{plat_cn}】中自动查找并抓取的群名/联系人名称: ").strip()
        if not group:
            print("❌ 群名不能为空。")
            return
        student = input(f"请输入该群对应的学生姓名 [默认与群名相同 '{group}']: ").strip() or group
        run_ui_collect(group_name=group, student_name=student, platform_choice=plat)
    elif choice == "4":
        student = input("请输入默认关联的学生姓名 [默认 '测试学生']: ").strip() or "测试学生"
        run_scan_inbox(student_name=student)
    else:
        print("已退出。")


def main() -> None:
    parser = argparse.ArgumentParser(description="里程碑 M1 自动采集探针工具")
    parser.add_argument("--inspect", action="store_true", help="安装 WorkBuddy Skill 并输出窗口结构诊断报告")
    parser.add_argument("--collect", action="store_true", help="执行 UIAutomation 真机群聊自动抓取")
    parser.add_argument("--platform", choices=["wecom", "wechat"], default="wecom", help="目标客户端: wecom 或 wechat")
    parser.add_argument("--group", type=str, default="", help="目标群聊或好友名称")
    parser.add_argument("--student", type=str, default="", help="对应学生姓名")
    parser.add_argument("--scan-inbox", action="store_true", help="扫描并解析 data/inbox 目录文件")

    args = parser.parse_args()

    if args.inspect:
        run_inspect()
    elif args.collect:
        if not args.group:
            parser.error("--collect 模式必须指定 --group <群聊名称>")
        run_ui_collect(
            group_name=args.group,
            student_name=args.student or args.group,
            platform_choice=args.platform,
        )
    elif args.scan_inbox:
        run_scan_inbox(student_name=args.student or "测试学生")
    else:
        interactive_menu()


if __name__ == "__main__":
    main()
