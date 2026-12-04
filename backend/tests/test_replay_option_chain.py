"""Free replay: GET /replay/option-chain serves a strip of 0DTE strikes, calls and puts,
with each contract's whole-day prints. Mock provider, no network."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

DAY = "2026-10-13"
URL = "/api/replay/option-chain"


@pytest.fixture()
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _get(client, **over):
    params = {"underlying": "SPY", "center": 600, "date": DAY, "width": 3}
    params.update(over)
    return client.get(URL, params=params)


def test_spy_strip_shape(client):
    r = _get(client)
    assert r.status_code == 200
    j = r.json()
    assert j["underlying"] == "SPY" and j["expiry"] == DAY
    assert j["center"] == 600 and j["step"] == 1
    assert [row["strike"] for row in j["rows"]] == [597, 598, 599, 600, 601, 602, 603]
    row = j["rows"][3]
    assert row["call"]["contract_key"] == "SPY_261013_C_600"
    assert row["put"]["contract_key"] == "SPY_261013_P_600"
    for leg in (row["call"], row["put"]):
        assert leg["available"] is True
        assert len(leg["ts"]) == len(leg["close"]) == len(leg["volume"]) > 60
        assert leg["ts"] == sorted(leg["ts"])


def test_chain_matches_single_contract_bars(client):
    """The chain leg is the same prints /replay/option-bars serves for that contract."""
    leg = _get(client).json()["rows"][3]["call"]
    one = client.get(
        "/api/replay/option-bars",
        params={"underlying": "SPY", "type": "call", "strike": 600, "date": DAY},
    ).json()
    assert leg["close"] == [c["close"] for c in one["candles"]]
    want = [int(datetime.fromisoformat(c["ts"]).timestamp()) for c in one["candles"]]
    assert leg["ts"] == want


def test_naive_bar_times_are_utc():
    """Cached bars come back naive; their epoch must not depend on the machine's zone."""
    from app.api.routes.replay import _epoch_utc

    naive = datetime(2026, 11, 20, 14, 30)
    assert _epoch_utc(naive) == _epoch_utc(naive.replace(tzinfo=timezone.utc)) == 1795185000


def test_spxw_steps_by_five(client):
    j = _get(client, underlying="spxw", center=7575, width=2).json()
    assert j["underlying"] == "SPXW" and j["step"] == 5
    assert [row["strike"] for row in j["rows"]] == [7565, 7570, 7575, 7580, 7585]


@pytest.mark.parametrize(
    "over",
    [
        {"underlying": "TSLA"},
        {"center": 600.5},
        {"underlying": "SPXW", "center": 7577},
        {"center": -5},
        {"width": 0},
        {"width": 11},
    ],
)
def test_bad_params_400_or_422(client, over):
    assert _get(client, **over).status_code in (400, 422)


def test_one_failing_contract_is_unavailable_not_500(client):
    from app.api.deps import provider_dep
    from app.config import get_settings
    from app.main import app
    from app.providers.mock.provider import MockProvider

    class Flaky(MockProvider):
        def get_option_bars(self, contract, day, timeframe="1m"):
            if contract.option_type == "PUT" and contract.strike == 601:
                raise RuntimeError("provider outage")
            if contract.option_type == "CALL" and contract.strike == 599:
                return None
            return super().get_option_bars(contract, day, timeframe)

    app.dependency_overrides[provider_dep] = lambda: Flaky(get_settings())
    j = _get(client).json()
    by = {row["strike"]: row for row in j["rows"]}
    assert by[601]["put"]["available"] is False and by[601]["put"]["ts"] == []
    assert by[599]["call"]["available"] is False
    assert by[600]["call"]["available"] is True


def test_errored_contract_is_retried_once(client):
    from app.api.deps import provider_dep
    from app.config import get_settings
    from app.main import app
    from app.providers.mock.provider import MockProvider

    calls: dict[str, int] = {}

    class Hiccup(MockProvider):
        def get_option_bars(self, contract, day, timeframe="1m"):
            n = calls[contract.contract_key] = calls.get(contract.contract_key, 0) + 1
            if contract.option_type == "CALL" and contract.strike == 602 and n == 1:
                raise RuntimeError("429 too many requests")
            return super().get_option_bars(contract, day, timeframe)

    app.dependency_overrides[provider_dep] = lambda: Hiccup(get_settings())
    j = _get(client).json()
    by = {row["strike"]: row for row in j["rows"]}
    assert by[602]["call"]["available"] is True
    assert calls["SPY_261013_C_602"] == 2
