from pathlib import Path

from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum


def test_Given_baseline_spec__When_path_has_bare_id_parameter__Then_only_path_no_generic_id_fires_at_that_path(
    tmp_path: Path,
) -> None:
    spec = baseline_spec()
    spec["paths"]["/devices/{id}"] = {}  # an operation-less path item: these rules read only the path string

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [("path-no-generic-id", ("paths", "/devices/{id}"))]
