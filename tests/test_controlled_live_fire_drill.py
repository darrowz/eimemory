from eimemory.governance.evolution.controlled_live_fire_drill import comment_only_diff


def test_comment_only_diff_accepts_added_comment():
    ok, changed = comment_only_diff("x = 1\n", "x = 1\n# controlled-live-fire-drill: abc\n")
    assert ok
    assert changed == ["+# controlled-live-fire-drill: abc"]


def test_comment_only_diff_rejects_code_change_and_empty_diff():
    assert not comment_only_diff("x = 1\n", "x = 2\n")[0]
    assert not comment_only_diff("x = 1\n", "x = 1\n")[0]
    assert comment_only_diff("x = 1\n# a\n", "x = 1\n")[0]
