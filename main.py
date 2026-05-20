"""
# ============================================================
# [模块] main.py — 新闻自动化流水线系统主入口
# 标签: MAIN | ENTRYPOINT | PIPELINE | ORCHESTRATOR
#
# 功能:
#   1. 加载配置 (YAML + 环境变量覆盖)
#   2. 初始化各核心模块 (Scraper / Auditor / Processor / Downloader)
#   3. 构建事件驱动管道 (抓取 → 审核 → 播客/视频)
#   4. 支持命令行指定输出模式
#
# 用法:
#   python main.py                  # 启动全模式监听
#   python main.py --mode podcast   # 仅播客模式
#   python main.py --mode video     # 仅视频模式
#   python main.py --once           # 单次抓取模式 (用于测试)
# ============================================================
"""

import os
import sys
import asyncio
import argparse
import logging
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv
from openai import OpenAI

# 将项目根目录加入 Python 路径
sys.path.insert(0, str(Path(__file__).parent))

from core.scraper import TelegramScraper
from core.auditor import ContentAuditor
from core.processor import ContentProcessor
from core.downloader import AssetManager, extract_urls, check_dependencies

# ============================================================
# [标签: CONFIG_LOADER] 配置加载
# ============================================================
load_dotenv()


def load_config(config_path: str = "config/config.yaml") -> dict:
    """
    加载 YAML 配置文件, 并用环境变量覆盖敏感字段。
    优先级: 环境变量 > YAML 文件
    """
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    # 环境变量覆盖 Telegram 配置
    config["tg_api_id"] = int(os.getenv("TG_API_ID", config.get("tg_api_id", 0)))
    config["tg_api_hash"] = os.getenv("TG_API_HASH", config.get("tg_api_hash", ""))
    config["tg_phone"] = os.getenv("TG_PHONE", config.get("tg_phone", ""))

    # 环境变量覆盖 LLM 配置
    llm = config.setdefault("llm", {})
    llm["api_key"] = os.getenv("LLM_API_KEY", llm.get("api_key", ""))
    llm["api_base"] = os.getenv("LLM_API_BASE", llm.get("api_base", ""))
    llm["model"] = os.getenv("LLM_MODEL", llm.get("model", "gpt-4o"))

    return config


# ============================================================
# [标签: LOGGER_SETUP] 日志配置
# ============================================================
def setup_logging(log_file: str = "outputs/pipeline.log") -> logging.Logger:
    """
    配置全局日志: 控制台输出 + 文件持久化。
    """
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # 控制台 Handler
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(
        logging.Formatter(
            "[%(asctime)s] [%(name)s] %(levelname)s: %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    logger.addHandler(console)

    # 文件 Handler
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(name)-10s | %(levelname)-8s | %(message)s"
        )
    )
    logger.addHandler(file_handler)

    return logger


# ============================================================
# [标签: VALIDATION] 启动前配置校验
# ============================================================
def validate_config(config: dict) -> list[str]:
    """
    校验配置是否完整。返回缺失/问题的描述列表。
    """
    issues = []

    tg_id = config.get("tg_api_id", 0)
    tg_hash = config.get("tg_api_hash", "")
    if not tg_id or tg_id == 0:
        issues.append("tg_api_id 未配置 (在 config.yaml 或 TG_API_ID 环境变量中设置)")
    if not tg_hash:
        issues.append("tg_api_hash 未配置 (在 config.yaml 或 TG_API_HASH 环境变量中设置)")

    llm_key = config.get("llm", {}).get("api_key", "")
    if not llm_key:
        issues.append("LLM API Key 未配置 (在 config.yaml 或 LLM_API_KEY 环境变量中设置)")

    channels = config.get("target_channels", [])
    if not channels or channels == ["example_news_channel"]:
        issues.append("target_channels 未配置有效频道")

    deps = check_dependencies()
    if not deps.get("yt-dlp"):
        issues.append("yt-dlp 未安装 (pip install yt-dlp)")
    if not deps.get("ffmpeg"):
        issues.append("ffmpeg 未安装 (请从 https://ffmpeg.org 下载)")

    return issues


# ============================================================
# [标签: PIPELINE] 消息处理管道核心
# ============================================================
class NewsPipeline:
    """
    新闻自动化流水线编排器。
    连接 Scraper → Auditor → Processor → Downloader 各环节。
    """

    def __init__(self, config: dict, mode: str = "both"):
        self.config = config
        self.mode = mode  # "podcast" | "video" | "both"

        # 初始化 LLM 客户端
        llm_cfg = config["llm"]
        self.llm_client = OpenAI(
            api_key=llm_cfg["api_key"],
            base_url=llm_cfg["api_base"],
        )

        # 初始化各核心模块
        self.auditor = ContentAuditor(
            llm_client=self.llm_client,
            model=llm_cfg.get("model", "gpt-4o"),
        )

        self.processor = ContentProcessor(
            llm_client=self.llm_client,
            model=llm_cfg.get("model", "gpt-4o"),
            podcast_dir=config.get("output", {}).get("podcast_dir", "outputs/podcasts"),
            video_dir=config.get("output", {}).get("video_dir", "outputs/videos"),
        )

        self.asset_manager = AssetManager(
            base_dir=config.get("output", {}).get("video_dir", "outputs/videos"),
        )

        self.scraper = TelegramScraper(
            api_id=config["tg_api_id"],
            api_hash=config["tg_api_hash"],
            channels=config["target_channels"],
            min_text_length=config.get("content_filter", {}).get("min_text_length", 30),
            dedup_max_size=config.get("content_filter", {}).get("dedup_hash_size", 50000),
        )

        # 绑定管道回调
        self.scraper.set_pipeline(self._pipeline_handler)

    # ----------------------------------------------------------
    # [标签: PIPELINE_HANDLER] 管道消息处理
    # ----------------------------------------------------------
    async def _pipeline_handler(self, cleaned_text: str, raw_message):
        """
        流水线核心处理逻辑:
          1. 合规审核
          2. 通过 → 按模式分支生成内容
        """

        # 来源信息
        source_info = (
            f"频道: {getattr(raw_message.chat, 'title', 'N/A')} | "
            f"时间: {raw_message.date.isoformat() if raw_message.date else 'N/A'}"
        )

        # ---- 阶段一: 合规审核 ----
        audit_result = self.auditor.audit(cleaned_text)

        if not audit_result.get("passed", False):
            logging.getLogger("pipeline").warning(
                f"[管道] 消息被拒收 | 风险={audit_result.get('risk_level')} | "
                f"原因={audit_result.get('reason', 'N/A')}"
            )
            return

        logging.getLogger("pipeline").info("[管道] 审核通过, 进入内容生成阶段")

        # ---- 阶段二: 内容生成 ----
        if self.mode in ("podcast", "both"):
            try:
                self.processor.generate_podcast(cleaned_text, source_info)
            except Exception as e:
                logging.getLogger("pipeline").error(f"[管道] 播客生成失败: {e}")

        if self.mode in ("video", "both"):
            try:
                script = self.processor.generate_video_script(cleaned_text, source_info)

                # 自动下载脚本中引用的外部素材
                urls_from_text = extract_urls(cleaned_text)
                if urls_from_text:
                    project_dir = self.asset_manager.create_project()
                    self.asset_manager.download_all_urls(urls_from_text, project_dir)
                    logging.getLogger("pipeline").info(
                        f"[管道] 已尝试下载 {len(urls_from_text)} 个外部素材"
                    )
            except Exception as e:
                logging.getLogger("pipeline").error(f"[管道] 视频脚本生成失败: {e}")

    # ----------------------------------------------------------
    # [标签: RUN] 启动管道
    # ----------------------------------------------------------
    async def run(self):
        """启动全面的自动化流水线"""
        logger = logging.getLogger("pipeline")
        logger.info("=" * 60)
        logger.info("  新闻自动化流水线启动")
        logger.info(f"  模式: {self.mode}")
        logger.info(f"  监听频道: {self.config['target_channels']}")
        logger.info("=" * 60)
        await self.scraper.start()

    async def stop(self):
        """优雅关闭"""
        await self.scraper.stop()


# ============================================================
# [标签: MAIN] 程序入口
# ============================================================
async def main():
    parser = argparse.ArgumentParser(
        description="外国新闻自媒体自动化流水线 — Telegram 抓取 → LLM 审核 → 播客/视频输出"
    )
    parser.add_argument(
        "--mode",
        choices=["podcast", "video", "both"],
        default="both",
        help="输出模式: podcast (播客) / video (视频) / both (两者, 默认)",
    )
    parser.add_argument(
        "--config",
        default="config/config.yaml",
        help="配置文件路径 (默认: config/config.yaml)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="仅检查依赖与配置, 不启动服务",
    )
    args = parser.parse_args()

    # 加载配置
    config = load_config(args.config)

    # 日志
    log_file = config.get("output", {}).get("log_file", "outputs/pipeline.log")
    setup_logging(log_file)
    logger = logging.getLogger("main")

    # 依赖检查
    logger.info("正在检查系统依赖...")
    deps = check_dependencies()
    logger.info(f"  yt-dlp: {'✓' if deps['yt-dlp'] else '✗ 未安装'}")
    logger.info(f"  ffmpeg: {'✓' if deps['ffmpeg'] else '✗ 未安装'}")

    # 配置校验
    issues = validate_config(config)
    if issues:
        logger.error("配置校验失败, 请修正以下问题后重试:")
        for issue in issues:
            logger.error(f"  - {issue}")
        if args.check:
            sys.exit(1)
        logger.warning("将尝试继续启动 (部分功能可能不可用)...")

    if args.check:
        logger.info("配置校验完成 (--check 模式, 不启动服务)")
        return

    # 启动流水线
    pipeline = NewsPipeline(config, mode=args.mode)
    try:
        await pipeline.run()
    except KeyboardInterrupt:
        logger.info("收到中断信号, 正在关闭...")
        await pipeline.stop()
    except Exception as e:
        logger.exception(f"流水线异常退出: {e}")
        await pipeline.stop()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
