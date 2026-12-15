import pytest

from webhookrelay.config import ConfigError, parse_config

GOOD = {"admin_token": "a" * 20,
        "sources": {"crm": {"secrets": ["b" * 20], "target": "https://x.internal/h"}}}


def test_env_secret_is_resolved(monkeypatch):
    monkeypatch.setenv("CRM_SECRET", "c" * 24)
    cfg = parse_config({**GOOD, "sources": {"crm": {"secrets": ["env:CRM_SECRET"],
                                                    "target": "https://x.internal/h"}}})
    assert cfg.sources["crm"].secrets == ["c" * 24]


@pytest.mark.parametrize("change, message", [
    ({"sources": {}}, "at least one source"),
    ({"sources": {"Bad Name": {"secrets": ["b" * 20], "target": "https://x"}}}, "bad source name"),
    ({"sources": {"crm": {"secrets": ["short"], "target": "https://x"}}}, "at least 16"),
    ({"sources": {"crm": {"secrets": ["b" * 20], "target": "ftp://x"}}}, "http(s) URL"),
    ({"sources": {"crm": {"secrets": ["env:NOT_SET_ANYWHERE"], "target": "https://x"}}}, "not set"),
    ({"admin_token": "tiny"}, "at least 16"),
])
def test_bad_configs_fail_loudly(change, message):
    with pytest.raises(ConfigError, match=message.replace("(", r"\(").replace(")", r"\)")):
        parse_config({**GOOD, **change})
