from .helpers import GivenBaselineSpec


class TestBaselineSpec(GivenBaselineSpec):
    def test_When_linted_unchanged__Then_no_rule_fires(self) -> None:
        findings = self.run_vacuum()

        assert findings == []


class TestInfoVersionSemver(GivenBaselineSpec):
    def test_When_info_version_is_not_semver__Then_it_fires_at_info_version(self) -> None:
        self.spec["info"]["version"] = self.faker.word()

        findings = self.run_vacuum()

        assert findings == [("info-version-semver", ("info", "version"))]
