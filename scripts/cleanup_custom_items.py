"""清理没有用处的自建指标（2026-11-21）：没有任何检查单的结果或草稿用到的、本账户自建的指标
（例如删掉的检查单留下的；英文别名导入之前把 Hemoglobin 等已有指标当成新指标建出来的）。
连同它的指标说明、别名、类别、收藏一起删除。“自己新增的单位”不算（那是单位设置），不会删。

--rename-english：名称里没有汉字的自建指标（英文报告确认时按英文原名建的，如 Nucleated RBC），
请本地模型给出中文名，改成中文名；英文名保留为别名（以后的英文报告照样能对上），已入库的结果不受影响。

用法（先备份：python -m scripts.backup）：
    python -m scripts.cleanup_custom_items                        # 只列出，不删除
    python -m scripts.cleanup_custom_items --yes                  # 删除列出的指标（不能恢复）
    python -m scripts.cleanup_custom_items --rename-english       # 列出英文名的自建指标和模型给的中文名
    python -m scripts.cleanup_custom_items --rename-english --yes # 改名
"""
import argparse
import re

from sqlmodel import Session, select

from app.db import engine
from app.models import ItemAlias, User
from app.services import custom_items_db as cdb
from app.services import name_match, pipeline
from app.services.store import ALIAS_SOURCE_NEW
from app.services.text_norm import normalize_alias


def rename_english(s: Session, user: User, apply: bool) -> int:
    items = [it for it in cdb.own_items(s, user.id)
             if it.base_item_id is None and not re.search(r"[一-龥]", it.name_cn or "")]
    if not items:
        return 0
    dict_items = [it for it in pipeline.visible_items(s, user.id) if not it.is_custom]
    aliases: dict[int, list[str]] = {}
    for a in pipeline.visible_aliases(s, user.id):
        aliases.setdefault(a.item_id, []).append(a.alias)
    cands = [name_match.Candidate(it.code, it.name_cn, it.abbr or "", name_match.english_name(aliases.get(it.id, [])),
                                  it.context or "") for it in sorted(dict_items, key=lambda it: (it.sort_order, it.code))]
    queries = [name_match.Query(i, it.name_cn, "", it.context or "") for i, it in enumerate(items)]
    answers = pipeline.ask_names(queries, cands)
    names = {c.code: c.name for c in cands}
    taken = {normalize_alias(it.name_cn) for it in cdb.own_items(s, user.id)}
    print(f"账户 {user.username}：{len(items)} 个英文名的自建指标")
    n = 0
    for i, it in enumerate(items):
        a = answers.get(i)
        new = a.name_cn if a else None
        if a and a.code:  # 和指标库里已有的是同一个：改成同名只会更乱
            print(f"  {it.code}  {it.name_cn}：和已有指标「{names[a.code]}」是同一个，不改名"
                  "（没有结果在用的话，运行不加 --rename-english 的清理会删掉它）")
            continue
        if not new:
            print(f"  {it.code}  {it.name_cn} → 模型没有给出中文名，不改")
            continue
        if normalize_alias(new) in taken:
            print(f"  {it.code}  {it.name_cn} → {new}：已经有同名的自建指标，不改")
            continue
        print(f"  {it.code}  {it.name_cn} → {new}")
        if apply:
            old = it.name_cn
            mine = {(a.alias_norm, a.context) for a in s.exec(select(ItemAlias).where(ItemAlias.user_id == user.id)).all()}
            seed = {(a.alias_norm, a.context) for a in s.exec(select(ItemAlias).where(ItemAlias.user_id == None)).all()}  # noqa: E711
            for alias in (old, new):  # 英文原名和中文名都要能查到这个指标（别名表）
                key = (normalize_alias(alias), it.context or "")
                if key[0] and key not in mine and key not in seed:
                    s.add(ItemAlias(item_id=it.id, alias=alias[:64], alias_norm=key[0], context=key[1],
                                    source=ALIAS_SOURCE_NEW, user_id=user.id))
            it.name_cn = new[:64]
            s.add(it)
            s.commit()
            taken.add(normalize_alias(new))
            n += 1
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description="清理没有用处的自建指标")
    ap.add_argument("--yes", action="store_true", help="真的删除 / 改名（不加只列出）")
    ap.add_argument("--rename-english", action="store_true", help="把英文名的自建指标改成模型给的中文名")
    args = ap.parse_args()
    if args.rename_english:
        with Session(engine) as s:
            done = sum(rename_english(s, u, args.yes) for u in s.exec(select(User).order_by(User.id)).all())
        print(f"已改名 {done} 个。" if args.yes else "确认要改名的话，加 --yes 再运行一次。")
        return
    total = 0
    with Session(engine) as s:
        for user in s.exec(select(User).order_by(User.id)).all():
            items = cdb.unused_items(s, user.id)
            if not items:
                continue
            print(f"账户 {user.username}：{len(items)} 个没有用处的自建指标")
            for it in items:
                print(f"  {it.code}  {it.name_cn}" + (f"（{it.std_unit}）" if it.std_unit else ""))
                if args.yes:
                    cdb.delete(s, user.id, it)
            total += len(items)
        same = sum(len(cdb.same_name_items(s, u.id)) for u in s.exec(select(User)).all())
    if same:
        print(f"另有 {same} 个自建指标和字典指标同名（字典后来新加的），"
              "用 python -m scripts.merge_custom_items 查看并合并。")
    if not total:
        print("没有需要清理的自建指标。")
    elif args.yes:
        print(f"已删除 {total} 个。")
    else:
        print(f"共 {total} 个。确认要删除的话，加 --yes 再运行一次（删除后不能恢复，先运行 python -m scripts.backup 备份）。")


if __name__ == "__main__":
    main()
