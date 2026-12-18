import pytest

from proofline import ladder
from proofline.config import DEFAULTS
from proofline.recovery import MENU, NO_ATTEMPT, allowed_options


def test_cap_blocked_only_no_attempt():
    t = {"id": "T1", "status": "blocked", "blocked_reason": ladder.CAP}
    got = allowed_options(t, [t], DEFAULTS, now=0.0, stop_at=10000.0, max_minutes=30)
    assert got
    assert set(got) <= set(NO_ATTEMPT)
    assert got == [o for o in MENU if o in got]
