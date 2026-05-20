"""
# ============================================================
# [模块] core/auditor.py — AI 合规审核与安全过滤器
# 标签: AUDITOR | COMPLIANCE | SAFETY_FILTER | LLM
#
# 功能:
#   1. 调用 LLM 对新闻内容进行多维度合规审查
#   2. 审核维度: 涉黄 / 极端血腥暴力 / 无来源恶性谣言 / 政治敏感
#   3. 审核不通过的消息记录到日志并返回拒绝状态
#   4. 审核通过的消息传递到下游分支 (播客 / 视频)
# ============================================================
"""

import json
import logging
import re
from datetime import datetime
from openai import OpenAI
from config.prompts import AUDIT_SYSTEM_PROMPT

# ============================================================
# [标签: LOGGER] 模块日志
# ============================================================
logger = logging.getLogger("auditor")

# ============================================================
# [标签: REJECT_LOG] 拒收日志
# ============================================================
REJECT_LOG_PATH = "outputs/reject_log.jsonl"


def _log_rejection(raw_text: str, reason: str, risk_level: str, tags: list[str]):
    """
    将被拒收的消息写入 JSONL 日志，便于后续审计。
    """
    record = {
        "timestamp": datetime.now().isoformat(),
        "risk_level": risk_level,
        "reason": reason,
        "tags": tags,
        "text_preview": raw_text[:200],
    }
    try:
        with open(REJECT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.error(f"[拒收日志] 写入失败: {e}")


# ============================================================
# [标签: LLM_RESPONSE_PARSE] LLM 审核结果解析
# ============================================================
def _parse_audit_response(response_text: str) -> dict:
    """
    从 LLM 的原始响应中提取 JSON 审核结果。
    兼容 GPT 模型的 Markdown 代码块包裹格式。
    """
    # 尝试直接解析
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        pass

    # 尝试从 Markdown 代码块中提取
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", response_text)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # 兜底: 返回默认高风险结果
    logger.warning(f"[解析] 无法解析 LLM 审核响应, 默认拒收: {response_text[:100]}")
    return {
        "passed": False,
        "risk_level": "high",
        "reason": "无法解析审核结果, 保守拒收",
        "tags": ["parse_error"],
    }


# ============================================================
# [标签: AUDITOR_CLASS] 合规审核器
# ============================================================
class ContentAuditor:
    """
    新闻内容合规审核器。
    使用 LLM 对文本进行多维度安全审查, 输出通过/拒绝判定。
    """

    def __init__(self, llm_client: OpenAI, model: str = "gpt-4o"):
        self.llm = llm_client
        self.model = model

    def audit(self, text: str) -> dict:
        """
        对单条新闻执行合规审查。

        返回值:
          {
            "passed": bool,
            "risk_level": str,    # safe / low / medium / high / blocked
            "reason": str,
            "tags": list[str],
          }
        """
        logger.info(f"[审核] 开始审查: {text[:60]}...")

        try:
            response = self.llm.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": AUDIT_SYSTEM_PROMPT},
                    {"role": "user", "content": f"请审核以下新闻内容:\n\n{text}"},
                ],
                temperature=0.1,  # 审核场景低温度保证一致性
                max_tokens=512,
            )

            raw_response = response.choices[0].message.content or "{}"
            result = _parse_audit_response(raw_response)

        except Exception as e:
            logger.error(f"[审核] LLM 调用异常: {e}")
            result = {
                "passed": False,
                "risk_level": "high",
                "reason": f"LLM 调用失败: {str(e)}",
                "tags": ["llm_error"],
            }

        # 拒收内容写入日志
        if not result.get("passed", False):
            _log_rejection(
                text,
                result.get("reason", "未知原因"),
                result.get("risk_level", "unknown"),
                result.get("tags", []),
            )
            logger.warning(
                f"[审核] 拒收 | 风险等级={result.get('risk_level')} | "
                f"原因={result.get('reason', 'N/A')}"
            )
        else:
            logger.info(f"[审核] 通过 | 风险等级={result.get('risk_level', 'safe')}")

        return result
