import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools" / "synthetic_data"))


@pytest.fixture(scope="session")
def day():
    """Context and invoices of the payment day. The data is regenerated each time; the generator is deterministic."""
    import make_fixtures
    make_fixtures.main()
    from guard.sources import load_day
    ctx, invoices = load_day(ROOT)
    return ctx, {inv["case"]: inv for inv in invoices}
