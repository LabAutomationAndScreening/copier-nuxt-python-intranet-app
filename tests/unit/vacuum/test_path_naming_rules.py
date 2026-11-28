from pathlib import Path

import pytest
from faker import Faker

from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum

# Arbitrary in every respect except that it is not the baseline's own resource: vacuum flags two templated paths that
# differ only in a parameter's name. Fixed only because no generator reliably produces a name the naming rules accept.
_RESOURCE = "/sensors"


@pytest.mark.parametrize(
    ("path", "expected_rule_ids"),
    [
        pytest.param(f"{_RESOURCE}/{{id}}", ["path-no-generic-id"], id="bare-generic-id"),
        pytest.param(f"{_RESOURCE}/{{code}}", [], id="natural-key-is-not-generic"),
        pytest.param(f"{_RESOURCE}/{{sensor_id}}", [], id="resource-qualified-id"),
    ],
)
def test_Given_baseline_spec__When_path_added__Then_path_no_generic_id_fires_only_for_a_generic_parameter_name(
    tmp_path: Path, faker: Faker, path: str, expected_rule_ids: list[str]
) -> None:
    spec = baseline_spec(faker)
    spec["paths"][path] = {}  # an operation-less path item: these rules read only the path string

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]
