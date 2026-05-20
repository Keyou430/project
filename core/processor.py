"""
# ============================================================
# [模块] core/processor.py — LLM 文稿生成引擎
# 标签: PROCESSOR | PODCAST | VIDEO | LLM | CONTENT_ENGINE
#
# 功能:
#   1. 播客分支 (PODCAST): 生成双人对谈口语化 Markdown → NotebookLM
#   2. 视频分支 (VIDEO):   生成双栏分镜 JSON → 剪辑素材准备
#   3. 统一的 LLM 调用接口, 支持 OpenAI / DeepSeek 兼容协议
# ============================================================
"""

import json
import os
import re
import logging
from datetime import datetime
from openai import OpenAI
from config.prompts import (
    PODCAST_SYSTEM_PROMPT,
    VIDEO_SYSTEM_PROMPT,
    EDITING_README_PROMPT,
)

# ============================================================
# [标签: LOGGER] 模块日志
# ============================================================
logger = logging.getLogger("processor")


# ============================================================
# [标签: JSON_PARSE] JSON 响应解析工具
# ============================================================
def _extract_json(response_text: str) -> dict:
    """
    从 LLM 响应中提取 JSON 对象。
    兼容 Markdown 代码块与纯文本混合输出。
    """
    # 尝试直接解析
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        pass

    # 从 Markdown ```json ... ``` 中提取
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", response_text)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # 从文本中提取第一个 { ... } 块
    match = re.search(r"\{[\s\S]*\}", response_text)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass

    logger.error(f"[解析] 无法从响应中提取 JSON: {response_text[:200]}")
    return {"error": "json_parse_failed", "raw": response_text}


# ============================================================
# [标签: PROCESSOR_CLASS] 文稿生成引擎
# ============================================================
class ContentProcessor:
    """
    多模态内容生成引擎。
    根据模式将新闻文本改写为播客稿或视频分镜脚本。
    """

    def __init__(
        self,
        llm_client: OpenAI,
        model: str = "gpt-4o",
        podcast_dir: str = "outputs/podcasts",
        video_dir: str = "outputs/videos",
    ):
        self.llm = llm_client
        self.model = model
        self.podcast_dir = podcast_dir
        self.video_dir = video_dir
        os.makedirs(podcast_dir, exist_ok=True)
        os.makedirs(video_dir, exist_ok=True)

    # ----------------------------------------------------------
    # [标签: LLM_CALL] 统一 LLM 调用
    # ----------------------------------------------------------
    def _call_llm(
        self,
        system_prompt: str,
        user_content: str,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> str:
        """
        封装 OpenAI 兼容的 LLM 调用。
        返回模型响应文本。
        """
        response = self.llm.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return response.choices[0].message.content or ""

    # ----------------------------------------------------------
    # [标签: PODCAST_MODE] 播客文稿生成
    # ----------------------------------------------------------
    def generate_podcast(self, news_text: str, source_info: str = "") -> str:
        """
        将新闻文本转化为双人对谈播客 Markdown 文稿。

        参数:
          news_text:   审核通过后的新闻原文
          source_info: 来源附加信息 (频道名、时间等)

        返回:
          播客文稿的 Markdown 字符串
        """
        logger.info("[播客] 开始生成播客文稿...")

        user_prompt = f"## 新闻来源信息\n{source_info}\n\n## 新闻原文\n{news_text}"
        result = self._call_llm(PODCAST_SYSTEM_PROMPT, user_prompt)

        # 保存到文件
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"podcast_{timestamp}.md"
        filepath = os.path.join(self.podcast_dir, filename)

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(result)

        logger.info(f"[播客] 文稿已保存: {filepath}")
        return result

    # ----------------------------------------------------------
    # [标签: VIDEO_MODE] 视频分镜脚本生成
    # ----------------------------------------------------------
    def generate_video_script(self, news_text: str, source_info: str = "") -> dict:
        """
        将新闻文本转化为双栏分镜脚本 (JSON 格式)。

        参数:
          news_text:   审核通过后的新闻原文
          source_info: 来源附加信息 (频道名、时间等)

        返回:
          解析后的分镜脚本 dict, 包含 storyboard / editing_logic
        """
        logger.info("[视频] 开始生成分镜脚本...")

        user_prompt = f"## 新闻来源信息\n{source_info}\n\n## 新闻原文\n{news_text}"
        result_text = self._call_llm(VIDEO_SYSTEM_PROMPT, user_prompt)
        script = _extract_json(result_text)

        # 创建按日期归档的输出目录
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        project_dir = os.path.join(self.video_dir, f"Project_{timestamp}")
        assets_dir = os.path.join(project_dir, "assets")
        os.makedirs(assets_dir, exist_ok=True)

        # 保存脚本
        script_path = os.path.join(project_dir, "script.json")
        with open(script_path, "w", encoding="utf-8") as f:
            json.dump(script, f, ensure_ascii=False, indent=2)

        # 保存人类可读的双栏 Markdown 版脚本
        script_md_path = os.path.join(project_dir, "script.md")
        _export_storyboard_markdown(script, script_md_path)

        # 生成剪辑思路说明书
        self._generate_editing_readme(script, project_dir)

        logger.info(f"[视频] 项目文件已生成: {project_dir}")
        return script

    # ----------------------------------------------------------
    # [标签: EDITING_README] 剪辑思路说明书
    # ----------------------------------------------------------
    def _generate_editing_readme(self, script: dict, project_dir: str):
        """
        使用 LLM 生成给人类剪辑师的剪辑思路说明书 (readme.md)。
        包含黄金3秒实现、BGM方案、音频闪避、转场等具体参数。
        """
        logger.info("[剪辑说明书] 开始生成...")

        script_json = json.dumps(script, ensure_ascii=False, indent=2)
        user_prompt = f"请根据以下分镜脚本生成剪辑思路说明书:\n\n{script_json}"

        result = self._call_llm(EDITING_README_PROMPT, user_prompt, temperature=0.6)

        readme_path = os.path.join(project_dir, "readme.md")
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write(result)

        logger.info(f"[剪辑说明书] 已保存: {readme_path}")


# ============================================================
# [标签: MARKDOWN_EXPORT] 双栏脚本 Markdown 导出
# ============================================================
def _export_storyboard_markdown(script: dict, filepath: str):
    """
    将 JSON 分镜脚本转为人类可读的双栏 Markdown 表格格式。
    """
    title = script.get("title", "未命名项目")
    total_dur = script.get("total_duration_sec", "N/A")
    storyboard = script.get("storyboard", [])
    editing = script.get("editing_logic", {})

    lines = [
        f"# {title}",
        f"",
        f"> 总时长: {total_dur} 秒",
        f"",
        f"## 剪辑逻辑概要",
        f"",
        f"- **整体风格**: {editing.get('overall_style', 'N/A')}",
        f"- **BGM建议**: {editing.get('bgm_suggestion', 'N/A')}",
        f"- **开头钩子**: {editing.get('hook_strategy', 'N/A')}",
        f"- **节奏要点**: {editing.get('pacing_notes', 'N/A')}",
        f"- **转场风格**: {editing.get('transition_style', 'N/A')}",
        f"",
        f"---",
        f"",
        f"## 分镜表 (双栏: 画面 | 音频)",
        f"",
        f"| # | 画面 (Visual) | 旁白 (Audio) | 时长 | 素材提示 |",
        f"|---|---|---|---|---|",
    ]

    for shot in storyboard:
        idx = shot.get("index", "-")
        visual = shot.get("visual", "").replace("\n", " ")
        audio = shot.get("audio", "").replace("\n", " ")
        dur = shot.get("duration_sec", "-")
        hint = shot.get("asset_hint", "-")
        lines.append(f"| {idx} | {visual} | {audio} | {dur}s | {hint} |")

    lines.append("")
    lines.append("---")
    lines.append(f"*本脚本由 ContentProcessor 自动生成于 {datetime.now().isoformat()}*")

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
