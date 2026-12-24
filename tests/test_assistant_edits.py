"""健康助手代用户修改 / 提交反馈：找记录、卡片文字、改前改后、补救识别（纯函数）。"""
from datetime import date

from app.services import assistant_actions as acts
from app.services import assistant_edits as edits

TODAY = date(2026, 11, 19)
REC = edits.Records(
    members=[edits.MemberRec(1, "张三", "male", "1965-06-22", "父亲", "165", "62"),
             edits.MemberRec(2, "李四", "female", "", "母亲")],
    meds=[edits.MedRec(10, 1, "氨氯地平", "5", "mg", "2026-10-01"),
          edits.MedRec(11, 1, "阿司匹林", "100", "mg", "2025-03-01", "2025-09-01", "疗程结束"),
          edits.MedRec(12, 1, "阿司匹林", "100", "mg", "2026-01-01"),
          edits.MedRec(13, 2, "二甲双胍", "", "", "2024-01-01", "2024-06-01"),
          edits.MedRec(14, 2, "二甲双胍", "", "", "2025-01-01", "2025-06-01")],
    events=[edits.EventRec(20, 1, "阑尾切除手术", "surgery", "2026-11-14")])
MEMBERS = [acts.MemberInfo(m.id, m.name, m.gender, m.relation) for m in REC.members]


def build(tool, args):
    return acts.build_action(tool, args, MEMBERS, TODAY, REC)


def test_edit_member_shows_before_and_after():
    a = build("edit_family_member", {"member": "爸爸", "height_cm": 168, "weight_kg": 62, "gender": "男"})
    assert a["type"] == "edit_member" and a["target_id"] == 1 and a["ready"]
    assert a["changes"] == {"height": "168"}            # 体重、性别没变，不算修改
    assert a["text"]["intro"] == "好的，修改 张三（你的父亲）："
    assert a["text"]["lines"] == ["身高 165 cm → 168 cm"]
    assert a["ok"] == "确认修改" and a["ask"] == []
    b = build("edit_family_member", {"member": "李四", "birth_date": "1968-02-03", "relation": "妻子"})
    assert b["text"]["lines"] == ["出生日期 未填 → 1968年2月3日", "与你的关系 母亲 → 妻子"]


def test_edit_member_needs_target_and_change():
    a = build("edit_family_member", {"member": "奶奶", "height_cm": 150})
    assert a["target_id"] is None and not a["ready"] and a["ask"] == ["是哪位家人？"]
    b = build("edit_family_member", {"member": "张三", "height_cm": 165})
    assert not b["ready"] and b["ask"] == ["要改成什么呢？"]


def test_edit_med_ops():
    stop = build("edit_medication", {"member": "爸爸", "medication": "阿司匹林", "op": "停药",
                                     "end_date": "2026-11-12", "stop_reason": "医生建议停药"})
    assert stop["target_id"] == 12 and stop["op"] == "stop" and stop["ready"]   # 两条同名，取还在用的那条
    assert stop["text"]["lines"] == ["停药日期：11月12日", "原因：医生建议停药"] and stop["ok"] == "确认停药"
    adj = build("edit_medication", {"medication": "氨氯地平", "op": "调整剂量", "dose_per_day": 10})
    assert adj["target_id"] == 10 and adj["changes"] == {"dose": "10", "dose_unit": "mg", "start": "2026-11-19"}
    assert adj["text"]["lines"] == ["每天 5 mg → 每天 10 mg", "从 11月19日 起（之前的记录在前一天结束）"]
    assert adj["text"]["note"] == ""                     # 没说日期，默认今天，不提示“推算”
    fix = build("edit_medication", {"member": "张三", "medication": "氨氯地平", "op": "修改", "start_date": "2026-10-05"})
    assert fix["text"]["lines"] == ["开始日期 10月1日 → 10月5日"] and fix["text"]["note"]
    nostop = build("edit_medication", {"medication": "氨氯地平", "op": "停药"})
    assert not nostop["ready"] and nostop["ask"] == ["是哪天停的？"]


def test_edit_med_ambiguous_or_missing():
    a = build("edit_medication", {"member": "李四", "medication": "二甲双胍", "op": "修改", "dose_per_day": 500})
    assert a["target_id"] is None and not a["ready"]
    assert a["ask"][0].startswith("有 2 条“二甲双胍”的记录：2024年1月1日开始的（已停用）")
    b = build("edit_medication", {"member": "张三", "medication": "布洛芬", "op": "停药"})
    assert b["ask"] == ["没有找到张三“布洛芬”的用药记录，药名或家人对吗？"]


def test_edit_event():
    a = build("edit_health_event", {"event": "阑尾切除", "date": "2026-11-11"})
    assert a["target_id"] == 20 and a["ready"]
    assert a["text"]["intro"] == "好的，修改“阑尾切除手术”：" and a["text"]["lines"] == ["日期 11月14日 → 11月11日"]
    assert not build("edit_health_event", {"event": "骨折"})["ready"]


def test_feedback_card():
    a = build("add_feedback", {"favorites": ["趋势图"], "improvements": ["拍照"], "message": "希望识别再快一点"})
    assert a["changes"] == {"favorites": ["trend"], "improvements": ["photo"], "message": "希望识别再快一点"}
    assert a["text"]["lines"] == ["最喜欢：趋势图", "需要改进：拍照 / 相册识别", "留言：希望识别再快一点"]
    assert a["ok"] == "确认提交" and a["ready"]
    assert not build("add_feedback", {})["ready"]


def test_history_and_same_card():
    a = build("edit_family_member", {"member": "爸爸", "height_cm": 168})
    assert acts.tool_args(a) == {"member": "爸爸", "height_cm": 168}
    assert acts.summary(a).startswith("【修改家庭成员：修改 张三（你的父亲）：身高 165 cm → 168 cm。已生成待确认卡片")
    assert acts.same_card(build("edit_family_member", {"member": "张三", "height_cm": 168}), a)
    assert not acts.same_card(build("edit_family_member", {"member": "张三", "height_cm": 170}), a)


def test_merged_values_for_confirm():
    m = edits.merged_member(REC.members[0], {"height": "168"})
    assert m == {"name": "张三", "gender": "male", "birth_date": "1965-06-22", "relation": "父亲",
                 "height": "168", "weight": "62"}
    assert edits.merged_event(REC.events[0], {"date": "2026-11-11"})["date"] == "2026-11-11"


def test_detect_edit_and_feedback():
    assert acts.detect_kind("把爸爸的身高改成168") == "edit_member"
    assert acts.detect_kind("爸爸的阿司匹林上周停了") == "edit_med"
    assert acts.detect_kind("氨氯地平从今天起调整为每天10mg") == "edit_med"
    assert acts.detect_kind("阑尾切除的日期写错了") == "edit_event"
    assert acts.detect_kind("帮我反馈一下：希望识别快一点") == "feedback"
    assert acts.detect_kind("帮我添加家人 m3") == "members"
    assert acts.detect_kind("饮食上有什么建议？") is None


def test_tools_have_no_delete():
    names = [t["function"]["name"] for t in acts.TOOLS]
    assert not [n for n in names if "delete" in n or "remove" in n or "report" in n]
    assert "不能删除任何东西" in acts.PROMPT_RULE
