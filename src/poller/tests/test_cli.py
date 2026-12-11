# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""The local harness runs the production code path with no AWS calls.

This is the check behind the README's zero-cost verification claim: if the CLI
stops working, the quickstart in the README is wrong.
"""

from __future__ import annotations

import json

import pytest
from conftest import FIXTURES_DIR, NOW_UTC

from surge_guard.cli import run

BUNDLE_NAMES = [
    "normal_baseline.json",
    "insurtech_cat_hail_spike.json",
    "fintech_rate_spike.json",
    "extreme_surge_above_ceiling.json",
]


@pytest.mark.parametrize("bundle", BUNDLE_NAMES)
def test_every_bundle_evaluates_cleanly(bundle, capsys):
    exit_code = run(["--fixture", str(FIXTURES_DIR / bundle), "--now", NOW_UTC])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "audit records written" in output
    assert "sha256 verified:" in output
    # Every record written must verify; a mismatch would exit 2.
    written = [line for line in output.splitlines() if line.startswith("audit records written")][0]
    count = written.split("audit records written")[1].strip().split(" ")[0]
    assert f"verified: {count}/{count}" in written


def test_approval_mode_is_the_default_and_writes_no_setpoint(capsys):
    run(["--fixture", str(FIXTURES_DIR / "insurtech_cat_hail_spike.json"), "--now", NOW_UTC])
    output = capsys.readouterr().out

    assert "approval required" in output
    assert "APPROVAL_REQUIRED" in output
    assert "setpoint writes       0" in output


def test_automated_mode_applies_a_bounded_setpoint(capsys):
    run(["--fixture", str(FIXTURES_DIR / "insurtech_cat_hail_spike.json"), "--now", NOW_UTC, "--auto"])
    output = capsys.readouterr().out

    assert "automated (bounded)" in output
    assert "WARM_STAGE" in output
    assert "setpoint writes       1" in output


def test_the_ceiling_is_visible_in_the_output(capsys):
    run(["--fixture", str(FIXTURES_DIR / "extreme_surge_above_ceiling.json"), "--now", NOW_UTC, "--auto"])
    output = capsys.readouterr().out

    assert "clamped" in output
    assert "yes" in output


def test_capacity_overrides_are_honoured(capsys):
    run(
        [
            "--fixture",
            str(FIXTURES_DIR / "insurtech_cat_hail_spike.json"),
            "--now",
            NOW_UTC,
            "--auto",
            "--min-capacity",
            "5",
            "--max-capacity",
            "8",
        ]
    )
    output = capsys.readouterr().out

    assert "min=5 ceiling=8" in output
    assert "setpoint writes       1 -> 8" in output


def test_a_failing_signal_is_reported_and_can_fail_the_run(capsys):
    clean = run(["--fixture", str(FIXTURES_DIR / "adapter_transient_failure.json"), "--now", NOW_UTC])
    assert clean == 0
    assert "dead-lettered         1" in capsys.readouterr().out

    strict = run(
        ["--fixture", str(FIXTURES_DIR / "adapter_transient_failure.json"), "--now", NOW_UTC, "--fail-on-error"]
    )
    assert strict == 1


def test_preloaded_state_reproduces_a_cooldown(tmp_path, capsys):
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "cat_hail_flood": {
                    "in_surge": True,
                    "last_decision": "WARM_STAGE",
                    "last_action_at_utc": "2026-12-10T14:50:00Z",
                    "last_capacity": 6,
                }
            }
        ),
        encoding="utf-8",
    )

    run(
        [
            "--fixture",
            str(FIXTURES_DIR / "insurtech_cat_hail_spike.json"),
            "--now",
            NOW_UTC,
            "--auto",
            "--state",
            str(state_file),
        ]
    )
    output = capsys.readouterr().out

    assert "COOLDOWN_ACTIVE" in output
    assert "setpoint writes       0" in output


def test_records_can_be_printed_for_inspection(capsys):
    run(["--fixture", str(FIXTURES_DIR / "normal_baseline.json"), "--now", NOW_UTC, "--show-records"])
    output = capsys.readouterr().out

    assert '"digest_algorithm":"SHA-256"' in output
    assert '"canonical_form":"json-sorted-keys-compact-utf8-float6"' in output
