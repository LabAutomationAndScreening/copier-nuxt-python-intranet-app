from pathlib import Path

from faker import Faker

from .helpers import ITEM_PATH
from .helpers import baseline_spec
from .helpers import query_parameter
from .helpers import random_camel_case_name
from .helpers import random_snake_case_name
from .helpers import rename_item_path_parameter
from .helpers import rule_locations
from .helpers import run_vacuum


def test_Given_baseline_spec__When_path_parameter_is_camel_case__Then_only_path_param_snake_case_fires_at_it(
    tmp_path: Path, faker: Faker
) -> None:
    spec = baseline_spec(faker)
    path = rename_item_path_parameter(spec, new_name=random_camel_case_name(faker))

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [("path-param-snake-case", ("paths", path, "get", "parameters", 0))]


def test_Given_baseline_spec__When_query_parameter_is_snake_case__Then_only_query_param_camel_case_fires_at_it(
    tmp_path: Path, faker: Faker
) -> None:
    spec = baseline_spec(faker)
    parameters = spec["paths"][ITEM_PATH]["get"]["parameters"]
    parameters.append(query_parameter(faker, name=random_snake_case_name(faker)))

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [
        ("query-param-camel-case", ("paths", ITEM_PATH, "get", "parameters", len(parameters) - 1))
    ]
