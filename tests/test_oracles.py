"""Oracle service, its HTTP protocol, and the localhost policy exception."""

import json
import os
import urllib.request

from eval.oracles import load_config, quote, run_cache, start_oracle
from pirl.tools import ExecutionPolicy, PathPolicy, check_command


def test_pricing_oracle_rules():
    assert quote({"items": ["10.00", "10.00"], "tax_rate": 7.5}) == {
        "subtotal": 2000,
        "discount": 100,
        "tax": 143,
        "total": 2043,
    }
    assert quote({"items": ["20.00"], "tax_rate": 0})["discount"] == 100
    assert quote({"items": ["20.50"], "tax_rate": 0})["discount"] == 103


def test_config_oracle_rules():
    result = load_config(
        {"file": {"host": "file.local", "port": 8080}, "env": {"APP_PORT": "9000", "APP_DEBUG": "true"}}
    )
    assert result["config"] == {"host": "file.local", "port": 9000, "debug": True}
    try:
        load_config({"env": {"APP_PORT": "nope", "APP_DEBUG": "maybe"}})
    except ValueError as error:
        assert "port must be an int" in str(error)
    else:
        raise AssertionError("invalid config should raise")


def test_cache_oracle_rules():
    result = run_cache(
        {
            "capacity": 2,
            "ttl": 10,
            "ops": [
                {"op": "set", "key": "a", "value": 1},
                {"op": "set", "key": "b", "value": 2},
                {"op": "get", "key": "a"},
                {"op": "set", "key": "c", "value": 3},
                {"op": "get", "key": "b"},
                {"op": "advance", "seconds": 10},
                {"op": "get", "key": "c"},
            ],
        }
    )
    assert result["results"] == [None, None, 1, None, None, None, None]
    assert (result["hits"], result["misses"]) == (1, 2)


def test_oracle_http_roundtrip():
    oracle = start_oracle("pricing")
    try:
        with urllib.request.urlopen(oracle.url + "/", timeout=5) as response:
            assert response.status == 200
        body = json.dumps({"items": ["19.99"], "tax_rate": 0}).encode()
        request = urllib.request.Request(
            oracle.url + "/quote",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["subtotal"] == 1999
    finally:
        oracle.close()


def test_localhost_http_policy_is_opt_in(monkeypatch):
    policy = ExecutionPolicy()
    command = "curl http://127.0.0.1:9999/quote"
    assert "rejected" in policy.check_bash(command)
    monkeypatch.setenv("PIRL_ALLOW_LOCAL_HTTP", "1")
    assert policy.check_bash(command) == ""
    assert policy.check_bash('curl "$ORACLE_URL/quote"') == ""
    assert "rejected" in policy.check_bash("curl https://example.com/data")
    assert "rejected" in policy.check_bash("curl http://127.0.0.1:9999/quote https://evil.example")


def test_url_is_not_mistaken_for_a_path(tmp_path):
    policy = PathPolicy.build(tmp_path)
    assert check_command(policy, "curl http://127.0.0.1:9999/quote", write=False) == ""


def test_cache_oracle_rejects_zero_capacity():
    try:
        run_cache({"capacity": 0, "ttl": 1, "ops": []})
    except ValueError as error:
        assert "capacity" in str(error)
    else:
        raise AssertionError("capacity 0 should be rejected")


def test_interpreter_oracle_probe_is_read_only():
    from pirl.tools import _bash_looks_read_only

    probe = (
        "python3 -c \"import urllib.request; "
        "print(urllib.request.urlopen('http://127.0.0.1:1/').read())\""
    )
    assert _bash_looks_read_only(probe) is True
    assert _bash_looks_read_only(probe + " > out.txt") is False

