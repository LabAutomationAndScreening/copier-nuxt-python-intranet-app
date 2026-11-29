import pytest

from .helpers import GivenBaselineSpec

# Arbitrary in every respect except that it is not the baseline's own resource: vacuum flags two templated paths that
# differ only in a parameter's name. Fixed only because no generator reliably produces a name the naming rules accept.
_RESOURCE = "/sensors"

# An arbitrary plural word, for segments that must not read as a singular resource: resources-plural flags any static
# segment that does not end in "s".
_PLURAL_WORD = "widgets"

# The natural-key names the ruleset deliberately leaves off path-no-generic-id's list of generic names.
_NATURAL_KEY_NAMES = ("code", "slug", "name", "type")

# The non-HTTP action verbs no-action-verbs-in-path forbids as path segments.
_ACTION_VERBS = ("list", "create", "add", "update", "edit", "remove", "fetch", "retrieve", "make")


class TestPathNoGenericId(GivenBaselineSpec):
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
    def test_When_path_names_a_parameter__Then_it_fires_only_for_a_generic_name(
        self, candidate_parameter_names: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        path = f"{_RESOURCE}/{{{self.faker.random_element(candidate_parameter_names)}}}"
        self.add_operationless_path(path)

        findings = self.run_vacuum()

        assert findings == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]


class TestNoActionVerbsInPath(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_last_segments", "expected_rule_ids"),
        [
            # No verb ends in "s", so resources-plural also reads a verb segment as a singular resource.
            pytest.param(
                _ACTION_VERBS, ["no-action-verbs-in-path", "resources-plural"], id="arbitrary-verb-as-whole-segment"
            ),
            pytest.param(
                tuple(f"{verb}-{_PLURAL_WORD}" for verb in _ACTION_VERBS),
                ["no-action-verbs-in-path"],
                id="arbitrary-verb-before-hyphen",
            ),
            # The trailing "s" continues the word past the verb (as in /listings), and also keeps resources-plural quiet.
            pytest.param(tuple(f"{verb}s" for verb in _ACTION_VERBS), [], id="arbitrary-verb-starting-a-longer-word"),
        ],
    )
    def test_When_path_segment_starts_with_an_action_verb__Then_it_fires_only_when_the_verb_is_a_whole_word(
        self, candidate_last_segments: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        path = f"{_RESOURCE}/{self.faker.random_element(candidate_last_segments)}"
        self.add_operationless_path(path)

        findings = self.run_vacuum()

        assert findings == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]


class TestNoUrlVersioning(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("path_template", "expected_rule_ids"),
        [
            pytest.param(f"/v{{version}}{_RESOURCE}", ["no-url-versioning"], id="version-as-whole-segment"),
            pytest.param(f"{_RESOURCE}/v{{version}}{_PLURAL_WORD}", [], id="version-continuing-into-a-word"),
        ],
    )
    def test_When_path_segment_starts_with_a_version__Then_it_fires_only_for_a_whole_version_segment(
        self, path_template: str, expected_rule_ids: list[str]
    ) -> None:
        # Any version number matches; 1-3 because resources-plural allowlists only v1-v3 and would also fire on others.
        path = path_template.format(version=self.faker.random_int(1, 3))
        self.add_operationless_path(path)

        findings = self.run_vacuum()

        assert findings == [(rule_id, ("paths", path)) for rule_id in expected_rule_ids]


class TestNoEmptyPathSegments(GivenBaselineSpec):
    def test_When_path_has_an_empty_segment__Then_it_fires_at_the_path(self) -> None:
        path = f"{_RESOURCE}//{_PLURAL_WORD}"
        self.add_operationless_path(path)

        findings = self.run_vacuum()

        assert findings == [("no-empty-path-segments", ("paths", path))]
