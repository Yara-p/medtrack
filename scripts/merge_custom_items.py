"""自建指标并入同名的字典指标（2026-11-21）：字典后来新加了某个指标（如“尿肌酐”），而以前确认检查单时
已经按同一名称自动建过自建指标，结果挂在自建的那个上，字典的那个是空的，指标追踪里就有两个同名指标。

2026-11-26 起按三条确定的规则找（名字只是“相近”的不合并）：
  1. 同名：名称相同（归一化后）、标本相同；
  2. 自己新增的单位（“血小板计数（Thousand/uL）”）：单位现在能换算到基础指标的标准单位；
  3. 报告原名能查到：这个自建指标每条结果在报告上印的名称，现在都能用指标库的写法查到同一个字典指标
     （如字典新加了“有核红细胞百分比”，写法含 Nucleated RBC）。
结果换算到字典指标的标准单位（报告原文、原单位、印的参考范围不变）；
检查单草稿里指向自建指标的行改指向字典指标；收藏一起移过去；然后删掉自建指标（连同 AI 写的说明、别名、类别）。
单位换算不了、或字典指标在同一天已经有结果的，不合并，只说明原因。“自己新增的单位”不算。

用法（先备份：python -m scripts.backup）：
    python -m scripts.merge_custom_items          # 只列出，不改
    python -m scripts.merge_custom_items --yes    # 合并列出的指标（不能恢复）
"""
import argparse

from sqlmodel import Session, select

from app.db import engine
from app.models import User
from app.services import custom_items_db as cdb
from app.services import pipeline


def main() -> None:
    ap = argparse.ArgumentParser(description="自建指标并入字典指标")
    ap.add_argument("--yes", action="store_true", help="真的合并（不加只列出）")
    args = ap.parse_args()
    found = done = 0
    with Session(engine) as s:
        for user in s.exec(select(User).order_by(User.id)).all():
            pairs = cdb.merge_candidates(s, user.id)
            if not pairs:
                continue
            conversions = pipeline.load_verify_context(s, user.id).conversions
            print(f"账户 {user.username}：")
            for item, target, rule in pairs:
                found += 1
                plan = cdb.merge_plan(s, item, target, conversions)
                print(f"  {item.code}「{item.name_cn}」（{item.std_unit or '无单位'}）→ 字典 {target.code}"
                      f"「{target.name_cn}」（{target.std_unit or '无单位'}），{len(plan.results)} 条结果［{rule}］")
                for r, (v, lo, hi) in plan.results:
                    ref = f"{lo:g}-{hi:g}" if lo is not None and hi is not None else (r.ref_text or "—")
                    print(f"      {r.sampled_at.date()}  {r.raw_value} {r.unit_raw or ''} → "
                          f"{'—' if v is None else f'{v:g}'} {target.std_unit or ''}（参考 {ref}）")
                if plan.problem:
                    print(f"      不合并：{plan.problem}")
                elif args.yes:
                    cdb.merge(s, user.id, plan)
                    done += 1
    if not found:
        print("没有可以并入字典指标的自建指标。")
    elif args.yes:
        print(f"已合并 {done} 个。重启网站后生效。")
    else:
        print("确认要合并的话，加 --yes 再运行一次（不能恢复，先运行 python -m scripts.backup 备份）。")


if __name__ == "__main__":
    main()
