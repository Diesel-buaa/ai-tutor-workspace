from __future__ import annotations

import base64
import io
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from openai import OpenAI
from PIL import Image


def encode_image_to_data_url(image_path: Path, max_side: int = 1600, quality: int = 88) -> str:
    """将本地聊天截图或数理题图无损缩放编码为 Base64 Data URL，兼顾公式清晰度与多图并发速度"""
    img = Image.open(image_path)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    w, h = img.size
    if max(w, h) > max_side:
        scale = max_side / float(max(w, h))
        img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """稳健提取大模型返回的 JSON 对象（兼容 ```json 代码块包裹或前后思考文本）"""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("LLM 返回内容为空，无法解析 JSON。")

    # 1. 优先提取 ```json ... ``` 代码块
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    for block in reversed(fenced):
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            continue

    # 2. 直接整体解析
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 3. 截取最外层 { ... }
    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = text[first_brace : last_brace + 1]
        return json.loads(candidate)

    raise ValueError(f"无法从模型输出中提取合法 JSON: {text[:300]}...")


class ZhipuTutorLLM:
    """
    智谱 BigModel (OpenAI 兼容接口) 统一多模态与推理调度器：
    内置模型自动降级容错（例如账号未开通某子型号时自动回退至同系可用型号）。
    """

    VLM_FALLBACKS = ["glm-4.6v", "glm-4.5v", "glm-4v-plus-0111", "glm-4v-plus"]
    REASONING_FALLBACKS = ["glm-4.7", "glm-4.5", "glm-4-plus", "glm-4-air"]

    def __init__(self, env_path: Optional[Path] = None) -> None:
        if env_path and env_path.exists():
            load_dotenv(dotenv_path=env_path, override=True)
        else:
            load_dotenv(override=True)

        self.api_key = (
            os.getenv("ZHIPU_API_KEY")
            or os.getenv("LLM_API_KEY")
            or ""
        ).strip()
        if not self.api_key:
            raise RuntimeError("未在 .env 中检测到 ZHIPU_API_KEY，请先填写智谱 API Key。")

        self.base_url = (
            os.getenv("LLM_BASE_URL") or "https://open.bigmodel.cn/api/paas/v4/"
        ).strip()
        self.vlm_model = (os.getenv("VLM_MODEL_NAME") or "glm-4.6v").strip()
        self.reasoning_model = (os.getenv("REASONING_MODEL_NAME") or "glm-4.7").strip()
        self.embedding_model = (os.getenv("EMBEDDING_MODEL_NAME") or "embedding-3").strip()

        self.client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=180.0)

    def _candidate_chain(self, primary: str, defaults: list[str]) -> list[str]:
        chain = [primary]
        for m in defaults:
            if m not in chain:
                chain.append(m)
        return chain

    def chat_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.3,
        max_tokens: int = 8192,
        enable_thinking: bool = False,
    ) -> tuple[str, str]:
        """调用智谱文本推理模型，默认关闭冗长隐藏思考以保证结构化输出速度；验算复杂数理题时可开启 enable_thinking=True"""
        last_err: Optional[Exception] = None
        thinking_cfg = {"thinking": {"type": "enabled" if enable_thinking else "disabled"}}
        for model_name in self._candidate_chain(self.reasoning_model, self.REASONING_FALLBACKS):
            try:
                resp = self.client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra_body=thinking_cfg,
                )
                msg = resp.choices[0].message
                content = (msg.content or "").strip()
                if not content and hasattr(msg, "reasoning_content"):
                    content = (getattr(msg, "reasoning_content") or "").strip()
                self.reasoning_model = model_name
                return content, model_name
            except Exception as exc:
                last_err = exc
                err_msg = str(exc).lower()
                if "401" in err_msg or "apikey" in err_msg or "authentication" in err_msg:
                    raise
                continue
        raise RuntimeError(f"智谱文本模型调用失败: {last_err}")

    def chat_vision(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        temperature: float = 0.2,
        max_tokens: int = 8192,
        enable_thinking: bool = False,
    ) -> tuple[str, str]:
        """调用智谱多模态视觉大模型读取多张聊天截图/数理题图，返回 (输出文本, 实际命中的模型名)"""
        user_content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        for img_p in image_paths:
            if img_p.exists():
                data_url = encode_image_to_data_url(img_p)
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url},
                    }
                )

        last_err: Optional[Exception] = None
        thinking_cfg = {"thinking": {"type": "enabled" if enable_thinking else "disabled"}}
        for model_name in self._candidate_chain(self.vlm_model, self.VLM_FALLBACKS):
            try:
                resp = self.client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra_body=thinking_cfg,
                )
                msg = resp.choices[0].message
                content = (msg.content or "").strip()
                if not content and hasattr(msg, "reasoning_content"):
                    content = (getattr(msg, "reasoning_content") or "").strip()
                self.vlm_model = model_name
                return content, model_name
            except Exception as exc:
                last_err = exc
                err_msg = str(exc).lower()
                if "401" in err_msg or "apikey" in err_msg or "authentication" in err_msg:
                    raise
                continue
        raise RuntimeError(f"智谱视觉多模态模型调用失败: {last_err}")

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """调用智谱 embedding-3 生成语义向量，用于跨学生共性问题库的混合语义检索"""
        cleaned = [t.strip()[:3000] or "空" for t in texts]
        if not cleaned:
            return []
        for model_name in self._candidate_chain(self.embedding_model, ["embedding-3", "embedding-2"]):
            try:
                resp = self.client.embeddings.create(model=model_name, input=cleaned)
                self.embedding_model = model_name
                # 按 index 顺序对齐返回
                ordered = sorted(resp.data, key=lambda d: d.index)
                return [list(item.embedding) for item in ordered]
            except Exception as exc:
                err_msg = str(exc).lower()
                if "401" in err_msg or "apikey" in err_msg or "authentication" in err_msg:
                    raise
                continue
        return []
