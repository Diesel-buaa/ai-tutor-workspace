from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from datetime import datetime
from PIL import Image

from src.collectors.inbox_watcher import InboxWatcher
from src.collectors.ui_collector import (
    build_group_match_tokens,
    extract_local_images_from_cf_html,
    images_nearly_identical,
    safe_folder_name,
    sanitize_search_query,
)
from src.collectors.win_ocr import (
    OcrLineBox,
    check_page_against_window,
    compute_teaching_window,
    contains_earlier_date_divider,
    parse_divider_datetime,
)
from src.models.chat_schema import MessageType, RawChatMessage, SenderRole, SourcePlatform
from src.parsers.session_slicer import SessionSlicer, is_noise_message


class TestM1CollectorAndSlicer(unittest.TestCase):
    def setUp(self) -> None:
        self.slicer = SessionSlicer(episode_gap_minutes=25)

    def test_noise_filter_preserves_math_and_images(self) -> None:
        noise = RawChatMessage(msg_id="1", text_content="收到老师！", sender_role=SenderRole.STUDENT)
        self.assertTrue(is_noise_message(noise))

        math_short = RawChatMessage(msg_id="2", text_content="a>1", sender_role=SenderRole.STUDENT)
        self.assertFalse(is_noise_message(math_short))

        img_msg = RawChatMessage(
            msg_id="3",
            msg_type=MessageType.IMAGE,
            text_content="[图片]",
            media_path="data/media/stu/img_001.png",
            sender_role=SenderRole.STUDENT,
        )
        self.assertFalse(is_noise_message(img_msg))

    def test_episode_slicing_by_time_gap_and_new_image(self) -> None:
        msgs = [
            RawChatMessage(
                msg_id="m1",
                timestamp="2026-11-30 19:00",
                sender_name="张同学",
                sender_role=SenderRole.STUDENT,
                msg_type=MessageType.IMAGE,
                text_content="[图片]",
                media_path="data/media/张同学/2026-11-30/prob1.png",
            ),
            RawChatMessage(
                msg_id="m2",
                timestamp="2026-11-30 19:01",
                sender_name="张同学",
                sender_role=SenderRole.STUDENT,
                msg_type=MessageType.VOICE,
                text_content="老师这道导数含参单调性讨论我卡在求导后判别式符号了",
                voice_duration_sec=14,
            ),
            RawChatMessage(
                msg_id="m3",
                timestamp="2026-11-30 19:03",
                sender_name="李老师",
                sender_role=SenderRole.TEACHER,
                msg_type=MessageType.VOICE,
                text_content="先看最高次项系数 a 是否为 0，再对判别式 Delta = 4a^2 - 8a 做因式分解",
                voice_duration_sec=22,
            ),
            RawChatMessage(
                msg_id="m4",
                timestamp="2026-11-30 19:05",
                sender_name="张同学",
                sender_role=SenderRole.STUDENT,
                msg_type=MessageType.TEXT,
                text_content="好的老师",
            ),
            # 间隔 45 分钟后问第二道物理电磁感应题 -> 自动切分为第二个答疑事件包
            RawChatMessage(
                msg_id="m5",
                timestamp="2026-11-30 19:50",
                sender_name="张同学",
                sender_role=SenderRole.STUDENT,
                msg_type=MessageType.IMAGE,
                text_content="[图片]",
                media_path="data/media/张同学/2026-11-30/prob2_physics.png",
            ),
            RawChatMessage(
                msg_id="m6",
                timestamp="2026-11-30 19:51",
                sender_name="张同学",
                sender_role=SenderRole.STUDENT,
                msg_type=MessageType.TEXT,
                text_content="单杆切割含电容器这个加速度为什么是恒定的？",
            ),
        ]

        batch = self.slicer.build_batch(
            messages=msgs,
            student_name="张同学",
            chat_group_name="张同学高三数理伴学群",
            source_platform=SourcePlatform.WECOM_UI,
            date_str="2026-11-30",
        )

        self.assertEqual(len(batch.episodes), 2)
        self.assertEqual(batch.image_count, 2)
        self.assertEqual(batch.voice_transcribed_count, 2)
        self.assertEqual(len(batch.episodes[0].messages), 3)
        # m4 "好的老师" 在 m5 切分前统计为噪音
        self.assertEqual(batch.episodes[0].filtered_noise_count, 1)
        self.assertEqual(batch.episodes[0].image_paths, ["data/media/张同学/2026-11-30/prob1.png"])
        self.assertEqual(batch.episodes[1].image_paths, ["data/media/张同学/2026-11-30/prob2_physics.png"])

    def test_workbuddy_json_and_exskill_txt_inbox_ingestion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir()

            wb_payload = {
                "source_platform": "workbuddy",
                "chat_group_name": "王同学物理答疑群",
                "student_name": "王同学",
                "teacher_names": ["老师"],
                "messages": [
                    {
                        "timestamp": "2026-11-30 20:00:00",
                        "sender_name": "王同学",
                        "msg_type": "text",
                        "text_content": "老师，动量守恒在斜面滑块模型里是不是只有水平方向成立？",
                    },
                    {
                        "timestamp": "2026-11-30 20:02:00",
                        "sender_name": "老师",
                        "msg_type": "text",
                        "text_content": "完全正确！因为竖直方向支持力不等于总重力，合外力不为零，只能列水平方向动量守恒。",
                    },
                    {
                        "timestamp": "2026-11-30 20:03:00",
                        "sender_name": "王同学",
                        "msg_type": "text",
                        "text_content": "谢谢老师",
                    },
                ],
            }
            (inbox / "wb_王同学_20261130.json").write_text(
                json.dumps(wb_payload, ensure_ascii=False), encoding="utf-8"
            )

            txt_content = (
                "2026-11-30 21:10:00 陈同学: 老师，椭圆焦点三角形面积公式 b^2*tan(theta/2) 大题能直接用吗？\n"
                "2026-11-30 21:12:00 老师: 选填直接秒杀，解答题建议花两行用余弦定理+面积公式推导一下最稳不扣步骤分。\n"
                "2026-11-30 21:12:30 陈同学: 收到\n"
            )
            (inbox / "wechat_backup_chen.txt").write_text(txt_content, encoding="utf-8")

            parsed_batches = []

            def _cb(p: Path) -> None:
                b = self.slicer.parse_file(p, student_name="陈同学")
                parsed_batches.append(b)
                watcher.archive_processed_file(p)

            watcher = InboxWatcher(inbox_dir=inbox, on_file_ready=_cb)
            watcher.scan_existing()

            self.assertEqual(len(parsed_batches), 2)
            self.assertEqual(parsed_batches[0].source_platform, SourcePlatform.WORKBUDDY)
            self.assertEqual(len(parsed_batches[0].episodes[0].messages), 2)
            self.assertEqual(parsed_batches[1].source_platform, SourcePlatform.EXPORT_FILE)
            self.assertEqual(len(parsed_batches[1].episodes[0].messages), 2)
            # 确认原 inbox 已清空并移入 processed
            remaining = [f for f in inbox.iterdir() if f.is_file()]
            self.assertEqual(len(remaining), 0)
            self.assertEqual(len(list((inbox / "processed").iterdir())), 2)

    def test_sanitize_external_group_search_query(self) -> None:
        raw_group = "22:30🔵（11.21-1.4林知夏VIP专属陪伴群"
        cleaned = sanitize_search_query(raw_group, student_name="林知夏")
        self.assertEqual(cleaned, "林知夏VIP专属陪伴群")
        self.assertNotIn(":", safe_folder_name(raw_group))
        tokens = build_group_match_tokens(raw_group, "林知夏")
        self.assertIn("林知夏", tokens)

    def test_earlier_date_divider_detection(self) -> None:
        # 场景 1：晚间 22:30 运行 -> 教学窗为 [12-04 01:00, 12-05 01:00)
        ref_evening = datetime(2026, 12, 4, 22, 30)
        w_start, w_end = compute_teaching_window(ref_evening, cutoff_hour=1)
        self.assertEqual(w_start, datetime(2026, 12, 4, 1, 0))
        self.assertEqual(w_end, datetime(2026, 12, 5, 1, 0))

        # 当日 19:35 在窗口内 -> 不停止
        today_valid = [
            OcrLineBox("19:35", 450, 20, 50, 16),
            OcrLineBox("老师我昨天那道物理题重做了一遍", 160, 80, 280, 22),
        ]
        hit, _ = contains_earlier_date_divider(today_valid, reference_now=ref_evening, image_width=1000)
        self.assertFalse(hit)

        # 当日凌晨 0:41 早于当日 01:00 分界线 -> 立即触发停止！
        before_1am_same_day = [OcrLineBox("0:41", 450, 20, 45, 16)]
        hit_041, lbl_041 = contains_earlier_date_divider(before_1am_same_day, reference_now=ref_evening, image_width=1000)
        self.assertTrue(hit_041)
        self.assertEqual(lbl_041, "0:41")

        # 场景 2：凌晨 01:20 复盘刚收盘的周期 -> 教学窗为 [12-03 01:00, 12-04 01:00)
        late_night = datetime(2026, 12, 4, 1, 20)
        lw_start, lw_end = compute_teaching_window(late_night, cutoff_hour=1)
        self.assertEqual(lw_start, datetime(2026, 12, 3, 1, 0))
        self.assertEqual(lw_end, datetime(2026, 12, 4, 1, 0))

        # 0:41 (12-04 00:41) 与 昨天 22:40 (12-03 22:40) 均属于 [12-03 01:00, 12-04 01:00) -> 不停止！
        self.assertFalse(contains_earlier_date_divider([OcrLineBox("0:41", 450, 20, 45, 16)], reference_now=late_night)[0])
        self.assertFalse(contains_earlier_date_divider([OcrLineBox("昨天 22:40", 450, 20, 85, 16)], reference_now=late_night)[0])

        # 昨天 0:10 (12-03 00:10) 早于 12-03 01:00 -> 精准触发停止！(对应跨日凌晨真实分割线)
        hit_yest_010, lbl_010 = contains_earlier_date_divider(
            [OcrLineBox("昨天0：10", 450, 20, 85, 16)], reference_now=late_night
        )
        self.assertTrue(hit_yest_010)
        self.assertEqual(lbl_010, "昨天0：10")

        # 凌晨 1:15 新发消息 (>= 12-04 01:00) -> 判定为 only_after_end 跳过并继续上翻
        _, _, only_after = check_page_against_window(
            [OcrLineBox("1:15", 450, 20, 45, 16)], 1000, lw_start, lw_end, reference_now=late_night
        )
        self.assertTrue(only_after)

    def test_cf_html_image_extraction_and_scroll_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_img = Path(tmp) / "math_problem.png"
            img_a = Image.new("RGB", (400, 300), color=(255, 255, 255))
            img_b = Image.new("RGB", (400, 300), color=(255, 255, 255))
            img_c = Image.new("RGB", (400, 300), color=(20, 20, 20))
            img_a.save(fake_img, format="PNG")

            file_uri = fake_img.as_uri()
            html_payload = f'<html><body><img src="{file_uri}" /></body></html>'
            extracted = extract_local_images_from_cf_html(html_payload)
            self.assertEqual(len(extracted), 1)
            self.assertEqual(extracted[0].resolve(), fake_img.resolve())

            self.assertTrue(images_nearly_identical(img_a, img_b))
            self.assertFalse(images_nearly_identical(img_a, img_c))

    def test_weekly_window_and_weekday_divider_parsing(self) -> None:
        # 2026-12-06 是星期日 (weekday=6)，近 7 天窗口应为 [2026-11-30 01:00, 2026-12-07 01:00)
        ref_sun = datetime(2026, 12, 6, 20, 0)
        w_start, w_end = compute_teaching_window(ref_sun, cutoff_hour=1, days=7)
        self.assertEqual(w_start, datetime(2026, 11, 30, 1, 0))
        self.assertEqual(w_end, datetime(2026, 12, 7, 1, 0))

        # 星期一 19:30 -> 2026-11-30 19:30 (在近 7 天窗口内，不应停止)
        dt_mon = parse_divider_datetime("星期一 19:30", reference_now=ref_sun)
        self.assertEqual(dt_mon, datetime(2026, 11, 30, 19, 30))
        hit_mon, _, _ = check_page_against_window([OcrLineBox("星期一 19:30", 450, 20, 90, 16)], 1000, w_start, w_end, ref_sun)
        self.assertFalse(hit_mon)

        # 星期三 21:00 -> 2026-12-02 21:00 (在窗口内)
        self.assertEqual(parse_divider_datetime("星期三 21:00", reference_now=ref_sun), datetime(2026, 12, 2, 21, 0))

        # 星期日 22:10 (与今天同星期 -> 7 天前即 2026-11-29 22:10，早于 11-30 01:00 -> 应精准触发停止！)
        dt_prev_sun = parse_divider_datetime("星期日 22:10", reference_now=ref_sun)
        self.assertEqual(dt_prev_sun, datetime(2026, 11, 29, 22, 10))
        hit_prev_sun, lbl, _ = check_page_against_window([OcrLineBox("星期日 22:10", 450, 20, 90, 16)], 1000, w_start, w_end, ref_sun)
        self.assertTrue(hit_prev_sun)
        self.assertEqual(lbl, "星期日 22:10")

        # 11月29日 18:00 -> 早于 11-30 01:00 -> 应触发停止
        hit_1129, _, _ = check_page_against_window([OcrLineBox("11月29日 18:00", 450, 20, 100, 16)], 1000, w_start, w_end, ref_sun)
        self.assertTrue(hit_1129)

        # 聊天正文中的"周日一起"、"放在周天吧"绝不能被误判为时间分割线！
        self.assertIsNone(parse_divider_datetime("周日一起", reference_now=ref_sun))
        self.assertIsNone(parse_divider_datetime("放在周天吧", reference_now=ref_sun))
        self.assertIsNone(parse_divider_datetime("11月29日作业", reference_now=ref_sun))


if __name__ == "__main__":
    unittest.main()
