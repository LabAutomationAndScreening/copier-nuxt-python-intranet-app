import pytest

from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec

# The codes no-discouraged-status-codes forbids.
_DISCOURAGED_CODES = ("205", "206", "408", "417", "424", "505", "511")

# No code from 452 to 499 is registered with IANA (nginx's 499 among them), and none is on Zalando's "do not use" list.
_UNREGISTERED_4XX_CODES = tuple(str(code) for code in range(452, 500))


class TestNoDiscouragedStatusCodes(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_codes", "expected_rule_ids"),
        [
            pytest.param(_DISCOURAGED_CODES, ["no-discouraged-status-codes"], id="arbitrary-discouraged-code"),
            pytest.param(("422",), [], id="fastapi-validation-error"),
        ],
    )
    def test_When_response_added__Then_it_fires_only_for_a_discouraged_code(
        self, candidate_codes: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        code = self.faker.random_element(candidate_codes)
        # A problem+json body passes the error-response rules on a 4xx or 5xx, and response-media-type-json on any code.
        self.item_get_operation["responses"][code] = self.problem_json_response()

        findings = self.run_vacuum()

        assert findings == [(rule_id, ("paths", ITEM_PATH, "get", "responses", code)) for rule_id in expected_rule_ids]


class TestOfficialStatusCodes(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_codes", "expected_rule_ids"),
        [
            pytest.param(_UNREGISTERED_4XX_CODES, ["official-status-codes"], id="arbitrary-unregistered-4xx"),
        ],
    )
    def test_When_response_added__Then_it_fires_only_for_an_unregistered_code(
        self, candidate_codes: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        code = self.faker.random_element(candidate_codes)
        self.item_get_operation["responses"][code] = self.problem_json_response()

        findings = self.run_vacuum()

        assert findings == [(rule_id, ("paths", ITEM_PATH, "get", "responses", code)) for rule_id in expected_rule_ids]
