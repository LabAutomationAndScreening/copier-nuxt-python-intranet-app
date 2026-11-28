from pathlib import Path

from faker import Faker

from .helpers import baseline_spec
from .helpers import rule_locations
from .helpers import run_vacuum


def test_Given_baseline_spec__When_info_version_is_not_semver__Then_only_info_version_semver_fires_at_info_version(
    tmp_path: Path, faker: Faker
) -> None:
    spec = baseline_spec(faker)
    spec["info"]["version"] = faker.word()

    findings = run_vacuum(spec=spec, tmp_path=tmp_path)

    assert rule_locations(findings) == [("info-version-semver", ("info", "version"))]


def test_When_baseline_spec_is_linted_unchanged__Then_no_rule_fires(tmp_path: Path, faker: Faker) -> None:
    findings = run_vacuum(spec=baseline_spec(faker), tmp_path=tmp_path)

    assert findings == []
