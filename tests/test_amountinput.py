import pytest
import web.amountinput as mod

CASES = [
    ("aif_caret_keep", (1,)),
    ("aif_delete_sep", (1,)),
    ("aif_paste_parse", (1,)),
    ("aif_precision_cap", (1,)),
    ("aif_compose_guard", (1,)),
    ("aif_submit_truth", (1,)),
    ("load_amountinput", (1,)),
    ("build_amountinput", (1,)),
    ("render_amountinput", (1,)),
    ("validate_amountinput", (1,)),
    ("metrics_amountinput", (1,)),
    ("audit_amountinput", (1,)),
    ("fallback_amountinput", (1,)),
    ("determinism_amountinput", (1,)),
    ("replay_amountinput", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
