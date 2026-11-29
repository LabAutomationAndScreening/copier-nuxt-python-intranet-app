import pytest

from .helpers import GivenBaselineSpec

# The codes no-discouraged-status-codes forbids.
_DISCOURAGED_CODES = ("205", "206", "408", "417", "424", "505", "511")

# No code from 452 to 499 is registered with IANA (nginx's 499 among them), and none is on Zalando's "do not use" list.
_UNREGISTERED_4XX_CODES = tuple(str(code) for code in range(452, 500))

# Codes IANA lists but not as in use: 418 is marked unused, 510 obsoleted, and 104 was a temporary registration that
# expired. 306, also marked unused, is left out because no-redirect-responses flags it as well.
_RETIRED_CODES = ("104", "418", "510")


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
        response_path = self.add_item_get_response(code=self.faker.random_element(candidate_codes))

        findings = self.run_vacuum()

        assert findings == [(rule_id, response_path) for rule_id in expected_rule_ids]


class TestOfficialStatusCodes(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_codes", "expected_rule_ids"),
        [
            pytest.param(_UNREGISTERED_4XX_CODES, ["official-status-codes"], id="arbitrary-unregistered-4xx"),
            pytest.param(_RETIRED_CODES, ["official-status-codes"], id="arbitrary-retired-code"),
        ],
    )
    def test_When_response_added__Then_it_fires_only_for_an_unofficial_code(
        self, candidate_codes: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        response_path = self.add_item_get_response(code=self.faker.random_element(candidate_codes))

        findings = self.run_vacuum()

        assert findings == [(rule_id, response_path) for rule_id in expected_rule_ids]
