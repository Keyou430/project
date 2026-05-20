"""
# ============================================================
# [模块] core/scraper.py — Telegram 频道抓取与去重引擎
# 标签: SCRAPER | TELEGRAM | DEDUP
#
# 功能:
#   1. 基于 Telethon 实时监听目标频道的新消息
#   2. 文本清洗: 去除广告链接、电报后缀、多余空白
#   3. 内存去重: 使用 hashlib (MD5) 对消息摘要进行去重
#   4. 消息入站: 清洗后的消息推送到下游处理管道
# ============================================================
"""

import os
import re
import hashlib
import logging
from telethon import TelegramClient, events

# ============================================================
# [标签: LOGGER] 模块日志
# ============================================================
logger = logging.getLogger("scraper")

# ============================================================
# [标签: PATTERNS] 正则清洗规则集
# ============================================================
# 匹配 Telegram 内部短链接 (如 https://t.me/xxx)
RE_TELEGRAM_LINK = re.compile(r"https?://t\.me/\S+")
# 匹配常见短链接服务
RE_SHORTLINK = re.compile(r"https?://(bit\.ly|tinyurl\.com|ow\.ly|buff\.ly)/\S+")
# 匹配电报频道转发标记 (如 "Forwarded from xxx")
RE_FORWARD_TAG = re.compile(r"Forwarded from .+")
# 连续换行转为单个换行
RE_MULTILINE = re.compile(r"\n{3,}")
# HTML 标签残留
RE_HTML_TAG = re.compile(r"<[^>]+>")
# 首尾空白与零宽字符
RE_ZERO_WIDTH = re.compile(r"[​-‏ - ­]")


# ============================================================
# [标签: CLEAN_TEXT] 文本清洗函数
# ============================================================
def clean_text(text: str) -> str:
    """
    清洗原始 Telegram 消息文本:
      - 过滤广告/短链接
      - 去除 HTML 标签残留
      - 去除零宽字符
      - 压缩多余换行与空白
    """
    if not text:
        return ""

    text = RE_TELEGRAM_LINK.sub("", text)
    text = RE_SHORTLINK.sub("", text)
    text = RE_FORWARD_TAG.sub("", text)
    text = RE_HTML_TAG.sub("", text)
    text = RE_ZERO_WIDTH.sub("", text)
    text = RE_MULTILINE.sub("\n\n", text)
    text = text.strip()

    return text


# ============================================================
# [标签: DEDUP] 消息去重器
# ============================================================
class MessageDeduplicator:
    """
    基于内存集合的消息去重器。
    使用文本前 N 字符的 MD5 摘要作为去重键。
    生产环境可替换为 Redis (SET 结构 + TTL)。
    """

    def __init__(self, max_size: int = 50000):
        self._seen: set[str] = set()
        self._max_size = max_size

    def is_duplicate(self, text: str) -> bool:
        """
        检查文本是否重复。返回 True 表示重复 (应丢弃)。
        """
        summary = text[:80].encode("utf-8", errors="ignore")
        digest = hashlib.md5(summary).hexdigest()

        if digest in self._seen:
            return True

        # 防止内存无限增长
        if len(self._seen) >= self._max_size:
            self._seen.clear()
            logger.warning("[去重] 哈希集合达到上限, 已清空重置")

        self._seen.add(digest)
        return False

    def reset(self):
        """清空去重记录"""
        self._seen.clear()


# ============================================================
# [标签: SCRAPER_CLIENT] Telegram 抓取客户端
# ============================================================
class TelegramScraper:
    """
    Telegram 频道消息抓取器。
    封装 Telethon 客户端, 处理新消息事件并执行清洗+去重。
    """

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        channels: list[str],
        min_text_length: int = 30,
        dedup_max_size: int = 50000,
    ):
        self.api_id = api_id
        self.api_hash = api_hash
        self.channels = channels
        self.min_text_length = min_text_length
        self.client = TelegramClient("session_news", api_id, api_hash)
        self.deduplicator = MessageDeduplicator(max_size=dedup_max_size)
        self._pipeline_callback = None  # 下游处理回调

    # ----------------------------------------------------------
    # [标签: PIPELINE_BINDING] 绑定下游管道
    # ----------------------------------------------------------
    def set_pipeline(self, callback):
        """
        设置消息处理回调函数。
        callback 签名为: async def callback(cleaned_text: str, raw_event)
        """
        self._pipeline_callback = callback

    # ----------------------------------------------------------
    # [标签: EVENT_HANDLER] 新消息事件处理器
    # ----------------------------------------------------------
    async def _on_new_message(self, event):
        """
        Telethon 新消息事件回调。
        执行: 提取文本 → 清洗 → 长度过滤 → 去重 → 推送下游
        """
        raw_text = event.message.message or ""
        cleaned = clean_text(raw_text)

        # 长度过滤
        if not cleaned or len(cleaned) < self.min_text_length:
            return

        # 去重
        if self.deduplicator.is_duplicate(cleaned):
            logger.info(f"[去重] 重复消息已过滤: {cleaned[:40]}...")
            return

        logger.info(f"[新消息] 频道={event.chat_id} | 内容={cleaned[:60]}...")

        # 推送到下游处理管道
        if self._pipeline_callback:
            await self._pipeline_callback(cleaned, event.message)

    # ----------------------------------------------------------
    # [标签: START] 启动监听
    # ----------------------------------------------------------
    async def start(self):
        """
        启动 Telegram 客户端并注册事件监听。
        """
        await self.client.start()
        logger.info(f"[启动] Telegram 客户端已连接 | 监听频道: {self.channels}")

        @self.client.on(events.NewMessage(chats=self.channels))
        async def handler(event):
            await self._on_new_message(event)

        logger.info("[监听] 事件处理器已注册, 等待新消息...")
        await self.client.run_until_disconnected()

    # ----------------------------------------------------------
    # [标签: STOP] 停止监听
    # ----------------------------------------------------------
    async def stop(self):
        """断开 Telegram 客户端连接"""
        await self.client.disconnect()
        logger.info("[停止] Telegram 客户端已断开")
