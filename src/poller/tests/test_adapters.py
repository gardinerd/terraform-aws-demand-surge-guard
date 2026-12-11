# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Adapter contract: normalisation, the transient/permanent status split, TLS
enforcement and relay signature verification (TC-06, TC-07)."""

from __future__ import annotations

import json
import urllib.error

import pytest
from conftest import FIXTURES_DIR, NOW_UTC, make_policy

from surge_guard.adapters import build_adapter
from surge_guard.adapters.base import baseline_from_series, normalise_payload
from surge_guard.adapters.fixture_replay import FixtureReplayAdapter
from surge_guard.adapters.http_signal import build_url, require_https
from surge_guard.adapters.official_api import OfficialApiAdapter
from surge_guard.adapters.webhook_relay import WebhookRelayAdapter, expected_signature
from surge_guard.errors import ConfigurationError, PermanentSignalError, TransientSignalError
from surge_guard.testing import FakeHttpResponse, fake_opener, frozen_clock

ENTRY = make_policy().watchlist[0]
CLOCK = frozen_clock(NOW_UTC)


# --- Normalisation -----------------------------------------------------------


def test_series_baseline_uses_the_median_of_the_history():
    """A single spike inside the lookback window must not inflate the baseline
    and mask the surge that follows it."""
    assert baseline_from_series([31, 29, 34, 33, 88], ENTRY) == 32.0
    assert baseline_from_series([30, 95, 31, 30, 92], ENTRY) == 30.5


def test_series_shorter_than_two_points_falls_back_to_the_configured_baseline():
    assert baseline_from_series([88], ENTRY) == ENTRY.baseline_index


def test_normalise_prefers_an_explicit_current_index():
    observation = normalise_payload(
        {"current_index": 88, "baseline_index": 34},
        ENTRY,
        mode="FIXTURE_REPLAY",
        source="test",
        clock=CLOCK,
    )

    assert observation.current_index == 88.0
    assert observation.baseline_index == 34.0
    assert observation.query_group == ENTRY.name
    assert observation.observed_at_utc == NOW_UTC


def test_normalise_derives_both_values_from_a_series():
    observation = normalise_payload(
        {"series": [31, 29, 34, 33, 88]},
        ENTRY,
        mode="FIXTURE_REPLAY",
        source="test",
        clock=CLOCK,
    )

    assert observation.current_index == 88.0
    assert observation.baseline_index == 32.0
    assert observation.raw_points == 5


def test_normalise_rejects_payloads_with_no_signal():
    with pytest.raises(PermanentSignalError):
        normalise_payload({}, ENTRY, mode="FIXTURE_REPLAY", source="test", clock=CLOCK)


def test_normalise_rejects_non_numeric_and_negative_values():
    with pytest.raises(PermanentSignalError):
        normalise_payload({"series": ["high"]}, ENTRY, mode="FIXTURE_REPLAY", source="test", clock=CLOCK)
    with pytest.raises(PermanentSignalError):
        normalise_payload({"current_index": -5}, ENTRY, mode="FIXTURE_REPLAY", source="test", clock=CLOCK)


def test_normalise_falls_back_when_the_reported_baseline_is_zero():
    observation = normalise_payload(
        {"current_index": 50, "baseline_index": 0},
        ENTRY,
        mode="FIXTURE_REPLAY",
        source="test",
        clock=CLOCK,
    )

    assert observation.baseline_index == ENTRY.baseline_index


# --- FIXTURE_REPLAY ----------------------------------------------------------


def test_fixture_adapter_replays_a_bundled_observation():
    adapter = FixtureReplayAdapter(FIXTURES_DIR / "insurtech_cat_hail_spike.json", clock=CLOCK)
    observation = adapter.fetch(ENTRY)

    assert observation.adapter_mode == "FIXTURE_REPLAY"
    assert observation.current_index == 88.0
    assert observation.baseline_index == 32.0
    assert observation.source.startswith("fixture:")


def test_fixture_adapter_reports_a_missing_watch_as_permanent():
    adapter = FixtureReplayAdapter(FIXTURES_DIR / "fintech_rate_spike.json", clock=CLOCK)

    with pytest.raises(PermanentSignalError):
        adapter.fetch(ENTRY)


def test_fixture_adapter_can_simulate_upstream_failures():
    adapter = FixtureReplayAdapter(FIXTURES_DIR / "adapter_transient_failure.json", clock=CLOCK)
    policy = make_policy(
        watchlist=[
            {"name": "unreachable_signal", "keywords": ["x"], "geo": "US", "baseline_index": 30, "spike_threshold": 60}
        ]
    )

    with pytest.raises(TransientSignalError):
        adapter.fetch(policy.watchlist[0])


def test_fixture_adapter_rejects_a_missing_or_malformed_bundle(tmp_path):
    with pytest.raises(ConfigurationError):
        FixtureReplayAdapter(tmp_path / "absent.json", clock=CLOCK).fetch(ENTRY)

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        FixtureReplayAdapter(broken, clock=CLOCK).fetch(ENTRY)

    wrong_shape = tmp_path / "wrong.json"
    wrong_shape.write_text('{"observations": {}}', encoding="utf-8")
    with pytest.raises(ConfigurationError):
        FixtureReplayAdapter(wrong_shape, clock=CLOCK).fetch(ENTRY)


# --- HTTP plumbing -----------------------------------------------------------


def test_plaintext_endpoints_are_refused():
    with pytest.raises(PermanentSignalError):
        require_https("http://trends.example.com/v1")
    with pytest.raises(PermanentSignalError):
        require_https("https:///no-host")


def test_build_url_preserves_existing_query_parameters():
    url = build_url("https://trends.example.com/v1?tenant=acme", {"geo": "CA-ON", "window": "now_7d"})

    assert url.startswith("https://trends.example.com/v1?")
    assert "tenant=acme" in url
    assert "geo=CA-ON" in url
    assert "window=now_7d" in url


def _official(responses):
    return OfficialApiAdapter(
        "https://trends.example.com/v1/index",
        token="secret-token",
        opener=fake_opener(responses),
        clock=CLOCK,
    )


def test_official_api_adapter_normalises_a_successful_response():
    body = json.dumps({"series": [31, 29, 34, 33, 88], "geo": "CA-ON", "window": "now_7d"})
    observation = _official([FakeHttpResponse(body)]).fetch(ENTRY)

    assert observation.adapter_mode == "OFFICIAL_API"
    assert observation.current_index == 88.0
    assert observation.baseline_index == 32.0


def test_official_api_adapter_sends_the_watch_parameters():
    requests: list[dict] = []
    adapter = OfficialApiAdapter(
        "https://trends.example.com/v1/index",
        token=None,
        opener=fake_opener([FakeHttpResponse('{"current_index": 40}')], requests=requests),
        clock=CLOCK,
    )
    adapter.fetch(ENTRY)

    assert "geo=CA-ON" in requests[0]["url"]
    assert "window=now_7d" in requests[0]["url"]
    assert "hail+damage+claim" in requests[0]["url"]


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
def test_retryable_statuses_map_to_transient_errors(status):
    error = urllib.error.HTTPError("https://trends.example.com/v1/index", status, "nope", {}, None)

    with pytest.raises(TransientSignalError) as caught:
        _official([error]).fetch(ENTRY)

    assert caught.value.status == status


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_client_errors_map_to_permanent_errors(status):
    error = urllib.error.HTTPError("https://trends.example.com/v1/index", status, "nope", {}, None)

    with pytest.raises(PermanentSignalError) as caught:
        _official([error]).fetch(ENTRY)

    assert caught.value.status == status


def test_network_failures_are_transient():
    with pytest.raises(TransientSignalError):
        _official([urllib.error.URLError("connection reset")]).fetch(ENTRY)


def test_a_non_json_body_is_permanent():
    with pytest.raises(PermanentSignalError):
        _official([FakeHttpResponse("<html>maintenance</html>")]).fetch(ENTRY)


def test_a_json_array_body_is_permanent():
    with pytest.raises(PermanentSignalError):
        _official([FakeHttpResponse("[1, 2, 3]")]).fetch(ENTRY)


# --- WEBHOOK_RELAY -----------------------------------------------------------


def _relay(body, *, headers=None, secret="relay-secret"):
    return WebhookRelayAdapter(
        "https://relay.internal.example.com/trends",
        hmac_secret=secret,
        opener=fake_opener([FakeHttpResponse(body, headers=headers or {})]),
        clock=CLOCK,
    )


def test_relay_accepts_a_correctly_signed_body():
    body = json.dumps({"current_index": 88, "baseline_index": 32})
    signature = expected_signature("relay-secret", body.encode("utf-8"))
    observation = _relay(body, headers={"x-signature": signature}).fetch(ENTRY)

    assert observation.adapter_mode == "WEBHOOK_RELAY"
    assert observation.current_index == 88.0


def test_relay_rejects_an_unsigned_body():
    with pytest.raises(PermanentSignalError):
        _relay(json.dumps({"current_index": 88})).fetch(ENTRY)


def test_relay_rejects_a_wrongly_signed_body():
    with pytest.raises(PermanentSignalError):
        _relay(json.dumps({"current_index": 88}), headers={"x-signature": "deadbeef"}).fetch(ENTRY)


def test_relay_without_a_secret_skips_verification():
    observation = _relay(json.dumps({"current_index": 88}), secret=None).fetch(ENTRY)

    assert observation.current_index == 88.0


# --- Dispatch ----------------------------------------------------------------


def test_build_adapter_dispatches_on_mode(tmp_path):
    fixture = FIXTURES_DIR / "normal_baseline.json"
    replay = build_adapter(mode="FIXTURE_REPLAY", package_root=tmp_path, fixture_file=str(fixture), clock=CLOCK)
    official = build_adapter(
        mode="OFFICIAL_API",
        package_root=tmp_path,
        endpoint="https://trends.example.com/v1",
        opener=fake_opener([]),
        clock=CLOCK,
    )
    relay = build_adapter(
        mode="WEBHOOK_RELAY",
        package_root=tmp_path,
        endpoint="https://relay.internal.example.com/trends",
        opener=fake_opener([]),
        clock=CLOCK,
    )

    assert isinstance(replay, FixtureReplayAdapter)
    assert isinstance(official, OfficialApiAdapter)
    assert isinstance(relay, WebhookRelayAdapter)


def test_build_adapter_resolves_fixture_paths_against_the_package_root():
    adapter = build_adapter(
        mode="FIXTURE_REPLAY",
        package_root=FIXTURES_DIR.parent,
        fixture_file="fixtures/normal_baseline.json",
        clock=CLOCK,
    )

    assert isinstance(adapter, FixtureReplayAdapter)
    assert adapter.path.is_file()


def test_build_adapter_rejects_an_unknown_mode_or_missing_wiring(tmp_path):
    with pytest.raises(ConfigurationError):
        build_adapter(mode="CARRIER_PIGEON", package_root=tmp_path)
    with pytest.raises(ConfigurationError):
        build_adapter(mode="FIXTURE_REPLAY", package_root=tmp_path, fixture_file=None)
    with pytest.raises(ConfigurationError):
        build_adapter(mode="OFFICIAL_API", package_root=tmp_path, endpoint=None)
