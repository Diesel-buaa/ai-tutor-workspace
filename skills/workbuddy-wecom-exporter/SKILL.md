---
name: workbuddy-wecom-exporter
description: 将企业微信指定师生答疑小群的当日聊天记录无损导出为标准 JSON/Markdown 文件，直接投递至本地私教 AI 工作台监听目录。当用户触发每日答疑群归档或定时导出企业微信聊天记录时调用。
---

# 企业微信师生答疑无损导出技能 (WorkBuddy -> AI-Weixin Inbox)

## 核心原则（严禁违背）
1. **绝对忠于原文**：本技能仅做**结构化无损搬运**，严禁对老师或学生的原话进行概括、改写、删减或主观总结！数理符号、公式表达、数字必须 100% 原样保留。
2. **保留双边完整对话**：同时保留学生与老师双方的每一条发言、时间戳、语音转写文本及图片/文件附件标记。

## 执行步骤
1. **读取目标群聊**：调用企业微信消息连接器，获取指定群聊（或过去 24 小时内有新消息的预设学生小群）的完整聊天记录。
2. **结构化转换**：将每个群聊的记录输出为如下标准 JSON 结构（或带元数据的标准对话文本）：
   ```json
   {
     "source_platform": "workbuddy",
     "chat_group_name": "群聊完整名称",
     "student_name": "学生姓名或昵称",
     "teacher_names": ["老师昵称"],
     "collected_at": "YYYY-MM-DD HH:MM:SS",
     "messages": [
       {
         "timestamp": "YYYY-MM-DD HH:MM:SS",
         "sender_name": "发送人昵称",
         "msg_type": "text | voice | image | file",
         "text_content": "原话文本或语音转文字内容",
         "media_path": "若可获取本地图片/附件路径则填入，否则留空"
       }
     ]
   }
   ```
3. **落盘投递至监听目录**：
   - 将文件直接写入项目本地路径：`<PROJECT_ROOT>\data\inbox\`
   - 文件命名规范：`wb_<群聊名称>_<YYYYMMDD_HHMMSS>.json`（UTF-8 编码）。
   - 若群内包含图片附件且支持转存，一并保存至 `<PROJECT_ROOT>\data\media\inbox_assets\` 并在 `media_path` 中填入绝对路径。
