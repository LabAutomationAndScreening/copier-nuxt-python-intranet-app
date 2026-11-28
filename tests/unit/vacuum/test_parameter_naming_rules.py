from pathlib import Path

from .helpers import ITEM_PATH
from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum


def test_Given_baseline_spec__When_path_parameter_is_camel_case__Then_only_path_param_snake_case_fires_at_it(
    tmp_path: Path,
) -> None:
    spec = baseline_spec()
    path_item = spec["paths"].pop(ITEM_PATH)
    path_item["get"]["parameters"][0]["name"] = "deviceId"
    spec["paths"]["/devices/{deviceId}"] = path_item

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [
        ("path-param-snake-case", ("paths", "/devices/{deviceId}", "get", "parameters", 0))
    ]
