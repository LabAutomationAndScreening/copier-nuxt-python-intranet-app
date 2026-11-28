from .helpers import ITEM_PATH
from .helpers import GivenBaselineSpec


class TestPathParamSnakeCase(GivenBaselineSpec):
    def test_When_path_parameter_is_camel_case__Then_it_fires_at_the_parameter(self) -> None:
        path = self.rename_item_path_parameter(new_name=self.random_camel_case_name())

        findings = self.run_vacuum()

        assert findings == [("path-param-snake-case", ("paths", path, "get", "parameters", 0))]


class TestQueryParamCamelCase(GivenBaselineSpec):
    def test_When_query_parameter_is_snake_case__Then_it_fires_at_the_parameter(self) -> None:
        parameters = self.spec["paths"][ITEM_PATH]["get"]["parameters"]
        parameters.append(self.query_parameter(name=self.random_snake_case_name()))

        findings = self.run_vacuum()

        assert findings == [("query-param-camel-case", ("paths", ITEM_PATH, "get", "parameters", len(parameters) - 1))]
