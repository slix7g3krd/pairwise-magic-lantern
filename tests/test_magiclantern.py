import pytest
import graphics.magiclantern as mod

CASES = [
    ("mlt_slide_travel", (1,)),
    ("mlt_focus_frame", (1,)),
    ("mlt_color_drift", (1,)),
    ("mlt_power_sag", (1,)),
    ("mlt_dissolve_clock", (1,)),
    ("mlt_sequence", (1,)),
    ("load_magiclantern", (1,)),
    ("build_magiclantern", (1,)),
    ("render_magiclantern", (1,)),
    ("validate_magiclantern", (1,)),
    ("metrics_magiclantern", (1,)),
    ("audit_magiclantern", (1,)),
    ("fallback_magiclantern", (1,)),
    ("determinism_magiclantern", (1,)),
    ("replay_magiclantern", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
