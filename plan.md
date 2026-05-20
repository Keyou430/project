# 外国新闻自媒体自动化流水线（Telegram 抓取 -> LLM 审核改写 -> 播客/视频输出）建设方案

本项目旨在构建一个端到端的新闻自动化处理与内容生产系统。通过技术手段实现海外即时新闻的“监听-清洗-安全合规审计-内容重构（播客/视频脚本）-素材检索-粗剪思路引导”的全自动化闭环。

---

## 1. 架构总览与系统设计

系统采用模块化、管道化的事件驱动架构，确保各组件松耦合，方便后续独立扩展。

### 1.1 数据流向图
```
[Telegram 频道] 
       │ (Telethon 实时监听)
       ▼
[原始消息队列] -> 文本清洗、去重 (Redis Deduplication)
       │
       ▼
[内容合规与智能核心] -> 调用 LLM 进行合规审查 (符合各大平台审核标准)
       │
       ├──► [路径 A：播客流] ──► 生成双人对谈口语化 Markdown ──► 投入 NotebookLM
       │
       └──► [路径 B：视频流] ──► 1. 生成双栏分镜脚本 (Visual/Audio)
                                2. 解析第三方链接 (yt-dlp 下载)
                                3. 输出本地素材 + 剪辑思路说明书 (Readme_Edit.md)
```

### 1.2 目录结构规划
```text
news-automation/
│
├── config/
│   └── config.yaml          # API 密钥、频道配置、Prompt 模板
├── core/
│   ├── scraper.py           # Telegram 抓取核心
│   ├── auditor.py           # 合规审核与安全过滤
│   ├── processor.py         # LLM 文稿生成引擎
│   └── downloader.py        # 视频/媒体素材下载器
├── outputs/
│   ├── podcasts/            # 播客文稿输出目录
│   └── videos/              # 视频脚本与对应素材目录
│       └── [Project_Date]/  # 按日期或主题归档
│           ├── assets/      # 视频片段、图片素材
│           ├── script.md    # 双栏分镜脚本
│           └── readme.md    # 剪辑思路说明书
├── requirements.txt         # 依赖清单
└── main.py                  # 系统主入口
```

---

## 2. 详细实现步骤与代码片段

### 阶段一：数据源抓取与去重模块

利用 `Telethon` 监听 Telegram 频道，并利用 `hashlib` 和内存/轻量数据库进行文本去重。

#### 1. 依赖安装
```bash
pip install telethon pyyaml openssl
```

#### 2. `core/scraper.py` 核心实现
```python
import os
re
import hashlib
from telethon import TelegramClient, events
import yaml

# 载入配置
with open('config/config.yaml', 'r', encoding='utf-8') as f:
    config = yaml.safe_load(f)

# 初始化 Telegram 客户端
client = TelegramClient('session_news', config['tg_api_id'], config['tg_api_hash'])

# 简单内存去重集合（生产环境建议换成 Redis）
seen_hashes = set()

def clean_text(text):
    if not text:
        return ""
    # 去除多余空格、广告链接或特定电报后缀
    text = re.sub(r'https://t\.me/\S+', '', text)
    text = re.sub(r'\n+', '\n', text).strip()
    return text

def is_duplicate(text):
    text_summary = text[:50].encode('utf-8')
    text_hash = hashlib.md5(text_summary).hexdigest()
    if text_hash in seen_hashes:
        return True
    seen_hashes.add(text_hash)
    return False

@client.on(events.NewMessage(chats=config['target_channels']))
async def handler(event):
    raw_text = event.message.message
    cleaned = clean_text(raw_text)
    if not cleaned or len(cleaned) < 30:
        return
    if is_duplicate(cleaned):
        print(f"[去重] 过滤重复")
        return
    print(f"[新消息捕捉] {cleaned[:30]}...")
    await process_pipeline(cleaned, event.message)
```

### 阶段二：AI 智能处理与内容合规模块

#### 2. `core/auditor.py` 核心审核逻辑提示词设计
在此模块中，需要定义系统提示词（System Prompt）以确保 AI 生成的内容符合各大平台合规标准：
- **第一步：合规审查**：过滤涉黄、极端血腥暴力、以及无来源的恶性谣言。如果不符合，系统直接拒收并记录日志。
- **第二步：播客分支 (PODCAST)**：输出 Markdown 格式，注重多维观点聚合和自然的口语化深度表达，方便直接拖入 NotebookLM。
- **第三步：视频分支 (VIDEO)**：输出规范的 JSON 串，包含 `title`、分镜数组（包含画面描述 `visual`、旁白 `audio`、预估时长 `duration`）以及整体 `editing_logic` 剪辑思路。

```python
# 伪代码片段：调用 OpenAI/DeepSeek API 示例
from openai import OpenAI

def request_llm_processing(raw_text, mode="VIDEO"):
    # 使用针对自媒体合规重构的专用 Prompt 进行请求
    # 详细 Prompt 细节可见 plan.md 的完整文本
    pass
```

### 阶段三：视频素材自动化下载与剪辑引导模块

#### 2. `core/downloader.py` 素材准备核心实现
```python
import os
import subprocess
import json

def download_external_media(url, output_path):
    try:
        # 调用 yt-dlp 命令行下载高质量 mp4 视频片段
        command = [
            'yt-dlp',
            '-f', 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]',
            '--output', f"{output_path}.%(ext)s",
            url
        ]
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        print(f"🎨 外部素材下载成功: {output_path}")
    except Exception as e:
        print(f"❌ yt-dlp 下载失败: {str(e)}")
```

系统在下载完成后，会自动生成一个项目文件夹，内含 `script.md`（双栏分镜脚本）与 `readme.md`（给人类剪辑师看的思路说明书，指导黄金3秒、BGM垫乐、音频闪避等具体参数）。

---

## 3. 详细操作部署流程

1. **凭证准备**：前往 [my.telegram.org](https://my.telegram.org/) 申请 `api_id` 与 `api_hash`；准备大模型 API Key。
2. **环境依赖**：系统必须在本地安装 `ffmpeg` 与 `yt-dlp` 工具，以便解析和封装多媒体素材。
3. **运行测试**：首次启动时在终端根据提示输入手机号验证码，系统会生成本地 `.session` 凭证，随后进入全自动监听流。
