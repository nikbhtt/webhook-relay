import pytest

from webhookrelay.signing import SignatureError, sign, verify

from .conftest import NEW, OLD

NOW = 1_800_000_000
BODY = b'{"id":"evt_1","type":"payment.succeeded","amount":4999}'


def reason(header, body=BODY, secrets=(NEW,), now=NOW):
    with pytest.raises(SignatureError) as exc:
        verify(header, body, secrets, now=now)
    return exc.value.reason


def test_valid_signature_returns_timestamp():
    assert verify(sign(NEW, BODY, NOW), BODY, [NEW], now=NOW + 10) == NOW


def test_one_changed_byte_in_body_is_rejected():
    header = sign(NEW, BODY, NOW)
    assert reason(header, BODY.replace(b"4999", b"9999")) == "mismatch"


def test_timestamp_cannot_be_swapped_to_dodge_replay_window():
    old = sign(NEW, BODY, NOW - 3600)
    mac = old.split("v1=")[1]
    assert reason(f"t={NOW},v1={mac}") == "mismatch"


def test_old_and_future_timestamps_are_rejected():
    assert reason(sign(NEW, BODY, NOW - 301)) == "stale"
    assert reason(sign(NEW, BODY, NOW + 301)) == "future"


def test_key_rotation_accepts_either_secret_and_multi_signature_headers():
    assert verify(sign(OLD, BODY, NOW), BODY, [NEW, OLD], now=NOW) == NOW
    both = sign(OLD, BODY, NOW) + "," + sign(NEW, BODY, NOW).split(",")[1]
    assert verify(both, BODY, [NEW], now=NOW) == NOW
    assert reason(sign(OLD, BODY, NOW), secrets=[NEW]) == "mismatch"


@pytest.mark.parametrize("header", [None, "", "garbage", "t=abc,v1=" + "0" * 64,
                                    "t=1800000000", "t=1800000000,v1=xyz", "v1=" + "0" * 64])
def test_missing_or_malformed_headers(header):
    assert reason(header) in {"missing", "malformed"}
