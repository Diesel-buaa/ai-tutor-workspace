# Tutor Codex Workspace（数理伴学私教 AI 工作台）

> 面向高中全科/数理精品伴学导师的**本地优先（Local-First）多模态学情复盘、提分总纲对齐与跨学生教研自进化桌面软件**。  
> 采用极简 **Codex × Antigravity** 通栏分屏桌面交互，支持 Windows 11 原生无黑框 `.exe` 启动、窗口一键置顶贴靠企业微信、以及凌晨 `01:05` 无人值守定时批量复盘。

---

## 核心特性

1. **双轨零误触自动群聊巡检（`[01:00, 次日 01:00)` 教学日窗口）**
   - **主力通道（企业微信 5.0 外部互通群）**：结合 Windows 11 系统原生离线中文 OCR（`Windows.Media.Ocr`）实现左侧会话识别切群、顶部群名校验与**右侧聊天窗零点击纯悬停滚轮翻页截屏**，从物理层面杜绝误改群名或误触通话。
   - **应急备用通道**：兼容个人微信桌面巡检、`data/inbox/` 目录热监听（支持 WorkBuddy / `ex-skill` 导出的 `.json/.txt/.csv/.html/.md`）以及网页端多张截图直接拖拽导入。

2. **《精准提分规划》基线锁定与四层记忆架构（L1–L4）**
   - **L1 可溯源证据链**：报告中每一条答疑轨迹与错题卡点均绑定 `[分屏#xx]` 标签，点击即可当场调阅原群高清截图核实。
   - **L2 动态薄弱知识图谱 & 永久纠偏层**：增量合并每位学生的学科薄弱节点（严禁笼统归因于“粗心”，强制按四分流定位最先卡住的具体步骤）；师机商议中老师对 AI 的纠正会自动沉淀为该学生的长期 `CorrectionRule`。
   - **L3 提分总纲双版本防偏航对照**：导入 `.md/.docx/.pdf/.txt` 总规划时自动锁定永久只读的 `v1.0` 初心基线，同时维护随月考演进的 `v1.x` 当前执行版，实时监控作息熬夜红线与重点突破学科偏航，支持一键历史快照回滚。
   - **L4 跨学生《共性问题与破局解法》自进化库**：融合 `LightRAG` 低维知识实体 + 高维解题模型双层图谱与 `embedding-3` 稠密向量混合检索；归档时自动剥离学生真实姓名与微信昵称，支持**以图搜库**与同一卡点多套差异化解法（`v1 → v2 → v3`，“一坑多治”）持续生长。

3. **多模态精读 + 独立 Verifier 变式巩固题验算 + 高清公式长图导出**
   - 调用智谱 `glm-4.6v` 分批精读群聊分屏与手写草稿，结合 `glm-4.7` 生成结构化复盘草案与 1–2 道同模型变式巩固题，并由**独立 `Verifier` 角色**逐题重算核验（含化学方程式原子个数与电荷守恒、数理代数推导核查）。
   - 内置本地离线 `KaTeX` + `mhchem` 数理化公式渲染引擎与 `html2canvas` 2x 高清导学卡片导出器，一键生成温暖米白纸感 `.png` 指引长图发入伴学群。

4. **原生桌面软件体验与夜间无人值守（M4–M5）**
   - 提供 Codex 浅色 / Antigravity 深色双主题无框通栏界面，支持 `HWND_TOPMOST` 原生置顶贴靠；
   - 编译为无黑色命令框的原生 Windows `.exe` 并驻留系统托盘（`pystray`），支持顶栏**一键批量连跑全部在读生**或开启 `APScheduler` 每日凌晨 `01:05` 自动巡检与晨起气泡通知。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Collect["采集层 (01:00 ~ 次日01:00)"]
        A1["企业微信 5.0 视觉巡检\n(离线 WinOCR + 零点击滚轮)"]
        A2["个人微信巡检 / Inbox 热监听\n(.txt / .csv / .html / .json / 题图)"]
    end

    subgraph Brain["多模态诊断与双步验算层 (智谱 BigModel)"]
        B1["glm-4.6v 视觉精读\n群聊气泡 + 拍题手写批注"]
        B2["glm-4.7 总纲对齐合成\n错因四分流 + GOOD&BAD + 明日任务"]
        B3["独立 Verifier 裁判\n守恒/代数推导验算变式题"]
    end

    subgraph Memory["本地混合记忆与教研进化库 (SQLite + Markdown)"]
        M1["L1/L2 学生档案与动态薄弱图谱\n+ 永久纠偏层 + 版本快照回滚"]
        M2["L3 《精准提分规划》\nv1.0 锁定基线 vs v1.x 执行版"]
        M3["L4 跨学生共性问题与破局解法库\n(LightRAG 实体图谱 + Embedding-3)"]
    end

    subgraph Desktop["原生桌面工作台 (Edge App + FastAPI + Tray)"]
        D1["Codex × Antigravity 通栏界面\n原图核对 / Copilot 商议 / KaTeX 长图导出"]
        D2["系统托盘常驻 & APScheduler\n凌晨 01:05 自动批量巡检"]
    end

    A1 & A2 --> B1 --> B2 --> B3 --> D1
    M1 & M2 <--> B2
    M3 <-->|"检索推送 / 脱敏蒸馏 v1→v2"| B2
    D2 --> A1
```

---

## 快速开始（Windows 10 / 11）

### 1. 环境准备

要求本机安装 **Python 3.11+**、**Node.js 18+**（仅用于拉取本地离线公式渲染静态包）及 **Microsoft Edge**（Windows 11 自带）。

```powershell
# 1. 创建并激活虚拟环境
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 2. 安装前端本地离线公式与长图渲染依赖 (KaTeX + mhchem + Marked + html2canvas)
npm install --prefix src/web/vendor

# 3. 配置智谱开放平台 API Key
Copy-Item .env.example .env
# 打开 .env 填入 ZHIPU_API_KEY=你的密钥
```

### 2. 编译并启动无黑框原生桌面软件

```powershell
# 一键生成应用图标并编译原生 Windows GUI 启动器 (数理伴学私教AI工作台.exe)
.\.venv\Scripts\python.exe scripts\build_desktop_app.py
```

编译完成后，直接双击项目根目录下的 **`数理伴学私教AI工作台.exe`**（也可将其直接复制/发送快捷方式到电脑桌面）：
- 首次启动若 `plan_v0/` 为空，系统会自动加载 [`examples/sample_plans/`](examples/sample_plans) 中的三位脱敏示例学生档案供体验；
- 点击左侧栏顶部 **`+`** 号即可上传真实学生的《精准提分规划》（`.md / .docx / .pdf / .txt`）锁定 `v1.0` 基线建档；
- 右下角系统托盘图标支持随时唤醒窗口、立即批量连跑全部在读生、开启每日凌晨 `01:05` 自动巡检或彻底退出后台服务。

*(开发调试时也可直接运行 `启动AI私教桌面工作台.bat` 查看实时控制台日志。)*

---

## 运行自动化测试

项目内置覆盖 M1–M5 全链路的 14 项离线单元与接口集成测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## 隐私与本地数据安全设计

- **100% 本地透明存储**：所有学生档案、原群截图、每日复盘 Markdown 与 SQLite 数据库均保存在本地 `data/` 目录下（已在 `.gitignore` 中严格排除，绝不上传代码仓库）。
- **跨学生教研库强制脱敏锁**：个体错题归档蒸馏至 L4《共性问题与破局解法库》时，系统自动对学生真实姓名及所有群内微信昵称执行硬性替换清洗。

---

## License

[MIT License](LICENSE)
