from proofline.recovery import MENU, NO_ATTEMPT


def test_menu_constants():
    assert MENU == ('rewrite', 'split', 'more_steps', 'fix_base', 'replan_later', 'defer', 'drop', 'reinterpret')
    assert NO_ATTEMPT == ('drop', 'defer', 'replan_later')
