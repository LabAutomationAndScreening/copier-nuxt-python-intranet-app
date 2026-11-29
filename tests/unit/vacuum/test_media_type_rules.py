import pytest

from .helpers import COLLECTION_PATH
from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec

# Every code from 400 to 407 is registered with IANA and none is on Zalando's "do not use" list (408 is), so
# official-status-codes and no-discouraged-status-codes stay quiet on any of them.
_UNFLAGGED_4XX_CODES = tuple(str(code) for code in range(400, 408))


class TestResponseMediaTypeJson(GivenBaselineSpec):
    def test_When_success_response_is_not_json__Then_it_fires_at_the_media_type(self) -> None:
        media_type = self.random_non_json_media_type()
        content = self.item_get_operation["responses"]["200"]["content"]
        content[media_type] = content.pop("application/json")

        findings = self.run_vacuum()

        assert findings == [
            ("response-media-type-json", ("paths", ITEM_PATH, "get", "responses", "200", "content", media_type))
        ]


class TestRequestMediaTypeJson(GivenBaselineSpec):
    def test_When_request_body_is_not_json__Then_it_fires_at_the_media_type(self) -> None:
        media_type = self.random_non_json_media_type()
        content = self.collection_post_operation["requestBody"]["content"]
        content[media_type] = content.pop("application/json")

        findings = self.run_vacuum()

        assert findings == [
            ("request-media-type-json", ("paths", COLLECTION_PATH, "post", "requestBody", "content", media_type))
        ]


class TestErrorResponseMediaTypesProblemJson(GivenBaselineSpec):
    @pytest.mark.parametrize(
        "candidate_response_keys",
        [
            pytest.param(_UNFLAGGED_4XX_CODES, id="arbitrary-4xx"),
            pytest.param(("4XX", "5XX"), id="arbitrary-error-range"),
            pytest.param(("default",), id="default-catch-all"),
        ],
    )
    def test_When_error_response_also_documents_plain_json__Then_it_fires_at_the_plain_json_media_type(
        self, candidate_response_keys: tuple[str, ...]
    ) -> None:
        response_key = self.faker.random_element(candidate_response_keys)
        response = self.problem_json_response()
        response["content"]["application/json"] = response["content"]["application/problem+json"]
        self.item_get_operation["responses"][response_key] = response

        findings = self.run_vacuum()

        assert findings == [
            (
                "error-response-media-types-problem-json",
                ("paths", ITEM_PATH, "get", "responses", response_key, "content", "application/json"),
            )
        ]


class TestErrorResponsesDocumentProblemJson(GivenBaselineSpec):
    @pytest.mark.parametrize(
        "candidate_response_keys",
        [
            pytest.param(_UNFLAGGED_4XX_CODES, id="arbitrary-4xx"),
            pytest.param(("4XX", "5XX"), id="arbitrary-error-range"),
            pytest.param(("default",), id="default-catch-all"),
        ],
    )
    def test_When_error_response_has_no_content__Then_it_fires_at_the_response(
        self, candidate_response_keys: tuple[str, ...]
    ) -> None:
        response_key = self.faker.random_element(candidate_response_keys)
        self.item_get_operation["responses"][response_key] = {"description": self.faker.sentence()}

        findings = self.run_vacuum()

        assert findings == [
            ("error-responses-document-problem-json", ("paths", ITEM_PATH, "get", "responses", response_key))
        ]
