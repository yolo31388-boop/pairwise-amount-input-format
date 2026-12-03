"""金额输入六项修复的行为回归测试（在 15 个契约用例之外）。

每个用例从题目描述的实际故障出发，检查可观察的数值性质，而不是
只检查函数"返回非 None"。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

import web.amountinput as ai


ALL_ENTRIES = [
    "aif_caret_keep", "aif_delete_sep", "aif_paste_parse", "aif_precision_cap",
    "aif_compose_guard", "aif_submit_truth", "load_amountinput",
    "build_amountinput", "render_amountinput", "validate_amountinput",
    "metrics_amountinput", "audit_amountinput", "fallback_amountinput",
    "determinism_amountinput", "replay_amountinput",
]


@pytest.mark.parametrize("name", ALL_ENTRIES)
def test_entry_accepts_seed_one(name):
    assert getattr(ai, name)(1) is not None


# ------------------------------------------------------------- 1. 光标还原

def test_caret_kept_in_middle_after_grouping():
    # 在 "1234" 的第 2 位插入后重排：光标应停在 1 与 234 之间，而不是末尾。
    assert ai.aif_caret_keep("1234", 2, "1,234") == 3


def test_caret_never_jumps_to_end_for_mid_edit():
    formatted = "1,234,567"
    for caret in range(len("1234567") + 1):
        position = ai.aif_caret_keep("1234567", caret, formatted)
        assert 0 <= position <= len(formatted)
        if caret < 7:
            assert position < len(formatted)


def test_caret_before_all_digits_skips_currency_prefix():
    assert ai.aif_caret_keep("1234", 0, "¥ 1,234") == 2


def test_caret_after_all_digits_goes_to_end():
    assert ai.aif_caret_keep("1234", 4, "1,234") == 5


def test_caret_matches_visual_prefix_not_raw_index():
    # 原文本 "1234567" 光标 4（1,234| 之后）：格式化后应落在 4 个数字后。
    assert ai.aif_caret_keep("1234567", 4, "1,234,567") == 5


def test_caret_without_formatted_is_clamped():
    assert ai.aif_caret_keep("1,234", 99) == 5
    assert ai.aif_caret_keep("1,234", -1) == 0


# ------------------------------------------------------- 2. 删除按语义单位

def test_backspace_on_comma_removes_only_comma():
    result = ai.aif_delete_sep("1,234", 2)
    assert result["removed"] == ","
    assert result["decorative"] is True
    # 逗号前后的数字都还在：没有"删了一个数字"。
    assert result["display"].replace(",", "") == "1234"


def test_delete_key_skips_nothing_when_caret_on_digit():
    # 光标 0 的前向删除目标是第一个数字，而不是后面的逗号。
    result = ai.aif_delete_sep("1,234", 0, "delete")
    assert result["removed"] == "1"
    assert result["display"].replace(",", "") == "234"


def test_backspace_on_digit_deletes_exactly_one_digit():
    result = ai.aif_delete_sep("1,234", 3)
    assert result["removed"] == "2"
    assert result["display"].replace(",", "") == "134"


def test_backspace_on_decimal_point_drops_both_point_and_fraction():
    result = ai.aif_delete_sep("12.34", 3)
    assert result["removed"] == ".34"
    assert result["display"] == "12"


def test_backspace_at_leading_position_is_noop():
    result = ai.aif_delete_sep("1,234", 0)
    assert result["removed"] == ""
    assert result["text"] == "1,234"


def test_delete_keeps_trailing_decimal_zero():
    result = ai.aif_delete_sep("12.30", 5)
    assert result["display"] == "12.3"


# ----------------------------------------------------------- 3. 粘贴宽松解析

@pytest.mark.parametrize(
    "pasted,expected",
    [
        ("¥ 1,234.50", "1234.50"),
        ("￥1,234.50", "1234.50"),
        ("RMB 1,234.5", "1234.5"),
        ("1,234.50 元", "1234.50"),
        ("  1 234,50 ", "1234.50"),       # 空格千分位 + 小数逗号
        ("1.234,50", "1234.50"),          # 欧洲写法
        ("１２３４．５", "1234.5"),         # 全角数字
        ("-¥1,234.50", "-1234.50"),
        ("(1,234.50)", "-1234.50"),       # 会计负数
        ("+1,234", "1234"),
        (".5", "0.5"),
        ("0001,234.50", "1234.50"),
    ],
)
def test_paste_parses_greeted_chat_text(pasted, expected):
    result = ai.aif_paste_parse(pasted)
    assert result["ok"] is True, result["error"]
    assert str(result["value"].normalize()) == str(Decimal(expected).normalize())


def test_paste_from_chat_never_turns_input_empty():
    result = ai.aif_paste_parse("¥ 1,234.50")
    assert result["text"] == "1,234.50"
    assert result["error"] is None


def test_paste_garbage_fails_loudly_instead_of_silently_empty():
    result = ai.aif_paste_parse("abc123")
    assert result["ok"] is False
    assert result["text"] == ""
    assert result["error"]


def test_paste_malformed_grouping_is_rejected():
    result = ai.aif_paste_parse("1,23,456")
    assert result["ok"] is False
    assert result["error"]


def test_paste_empty_string_reports_empty_amount():
    result = ai.aif_paste_parse("   ")
    assert result["ok"] is False
    assert "空" in result["error"]


# --------------------------------------------------------- 4. 精度显式提示

def test_precision_cap_is_explicit_not_silent():
    result = ai.aif_precision_cap("12.345")
    assert result["capped"] is True
    assert result["text"] == "12.35"
    assert "12.35" in result["notice"]
    assert "12.345" not in result["text"]


def test_precision_within_limit_has_no_notice():
    result = ai.aif_precision_cap("12.34")
    assert result["capped"] is False
    assert result["notice"] is None


def test_paste_over_precision_reports_notice():
    result = ai.aif_paste_parse("1,234.567")
    assert result["capped"] is True
    assert result["notice"]
    assert result["value"] == Decimal("1234.57")


def test_display_keeps_typed_precision_while_editing():
    # 编辑中不在用户眼皮底下静默截断：输入多少显示多少。
    assert ai.render_amountinput("12.345") == "12.345"


def test_validate_flags_precision_but_still_ok():
    report = ai.validate_amountinput("12.345")
    assert report["ok"] is True
    assert report["precision_exceeded"] is True
    assert report["notice"]
    assert report["text"] == "12.345"


def test_submit_uses_display_value_not_hidden_value():
    # 显示 12.35，提交也必须是 12.35；不能悄悄提交 12.345。
    assert ai.aif_submit_truth("12.35") == Decimal("12.35")
    assert ai.aif_submit_truth("¥ 12.35") == Decimal("12.35")


# ----------------------------------------------------------- 5. 输入法保护

def test_compose_guard_blocks_formatting_while_composing():
    assert ai.aif_compose_guard(True) is True
    assert ai.aif_compose_guard(False) is False


def test_compose_guard_reads_dom_event_flag():
    assert ai.aif_compose_guard({"isComposing": True}) is True
    assert ai.aif_compose_guard({"isComposing": False}) is False


def test_compose_guard_handles_json_false_string():
    assert ai.aif_compose_guard({"isComposing": "false"}) is False
    assert ai.aif_compose_guard({"isComposing": "true"}) is True


def test_compose_guard_treats_live_composition_as_active():
    assert ai.aif_compose_guard({"composition": "nihao"}) is True
    assert ai.aif_compose_guard({"composition": ""}) is False


# ------------------------------------------------------------- 6. 提交真值

def test_submit_truth_parses_displayed_grouped_value():
    assert ai.aif_submit_truth("1,234.50") == Decimal("1234.50")


def test_submit_truth_returns_none_for_unparseable():
    assert ai.aif_submit_truth("abc") is None


def test_submit_truth_never_requantizes_display():
    # 传入 max_decimals 也不应把显示值再舍入一次。
    assert ai.aif_submit_truth("12.345", 2) == Decimal("12.345")


def test_display_and_submit_share_same_source():
    display = ai.render_amountinput("1,234.567")
    assert display == "1,234.567"                      # 编辑中不截断
    capped = ai.aif_precision_cap(display)             # 提交前显式舍入
    assert capped["text"] == "1,234.57"
    assert ai.aif_submit_truth(capped["text"]) == Decimal("1234.57")


# ------------------------------------------------------------ 其余流水线

def test_load_and_build_are_consistent():
    loaded = ai.load_amountinput()
    built = ai.build_amountinput({"max_decimals": "3"})
    assert loaded["group_sep"] == built["group_sep"] == ","
    assert built["max_decimals"] == 3
    assert built["valid"] is True


def test_render_handles_currency_and_fixed_decimals():
    assert ai.render_amountinput("1234", {"fixed_decimals": 2}) == "1,234.00"
    assert ai.render_amountinput("1234.5", {"show_currency": True}) == "¥ 1,234.5"


def test_metrics_reports_separators_and_significant_chars():
    metrics = ai.metrics_amountinput("¥ 1,234.50")
    assert metrics["separators"] == 2
    assert metrics["significant"] == 7
    assert metrics["decimals"] == 2
    assert metrics["valid"] is True


def test_audit_records_every_event():
    records = ai.audit_amountinput(["1,234.50", "bad", {"text": "12.345"}])
    assert len(records) == 3
    assert records[0]["ok"] is True
    assert records[1]["ok"] is False
    assert records[2]["precision_exceeded"] is True


def test_fallback_preserves_raw_text_for_recovery():
    result = ai.fallback_amountinput("abc")
    assert result["value"] == Decimal("0")
    assert result["text"] == ""
    assert result["raw"] == "abc"
    assert result["ok"] is False


def test_determinism_independent_of_dict_order():
    assert ai.determinism_amountinput({"a": 1, "b": 2}) == ai.determinism_amountinput(
        {"b": 2, "a": 1}
    )


def test_replay_is_deterministic_and_uses_last_event():
    first = ai.replay_amountinput(["1234.567", "¥ 1,234.50"])
    second = ai.replay_amountinput(["1234.567", "¥ 1,234.50"])
    assert first["deterministic"] == second["deterministic"]
    assert first["final_display"] == "1,234.50"
    assert first["final_value"] == Decimal("1234.50")


def test_replay_of_single_event():
    report = ai.replay_amountinput("12.3")
    assert report["final_display"] == "12.3"
    assert report["states"] and report["states"][0]["ok"] is True
