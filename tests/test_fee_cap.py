"""A relay's fee never goes above what payers accept (fees.PAYER_FEE_CAP_BPS), set by hand or after rounding."""
import pytest

from emporia import fees, relay_config


@pytest.fixture
def fee_relay(monkeypatch):
    monkeypatch.setenv("EMPORIA_FEE_ADDRESS", "0x" + "1" * 40)
    return lambda bps: monkeypatch.setenv("EMPORIA_FEE_BPS", str(bps))


def test_a_higher_fee_counts_as_the_payers_cap(fee_relay):
    fee_relay(500)
    assert fees.fee_bps() == fees.PAYER_FEE_CAP_BPS
    assert fees.card()["fee_bps"] == fees.PAYER_FEE_CAP_BPS          # what the signed card says is what payers accept


def test_relay_config_refuses_a_fee_payers_would_refuse():
    setting = next(s for s in relay_config.SETTINGS if s.name == "EMPORIA_FEE_BPS")
    assert relay_config.check(setting, "300") == "300"
    with pytest.raises(ValueError, match="at most 300"):
        relay_config.check(setting, "500")


@pytest.mark.parametrize("bps", [100, 200, 300])
def test_no_price_carries_a_fee_payers_refuse(fee_relay, bps):
    fee_relay(bps)
    for price in range(1, 2001):
        fee = fees.fee_cents(price)
        assert fee * 10_000 <= price * fees.PAYER_FEE_CAP_BPS, (price, fee)
        assert sum(fees.split(price)) == price


def test_the_default_fee_is_unchanged(fee_relay):
    fee_relay(100)
    assert fees.fee_cents(1000) == 10 and fees.fee_cents(26) == 0 and fees.fee_cents(51) == 1
