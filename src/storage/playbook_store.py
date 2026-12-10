from __future__ import annotations

from contextlib import contextmanager
import json
import math
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

from src.models.playbook_schema import PlaybookMatchHit, PlaybookProblemCard


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-9 or norm_b <= 1e-9:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _char_bigrams(text: str) -> set[str]:
    clean = re.sub(r"[\s，。！？、：；（）()【】\[\]“”\"'·\-]+", "", (text or "").lower())
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _safe_filename(text: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\s]+', "_", (text or "").strip()).strip("_")
    return s[:40] or "card"


def render_playbook_card_markdown(card: PlaybookProblemCard) -> str:
    """将单张共性问题与多版本解法卡渲染为老师可直接阅读与复用的 Markdown 教研卡片"""
    entities_str = " ｜ ".join(f"`{e}`" for e in card.low_level_entities) if card.low_level_entities else "无"
    lines: list[str] = [
        f"# 【{card.subject}】{card.title} (`{card.card_id}`)",
        "",
        f"- **高阶思维模型 (High-Level Concept)**：`{card.high_level_concept}`",
        f"- **知识实体标签 (Low-Level Entities)**：{entities_str}",
        f"- **错因四分流**：`{card.error_category.value}` ｜ **典型难度**：`{card.difficulty_tier.value}` ｜ **跨学生累计命中**：`{card.total_hits} 次`",
        f"- **最后进化时间**：`{card.updated_at}`",
        "",
        "---",
        "",
        "## 一、 学生典型卡点表象（Problem Signature）",
        card.typical_symptom,
        "",
        "## 二、 深层认知与习惯根因",
        card.root_cause_diagnosis or "（见下方破局招式剖析）",
        "",
        f"## 三、 实战破局解法库（一坑多治 · 共 {len(card.solutions)} 种方案）",
        "",
    ]

    for sol in card.solutions:
        lines.extend(
            [
                f"### 🛠️ 解法 `{sol.version}`：{sol.method_title}",
                f"- **适用学生特征**：{sol.applicable_student_tier}",
                f"- **实战复用次数**：`{sol.hit_count}` ｜ **沉淀来源**：{sol.anonymized_source} (`{sol.created_at}`)",
                "",
                "**【拆解步骤与引导话术】**",
                sol.teaching_steps,
                "",
            ]
        )
        if sol.verification_action:
            lines.extend(
                [
                    "**【真懂检验动作 / 微变式】**",
                    sol.verification_action,
                    "",
                ]
            )

    return "\n".join(lines)


class PlaybookStore:
    """
    L4 跨学生共性教研问题库存储与 LightRAG 双层混合检索引擎：
    - 低维实体边 (Low-Level Entity Graph) + 高维概念边 (High-Level Concept Graph)
    - 智谱 embedding-3 稠密向量检索 + 实体图谱/字符二元组稀疏匹配融合打分
    - 所有卡片自动镜像输出至 data/playbook/cards/*.md 与总目录 PLAYBOOK_INDEX.md
    """

    def __init__(self, data_root: Path) -> None:
        self.data_root = data_root
        self.playbook_dir = data_root / "playbook"
        self.cards_dir = self.playbook_dir / "cards"
        self.db_path = data_root / "tutor_workspace.db"
        self.cards_dir.mkdir(parents=True, exist_ok=True)
        self._init_tables()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_tables(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS playbook_cards (
                    card_id TEXT PRIMARY KEY,
                    subject TEXT NOT NULL,
                    title TEXT NOT NULL,
                    high_level_concept TEXT,
                    error_category TEXT,
                    typical_symptom TEXT NOT NULL,
                    total_hits INTEGER NOT NULL DEFAULT 1,
                    card_json TEXT NOT NULL,
                    embedding_json TEXT,
                    markdown_path TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playbook_graph_edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    node_type TEXT NOT NULL,
                    node_label TEXT NOT NULL,
                    card_id TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0
                );

                CREATE INDEX IF NOT EXISTS idx_pb_graph_label ON playbook_graph_edges(node_label);
                CREATE INDEX IF NOT EXISTS idx_pb_subject ON playbook_cards(subject);
                """
            )

    @staticmethod
    def build_embedding_text(card: PlaybookProblemCard) -> str:
        sol_titles = "；".join(f"{s.method_title}: {s.teaching_steps[:120]}" for s in card.solutions)
        return (
            f"学科:{card.subject} | 标题:{card.title} | 模型:{card.high_level_concept} | "
            f"实体:{','.join(card.low_level_entities)} | 典型卡点:{card.typical_symptom} | "
            f"根因:{card.root_cause_diagnosis} | 解法:{sol_titles}"
        )

    def upsert_card(
        self,
        card: PlaybookProblemCard,
        embedding: Optional[list[float]] = None,
    ) -> Path:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not card.created_at:
            card.created_at = now_str
        card.updated_at = now_str

        # 清理同 card_id 旧名 markdown 文件，防止标题微调后残留双份文件
        for old_md in self.cards_dir.glob(f"{card.card_id}_*.md"):
            old_md.unlink(missing_ok=True)

        md_path = self.cards_dir / f"{card.card_id}_{_safe_filename(card.title)}.md"
        md_path.write_text(render_playbook_card_markdown(card), encoding="utf-8")

        emb_json: Optional[str] = json.dumps(embedding) if embedding else None

        with self._connect() as conn:
            if emb_json is None:
                prev = conn.execute(
                    "SELECT embedding_json FROM playbook_cards WHERE card_id = ?",
                    (card.card_id,),
                ).fetchone()
                if prev and prev["embedding_json"]:
                    emb_json = prev["embedding_json"]

            conn.execute(
                """
                INSERT INTO playbook_cards (
                    card_id, subject, title, high_level_concept, error_category,
                    typical_symptom, total_hits, card_json, embedding_json, markdown_path, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(card_id) DO UPDATE SET
                    subject=excluded.subject,
                    title=excluded.title,
                    high_level_concept=excluded.high_level_concept,
                    error_category=excluded.error_category,
                    typical_symptom=excluded.typical_symptom,
                    total_hits=excluded.total_hits,
                    card_json=excluded.card_json,
                    embedding_json=COALESCE(excluded.embedding_json, playbook_cards.embedding_json),
                    markdown_path=excluded.markdown_path,
                    updated_at=excluded.updated_at
                """,
                (
                    card.card_id,
                    card.subject,
                    card.title,
                    card.high_level_concept,
                    card.error_category.value,
                    card.typical_symptom,
                    card.total_hits,
                    card.model_dump_json(),
                    emb_json,
                    str(md_path),
                    now_str,
                ),
            )

            # 重建该卡片的 LightRAG 双层图谱关联边（低维实体边 + 高维思维模型边）
            conn.execute("DELETE FROM playbook_graph_edges WHERE card_id = ?", (card.card_id,))
            for ent in card.low_level_entities:
                lbl = ent.strip().lower()
                if lbl:
                    conn.execute(
                        "INSERT INTO playbook_graph_edges (node_type, node_label, card_id, weight) VALUES (?, ?, ?, ?)",
                        ("entity", lbl, card.card_id, 1.0),
                    )
            if card.high_level_concept.strip():
                conn.execute(
                    "INSERT INTO playbook_graph_edges (node_type, node_label, card_id, weight) VALUES (?, ?, ?, ?)",
                    ("concept", card.high_level_concept.strip().lower(), card.card_id, 1.25),
                )

        self._refresh_master_index()
        return md_path

    def get_card(self, card_id: str) -> Optional[PlaybookProblemCard]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT card_json FROM playbook_cards WHERE card_id = ?",
                (card_id,),
            ).fetchone()
        if not row:
            return None
        return PlaybookProblemCard.model_validate_json(row["card_json"])

    def list_cards(self, subject: Optional[str] = None) -> list[PlaybookProblemCard]:
        sql = "SELECT card_json FROM playbook_cards"
        params: tuple = ()
        if subject:
            sql += " WHERE subject = ?"
            params = (subject,)
        sql += " ORDER BY total_hits DESC, updated_at DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [PlaybookProblemCard.model_validate_json(r["card_json"]) for r in rows]

    def hybrid_search(
        self,
        query_text: str,
        query_embedding: Optional[list[float]] = None,
        subject_hint: Optional[str] = None,
        top_k: int = 3,
        min_score: float = 0.22,
    ) -> list[PlaybookMatchHit]:
        """
        借鉴 HKUDS/LightRAG 的双层混合检索引擎：
        同时计算：
          1. 智谱 embedding-3 语义向量余弦相似度 (捕获异词同义的深层卡点表达)
          2. 低维实体 + 高维模型图谱边命中 & 1-hop 同模型邻居扩散 + 中文二元组词汇重合度
        """
        q_low = (query_text or "").strip().lower()
        if not q_low:
            return []
        q_bigrams = _char_bigrams(q_low)

        with self._connect() as conn:
            rows = conn.execute(
                "SELECT card_id, subject, card_json, embedding_json FROM playbook_cards"
            ).fetchall()
            edge_rows = conn.execute(
                "SELECT node_type, node_label, card_id, weight FROM playbook_graph_edges"
            ).fetchall()

        # 统计直接命中的图谱节点与高维概念扩散
        direct_entity_hits: dict[str, list[str]] = {}
        hit_concepts: set[str] = set()
        concept_to_cards: dict[str, list[str]] = {}

        for er in edge_rows:
            ntype, nlabel, cid = er["node_type"], er["node_label"], er["card_id"]
            if ntype == "concept":
                concept_to_cards.setdefault(nlabel, []).append(cid)
            if len(nlabel) >= 2 and (nlabel in q_low or q_low in nlabel):
                direct_entity_hits.setdefault(cid, []).append(nlabel)
                if ntype == "concept":
                    hit_concepts.add(nlabel)

        hits: list[PlaybookMatchHit] = []
        for r in rows:
            card = PlaybookProblemCard.model_validate_json(r["card_json"])
            emb: list[float] = json.loads(r["embedding_json"]) if r["embedding_json"] else []

            # 1) 稠密向量分
            vec_score = _cosine_similarity(query_embedding, emb) if (query_embedding and emb) else 0.0

            # 2) 双层图谱实体与二元组字面分
            matched_ents = direct_entity_hits.get(card.card_id, [])
            ent_bonus = min(0.65, 0.22 * len(matched_ents))

            # 1-hop 高维概念图谱共现加分
            concept_low = card.high_level_concept.strip().lower()
            concept_hop_bonus = 0.15 if (concept_low and concept_low in hit_concepts) else 0.0

            card_surface = f"{card.title} {card.high_level_concept} {' '.join(card.low_level_entities)} {card.typical_symptom}"
            c_bigrams = _char_bigrams(card_surface)
            if q_bigrams and c_bigrams:
                inter = len(q_bigrams & c_bigrams)
                lexical_jaccard = inter / float(min(len(q_bigrams), len(c_bigrams)) * 0.6 + max(len(q_bigrams), len(c_bigrams)) * 0.4)
            else:
                lexical_jaccard = 0.0

            graph_score = min(1.0, ent_bonus + concept_hop_bonus + lexical_jaccard * 0.85)

            # 融合总分：有向量时 0.55*向量 + 0.45*图谱字面（或取显著高项保底）；无向量时纯图谱字面
            if query_embedding and emb:
                hybrid = max(0.55 * vec_score + 0.45 * graph_score, graph_score * 0.88)
            else:
                hybrid = graph_score

            # 学科对齐修正：同科或通用全科方法论加权，跨无关学科降权
            if subject_hint:
                sh = subject_hint.strip()
                if sh and sh in card.subject:
                    hybrid = min(1.0, hybrid + 0.08)
                elif "全科" not in card.subject and "习惯" not in card.subject and sh not in card.subject:
                    hybrid *= 0.72

            if hybrid >= min_score:
                reasons: list[str] = []
                if matched_ents:
                    reasons.append(f"命中图谱实体[{', '.join(matched_ents[:4])}]")
                if card.high_level_concept:
                    reasons.append(f"模型[{card.high_level_concept}]")
                if vec_score > 0.45:
                    reasons.append(f"语义相似={vec_score:.2f}")
                hits.append(
                    PlaybookMatchHit(
                        card=card,
                        hybrid_score=round(hybrid, 3),
                        vector_score=round(vec_score, 3),
                        graph_entity_score=round(graph_score, 3),
                        match_reason=" + ".join(reasons) or "综合症状特征匹配",
                    )
                )

        hits.sort(key=lambda h: (h.hybrid_score, h.card.total_hits), reverse=True)
        return hits[:top_k]

    def _refresh_master_index(self) -> Path:
        cards = self.list_cards()
        by_subj: dict[str, list[PlaybookProblemCard]] = {}
        for c in cards:
            by_subj.setdefault(c.subject, []).append(c)

        lines = [
            "# 📚 跨学生《共性问题与破局解法自进化库》总目录",
            "",
            f"> 累计收录共性问题卡：**{len(cards)} 张** ｜ 累计沉淀破局解法分支：**{sum(len(c.solutions) for c in cards)} 套**",
            "",
        ]
        for subj, items in by_subj.items():
            lines.append(f"## 【{subj}】（{len(items)} 张）")
            lines.append("| 卡片ID | 典型共性问题 | 高阶思维模型 | 解法分支数 | 累计命中 |")
            lines.append("| :--- | :--- | :--- | :---: | :---: |")
            for it in items:
                lines.append(
                    f"| `{it.card_id}` | {it.title} | {it.high_level_concept} | `{len(it.solutions)}` ({'/'.join(s.version for s in it.solutions)}) | `{it.total_hits}` |"
                )
            lines.append("")

        idx_path = self.playbook_dir / "PLAYBOOK_INDEX.md"
        idx_path.write_text("\n".join(lines), encoding="utf-8")
        return idx_path
