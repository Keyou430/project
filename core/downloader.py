"""
# ============================================================
# [模块] core/downloader.py — 视频/媒体素材下载器
# 标签: DOWNLOADER | YT_DLP | FFMPEG | ASSET_MANAGER
#
# 功能:
#   1. 调用 yt-dlp 下载外部视频/音频素材
#   2. 提取并截取指定时间段的片段
#   3. 自动组织输出到按项目归档的 assets/ 目录
#   4. 生成素材清单供剪辑参考
# ============================================================
"""

import os
import re
import json
import shutil
import logging
import subprocess
from datetime import datetime

# ============================================================
# [标签: LOGGER] 模块日志
# ============================================================
logger = logging.getLogger("downloader")


# ============================================================
# [标签: BINARY_CHECK] 外部依赖检查
# ============================================================
def check_dependencies() -> dict[str, bool]:
    """
    检查系统是否安装了必需的二进制工具: yt-dlp, ffmpeg。
    返回各工具的可用状态。
    """
    result = {}
    # 检查 yt-dlp
    result["yt-dlp"] = shutil.which("yt-dlp") is not None
    # 检查 ffmpeg
    result["ffmpeg"] = shutil.which("ffmpeg") is not None
    return result


# ============================================================
# [标签: URL_EXTRACT] 从文本提取所有 URL
# ============================================================
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")


def extract_urls(text: str) -> list[str]:
    """
    从新闻文本中提取所有外部链接。
    用于发现可下载的引用素材。
    """
    return _URL_PATTERN.findall(text)


# ============================================================
# [标签: VIDEO_DOWNLOAD] yt-dlp 视频下载
# ============================================================
def download_video(
    url: str,
    output_dir: str,
    filename_prefix: str = "asset",
    max_duration: int = 300,
) -> str | None:
    """
    使用 yt-dlp 下载视频素材。

    参数:
      url:             视频页面 URL
      output_dir:      输出目录
      filename_prefix: 文件名前缀
      max_duration:    最大下载时长 (秒), 超过则截断

    返回:
      下载成功返回文件路径, 失败返回 None
    """
    logger.info(f"[下载] 开始下载: {url}")

    output_template = os.path.join(output_dir, f"{filename_prefix}.%(ext)s")

    try:
        cmd = [
            "yt-dlp",
            "-f",
            "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "--merge-output-format", "mp4",
            "--output", output_template,
            "--no-playlist",
            "--max-filesize", "500M",
            url,
        ]

        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600)
        logger.info(f"[下载] 完成: {url}")

        # 查找下载的实际文件名
        for fname in os.listdir(output_dir):
            if fname.startswith(filename_prefix) and fname.endswith(".mp4"):
                return os.path.join(output_dir, fname)

        # yt-dlp 可能自动添加了扩展名
        direct_path = os.path.join(output_dir, f"{filename_prefix}.mp4")
        if os.path.exists(direct_path):
            return direct_path

        logger.warning(f"[下载] 找不到输出文件: {output_template}")
        return None

    except subprocess.CalledProcessError as e:
        logger.error(f"[下载] yt-dlp 调用失败: {e.stderr[:200] if e.stderr else str(e)}")
        return None
    except subprocess.TimeoutExpired:
        logger.error(f"[下载] 超时 (10分钟): {url}")
        return None
    except Exception as e:
        logger.error(f"[下载] 未知异常: {e}")
        return None


# ============================================================
# [标签: AUDIO_EXTRACT] FFmpeg 音频提取
# ============================================================
def extract_audio(video_path: str, output_dir: str) -> str | None:
    """
    从视频文件中提取音频为 MP3 格式。
    返回提取后的音频文件路径。
    """
    if not os.path.exists(video_path):
        logger.error(f"[音频提取] 文件不存在: {video_path}")
        return None

    base = os.path.splitext(os.path.basename(video_path))[0]
    output_path = os.path.join(output_dir, f"{base}_audio.mp3")

    try:
        cmd = [
            "ffmpeg",
            "-i", video_path,
            "-vn",              # 不要视频流
            "-acodec", "libmp3lame",
            "-q:a", "2",        # 高质量 MP3
            "-y",               # 覆盖已有文件
            output_path,
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
        logger.info(f"[音频提取] 完成: {output_path}")
        return output_path
    except Exception as e:
        logger.error(f"[音频提取] 失败: {e}")
        return None


# ============================================================
# [标签: CLIP_EXTRACT] FFmpeg 视频片段截取
# ============================================================
def extract_clip(
    video_path: str,
    start_sec: float,
    duration_sec: float,
    output_dir: str,
    clip_name: str = "clip",
) -> str | None:
    """
    从视频文件中截取指定时间段。

    参数:
      video_path:   源视频文件路径
      start_sec:    起始时间 (秒)
      duration_sec: 截取时长 (秒)
      output_dir:   输出目录
      clip_name:    输出片段名称

    返回:
      截取后的文件路径, 失败返回 None
    """
    if not os.path.exists(video_path):
        logger.error(f"[片段截取] 文件不存在: {video_path}")
        return None

    output_path = os.path.join(output_dir, f"{clip_name}.mp4")

    try:
        cmd = [
            "ffmpeg",
            "-ss", str(start_sec),
            "-i", video_path,
            "-t", str(duration_sec),
            "-c", "copy",        # 快速无损剪辑 (可能关键帧不精确)
            "-y",
            output_path,
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=120)
        logger.info(f"[片段截取] 完成: {output_path}")
        return output_path
    except Exception as e:
        logger.error(f"[片段截取] 失败: {e}")
        return None


# ============================================================
# [标签: ASSET_MANAGER] 素材管理器
# ============================================================
class AssetManager:
    """
    视频项目素材管理器。
    负责创建项目目录、批量下载素材、生成素材清单。
    """

    def __init__(self, base_dir: str = "outputs/videos"):
        self.base_dir = base_dir

    def create_project(self, project_name: str = "") -> str:
        """
        创建按时间戳归档的项目目录结构。
        返回项目根目录路径。
        """
        if not project_name:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            project_name = f"Project_{timestamp}"

        project_dir = os.path.join(self.base_dir, project_name)
        assets_dir = os.path.join(project_dir, "assets")
        os.makedirs(assets_dir, exist_ok=True)

        logger.info(f"[素材管理] 创建项目目录: {project_dir}")
        return project_dir

    def download_all_urls(
        self, urls: list[str], project_dir: str
    ) -> list[dict[str, str]]:
        """
        批量下载 URL 列表中的所有可下载资源。
        返回下载结果清单。
        """
        assets_dir = os.path.join(project_dir, "assets")
        results = []

        for i, url in enumerate(urls):
            prefix = f"asset_{i:03d}"
            result = {"url": url, "status": "failed", "local_path": None}

            filepath = download_video(url, assets_dir, filename_prefix=prefix)
            if filepath:
                result["status"] = "downloaded"
                result["local_path"] = filepath

            results.append(result)

        # 生成素材清单
        manifest_path = os.path.join(project_dir, "asset_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)

        logger.info(
            f"[素材管理] 下载完成: "
            f"{sum(1 for r in results if r['status'] == 'downloaded')}/{len(results)} 成功"
        )
        return results
