from pathlib import Path

import pytest
from faker import Faker

from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum

# Arbitrary in every respect except that it is not the baseline's own resource: vacuum flags two templated paths that
# differ only in a parameter's name. Fixed only because no generator reliably produces a name the naming rules accept.
_RESOURCE = "/sensors"

# The natural-key names the ruleset deliberately leaves off path-no-generic-id's list of generic names.
_NATURAL_KEY_NAMES = ("code", "slug", "name", "type")


@pytest.mark.parametrize(
    ("candidate_parameter_names", "expected_rule_ids"),
    [
        pytest.param(("id",), ["path-no-generic-id"], id="bare-generic-id"),
        pytest.param(_NATURAL_KEY_NAMES, [], id="arbitrary-natural-key"),
        # Deliberately unrelated to the resource's name: the rule only checks that the name is not generic, never
        # that it matches the resource.
        pytest.param(("widget_id",), [], id="non-generic-name"),
    ],
)
def test_Given_baseline_spec__When_path_added__Then_path_no_generic_id_fires_only_for_a_generic_parameter_name(
    tmp_path: Path, faker: Faker, candidate_parameter_names: tuple[str, ...], expected_rule_ids: list[str]
) -> None:
    path = f"{_RESOURCE}/{{{faker.random_element(candidate_parameter_names)}}}"
    spec = baseline_spec(faker)
    spec["paths"][path] = {}  # an operation-less path item: these rules read only the path string

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]
