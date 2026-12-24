"""健康助手代用户操作：工具调用 → 待确认卡片、追问、校验（纯函数；流式部分用 MockTransport 模拟 Ollama）。"""
import json
from datetime import date

import httpx

from app.enums import Gender
from app.services import assistant as asv
from app.services import assistant_actions as acts
from app.services.assistant_llm import ToolCall, request_body, stream_chat

TODAY = date(2026, 11, 19)
MEMBERS = [acts.MemberInfo(1, "张三", "male", "父亲"), acts.MemberInfo(2, "李四", "female", "母亲"),
           acts.MemberInfo(3, "小明", "male", "本人")]


def test_members_card_from_user_example():
    # “帮我添加两个人，一个 m1，十岁，一个 m2，15 岁，女”
    a = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10, "gender": ""},
                                                             {"name": "m2", "age": 15, "gender": "女"}]}, MEMBERS, TODAY)
    assert a["type"] == "members" and a["status"] == "draft"
    m1, m2 = a["items"]
    assert m1["gender"] == "" and m1["birth_date"] == "2016-01-01" and m1["est_age"] == "10"
    assert m2["gender"] == "female" and m2["birth_date"] == "2011-01-01"
    assert a["ask"][0] == "还想问一下：m1是男孩还是女孩？"
    assert a["ask"][1].startswith("另外，身高、体重、和你的关系方便告诉我吗？不说也可以。生日如果知道")
    assert a["text"] == {"intro": "好的，我来添加 2 位家人：", "lines": ["m1（约 10 岁）", "m2（女，约 15 岁）"], "note": ""}


def test_members_card_cleans_model_output():
    a = acts.build_action("add_family_members", {"members": [
        {"name": "  王五 ", "gender": "男", "birth_date": "1960-05-01", "height_cm": 170, "weight_kg": "abc", "age": 66},
        {"name": ""}, "garbage"]}, MEMBERS, TODAY)
    assert len(a["items"]) == 1
    it = a["items"][0]
    assert it["name"] == "王五" and it["birth_date"] == "1960-05-01" and "est_age" not in it
    assert it["height"] == "170" and it["weight"] == ""
    assert acts.build_action("add_family_members", {"members": []}, MEMBERS, TODAY) is None
    assert acts.build_action("delete_everything", {}, MEMBERS, TODAY) is None
    assert acts.build_action("add_family_members", "x", MEMBERS, TODAY) is None


def test_match_member():
    assert acts.match_member("张三", MEMBERS) == 1
    assert acts.match_member("爸爸", MEMBERS) == 1
    assert acts.match_member("妈妈", MEMBERS) == 2
    assert acts.match_member("我", MEMBERS) == 3
    assert acts.match_member("奶奶", MEMBERS) is None
    assert acts.match_member("", MEMBERS) is None
    assert acts.match_member("", MEMBERS[:1]) == 1      # 只有一位成员


def test_meds_and_events_cards():
    a = acts.build_action("add_medications", {"member": "爸爸", "medications": [
        {"name": "氨氯地平", "dose_per_day": 5, "start_date": "2026-10-01"}, {"name": "阿司匹林"}]}, MEMBERS, TODAY)
    assert a["member_id"] == 1 and a["members"][0] == {"id": 1, "name": "张三"}
    assert a["items"][0] == {"name": "氨氯地平", "dose": "5", "dose_unit": "mg", "start": "2026-10-01", "end": ""}
    assert a["ask"] == ["还想问一下：阿司匹林是哪天开始用的？", "阿司匹林每天用多少？不说也可以。"]
    assert a["text"]["intro"] == "好的，帮张三记录用药："
    assert a["text"]["lines"] == ["氨氯地平，每天 5 mg，10月1日开始", "阿司匹林"]
    assert a["text"]["note"] == "日期是按你说的推算的，不对请告诉我。"
    e = acts.build_action("add_health_events", {"member": "奶奶", "events": [{"title": "阑尾切除", "kind": "手术"}]},
                          MEMBERS, TODAY)
    assert e["member_id"] is None and e["items"][0]["kind"] == "surgery"
    assert e["ask"] == ["还想问一下：是哪位家人？“阑尾切除”是哪天？"]
    assert e["text"]["intro"] == "好的，记一下：" and e["text"]["lines"] == ["阑尾切除（手术）"]


def test_validate_uses_form_rules():
    _, errs = acts.validate("members", [{"name": "m1", "gender": "", "birth_date": "2016-01-01"},
                                        {"name": "m2", "gender": "female", "height": "500"}], None, TODAY)
    assert "gender" in errs[0] and "height" in errs[1]
    parsed, errs = acts.validate("members", [{"name": "m2", "gender": "female", "birth_date": "2011-01-01"}], None, TODAY)
    assert errs == [{}] and parsed[0].gender is Gender.female
    _, errs = acts.validate("members", [{"name": "a", "gender": "male"}, {"name": "a", "gender": "male"}], None, TODAY)
    assert "name" in errs[1]
    _, errs = acts.validate("meds", [{"name": "药", "start": "2027-01-01"}], 1, TODAY)
    assert "start" in errs[0]
    _, errs = acts.validate("events", [{"title": "手术", "date": "2026-01-01"}], None, TODAY)
    assert errs[0] == {"member": "请选择家庭成员"}


def test_summary_and_build_messages():
    a = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10}]}, MEMBERS, TODAY)
    assert acts.summary(a).startswith("【添加家庭成员：m1（性别未填，约10岁）。已生成待确认卡片，等用户确认。")
    assert "重新调用工具 add_family_members" in acts.summary(a)
    msgs = asv.build_messages([asv.Turn("user", "加个人"), asv.Turn("assistant", "", action=a)], TODAY,
                              acts.members_prompt(MEMBERS))
    assert "张三（男，父亲）" in msgs[0]["content"] and "调用对应的工具" in msgs[0]["content"]
    assert msgs[2]["tool_calls"][0]["function"] == {"name": "add_family_members",
                                                    "arguments": {"members": [{"name": "m1", "gender": "", "age": 10}]}}
    assert msgs[3]["role"] == "tool" and msgs[3]["content"].startswith("【添加家庭成员")
    assert acts.members_prompt([]) == "用户还没有添加家庭成员。"


def test_stream_chat_tool_calls():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        lines = [{"message": {"content": "", "tool_calls": [{"function": {
            "name": "add_family_members", "arguments": {"members": [{"name": "m1"}]}}}]}, "done": False},
                 {"message": {"content": ""}, "done": True}]
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    out = list(stream_chat([], httpx.Client(transport=httpx.MockTransport(handler)), tools=acts.TOOLS))
    assert out == [ToolCall("add_family_members", {"members": [{"name": "m1"}]})]
    assert calls[0]["tools"][0]["function"]["name"] == "add_family_members"
    assert "tools" not in request_body([])


def test_pending_draft_and_update_request():
    a = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10}]}, MEMBERS, TODAY)
    turns = [asv.Turn("user", "加 m1"), asv.Turn("assistant", "好的", action=a), asv.Turn("user", "m1 是男孩"),
             asv.Turn("assistant", "收到"), asv.Turn("user", "身高 140")]
    draft, said = acts.pending_draft(turns)
    assert draft is a and said == ["m1 是男孩", "身高 140"]
    assert acts.pending_draft(turns[:1]) == (None, [])
    assert acts.pending_draft([asv.Turn("assistant", "", action={**a, "status": "done"}), asv.Turn("user", "x")]) == (None, [])
    system, prompt, schema = acts.update_request(a, said, "", TODAY)
    assert '"name": "m1"' in prompt and "- 身高 140" in prompt and schema["required"] == ["members"]
    b = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10, "gender": "男"}]}, MEMBERS, TODAY)
    assert not acts.same_card(b, a) and acts.same_card(acts.build_action(
        "add_family_members", acts.tool_args(a), MEMBERS, TODAY), a)


def test_detect_kind():
    assert acts.detect_kind("帮我添加一个家庭成员，叫 m3，8岁") == "members"
    assert acts.detect_kind("加一个家人：王芳") == "members"
    assert acts.detect_kind("给我爸记一下用药：氨氯地平") == "meds"
    assert acts.detect_kind("帮我记一下，我上周三做了阑尾切除手术") == "events"
    assert acts.detect_kind("血脂高要注意什么？") is None          # 没有动词
    assert acts.detect_kind("记录一下我的心情") is None           # 没有对象
    s, p, schema = acts.extract_request("meds", "给我爸记一下用药", "用户的家庭成员：张三（男，父亲）。", TODAY)
    assert "2026-11-19" in p and "张三" in p and schema["required"] == ["medications"]


def test_cleanup_of_model_slips():
    a = acts.build_action("add_family_members", {"members": [{"name": "m2", "relation": "女", "age": 15}]}, MEMBERS, TODAY)
    assert a["items"][0]["gender"] == "female" and a["items"][0]["relation"] == ""
    e = acts.build_action("add_health_events", {"events": [{"title": "阑尾切除手术", "date": "2026-11-11"},
                                                           {"title": "开始低盐饮食"}, {"title": "搬家"}]}, MEMBERS, TODAY)
    assert [x["kind"] for x in e["items"]] == ["surgery", "diet", "other"]


def test_error_text():
    items = [{"name": "m1", "gender": ""}, {"name": "m2", "gender": "female", "height": "500"}]
    assert acts.error_text("members", items, [{"gender": "请选择性别"}, {"height": "请填写 30–250 之间的数字"}]) == \
        "m1还没说是男是女；m2的身高：请填写 30–250 之间的数字。可以点卡片上的按钮选，也可以直接告诉我。"
    assert acts.error_text("events", [{"title": "手术", "date": "2026-01-01"}], [{"member": "请选择家庭成员"}]) == \
        "还没说是哪位家人。可以点卡片上的按钮选，也可以直接告诉我。"
    assert acts.error_text("meds", [{"name": "药"}], [{}]) == ""


# —— 2026-11-26：卡片控件、对话里确认、从原话补信息、“与XX的关系” ——
from app.services.accounts import holder_name, relation_label


def test_holder_name():
    assert holder_name([("张三", "父亲"), ("小明", "本人")], "abc") == "小明"
    assert holder_name([("张三", "父亲")], "yara") == "yara"
    assert holder_name([("张三", "父亲")], "someone@example.com") == "你"
    assert holder_name([], "") == "你"
    assert relation_label("小明") == "与小明的关系" and relation_label("") == "与你的关系"


def test_card_names_relation_to_holder():
    a = acts.build_action("add_family_members", {"members": [{"name": "张丽", "birth_date": "1965-03-01"}]},
                          MEMBERS, TODAY, holder="小明", said="添加家人：我妈妈张丽，1965年3月出生")
    it = a["items"][0]
    assert it["relation"] == "母亲" and it["gender"] == "female"   # 关系从原话补上，性别从关系定
    assert a["text"]["lines"] == ["张丽（女，1965年3月1日出生，小明的母亲）"]
    assert a["holder"] == "小明"
    b = acts.build_action("add_family_members", {"members": [{"name": "m1", "gender": "男"}]}, MEMBERS, TODAY,
                          holder="小明")
    assert "和小明的关系" in b["ask"][-1]


def test_fill_from_text_meds():
    a = acts.build_action("add_medications", {"medications": [{"name": "氨氯地平", "start_date": "2026-10-01",
                                                               "end_date": "2027-10-01"}]},
                          MEMBERS, TODAY, said="给我爸记一下用药：氨氯地平，每天5mg，上个月1号开始")
    it = a["items"][0]
    assert it["dose"] == "5" and it["dose_unit"] == "mg" and it["end"] == ""   # 将来的停药日期不收
    assert a["member_id"] == 1                                                   # “我爸” → 父亲张三
    assert acts.build_action("add_medications", {"medications": [{"name": "x"}]}, MEMBERS, TODAY,
                             said="记一下我吃的药 x")["member_id"] == 3          # “我” → 本人


def test_set_field_updates_card():
    a = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10}]}, MEMBERS, TODAY)
    assert acts.set_field(a, 0, "gender", "male", TODAY) is None
    assert a["items"][0]["gender"] == "male" and "男是女" not in "".join(a["ask"]) and "男孩" not in "".join(a["ask"])
    assert acts.set_field(a, 0, "birth_date", "2016-05-02", TODAY) is None
    assert "est_age" not in a["items"][0] and "5月2日出生" in a["text"]["lines"][0]
    assert acts.set_field(a, 0, "relation", "儿子", TODAY) is None and "你的儿子" in a["text"]["lines"][0]
    assert acts.set_field(a, 0, "birth_date", "2099-01-01", TODAY) == "日期不能晚于今天"
    assert acts.set_field(a, 0, "gender", "x", TODAY) == "请选择性别"
    assert acts.set_field(a, 5, "gender", "male", TODAY) == "没有这一项"
    assert acts.set_field(a, 0, "name", "y", TODAY) == "这张卡片不能这样改"
    m = acts.build_action("add_medications", {"medications": [{"name": "x"}]}, MEMBERS, TODAY)
    assert m["member_id"] is None
    assert acts.set_field(m, 0, "member", "9", TODAY) == "请选择家庭成员"
    assert acts.set_field(m, 0, "member", "2", TODAY) is None and m["member_id"] == 2
    assert acts.set_field(m, 0, "start", "2026-11-01", TODAY) is None and m["items"][0]["start"] == "2026-11-01"
    m["status"] = "done"
    assert acts.set_field(m, 0, "start", "2026-11-02", TODAY) == "这张卡片不能这样改"


def test_confirm_and_cancel_words():
    for t in ("确认", "好的", "好", "可以", "确认添加", "对的", "嗯嗯", "OK", "好的！", "保存吧", "没问题"):
        assert acts.is_confirm(t), t
    for t in ("好的，m1是男孩", "确认一下m1的生日", "确认添加m3", "不对", "好的谢谢你帮我看看血糖"):
        assert not acts.is_confirm(t), t
    assert acts.is_cancel("取消") and acts.is_cancel("算了吧") and acts.is_cancel("不用了")
    assert not acts.is_cancel("取消阿司匹林")


def test_guard_update_drops_invented_values():
    old = acts.build_action("add_family_members", {"members": [{"name": "m1", "age": 10}, {"name": "m2", "age": 15}]},
                            MEMBERS, TODAY)
    new = acts.build_action("add_family_members", {"members": [
        {"name": "m1", "age": 10, "gender": "男"},
        {"name": "m2", "age": 15, "height_cm": 160, "weight_kg": 45.5, "birth_date": "2011-03-02"}]},
        MEMBERS, TODAY, said="m2身高160，是我女儿")
    out = acts.guard_update(new, old, ["m2身高160，是我女儿"])
    m1, m2 = out["items"]
    assert m2["height"] == "160" and m2["weight"] == ""          # 体重是模型编的
    assert m2["relation"] == "女儿" and m2["gender"] == "female"  # 关系从原话补上
    assert m2["birth_date"] == "2011-01-01" and m2["est_age"] == "15"   # 原话里没有日期：生日改回
    assert m1["gender"] == "male"                                  # 不是数字和日期的字段照常更新


def test_only_said_members_and_birth_month():
    said = "添加家人：我妈妈张丽，1965年3月出生"
    a = acts.build_action("add_family_members", {"members": [
        {"name": "张丽"}, {"name": "小明", "relation": "儿子"}, {"name": "未知", "gender": "女"}]},
        MEMBERS, TODAY, holder="小明", said=said)
    a = acts.only_said_members(a, said, TODAY)
    assert [it["name"] for it in a["items"]] == ["张丽"]           # 模型加进来的已有成员 / 编的人去掉
    it = a["items"][0]
    assert it["birth_date"] == "1965-03-01" and it["est_day"] == "ym"
    assert a["text"]["lines"] == ["张丽（女，1965年3月出生，小明的母亲）"]
    assert acts.only_said_members(acts.build_action("add_family_members", {"members": [{"name": "x"}]}, MEMBERS, TODAY),
                                  "添加家人", TODAY) is None
    assert acts.set_field(a, 0, "birth_date", "1965-03-08", TODAY) is None and "est_day" not in a["items"][0]


def test_fill_birth_over_model_age_and_self():
    said = "添加家人：我妈妈张丽，1965年3月出生"
    a = acts.build_action("add_family_members", {"members": [{"name": "张丽", "age": 61}]}, MEMBERS, TODAY, said=said)
    it = a["items"][0]
    assert it["birth_date"] == "1965-03-01" and "est_age" not in it and it["est_day"] == "ym"
    b = acts.build_action("add_family_members", {"members": [{"name": "林明", "gender": "男"}]}, MEMBERS, TODAY,
                          said="我自己叫林明，1990年5月8日出生，男，也加上")
    assert b["items"][0]["relation"] == "本人" and b["items"][0]["birth_date"] == "1990-05-08"
    assert "est_day" not in b["items"][0]


def test_pending_intent_over_several_turns():
    T = asv.Turn
    # 用户实际的对话（2026-11-26）：要求和信息分三句说
    turns = [T("user", "增加一个家庭成员"), T("assistant", "好的，请告诉我…"), T("user", "周小梅。女"),
             T("assistant", "好的…"), T("user", "1972年5月一日，母亲，160cm, 55kg")]
    kind, said = acts.pending_intent(turns)
    assert kind == "members" and said == ["增加一个家庭成员", "周小梅。女", "1972年5月一日，母亲，160cm, 55kg"]
    assert acts.pending_intent(turns[:1]) == ("members", ["增加一个家庭成员"])
    # 出过卡片之后，之前的要求算处理过了
    card = acts.build_action("add_family_members", {"members": [{"name": "x"}]}, MEMBERS, TODAY)
    assert acts.pending_intent(turns[:1] + [T("assistant", "", action=card), T("user", "谢谢")]) == (None, [])
    assert acts.pending_intent(turns[:1] + [T("assistant", "…"), T("user", "算了")]) == (None, [])
    assert acts.pending_intent([T("user", "血糖高怎么办")]) == (None, [])
    long = [T("user", "添加家人")] + [T("user", f"问题{i}") for i in range(acts.INTENT_TURNS)]
    assert acts.pending_intent(long) == (None, [])
    assert "叫什么名字" in acts.ask_first("members", "林明") and "和林明的关系" in acts.ask_first("members", "林明")


def test_claims_saved():
    for t in ("好的，已为您添加家庭成员“周小梅”", "已经保存好了", "添加成功！", "已帮你记录"):
        assert acts.claims_saved(t), t
    for t in ("请点击“确认提交”后保存", "需要您确认后才能添加", "建议记录每天的血压"):
        assert not acts.claims_saved(t), t


def test_relation_word_as_name_is_merged():
    said = "增加一个家庭成员\n周小梅。女\n1972年5月一日，母亲，160cm, 55kg"
    a = acts.build_action("add_family_members", {"members": [
        {"name": "周小梅", "gender": "女"},
        {"name": "母亲", "gender": "女", "birth_date": "1972-05-01", "height_cm": 160, "weight_kg": 55}]},
        MEMBERS, TODAY, said=said)
    a = acts.only_said_members(a, said, TODAY)
    assert len(a["items"]) == 1
    it = a["items"][0]
    assert (it["name"], it["relation"], it["birth_date"], it["height"], it["weight"]) == \
        ("周小梅", "母亲", "1972-05-01", "160", "55")


def test_duplicates_block_confirm():
    from app.services import assistant_edits as edits
    rec = edits.Records(members=[edits.MemberRec(1, "张三", "male")],
                        meds=[edits.MedRec(5, 1, "氨氯地平", "5", "mg", "2026-10-01", "", "")],
                        events=[edits.EventRec(7, 1, "阑尾切除", "surgery", "2026-01-02", "")])
    a = acts.mark_duplicates(acts.build_action("add_family_members", {"members": [{"name": "张三", "gender": "女"}]},
                                               MEMBERS, TODAY), rec)
    assert a["dup"] == ["张三"] and a["ok"] == "编辑" and a["ready"] is True
    assert a["text"] == {"intro": "家庭成员里已经有“张三”了，不能重复添加。", "lines": [], "note": ""}
    assert a["ask"] == ["要编辑张三的信息吗？"]
    e = acts.dup_to_edit({**a, "items": [{**a["items"][0], "height": "170"}]}, rec, TODAY)
    assert e["type"] == "edit_member" and e["target_id"] == 1 and e["changes"] == {"gender": "female", "height": "170"}
    b = acts.mark_duplicates(acts.build_action("add_family_members", {"members": [{"name": "王五", "gender": "女"}]},
                                               MEMBERS, TODAY), rec)
    assert b["ready"] is True and b["dups"] == []
    m = acts.build_action("add_medications", {"member": "张三", "medications": [
        {"name": "氨氯地平", "start_date": "2026-10-01"}]}, MEMBERS, TODAY)
    assert acts.duplicate_lines(m, rec) == ["“氨氯地平”这一天开始的用药已经记过了"]
    e = acts.build_action("add_health_events", {"member": "张三", "events": [{"title": "阑尾切除", "date": "2026-01-02"}]},
                          MEMBERS, TODAY)
    assert acts.duplicate_lines(e, rec) == ["“阑尾切除”这一天已经记过了"]


def test_fill_single_member_from_later_turns():
    it = {"name": "周小梅", "gender": "", "birth_date": "", "relation": "", "height": "", "weight": ""}
    acts.fill_single_member(it, "增加一个家庭成员\n 。女\n1972年5月一日，母亲，160cm, 55kg", TODAY)
    assert it == {"name": "周小梅", "gender": "female", "birth_date": "1972-05-01", "relation": "母亲",
                  "height": "160", "weight": "55"}
    it = {"name": "x", "gender": "", "birth_date": "", "relation": "", "height": "", "weight": ""}
    acts.fill_single_member(it, "她是我女儿，2015年十二月二十一号生，身高1.2米，体重50斤", TODAY)
    assert (it["birth_date"], it["height"], it["weight"], it["relation"], it["gender"]) == \
        ("2015-12-21", "120", "25", "女儿", "female")
    it = {"name": "x", "gender": "male", "birth_date": "", "relation": "父亲", "height": "170", "weight": ""}
    acts.fill_single_member(it, "身高175，体重60公斤，1960年3月", TODAY)
    assert it["height"] == "170" and it["weight"] == "60" and it["birth_date"] == "1960-03-01" and it["est_day"] == "ym"
    # 模型只给了名字和性别（用户没重复名字时常这样）→ 代码补上
    a = acts.build_action("add_family_members", {"members": [{"name": "周小梅", "gender": "女"}]}, MEMBERS, TODAY,
                          said="1972年5月一日，母亲，160cm, 55kg")
    assert a["items"][0]["birth_date"] == "1972-05-01" and a["items"][0]["weight"] == "55"


def test_relation_words_normalized():
    a = acts.build_action("add_family_members", {"members": [{"name": "王芳", "relation": "妈妈"},
                                                             {"name": "李雷", "relation": "我老公"}]}, MEMBERS, TODAY)
    assert [(it["relation"], it["gender"]) for it in a["items"]] == [("母亲", "female"), ("丈夫", "male")]
    b = acts.build_action("add_family_members", {"members": [{"name": "x", "relation": "我"}]}, MEMBERS, TODAY)
    assert b["items"][0]["relation"] == "本人"


def test_edit_card_keeps_its_target():
    from app.services import assistant_edits as edits
    rec = edits.Records(members=[edits.MemberRec(4, "郑明远", "male", relation="父亲"),
                                 edits.MemberRec(5, "周小梅", "female", relation="母亲")], holder="py")
    draft = acts.build_action("edit_family_member", {"member": "周小梅"}, [], TODAY, rec)
    assert draft["target_id"] == 5 and draft["ready"] is False
    # 回归示例：说“改成姐妹”，模型把人换成了郑明远
    out = acts.keep_target(draft, {"member": "郑明远", "relation": "姐妹"}, ["改成姐妹"], rec)
    new = acts.build_action("edit_family_member", out, [], TODAY, rec)
    assert new["target_id"] == 5 and new["changes"] == {"relation": "姐妹"} and new["ready"]
    # 模型没填关系 → 代码从原话补
    out = acts.keep_target(draft, {"member": "郑明远"}, ["改成姐妹"], rec)
    assert out == {"member": "周小梅", "relation": "姐妹"}
    # 用户明确说了另一位家人的名字 → 照模型的
    out = acts.keep_target(draft, {"member": "郑明远", "height_cm": 170}, ["不对，是改郑明远的身高170"], rec)
    assert out["member"] == "郑明远"
