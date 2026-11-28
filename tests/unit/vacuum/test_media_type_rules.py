from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec


class TestResponseMediaTypeJson(GivenBaselineSpec):
    def test_When_success_response_is_not_json__Then_it_fires_at_the_media_type(self) -> None:
        media_type = self.faker.mime_type("text")
        content = self.spec["paths"][ITEM_PATH]["get"]["responses"]["200"]["content"]
        content[media_type] = content.pop("application/json")

        findings = self.run_vacuum()

        assert findings == [
            ("response-media-type-json", ("paths", ITEM_PATH, "get", "responses", "200", "content", media_type))
        ]
