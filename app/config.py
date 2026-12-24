"""全局配置：从环境变量或 .env 读取。"""
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",  # 中文 Windows 默认 GBK，这里强制 UTF-8
        extra="ignore",
    )

    app_name: str = "家庭检查单"
    copyright_holder: str = "Yara Peng"  # 页面底部的版权信息
    author_username: str = ""  # 作者的登录用户名：只有这个账号能看全部使用反馈（/feedback/all）
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'health.db'}"
    secret_key: str = "change-me"
    # 外网访问（Tailscale Funnel，scripts\start.ps1 -Public 会设 PUBLIC_MODE=1）：
    # 设了 INVITE_CODE 注册就要填邀请码；外网模式又没设邀请码 → 不开放注册
    public_mode: bool = False
    invite_code: str = ""
    cookie_secure: bool = False  # 用 HTTPS 时设为 1：登录 cookie 只通过加密连接发送（scripts/start.ps1 会设）
    upload_dir: Path = BASE_DIR / "uploads"
    # 测试环境：另起一个服务（另一个数据库和上传目录），用核对页标注标准答案，/bench 统计识别准确率
    bench_mode: bool = False

    # 第 4 步：上传与预处理
    max_upload_mb: int = 20        # 单张照片大小上限
    max_pages: int = 10            # 一份检查单最多几张照片
    max_pdf_pages: int = 40        # 含 PDF 时合计最多几页（体检报告常有二三十页，非检验页不送 LLM）
    blur_threshold: float = 100.0  # 清晰度低于此值提示重拍；用自己的照片校准后可在 .env 里改 BLUR_THRESHOLD
    dup_hash_distance: int = 5     # 感知哈希距离 ≤ 此值视为可能重复（0–64，越小越严格）

    # 第 5 步：OCR（PaddleOCR，模型缓存在 %USERPROFILE%\.paddlex\official_models）
    ocr_det_model: str = "PP-OCRv5_server_det"  # 准确率优先；嫌慢可换 PP-OCRv5_mobile_det
    ocr_rec_model: str = "PP-OCRv5_server_rec"
    ocr_orientation_min_score: float = 0.9  # 方向分类置信度低于此值不旋转（误转比不转更糟）

    # 第 6 步：LLM 结构化抽取，默认使用本地 Ollama
    llm_base_url: str = "http://localhost:11434"
    # 第 6 步实测（5 张样例）：9b 无漏单位、无改名、无重复，4b 都有；8GB 显卡上约 7–45 秒/页
    llm_model: str = "qwen3.5:9b"
    llm_timeout_seconds: int = 300  # 单页最长约 45 秒，模型首次加载更慢
    llm_num_ctx: int = 8192         # 一页的输入加输出约 3000–5000 token

    # 健康助手（/assistant）：同一个本地 Ollama，不连外部服务
    assistant_model: str = ""              # 空 = 用 llm_model
    assistant_num_ctx: int = 16384         # 带入的检查结果 + 对话记录
    assistant_timeout_seconds: int = 300
    assistant_max_context_chars: int = 12000  # 一次带入的档案文字上限，超过就请用户缩小范围（不悄悄截断）
    assistant_max_chat_chars: int = 24000     # 一个对话累计文字上限，超过请用户开新对话


settings = Settings()
