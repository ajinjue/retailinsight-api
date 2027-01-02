"""deploy/artifact-registry-cleanup.json keeps enough api versions for three releases.

One publish adds three versions with the same time to the api package (seen in the owner's
image list, 2027-01-02): the digest Cloud Run deploys (no size shown), the image itself
(about 230 MB) and a small one (1710 bytes). mostRecentVersions counts versions, so
3 versions per publish x 3 releases = keepCount 9 (build log 2027-01-02).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

POLICY = Path(__file__).resolve().parents[1] / "deploy" / "artifact-registry-cleanup.json"
VERSIONS_PER_PUBLISH = 3
RELEASES_KEPT = 3


def _keep_rules_for_api(policies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        p
        for p in policies
        if p.get("action", {}).get("type") == "Keep"
        and "api" in p.get("mostRecentVersions", {}).get("packageNamePrefixes", [])
    ]


def _load() -> list[dict[str, Any]]:
    with POLICY.open(encoding="utf-8") as f:
        policies: list[dict[str, Any]] = json.load(f)
    return policies


def test_keep_rule_keeps_three_releases_of_api() -> None:
    keep = _keep_rules_for_api(_load())
    assert len(keep) == 1
    assert keep[0]["mostRecentVersions"]["keepCount"] >= VERSIONS_PER_PUBLISH * RELEASES_KEPT


def test_keep_rule_check_rejects_old_keep_count() -> None:
    # Negative control: the keep-3 rule of 2027-01-01 protects only one publish.
    policies = _load()
    for p in _keep_rules_for_api(policies):
        p["mostRecentVersions"]["keepCount"] = 3
    keep = _keep_rules_for_api(policies)
    assert keep[0]["mostRecentVersions"]["keepCount"] < VERSIONS_PER_PUBLISH * RELEASES_KEPT


def test_keep_rule_check_rejects_other_package() -> None:
    # Negative control: a keep rule for another package does not protect api.
    policies = _load()
    for p in policies:
        if "mostRecentVersions" in p:
            p["mostRecentVersions"]["packageNamePrefixes"] = ["web"]
    assert _keep_rules_for_api(policies) == []
