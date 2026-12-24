"""识别进度条：估算百分比和还要多久（纯函数，不依赖数据库）。

处理分两段：先逐页文字识别（OCR，PDF 文字页几乎不花时间），再逐页提取数据（本地模型，最慢）。
还没有完成任何一页时按经验速度估算；做完一页后按这次的实际速度重新算。
"""
from dataclasses import dataclass
from typing import Optional

OCR_SECONDS = 6.0    # 每页文字识别（实测 1.8–7.6 s，第一次还要加载模型）
LLM_SECONDS = 25.0   # 每页提取数据（qwen3.5:9b 实测 7–45 s）
MAX_PERCENT = 97     # 没真正完成前不到 100%


@dataclass
class Progress:
    stage: str                 # queued | ocr | extract | finishing
    percent: int
    remaining: Optional[float]  # 秒；None = 还不能估
    label: str                  # 例：“第 1 步：文字识别（已完成 1 / 3 页）”
    remaining_text: str         # 例：“预计还需约 2 分钟”


def remaining_text(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    if seconds < 20:
        return "快好了"
    if seconds < 60:
        return "预计还需不到 1 分钟"
    return f"预计还需约 {int(-(-seconds // 60))} 分钟"


def estimate(total: int, ocr_done: int, extracted: int, *, started: Optional[float],
             ocr_ended: Optional[float], now: float) -> Progress:
    """started / ocr_ended / now：秒（同一个时钟）。started 为 None = 还在排队或这次处理没有计时。"""
    total = max(total, 1)
    ocr_done, extracted = min(ocr_done, total), min(extracted, total)
    if ocr_done < total:
        stage, label = "ocr", f"第 1 步：文字识别（已完成 {ocr_done} / {total} 页）"
    elif extracted < total:
        stage, label = "extract", f"第 2 步：提取数据（已完成 {extracted} / {total} 页）"
    else:
        stage, label = "finishing", "即将完成…"

    if started is None:
        # 没有计时（排队中，或只重新处理一页）：按经验速度算剩下的工作
        left = (total - ocr_done) * OCR_SECONDS + (total - extracted) * LLM_SECONDS
        whole = total * (OCR_SECONDS + LLM_SECONDS)
        pct = round(100 * (1 - left / whole))
        return Progress(stage, min(max(pct, 2), MAX_PERCENT), left, label, remaining_text(left))

    elapsed = max(now - started, 0.0)
    if ocr_ended is None:
        ocr_rate = elapsed / ocr_done if ocr_done else OCR_SECONDS
        est_ocr = total * max(ocr_rate, 0.0)
        if not ocr_done:
            est_ocr = max(est_ocr, elapsed)
        est_total = est_ocr + total * LLM_SECONDS
    else:
        ocr_time = max(ocr_ended - started, 0.0)
        llm_elapsed = max(now - ocr_ended, 0.0)
        llm_rate = llm_elapsed / extracted if extracted else max(LLM_SECONDS, llm_elapsed)
        est_total = ocr_time + total * llm_rate
    # 当前这一页比预计慢时，剩余时间不能变成 0 或负数：至少留这一页的一小段
    floor = 3.0 if stage == "finishing" else 8.0
    left = max(est_total - elapsed, floor)
    pct = round(100 * elapsed / (elapsed + left)) if elapsed + left > 0 else 0
    return Progress(stage, min(max(pct, 2), MAX_PERCENT), left, label, remaining_text(left))
