from pathlib import Path

import pytest

from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum


@pytest.mark.parametrize(
    ("path", "expected_rule_ids"),
    [
        pytest.param("/devices/{id}", ["path-no-generic-id"], id="bare-generic-id"),
        pytest.param("/countries/{code}", [], id="natural-key-is-not-generic"),
        pytest.param("/devices/{device_id}", [], id="resource-qualified-id"),
    ],
)
def test_Given_baseline_spec__When_path_added__Then_path_no_generic_id_fires_only_for_a_generic_parameter_name(
    tmp_path: Path, path: str, expected_rule_ids: list[str]
) -> None:
    spec = baseline_spec()
    spec["paths"][path] = {}  # an operation-less path item: these rules read only the path string

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]
