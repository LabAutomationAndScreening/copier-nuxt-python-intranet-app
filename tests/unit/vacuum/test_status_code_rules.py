import copy

import pytest

from .helpers import COLLECTION_PATH
from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec

# The codes no-discouraged-status-codes forbids.
_DISCOURAGED_CODES = ("205", "206", "408", "417", "424", "505", "511")

# No code from 452 to 499 is registered with IANA (nginx's 499 among them), and none is on Zalando's "do not use" list.
_UNREGISTERED_4XX_CODES = tuple(str(code) for code in range(452, 500))

# Codes IANA lists but not as in use: 418 is marked unused, 510 obsoleted, and 104 was a temporary registration that
# expired. 306, also marked unused, is left out because no-redirect-responses flags it as well.
_RETIRED_CODES = ("104", "418", "510")

# The registered redirect codes, apart from 304 Not Modified and the unused 306.
_REDIRECT_CODES = ("300", "301", "302", "303", "305", "307", "308")

# The operations an OpenAPI path item can hold.
_OPERATION_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


class TestNoDiscouragedStatusCodes(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_codes", "expected_rule_ids"),
        [
            pytest.param(_DISCOURAGED_CODES, ["no-discouraged-status-codes"], id="arbitrary-discouraged-code"),
            pytest.param(("422",), [], id="fastapi-validation-error"),
        ],
    )
    def test_When_response_uses_a_code_zalando_discourages__Then_it_fires_except_for_fastapi_validation_errors(
        self, candidate_codes: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        response_path = self.add_item_get_response(code=self.faker.random_element(candidate_codes))

        findings = self.run_vacuum()

        assert findings == [(rule_id, response_path) for rule_id in expected_rule_ids]


class TestOfficialStatusCodes(GivenBaselineSpec):
    @pytest.mark.parametrize(
        "candidate_codes",
        [
            pytest.param(_UNREGISTERED_4XX_CODES, id="arbitrary-unregistered-4xx"),
            pytest.param(_RETIRED_CODES, id="arbitrary-retired-code"),
        ],
    )
    def test_When_response_uses_an_unofficial_code__Then_it_fires_at_the_response(
        self, candidate_codes: tuple[str, ...]
    ) -> None:
        response_path = self.add_item_get_response(code=self.faker.random_element(candidate_codes))

        findings = self.run_vacuum()

        assert findings == [("official-status-codes", response_path)]


class TestNoRedirectResponses(GivenBaselineSpec):
    @pytest.mark.parametrize(
        ("candidate_codes", "expected_rule_ids"),
        [
            pytest.param(_REDIRECT_CODES, ["no-redirect-responses"], id="arbitrary-redirect"),
            pytest.param(("3XX",), ["no-redirect-responses"], id="redirect-range"),
            pytest.param(("304",), [], id="not-modified"),
        ],
    )
    def test_When_response_uses_a_3xx_code__Then_it_fires_only_for_a_redirect(
        self, candidate_codes: tuple[str, ...], expected_rule_ids: list[str]
    ) -> None:
        response_path = self.add_item_get_response(code=self.faker.random_element(candidate_codes))

        findings = self.run_vacuum()

        assert findings == [(rule_id, response_path) for rule_id in expected_rule_ids]


class TestLocationHeaderOn201(GivenBaselineSpec):
    def test_When_post_documents_201_without_location__Then_it_fires_at_the_missing_header(self) -> None:
        self.collection_post_operation["responses"] = {"201": self.json_response()}

        findings = self.run_vacuum()

        assert findings == [
            ("location-header-on-201", ("paths", COLLECTION_PATH, "post", "responses", "201", "headers", "Location"))
        ]

    def test_When_post_documents_201_with_location__Then_no_rule_fires(self) -> None:
        response = self.json_response()
        response["headers"] = {"Location": {"description": self.faker.sentence(), "schema": {"type": "string"}}}
        self.collection_post_operation["responses"] = {"201": response}

        findings = self.run_vacuum()

        assert findings == []


class TestPathParameterOperationsDocument404(GivenBaselineSpec):
    def test_When_operation_on_a_parameterized_path_has_no_404__Then_it_fires_at_the_missing_response(self) -> None:
        method = self.faker.random_element(_OPERATION_METHODS)
        # A copy of the item GET keeps its path parameter declared, so the missing 404 is all that differs.
        operation = copy.deepcopy(self.item_get_operation)
        del operation["responses"]["404"]
        operation["operationId"] = self.faker.unique.word()
        self.spec["paths"][ITEM_PATH][method] = operation

        findings = self.run_vacuum()

        assert findings == [
            ("path-parameter-operations-document-404", ("paths", ITEM_PATH, method, "responses", "404"))
        ]

    def test_When_operation_on_a_path_without_a_parameter_has_no_404__Then_no_rule_fires(self) -> None:
        self.collection_post_operation["responses"] = {"200": self.json_response()}

        findings = self.run_vacuum()

        assert findings == []
