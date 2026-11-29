from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec

# The codes no-discouraged-status-codes forbids.
_DISCOURAGED_CODES = ("205", "206", "408", "417", "424", "505", "511")


class TestNoDiscouragedStatusCodes(GivenBaselineSpec):
    def test_When_response_uses_a_discouraged_code__Then_it_fires_at_the_response(self) -> None:
        code = self.faker.random_element(_DISCOURAGED_CODES)
        # A problem+json body passes the error-response rules on a 4xx or 5xx, and response-media-type-json on any code.
        self.item_get_operation["responses"][code] = self.problem_json_response()

        findings = self.run_vacuum()

        assert findings == [("no-discouraged-status-codes", ("paths", ITEM_PATH, "get", "responses", code))]
