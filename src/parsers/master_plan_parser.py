from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional

from src.models.student_schema import StudentProfile, StudentStatus
from src.storage.student_store import StudentStore

KNOWN_SUBJECTS = ("数学", "物理", "化学", "生物", "英语", "语文", "政治", "历史", "地理")


def _load_local_group_bindings() -> dict[str, dict[str, object]]:
    """可选从本地未入库配置 data/local_bindings.json 读取群聊与微信昵称映射（保护学生隐私不进入公开源码）"""
    cfg_path = Path(__file__).resolve().parent.parent.parent / "data" / "local_bindings.json"
    if cfg_path.exists():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def make_student_slug(student_name: str) -> str:
    """生成稳定、文件系统安全的学生目录标识（保留中文姓名便于老师直接在文件夹浏览 + 短哈希防重名）"""
    clean = re.sub(r'[<>:"/\\|?*\s]+', "_", student_name.strip()).strip("_")
    return clean or ("stu_" + hashlib.md5(student_name.encode("utf-8")).hexdigest()[:6])


def read_document_as_markdown(file_path: Path) -> str:
    """支持读取 .md / .txt / .docx / .pdf 格式的《精准提分规划》总文档"""
    suffix = file_path.suffix.lower()
    if suffix in {".md", ".txt", ".markdown"}:
        for enc in ("utf-8", "utf-8-sig", "gb18030"):
            try:
                return file_path.read_text(encoding=enc)
            except UnicodeDecodeError:
                continue
        return file_path.read_text(encoding="utf-8", errors="replace")

    if suffix == ".docx":
        from docx import Document

        doc = Document(str(file_path))
        blocks: list[str] = []
        for para in doc.paragraphs:
            t = para.text.strip()
            if not t:
                continue
            style_name = (para.style.name or "").lower() if para.style else ""
            if "heading 1" in style_name:
                blocks.append(f"# {t}")
            elif "heading 2" in style_name:
                blocks.append(f"## {t}")
            elif "heading 3" in style_name:
                blocks.append(f"### {t}")
            else:
                blocks.append(t)
        for table in doc.tables:
            for r_idx, row in enumerate(table.rows):
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                blocks.append("| " + " | ".join(cells) + " |")
                if r_idx == 0:
                    blocks.append("| " + " | ".join(["---"] * len(cells)) + " |")
        return "\n\n".join(blocks)

    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(p.strip() for p in pages if p.strip())

    raise ValueError(f"暂不支持的总规划文档后缀: {suffix}")


def _extract_first_score(patterns: list[str], text: str, min_total: float = 250.0) -> Optional[float]:
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            try:
                val = float(m.group(1))
                if min_total <= val <= 750:
                    return val
            except ValueError:
                continue
    return None


def parse_master_plan_file(file_path: Path) -> tuple[StudentProfile, str]:
    """
    解析《精准提分规划》总文档，提取结构化 StudentProfile 并返回完整原始文本以锁定 v1.0 基线。
    """
    raw_md = read_document_as_markdown(file_path)
    stem = file_path.stem.strip()

    is_archived = stem.startswith("归档_") or "归档_" in raw_md[:80]
    clean_stem = re.sub(r"^归档[_\s]*", "", stem)

    # 提取姓名与省份选科：例如 "林知夏·精准提分规划（山东高三物化生）"
    m_title = re.match(r"^([^·•\-_（(]+)[·•\-_]?.*?(?:[（(]([^）)]+)[）)]?)?$", clean_stem)
    student_name = m_title.group(1).strip() if m_title else clean_stem[:6]
    region_subjects = (m_title.group(2) or "").strip() if m_title else ""

    # 若正文中有显式“姓名：XXX”，二次校验
    m_name_body = re.search(r"姓名[*：:\s]+([\u4e00-\u9fff]{2,4})", raw_md)
    if m_name_body:
        student_name = m_name_body.group(1).strip()

    if not region_subjects:
        first_h1 = re.search(r"^#\s+.*?[（(]([^）)]+)[）)]", raw_md, flags=re.MULTILINE)
        if first_h1:
            region_subjects = first_h1.group(1).strip()

    # 提取基准总分、短期目标总分、长期目标总分
    baseline_score = _extract_first_score(
        [
            r"赋分总分[为：:\s]*(\d{3}(?:\.\d+)?)",
            r"裸分合计[为：:\s]*(\d{3}(?:\.\d+)?)",
            r"总分[：:\s]*(\d{3}(?:\.\d+)?)",
        ],
        raw_md,
    )
    short_target = _extract_first_score(
        [
            r"短期目标[^\n]{0,30}?(\d{3}(?:\.\d+)?)\s*[分+]?",
            r"下次考试[^\n]{0,20}?(\d{3}(?:\.\d+)?)",
        ],
        raw_md,
    )
    long_target = _extract_first_score(
        [
            r"长期目标[^\n]{0,25}?(\d{3}(?:\.\d+)?)\s*分?",
            r"高考冲\s*(\d{3}(?:\.\d+)?)",
        ],
        raw_md,
    )

    # 提取各科基准或单科目标摘要
    subj_benchmarks: dict[str, str] = {}
    for subj in KNOWN_SUBJECTS:
        matches = re.findall(rf"{subj}(?:裸分)?\s*\d{{2,3}}(?:\.\d+)?(?:\s*[-~、赋分]+\s*\d{{2,3}})?", raw_md[:1200])
        if matches:
            subj_benchmarks[subj] = " / ".join(dict.fromkeys(matches))

    # 提取重点攻克学科
    focus_subjects: list[str] = []
    m_focus = re.search(r"重点(?:攻克|提分|突破)(?:学科|科目)[*：:\s]*([^\n。]+)", raw_md)
    if m_focus:
        for subj in KNOWN_SUBJECTS:
            if subj in m_focus.group(1):
                focus_subjects.append(subj)
    if not focus_subjects or len(focus_subjects) == 1:
        for subj in ("物理", "数学", "化学", "英语"):
            if subj not in focus_subjects and re.search(
                rf"(重点突破{subj}|{subj}\s*重点提升|{subj}基础薄弱|减少{subj}|###\s*\*\*[（(1-4）)]*{subj})",
                raw_md,
            ):
                focus_subjects.append(subj)
    if not focus_subjects:
        focus_subjects = ["数学", "物理"]

    # 提取核心思路总纲
    core_strategy = ""
    m_core = re.search(r"核心思路[：:\s]*([^\n*]+)", raw_md)
    if m_core:
        core_strategy = m_core.group(1).strip()
    else:
        for line in raw_md.splitlines()[1:25]:
            clean_l = re.sub(r"[#*>\-\s]+", " ", line).strip()
            if len(clean_l) >= 18 and ("目标" in clean_l or "问题" in clean_l or "核心" in clean_l):
                core_strategy = clean_l[:120]
                break

    # 提取核心痛点标题列表
    weaknesses: list[str] = []
    for m_w in re.finditer(r"(?:###|\*\*)\s*[（(①②③④⑤1-5][）).、]?\s*([^\n*#]{3,28})", raw_md[:3500]):
        w_txt = m_w.group(1).strip()
        if any(k in w_txt for k in ("薄弱", "粗心", "不集中", "低效", "慢", "不明确", "着急", "不会", "不足", "压力")):
            if w_txt not in weaknesses:
                weaknesses.append(w_txt)

    binding = _load_local_group_bindings().get(student_name, {})
    slug = make_student_slug(student_name)

    profile = StudentProfile(
        slug=slug,
        student_name=student_name,
        status=StudentStatus.ARCHIVED if is_archived else StudentStatus.ACTIVE,
        region_subjects=region_subjects,
        chat_group_name=str(binding.get("chat_group_name", "")),
        wechat_aliases=list(binding.get("wechat_aliases", [])),
        baseline_total_score=baseline_score,
        short_term_target_score=short_target,
        long_term_target_score=long_target,
        subject_benchmarks=subj_benchmarks,
        focus_subjects=focus_subjects,
        core_strategy=core_strategy,
        key_weaknesses_from_plan=weaknesses[:8],
        current_plan_version="v1.0",
    )
    return profile, raw_md


def import_plan_directory(plan_dir: Path, store: StudentStore) -> list[StudentProfile]:
    """批量导入 plan_v0 目录下的全部《精准提分规划》文档并锁定 v1.0 原始基线"""
    imported: list[StudentProfile] = []
    for path in sorted(plan_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in {".md", ".txt", ".docx", ".pdf"}:
            continue
        profile, raw_md = parse_master_plan_file(path)
        store.upsert_student(profile, master_plan_markdown=raw_md, lock_as_v1_baseline=True)
        imported.append(profile)
    return imported
