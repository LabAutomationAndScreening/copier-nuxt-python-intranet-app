import json
import logging
import random
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from enum import Enum
from http import HTTPStatus
from typing import Annotated
from typing import NoReturn
from uuid import uuid4

import pytest
import structlog
from backend_api import fast_api_exception_handlers
from backend_api.app_def import HealthcheckResponse
from backend_api.app_def import app
from backend_api.camel_case_model import CamelCaseModel
from backend_api.fast_api_exception_handlers import TRACE_ID_LOG_FIELD
from backend_api.fast_api_exception_handlers import UNNAMED_STATUS_PROBLEM_TITLE
from backend_api.fast_api_exception_handlers import WHOLE_BODY_LOCATION_LABEL
from backend_api.fast_api_exception_handlers import WHOLE_BODY_POINTER
from backend_api.fast_api_exception_handlers import ParameterLocation
from backend_api.fast_api_exception_handlers import ProblemDetails
from backend_api.fast_api_exception_handlers import ValidationIssue
from backend_api.fast_api_exception_handlers import ValidationProblemDetails
from backend_api.fast_api_exception_handlers import register_exception_handlers
from backend_api.openapi_problem_responses import PROBLEM_JSON_MEDIA_TYPE
from backend_api.openapi_problem_responses import ProblemExample
from backend_api.openapi_problem_responses import problem_response
from fastapi import APIRouter
from fastapi import Cookie
from fastapi import Depends
from fastapi import FastAPI
from fastapi import Header
from fastapi import HTTPException
from fastapi import Path
from fastapi import Query
from fastapi import status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.testclient import TestClient
from pydantic import MISSING
from pydantic import AfterValidator
from pydantic import ConfigDict
from pydantic import Field
from pydantic import JsonValue
from pytest_mock import MockerFixture
from starlette.testclient import WebSocketDenialResponse

from .spy_helpers import logged_message
from .status_code_helpers import random_error_status_code_http_status_does_not_name
from .status_code_helpers import random_error_status_code_http_status_names

# The route is arbitrary in every respect: any route that takes a boolean query parameter would do, and this is one
# every app from the template has. So is everything else the tests use about it: its path, its method, the boolean
# parameter they send, and the method it does not answer. A test that needs the route to fail makes its response
# model's constructor raise.
_ARBITRARY_ROUTE = "/api/healthcheck"
_ARBITRARY_ROUTE_METHOD = "GET"
_ARBITRARY_ROUTE_BOOLEAN_QUERY_PARAMETER = "prependV"
_METHOD_THE_ARBITRARY_ROUTE_DOES_NOT_ANSWER = "DELETE"


def _make_the_arbitrary_route_raise(mocker: MockerFixture, side_effect: Exception | Callable[..., NoReturn]) -> None:
    _ = mocker.patch.object(
        HealthcheckResponse, HealthcheckResponse.__init__.__name__, autospec=True, side_effect=side_effect
    )


def _in_random_letter_case(text: str) -> str:
    return "".join(random.choice((char.lower(), char.upper())) for char in text)


def _random_client_error_status_code() -> int:
    return random.choice(
        (
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_403_FORBIDDEN,
            status.HTTP_404_NOT_FOUND,
            status.HTTP_409_CONFLICT,
        )
    )


def _random_server_error_status_code_above_500() -> int:
    return random.choice(
        (status.HTTP_502_BAD_GATEWAY, status.HTTP_503_SERVICE_UNAVAILABLE, status.HTTP_504_GATEWAY_TIMEOUT)
    )


def _random_status_code_forbidding_a_body() -> int:
    return random.choice((status.HTTP_204_NO_CONTENT, status.HTTP_205_RESET_CONTENT, status.HTTP_304_NOT_MODIFIED))


def _only_handler_log_record(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    records = [record for record in caplog.records if record.name == fast_api_exception_handlers.__name__]
    assert len(records) == 1
    return records[0]


_LOGGED_DETAIL_LIMIT = 2000

# json.loads accepts one from a client, but UTF-8 has no encoding for it
_LONE_SURROGATE = "\ud800"


class _WithNothingToEncode:
    __slots__ = ()


class _WithAUuidValue(Enum):
    MEMBER = uuid4()


@dataclass
class _Dataclass:
    pass


@dataclass
class _DataclassWithAnUnsetField:
    never_set: int = field(init=False)


def _detail_that_contains_itself() -> dict[str, object]:
    detail: dict[str, object] = {}
    detail[str(uuid4())] = detail
    return detail


class _BodyPayload(CamelCaseModel):
    item_count: int
    item_sizes: list[int] = Field(default_factory=list)
    item_counts_by_label: dict[str, int] = Field(default_factory=dict)


# The path and method are arbitrary: any route that takes a JSON body works, and the app's own routes have none.
_BODY_ROUTE = "/items"


def _respond_with_nothing() -> None:
    return None


def _allowed_methods(headers: Mapping[str, str]) -> list[str]:
    return sorted(headers["Allow"].split(", "))


# Arbitrary: any path works.
_WEBSOCKET_ROUTE = "/live"


def _wire_name(field_name: str) -> str:
    alias = _BodyPayload.model_fields[field_name].alias
    assert alias is not None  # CamelCaseModel's alias generator gives every field one
    return alias


def _validation_issue_wire_name(field_name: str) -> str:
    alias = ValidationIssue.model_fields[field_name].alias
    assert alias is not None  # CamelCaseModel's alias generator gives every field one
    return alias


def _client_for_an_app_with_a_body_route() -> TestClient:
    body_app = FastAPI()
    body_app.add_middleware(CORSMiddleware, allow_origins=["*"])

    @body_app.post(_BODY_ROUTE)
    def create_item(payload: _BodyPayload) -> None:
        pass

    register_exception_handlers(body_app)
    return TestClient(body_app, raise_server_exceptions=False)


_UNPROCESSABLE_CONTENT = str(status.HTTP_422_UNPROCESSABLE_CONTENT)
_VALIDATION_PROBLEM_DETAILS_SCHEMA = {"$ref": f"#/components/schemas/{ValidationProblemDetails.__name__}"}


def _problem_json_schema(response: JsonValue) -> JsonValue:
    assert isinstance(response, dict)
    content = response["content"]
    assert isinstance(content, dict)
    media_type = content[PROBLEM_JSON_MEDIA_TYPE]
    assert isinstance(media_type, dict)
    return media_type["schema"]


# Arbitrary in every respect: any path, and any method (the tests use GET), works.
_ROUTE_DECLARING_ITS_OWN_422 = "/declared"
_ROUTE_LEAVING_ITS_422_TO_FASTAPI = "/undeclared"


def _app_with_a_route_leaving_its_422_to_fastapi() -> FastAPI:
    """Build an app whose one route validates a query parameter without declaring a 422, as every app's health check does.

    That route is what makes FastAPI generate its own validation schemas, which the schema generator removes.
    """
    route_app = FastAPI()
    route_app.add_middleware(CORSMiddleware, allow_origins=["*"])

    @route_app.get(_ROUTE_LEAVING_ITS_422_TO_FASTAPI)
    def undeclared(count: int) -> None:
        pass

    return route_app


def _responses_fastapi_generates(app: FastAPI, *, path: str) -> dict[str, JsonValue]:
    """Get the responses FastAPI itself documents for the GET operation at a path, which the schema generator changes."""
    responses = get_openapi(title=app.title, version=app.version, routes=app.routes)["paths"][path]["get"]["responses"]
    assert isinstance(responses, dict)
    return responses


# Arbitrary in every respect: any path with a single parameter, and any method, works.
_ROUTE_WITH_ONE_PATH_PARAMETER = "/things/{thing_id}"


def _route_with_one_path_parameter_converted_by(converter: str) -> str:
    return _ROUTE_WITH_ONE_PATH_PARAMETER.removesuffix("}") + f":{converter}}}"


def _random_non_string_path_converter() -> str:
    return random.choice(("int", "float", "uuid"))


class _ParametersForbiddingExtraKeys(CamelCaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str | None = None


class _ParametersWithNoRules(CamelCaseModel):
    value: str | None = None


class _NoParametersForbiddingExtraKeys(CamelCaseModel):
    model_config = ConfigDict(extra="forbid")


# Arbitrary in every respect: any prefixes work.
_ROUTER_PREFIX = "/router"
_NESTED_ROUTER_PREFIX = "/nested"


# Arbitrary in every respect: any path and any method work for a route that documents a problem and raises it.
_DOCUMENTED_PROBLEM_ROUTE = "/widgets"
_DOCUMENTED_PROBLEM_ROUTE_METHOD = "GET"


def _app_with_a_route_raising_a_problem_it_documents(
    *, status_code: int, description: str, raised_detail: str, examples: Mapping[str, ProblemExample] | None = None
) -> FastAPI:
    documented_app = _app_with_a_route_leaving_its_422_to_fastapi()

    @documented_app.api_route(
        _DOCUMENTED_PROBLEM_ROUTE,
        methods=[_DOCUMENTED_PROBLEM_ROUTE_METHOD],
        responses=problem_response(status_code, description, instance=_DOCUMENTED_PROBLEM_ROUTE, examples=examples),
    )
    def raise_the_documented_problem() -> None:
        raise HTTPException(status_code=status_code, detail=raised_detail)

    register_exception_handlers(documented_app)
    return documented_app


class TestWhenOpenapiSchemaGenerated:
    def test_Given_a_route_with_parameters__Then_its_422_is_documented_as_validation_problem_details_with_no_example_of_its_own(
        self,
    ):
        schema = app.openapi()

        responses = schema["paths"][_ARBITRARY_ROUTE][_ARBITRARY_ROUTE_METHOD.lower()]["responses"]
        schemas = schema["components"]["schemas"]

        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA
        assert "example" not in responses[_UNPROCESSABLE_CONTENT]["content"][PROBLEM_JSON_MEDIA_TYPE]
        assert ValidationProblemDetails.__name__ in schemas

    def test_Given_a_route_documenting_its_own_422__Then_its_description_and_examples_are_kept(self):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(
            _ROUTE_DECLARING_ITS_OWN_422,
            responses=problem_response(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                str(uuid4()),
                instance=_ROUTE_DECLARING_ITS_OWN_422,
                examples={str(uuid4()): ProblemExample(summary=str(uuid4()), detail=str(uuid4()))},
            ),
        )
        def declared(count: int) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_DECLARING_ITS_OWN_422)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_DECLARING_ITS_OWN_422]["get"]["responses"]

        assert responses[_UNPROCESSABLE_CONTENT] == responses_fastapi_generates[_UNPROCESSABLE_CONTENT]

    def test_Given_a_route_declaring_a_422_with_no_content__Then_its_422_keeps_its_description_and_documents_validation_problem_details(
        self,
    ):
        description = str(uuid4())
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(
            _ROUTE_DECLARING_ITS_OWN_422,
            responses={status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": description}},
        )
        def declared(count: int) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        unprocessable_content = schema["paths"][_ROUTE_DECLARING_ITS_OWN_422]["get"]["responses"][
            _UNPROCESSABLE_CONTENT
        ]

        assert unprocessable_content["description"] == description
        assert _problem_json_schema(unprocessable_content) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_on_an_included_router_whose_only_input_is_an_unconstrained_string_path_parameter__Then_it_documents_no_422(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()
        router = APIRouter()

        @router.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        route_app.include_router(router, prefix=_ROUTER_PREFIX)
        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(
            route_app, path=f"{_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"
        )
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][f"{_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT not in responses

    @pytest.mark.parametrize(
        "status_code_key",
        [
            pytest.param(status.HTTP_422_UNPROCESSABLE_CONTENT, id="integer-status-code-key"),
            pytest.param(str(status.HTTP_422_UNPROCESSABLE_CONTENT), id="string-status-code-key"),
        ],
    )
    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_on_a_router_included_declaring_a_422_with_no_content__Then_its_422_keeps_its_description_and_documents_validation_problem_details(
        self, status_code_key: int | str
    ):
        description = str(uuid4())
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()
        router = APIRouter()

        @router.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        route_app.include_router(
            router,
            prefix=_ROUTER_PREFIX,
            responses={status_code_key: {"description": description}},
        )
        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][f"{_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert responses[_UNPROCESSABLE_CONTENT]["description"] == description
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_on_a_nested_router_whose_only_input_is_an_unconstrained_string_path_parameter__Then_it_documents_no_422(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()
        outer_router = APIRouter()
        nested_router = APIRouter()

        @nested_router.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        outer_router.include_router(nested_router, prefix=_NESTED_ROUTER_PREFIX)
        route_app.include_router(outer_router, prefix=_ROUTER_PREFIX)
        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(
            route_app, path=f"{_ROUTER_PREFIX}{_NESTED_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"
        )
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][f"{_ROUTER_PREFIX}{_NESTED_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"]["get"][
            "responses"
        ]

        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_a_route_whose_only_own_input_is_an_unconstrained_string_path_parameter_on_a_router_included_with_a_dependency_taking_an_integer_query_parameter__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()
        router = APIRouter()

        def dependency(count: int) -> None:
            pass

        @router.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        route_app.include_router(router, prefix=_ROUTER_PREFIX, dependencies=[Depends(dependency)])
        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][f"{_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter__Then_it_documents_no_422(self):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_WITH_ONE_PATH_PARAMETER)
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert str(status.HTTP_500_INTERNAL_SERVER_ERROR) in responses
        assert "default" in responses
        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_declaring_an_arbitrary_catch_all_error_response__Then_it_keeps_that_response_and_documents_no_422(
        self,
    ):
        catch_all_key = random.choice(("default", "4XX"))
        description = str(uuid4())
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER, responses={catch_all_key: {"description": description}})
        def declared(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert responses[catch_all_key]["description"] == description
        assert str(status.HTTP_500_INTERNAL_SERVER_ERROR) in responses
        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_an_app_whose_only_route_takes_only_an_unconstrained_string_path_parameter__Then_its_components_hold_neither_of_the_validation_schemas_fastapi_generates(
        self,
    ):
        route_app = FastAPI()
        route_app.add_middleware(CORSMiddleware, allow_origins=["*"])

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)
        schemas_fastapi_generates = get_openapi(
            title=route_app.title, version=route_app.version, routes=route_app.routes
        )["components"]["schemas"]
        assert "HTTPValidationError" in schemas_fastapi_generates
        assert "ValidationError" in schemas_fastapi_generates

        schema = route_app.openapi()

        schemas = schema["components"]["schemas"]

        assert ValidationProblemDetails.__name__ in schemas
        assert "HTTPValidationError" not in schemas
        assert "ValidationError" not in schemas

    @pytest.mark.parametrize(
        ("parameter_type", "parameter_default"),
        [
            pytest.param(str | None, None, id="nullable-defaulting-to-none"),
            pytest.param(str, str(uuid4()), id="string-with-an-arbitrary-default"),
        ],
    )
    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_an_optional_unconstrained_string_parameter_from_an_arbitrary_location_outside_the_path__Then_it_documents_no_422(
        self, parameter_type: type, parameter_default: str | None
    ):
        location = random.choice((Query, Header, Cookie))
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def unconstrained(thing_id: str, value: Annotated[parameter_type, location()] = parameter_default) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_WITH_ONE_PATH_PARAMETER)
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_an_optional_non_string_parameter_from_an_arbitrary_location_outside_the_path__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        non_string_type = random.choice((int, float, bool))
        location = random.choice((Query, Header, Cookie))
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def optional_non_string(thing_id: str, value: Annotated[non_string_type | None, location()] = None) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    @pytest.mark.parametrize(
        "parameter_model",
        [
            pytest.param(_ParametersForbiddingExtraKeys, id="model-rejecting-keys-its-fields-do-not-name"),
            pytest.param(_ParametersWithNoRules, id="model-with-no-rules"),
            pytest.param(_NoParametersForbiddingExtraKeys, id="model-with-no-fields-rejecting-every-key"),
        ],
    )
    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_a_parameter_model_whose_fields_alone_cannot_fail_from_an_arbitrary_location_outside_the_path__Then_it_documents_its_422_as_validation_problem_details(
        self, parameter_model: type[CamelCaseModel]
    ):
        location = random.choice((Query, Header, Cookie))
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def with_parameter_model(thing_id: str, parameters: Annotated[parameter_model, location()]) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_an_optional_parameter_model_rejecting_keys_its_fields_do_not_name_from_an_arbitrary_location_outside_the_path__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        location = random.choice((Query, Header, Cookie))
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def with_optional_parameter_model(
            thing_id: str, parameters: Annotated[_ParametersForbiddingExtraKeys | None, location()] = None
        ) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_documenting_its_own_422__Then_its_description_and_examples_are_kept(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(
            _ROUTE_WITH_ONE_PATH_PARAMETER,
            responses=problem_response(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                str(uuid4()),
                instance=_ROUTE_WITH_ONE_PATH_PARAMETER,
                examples={str(uuid4()): ProblemExample(summary=str(uuid4()), detail=str(uuid4()))},
            ),
        )
        def declared(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_WITH_ONE_PATH_PARAMETER)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert responses[_UNPROCESSABLE_CONTENT] == responses_fastapi_generates[_UNPROCESSABLE_CONTENT]

    @pytest.mark.parametrize(
        "status_code_key",
        [
            pytest.param(status.HTTP_422_UNPROCESSABLE_CONTENT, id="integer-status-code-key"),
            pytest.param(str(status.HTTP_422_UNPROCESSABLE_CONTENT), id="string-status-code-key"),
        ],
    )
    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_declaring_a_422_with_no_content__Then_its_422_keeps_its_description_and_documents_validation_problem_details(
        self,
        status_code_key: int | str,
    ):
        description = str(uuid4())
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(
            _ROUTE_WITH_ONE_PATH_PARAMETER,
            responses={status_code_key: {"description": description}},
        )
        def declared(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert responses[_UNPROCESSABLE_CONTENT]["description"] == description
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_a_required_unconstrained_nullable_string_parameter_from_an_arbitrary_location_outside_the_path__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        location = random.choice((Query, Header, Cookie))
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def required_parameter(thing_id: str, value: Annotated[str | None, location()]) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    @pytest.mark.parametrize(
        "path_parameter_type",
        [
            pytest.param(int, id="non-string-type"),
            pytest.param(
                Annotated[str, Path(max_length=random.randint(1, 100))], id="string-with-an-arbitrary-length-constraint"
            ),
            pytest.param(Annotated[str, AfterValidator(lambda value: value)], id="string-with-an-arbitrary-validator"),
        ],
    )
    def test_Given_a_route_whose_only_input_is_a_path_parameter_that_can_fail_validation__Then_it_documents_its_422_as_validation_problem_details(
        self,
        path_parameter_type: type,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def can_fail_validation(thing_id: path_parameter_type) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_that_its_path_converts_to_another_type__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_route_with_one_path_parameter_converted_by(_random_non_string_path_converter()))
        def converted(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_read_through_a_validation_alias_naming_its_path_segment__Then_it_documents_no_422(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def aliased(thing_id: Annotated[str, Path(alias=str(uuid4()), validation_alias="thing_id")]) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_WITH_ONE_PATH_PARAMETER)
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_a_route_whose_only_input_is_an_unconstrained_string_path_parameter_naming_no_segment_of_its_path__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def never_supplied(unmatched: Annotated[str, Path()]) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_whose_only_own_input_is_an_unconstrained_string_path_parameter_and_whose_dependency_takes_only_an_optional_unconstrained_string_query_parameter__Then_it_documents_no_422(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        def dependency(value: str | None = None) -> None:
            pass

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER, dependencies=[Depends(dependency)])
        def with_dependency(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)
        responses_fastapi_generates = _responses_fastapi_generates(route_app, path=_ROUTE_WITH_ONE_PATH_PARAMETER)
        assert _UNPROCESSABLE_CONTENT in responses_fastapi_generates

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT not in responses

    def test_Given_a_route_whose_only_own_input_is_an_unconstrained_string_path_parameter_and_whose_dependency_takes_an_integer_query_parameter__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        def dependency(count: int) -> None:
            pass

        @route_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER, dependencies=[Depends(dependency)])
        def with_dependency(thing_id: str) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["get"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA

    def test_Given_a_route_taking_an_unconstrained_string_path_parameter_and_a_json_body__Then_it_documents_its_422_as_validation_problem_details(
        self,
    ):
        route_app = _app_with_a_route_leaving_its_422_to_fastapi()

        @route_app.post(_ROUTE_WITH_ONE_PATH_PARAMETER)
        def with_body(thing_id: str, payload: _BodyPayload) -> None:
            pass

        register_exception_handlers(route_app)

        schema = route_app.openapi()

        responses = schema["paths"][_ROUTE_WITH_ONE_PATH_PARAMETER]["post"]["responses"]

        assert _UNPROCESSABLE_CONTENT in responses
        assert _problem_json_schema(responses[_UNPROCESSABLE_CONTENT]) == _VALIDATION_PROBLEM_DETAILS_SCHEMA


@pytest.mark.parametrize(
    ("status_code", "problem_model"),
    [
        pytest.param(
            random_error_status_code_http_status_names(), ProblemDetails, id="arbitrary-error-status-http-status-names"
        ),
        pytest.param(
            status.HTTP_422_UNPROCESSABLE_CONTENT, ValidationProblemDetails, id="422-listing-validation-issues"
        ),
        pytest.param(
            random_error_status_code_http_status_does_not_name(),
            ProblemDetails,
            id="arbitrary-error-status-http-status-does-not-name",
        ),
    ],
)
def test_Given_a_route_documenting_a_problem__When_the_route_raises_it__Then_the_response_body_is_the_documented_example_apart_from_its_trace_id(
    status_code: int, problem_model: type[ProblemDetails]
):
    description = str(uuid4())
    documented_app = _app_with_a_route_raising_a_problem_it_documents(
        status_code=status_code, description=description, raised_detail=description
    )
    client = TestClient(documented_app, raise_server_exceptions=False)

    response = client.request(_DOCUMENTED_PROBLEM_ROUTE_METHOD, _DOCUMENTED_PROBLEM_ROUTE)

    documented_example = documented_app.openapi()["paths"][_DOCUMENTED_PROBLEM_ROUTE][
        _DOCUMENTED_PROBLEM_ROUTE_METHOD.lower()
    ]["responses"][str(status_code)]["content"][PROBLEM_JSON_MEDIA_TYPE]["example"]
    documented = problem_model.model_validate(documented_example)

    assert response.status_code == status_code
    sent = problem_model.model_validate(response.json())
    assert set(response.json()) == set(documented_example)
    assert sent.model_dump(exclude={"trace_id"}) == documented.model_dump(exclude={"trace_id"})


def test_Given_a_route_documenting_a_problem_by_named_examples__When_the_route_raises_one_example__Then_the_response_body_is_that_example_value_apart_from_its_trace_id():
    status_code = random_error_status_code_http_status_names()
    example_name = str(uuid4())
    example = ProblemExample(summary=str(uuid4()), detail=str(uuid4()))
    documented_app = _app_with_a_route_raising_a_problem_it_documents(
        status_code=status_code,
        description=str(uuid4()),
        raised_detail=example.detail,
        examples={example_name: example, str(uuid4()): ProblemExample(summary=str(uuid4()), detail=str(uuid4()))},
    )
    client = TestClient(documented_app, raise_server_exceptions=False)

    response = client.request(_DOCUMENTED_PROBLEM_ROUTE_METHOD, _DOCUMENTED_PROBLEM_ROUTE)

    documented_example = documented_app.openapi()["paths"][_DOCUMENTED_PROBLEM_ROUTE][
        _DOCUMENTED_PROBLEM_ROUTE_METHOD.lower()
    ]["responses"][str(status_code)]["content"][PROBLEM_JSON_MEDIA_TYPE]["examples"][example_name]["value"]
    documented = ProblemDetails.model_validate(documented_example)

    assert response.status_code == status_code
    sent = ProblemDetails.model_validate(response.json())
    assert set(response.json()) == set(documented_example)
    assert sent.model_dump(exclude={"trace_id"}) == documented.model_dump(exclude={"trace_id"})


def test_Given_the_validation_problem_details_schema_example__When_its_request_is_sent__Then_the_response_body_is_the_example_apart_from_its_trace_id():
    (documented_example,) = app.openapi()["components"]["schemas"][ValidationProblemDetails.__name__]["examples"]
    documented = ValidationProblemDetails.model_validate(documented_example)
    (documented_issue,) = documented.errors
    assert documented_issue.parameter is not MISSING
    assert documented_issue.location == ParameterLocation.QUERY
    client = TestClient(app, raise_server_exceptions=False)

    # the example describes a query parameter that isn't a boolean, which a random string never is
    response = client.get(documented.instance, params={documented_issue.parameter: str(uuid4())})

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    sent = ValidationProblemDetails.model_validate(response.json())
    assert set(response.json()) == set(documented_example)
    assert sent.model_dump(exclude={"trace_id"}) == documented.model_dump(exclude={"trace_id"})


class TestGivenARouteTakingAJsonBody:
    @pytest.fixture(autouse=True)
    def _setup(self):
        self.client = _client_for_an_app_with_a_body_route()

    def test_When_a_body_field_fails_validation__Then_the_issue_points_at_the_field_by_its_wire_name__and_detail_names_only_that_field(
        self,
    ):
        wire_name = _wire_name("item_count")

        response = self.client.post(_BODY_ROUTE, json={wire_name: str(uuid4())})

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert len(problem.errors) == 1
        issue = problem.errors[0]
        assert issue.pointer == f"#/{wire_name}"
        assert issue.parameter is MISSING
        assert issue.location is MISSING
        assert issue.code == "int_parsing"
        assert problem.detail == f"{wire_name}: {issue.detail}"

    def test_When_a_body_field_fails_validation__Then_the_issue_sends_its_pointer_and_leaves_out_the_parameter_fields(
        self,
    ):
        response = self.client.post(_BODY_ROUTE, json={_wire_name("item_count"): str(uuid4())})

        issue_keys = set(response.json()["errors"][0])

        assert _validation_issue_wire_name("pointer") in issue_keys
        assert _validation_issue_wire_name("parameter") not in issue_keys
        assert _validation_issue_wire_name("location") not in issue_keys

    def test_When_a_body_value_under_a_key_holding_json_pointer_and_uri_special_characters_fails_validation__Then_the_issue_points_at_it_escaped_per_rfc_6901_and_percent_encoded(
        self,
    ):
        count_wire_name = _wire_name("item_count")
        counts_wire_name = _wire_name("item_counts_by_label")
        # "/" and "~" are the characters RFC 6901 escapes (as ~1 and ~0); a space is one a URI fragment percent-encodes
        label = "a/b~c d"

        response = self.client.post(
            _BODY_ROUTE, json={count_wire_name: random.randint(1, 100), counts_wire_name: {label: str(uuid4())}}
        )

        problem = ValidationProblemDetails.model_validate(response.json())

        assert len(problem.errors) == 1
        assert problem.errors[0].pointer == f"#/{counts_wire_name}/a~1b~0c%20d"

    def test_When_one_item_of_a_body_list_fails_validation__Then_the_issue_points_at_that_item_by_its_index(self):
        count_wire_name = _wire_name("item_count")
        sizes_wire_name = _wire_name("item_sizes")
        sizes: list[int | str] = [random.randint(1, 100) for _ in range(random.randint(1, 5))]
        invalid_index = random.randint(0, len(sizes))
        sizes.insert(invalid_index, str(uuid4()))

        response = self.client.post(_BODY_ROUTE, json={count_wire_name: random.randint(1, 100), sizes_wire_name: sizes})

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert len(problem.errors) == 1
        assert problem.errors[0].pointer == f"#/{sizes_wire_name}/{invalid_index}"

    def test_When_several_body_values_fail_validation__Then_detail_names_where_the_first_is_and_counts_the_rest(
        self,
    ):
        count_wire_name = _wire_name("item_count")
        sizes_wire_name = _wire_name("item_sizes")
        further_invalid_count = random.randint(1, 3)
        invalid_sizes = [str(uuid4()) for _ in range(further_invalid_count)]

        response = self.client.post(_BODY_ROUTE, json={count_wire_name: str(uuid4()), sizes_wire_name: invalid_sizes})

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert len(problem.errors) == 1 + further_invalid_count
        first_issue = problem.errors[0]
        assert first_issue.pointer == f"#/{count_wire_name}"
        assert problem.detail == f"{count_wire_name}: {first_issue.detail} (and {further_invalid_count} more)"

    def test_When_a_required_body_is_missing__Then_422_with_the_issue_pointing_at_the_whole_body__and_detail_naming_the_request_body(
        self,
    ):
        response = self.client.post(_BODY_ROUTE)

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert len(problem.errors) == 1
        issue = problem.errors[0]
        assert issue.pointer == WHOLE_BODY_POINTER
        assert issue.parameter is MISSING
        assert issue.location is MISSING
        assert issue.code == "missing"
        assert problem.detail == f"{WHOLE_BODY_LOCATION_LABEL}: {issue.detail}"

    def test_When_the_body_is_not_valid_json__Then_422_with_the_issue_pointing_at_the_whole_body(self):
        unquoted_text = str(uuid4())

        response = self.client.post(_BODY_ROUTE, content=unquoted_text, headers={"Content-Type": "application/json"})

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert len(problem.errors) == 1
        issue = problem.errors[0]
        assert issue.pointer == WHOLE_BODY_POINTER
        assert issue.code == "json_invalid"


class TestExceptionHandlers:
    @pytest.fixture(autouse=True)
    def _setup(self, mocker: MockerFixture):
        self.mocker = mocker
        self.client = TestClient(
            app,
            raise_server_exceptions=False,  # this makes sure our exception handlers get exercised
        )
        self.spied_logger_error = mocker.spy(fast_api_exception_handlers.logger, "error")
        self.spied_uuid_generator = mocker.spy(fast_api_exception_handlers, "uuid7")
        self.spied_logger_warning = mocker.spy(fast_api_exception_handlers.logger, "warning")

    def test_Given_malformed_input_to_api_route__Then_uuid_in_log_and_response_and_response_contains_details__and_names_the_invalid_query_parameter__and_cors_headers(
        self,
    ):
        response = self.client.request(
            _ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE, params={_ARBITRARY_ROUTE_BOOLEAN_QUERY_PARAMETER: str(uuid4())}
        )

        self.spied_uuid_generator.assert_called_once()
        expected_uuid = str(self.spied_uuid_generator.spy_return)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        self.spied_logger_warning.assert_called_once()
        log_message = logged_message(self.spied_logger_warning)
        assert response.headers["Content-Type"] == "application/problem+json"
        assert "Access-Control-Allow-Origin" in response.headers
        assert "Access-Control-Allow-Credentials" in response.headers
        assert problem.type == "about:blank"
        assert problem.title == "Validation Error"
        assert problem.status == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert problem.instance == _ARBITRARY_ROUTE
        assert len(problem.errors) == 1
        issue = problem.errors[0]
        assert issue.parameter == _ARBITRARY_ROUTE_BOOLEAN_QUERY_PARAMETER
        assert issue.location == ParameterLocation.QUERY
        assert issue.code == "bool_parsing"
        assert "valid boolean" in issue.detail
        assert problem.detail == f"{issue.parameter}: {issue.detail}"
        assert expected_uuid in log_message
        assert _ARBITRARY_ROUTE_METHOD in log_message
        assert _ARBITRARY_ROUTE in log_message

    def test_Given_malformed_input_to_api_route__Then_the_issue_sends_its_parameter_fields_and_leaves_out_the_pointer(
        self,
    ):
        response = self.client.request(
            _ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE, params={_ARBITRARY_ROUTE_BOOLEAN_QUERY_PARAMETER: str(uuid4())}
        )

        issue_keys = set(response.json()["errors"][0])

        assert _validation_issue_wire_name("parameter") in issue_keys
        assert _validation_issue_wire_name("location") in issue_keys
        assert _validation_issue_wire_name("pointer") not in issue_keys

    def test_Given_calling_route_that_triggers_http_error__Then_uuid_in_log_and_response_and_response_contains_details_and_cors_headers_and_the_method_the_route_allows(
        self,
    ):
        response = self.client.request(_METHOD_THE_ARBITRARY_ROUTE_DOES_NOT_ANSWER, _ARBITRARY_ROUTE)

        self.spied_uuid_generator.assert_called_once()
        expected_uuid = str(self.spied_uuid_generator.spy_return)
        assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
        problem = ProblemDetails.model_validate(response.json())
        self.spied_logger_warning.assert_called_once()
        log_message = logged_message(self.spied_logger_warning)
        assert response.headers["Content-Type"] == "application/problem+json"
        assert "Access-Control-Allow-Origin" in response.headers
        assert "Access-Control-Allow-Credentials" in response.headers
        assert response.headers.get("Allow") == _ARBITRARY_ROUTE_METHOD
        assert problem.type == "about:blank"
        assert problem.title == HTTPStatus(status.HTTP_405_METHOD_NOT_ALLOWED).phrase
        assert problem.status == status.HTTP_405_METHOD_NOT_ALLOWED
        assert problem.detail == "Method Not Allowed"
        assert problem.error_type == "HTTPException"
        assert problem.instance == _ARBITRARY_ROUTE
        assert problem.trace_id == expected_uuid
        assert expected_uuid in log_message
        assert _METHOD_THE_ARBITRARY_ROUTE_DOES_NOT_ANSWER in log_message
        assert _ARBITRARY_ROUTE in log_message

    def test_Given_route_raises_http_exception_with_a_detail_holding_values_plain_json_cannot_encode__Then_detail_is_json_encoded(
        self,
    ):
        expected_status_code = random_error_status_code_http_status_names()
        uuid_key, uuid_value = uuid4(), uuid4()
        moment = datetime.now(tz=UTC)
        already_valid_json = [random.randint(1, 100), random.randint(1, 100)]
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=expected_status_code,
                detail={uuid_key: uuid_value, "moment": moment, "already_valid_json": already_valid_json},
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert json.loads(problem.detail) == {
            str(uuid_key): str(uuid_value),
            "moment": moment.isoformat(),
            "already_valid_json": already_valid_json,
        }

    def test_Given_route_raises_http_exception_with_non_ascii_text_in_a_non_string_detail__Then_detail_has_the_real_characters(
        self,
    ):
        non_ascii_text = f"{random.randint(1, 100)} \N{GREEK SMALL LETTER MU}L"
        expected_detail = {"volume": non_ascii_text}
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(status_code=random_error_status_code_http_status_names(), detail=expected_detail),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        assert non_ascii_text in problem.detail
        assert json.loads(problem.detail) == expected_detail

    def test_Given_route_raises_http_exception_with_text_utf_8_cannot_encode_in_a_non_string_detail__Then_detail_is_json_encoded(
        self,
    ):
        expected_status_code = random_error_status_code_http_status_names()
        expected_detail = {"name": f"{uuid4()}{_LONE_SURROGATE}"}
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=expected_status_code, detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert json.loads(problem.detail) == expected_detail

    @pytest.mark.parametrize(
        "detail",
        [
            pytest.param({str(uuid4()): b"\xff"}, id="bytes-that-are-not-utf-8"),
            pytest.param({str(uuid4()): _WithNothingToEncode()}, id="object-without-a-dict"),
            pytest.param({(str(uuid4()), str(uuid4())): str(uuid4())}, id="tuple-as-a-key"),
            pytest.param({str(uuid4()): _WithAUuidValue.MEMBER}, id="enum-whose-value-json-cannot-encode"),
            pytest.param({str(uuid4()): _Dataclass}, id="dataclass-itself-not-an-instance"),
            pytest.param(_detail_that_contains_itself(), id="contains-itself"),
        ],
    )
    def test_Given_route_raises_http_exception_with_a_detail_fastapi_cannot_encode__Then_the_problem_keeps_its_status__and_its_detail_is_the_repr(
        self, detail: object
    ):
        expected_status_code = random_error_status_code_http_status_names()
        _make_the_arbitrary_route_raise(self.mocker, HTTPException(status_code=expected_status_code, detail=detail))

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert problem.detail == repr(detail)

    def test_Given_route_raises_http_exception_with_a_detail_whose_repr_fails_too__Then_the_problem_keeps_its_status__and_its_detail_names_the_type(
        self,
    ):
        expected_status_code = random_error_status_code_http_status_names()
        detail = _DataclassWithAnUnsetField()
        with pytest.raises(AttributeError, match="never_set"):
            _ = repr(detail)
        _make_the_arbitrary_route_raise(self.mocker, HTTPException(status_code=expected_status_code, detail=detail))

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert _DataclassWithAnUnsetField.__name__ in problem.detail

    def test_Given_route_raises_http_exception_with_a_detail_holding_an_exception__Then_the_detail_has_its_message(
        self,
    ):
        key = str(uuid4())
        expected_message = str(uuid4())
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=random_error_status_code_http_status_names(), detail={key: ValueError(expected_message)}
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        assert json.loads(problem.detail) == {key: expected_message}

    def test_Given_route_raises_http_exception_with_text_utf_8_cannot_encode_as_its_detail__Then_the_problem_keeps_its_status_and_detail(
        self,
    ):
        expected_status_code = random_error_status_code_http_status_names()
        expected_detail = f"{uuid4()}{_LONE_SURROGATE}"
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=expected_status_code, detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert problem.detail == expected_detail

    def test_Given_route_mocked_to_raise_an_http_exception_with_headers_that_only_hold_for_another_response_and_a_cors_header__Then_the_response_sends_none_of_those_values__and_sends_the_other_header(
        self,
    ):
        other_header_name = f"X-{uuid4()}"
        other_header_value = str(uuid4())
        value_not_to_send = str(uuid4())
        names_of_headers_not_to_take = [
            "Access-Control-Allow-Origin",
            "Connection",
            "Content-Digest",
            "Content-Disposition",
            "Content-Encoding",
            "Content-Language",
            "Content-Length",
            "Content-MD5",
            "Content-Type",
            "Date",
            "Digest",
            "Keep-Alive",
            "Repr-Digest",
            "Server",
            "Trailer",
            "Transfer-Encoding",
        ]
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=random_error_status_code_http_status_names(),
                detail=str(uuid4()),
                headers={
                    other_header_name: other_header_value,
                    **{_in_random_letter_case(name): value_not_to_send for name in names_of_headers_not_to_take},
                },
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.headers.get(other_header_name) == other_header_value
        assert [name for name, value in response.headers.multi_items() if value == value_not_to_send] == []

    def test_Given_route_mocked_to_raise_an_http_exception_with_one_header_twice__Then_the_response_sends_both_values(
        self,
    ):
        header_name = f"X-{uuid4()}"
        first_value, second_value = str(uuid4()), str(uuid4())
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=random_error_status_code_http_status_names(),
                headers={header_name.upper(): first_value, header_name.lower(): second_value},
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.headers.get_list(header_name) == [first_value, second_value]

    def test_Given_route_mocked_to_raise_an_http_exception_with_a_status_that_forbids_a_body__Then_the_response_has_no_body_or_content_type__and_sends_the_headers_not_describing_a_body(
        self,
    ):
        expected_status_code = _random_status_code_forbidding_a_body()
        header_name = f"X-{uuid4()}"
        header_value = str(uuid4())
        length_of_another_body = str(random.randint(1, 1000))
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=expected_status_code,
                headers={
                    header_name: header_value,
                    "Content-Length": length_of_another_body,
                    "Content-Type": f"text/{uuid4()}",
                },
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        assert response.content == b""
        assert "Content-Type" not in response.headers
        assert response.headers.get("Content-Length") != length_of_another_body
        assert response.headers.get(header_name) == header_value
        assert "Access-Control-Allow-Origin" in response.headers

    def test_Given_route_mocked_to_raise_a_304_with_a_content_location__Then_the_response_sends_it(self):
        expected_location = f"/{uuid4()}"
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(status_code=status.HTTP_304_NOT_MODIFIED, headers={"Content-Location": expected_location}),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == status.HTTP_304_NOT_MODIFIED
        assert response.headers.get("Content-Location") == expected_location

    def test_Given_route_mocked_to_raise_an_http_exception_with_a_status_code_http_status_does_not_name__Then_the_problem_keeps_that_status__and_is_given_the_generic_title(
        self,
    ):
        expected_status_code = random_error_status_code_http_status_does_not_name()
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=expected_status_code, detail=str(uuid4()))
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        assert problem.status == expected_status_code
        assert problem.title == UNNAMED_STATUS_PROBLEM_TITLE

    def test_Given_route_mocked_to_raise_a_422_http_exception__Then_the_problem_is_titled_with_its_status_phrase__and_lists_no_validation_issues(
        self,
    ):
        expected_detail = str(uuid4())
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        problem = ValidationProblemDetails.model_validate(response.json())
        assert problem.title == HTTPStatus(status.HTTP_422_UNPROCESSABLE_CONTENT).phrase
        assert problem.detail == expected_detail
        assert problem.errors == []

    def test_Given_route_mocked_to_read_its_log_context_and_then_error__Then_its_log_context_carries_the_trace_id_the_problem_reports(
        self,
    ):
        log_context_inside_the_route: dict[str, object] = {}

        def read_log_context_then_raise(*_: object, **__: object) -> NoReturn:
            log_context_inside_the_route.update(structlog.contextvars.get_contextvars())
            raise RuntimeError(str(uuid4()))

        _make_the_arbitrary_route_raise(self.mocker, read_log_context_then_raise)

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())

        assert problem.trace_id != ""
        assert log_context_inside_the_route.get(TRACE_ID_LOG_FIELD) == problem.trace_id

    def test_Given_route_mocked_to_error_and_error_details_should_be_displayed__Then_uuid_in_log_and_response__and_details_in_response_and_log__and_cors_headers_in_response(
        self,
    ):
        expected_error_message = str(uuid4())
        _ = self.mocker.patch.object(
            fast_api_exception_handlers,
            fast_api_exception_handlers.should_show_error_details.__name__,
            autospec=True,
            return_value=True,
        )
        expected_error = RuntimeError(expected_error_message)
        _make_the_arbitrary_route_raise(self.mocker, expected_error)

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        self.spied_uuid_generator.assert_called_once()
        expected_uuid = str(self.spied_uuid_generator.spy_return)
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        problem = ProblemDetails.model_validate(response.json())
        self.spied_logger_error.assert_called_once()
        log_call_kwargs = self.spied_logger_error.call_args[1]
        log_message = logged_message(self.spied_logger_error)
        log_stack_trace = str(log_call_kwargs["exc_info"])
        assert response.headers["Content-Type"] == "application/problem+json"
        assert "Access-Control-Allow-Origin" in response.headers
        assert "Access-Control-Allow-Credentials" in response.headers
        assert problem.type == "about:blank"
        assert problem.title == HTTPStatus(status.HTTP_500_INTERNAL_SERVER_ERROR).phrase
        assert problem.status == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert expected_error_message in problem.detail
        assert problem.error_type == expected_error.__class__.__name__
        assert problem.instance == _ARBITRARY_ROUTE
        assert expected_uuid in log_message
        assert _ARBITRARY_ROUTE_METHOD in log_message
        assert _ARBITRARY_ROUTE in log_message
        assert expected_error_message in log_stack_trace

    def test_Given_route_mocked_to_error_with_a_message_utf_8_cannot_encode__Then_the_500_is_a_problem_with_that_message_and_the_trace_id(
        self,
    ):
        expected_error_message = f"{uuid4()}{_LONE_SURROGATE}"
        _make_the_arbitrary_route_raise(self.mocker, RuntimeError(expected_error_message))

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        self.spied_uuid_generator.assert_called_once()
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert response.headers["Content-Type"] == PROBLEM_JSON_MEDIA_TYPE
        problem = ProblemDetails.model_validate(response.json())
        assert problem.detail == expected_error_message
        assert problem.trace_id == str(self.spied_uuid_generator.spy_return)

    def test_Given_route_mocked_to_error_and_error_details_should_not_be_displayed__Then_uuid_in_log_and_response__and_no_details_in_response_but_details_in_log(
        self,
    ):
        expected_error_message = str(uuid4())
        _ = self.mocker.patch.object(
            fast_api_exception_handlers,
            fast_api_exception_handlers.should_show_error_details.__name__,
            autospec=True,
            return_value=False,
        )
        expected_error = ValueError(expected_error_message)  # arbitrary error type
        _make_the_arbitrary_route_raise(self.mocker, expected_error)

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        self.spied_uuid_generator.assert_called_once()
        expected_uuid = str(self.spied_uuid_generator.spy_return)
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        problem = ProblemDetails.model_validate(response.json())
        self.spied_logger_error.assert_called_once()
        log_call_kwargs = self.spied_logger_error.call_args[1]
        log_message = logged_message(self.spied_logger_error)
        log_stack_trace = str(log_call_kwargs["exc_info"])
        assert response.headers["Content-Type"] == "application/problem+json"
        assert "Access-Control-Allow-Origin" in response.headers
        assert "Access-Control-Allow-Credentials" in response.headers
        assert problem.type == "about:blank"
        assert problem.title == HTTPStatus(status.HTTP_500_INTERNAL_SERVER_ERROR).phrase
        assert problem.status == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert problem.detail == "An unexpected error occurred."
        assert problem.error_type == expected_error.__class__.__name__
        assert problem.instance == _ARBITRARY_ROUTE
        assert expected_uuid in log_message
        assert _ARBITRARY_ROUTE_METHOD in log_message
        assert _ARBITRARY_ROUTE in log_message
        assert expected_error_message in log_stack_trace


class TestGivenRouteMockedToRaiseHttpExceptionWhenRequested:
    @pytest.fixture(autouse=True)
    def _setup(self, mocker: MockerFixture, caplog: pytest.LogCaptureFixture):
        self.mocker = mocker
        self.caplog = caplog
        self.client = TestClient(
            app,
            raise_server_exceptions=False,  # this makes sure our exception handlers get exercised
        )

    def _make_route_raise_client_error_from(self, cause: Exception, *, detail: str) -> None:
        def raise_from_cause(*_: object, **__: object) -> NoReturn:
            raise HTTPException(status_code=_random_client_error_status_code(), detail=detail) from cause

        _make_the_arbitrary_route_raise(self.mocker, raise_from_cause)

    @pytest.mark.parametrize(
        "expected_status_code",
        [
            pytest.param(_random_client_error_status_code(), id="arbitrary-4xx"),
            pytest.param(status.HTTP_500_INTERNAL_SERVER_ERROR - 1, id="highest-4xx"),
        ],
    )
    def test_Given_client_error_status__Then_one_warning_line_without_traceback_naming_request_status_detail_and_trace_id(
        self, expected_status_code: int
    ):
        expected_detail = str(uuid4())
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=expected_status_code, detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        record = _only_handler_log_record(self.caplog)

        assert record.levelno == logging.WARNING
        assert record.exc_info is None
        assert record.getMessage() == (
            f"{HTTPException.__name__} on {_ARBITRARY_ROUTE_METHOD} {_ARBITRARY_ROUTE} [urn:uuid:{problem.trace_id}] "
            f"{expected_status_code}: {expected_detail}"
        )

    @pytest.mark.parametrize(
        "expected_status_code",
        [
            pytest.param(status.HTTP_500_INTERNAL_SERVER_ERROR, id="lowest-5xx"),
            pytest.param(_random_server_error_status_code_above_500(), id="arbitrary-5xx"),
        ],
    )
    def test_Given_server_error_status__Then_warning_logged_with_traceback_and_trace_id(
        self, expected_status_code: int
    ):
        expected_error = HTTPException(status_code=expected_status_code, detail=str(uuid4()))
        _make_the_arbitrary_route_raise(self.mocker, expected_error)

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        record = _only_handler_log_record(self.caplog)

        assert record.levelno == logging.WARNING
        assert record.exc_info is not None
        assert record.exc_info[1] is expected_error
        assert problem.trace_id in record.getMessage()

    def test_Given_client_error_status_and_detail_is_not_a_string__Then_one_warning_line_with_json_encoded_detail(
        self,
    ):
        expected_detail = {"field": str(uuid4()), "values": [random.randint(1, 100), random.randint(1, 100)]}
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=_random_client_error_status_code(), detail=expected_detail)
        )

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        record = _only_handler_log_record(self.caplog)

        assert record.exc_info is None
        assert json.dumps(expected_detail) in record.getMessage()

    def test_Given_client_error_status_and_detail_contains_line_breaks_and_control_characters__Then_one_warning_line_with_them_escaped__and_response_detail_unchanged(
        self,
    ):
        head, middle, tail = str(uuid4()), str(uuid4()), str(uuid4())
        expected_detail = f"{head}\r{middle}\n{tail}\x1b\u2028\x85\x00"
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=_random_client_error_status_code(), detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        message = _only_handler_log_record(self.caplog).getMessage()

        assert f"{head}\\r{middle}\\n{tail}\\x1b\\u2028\\x85\\x00" in message
        assert message.isprintable()
        assert problem.detail == expected_detail

    def test_Given_client_error_status_and_detail_of_line_breaks_that_escape_past_the_log_limit__Then_escaped_logged_detail_truncated__and_response_detail_complete(
        self,
    ):
        shortest_detail_escaping_past_the_limit = _LOGGED_DETAIL_LIMIT // len("\\n") + 1
        expected_detail = "\n" * random.randint(shortest_detail_escaping_past_the_limit, _LOGGED_DETAIL_LIMIT)
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=_random_client_error_status_code(), detail=expected_detail)
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        problem = ProblemDetails.model_validate(response.json())
        message = _only_handler_log_record(self.caplog).getMessage()

        assert message.endswith("\\n...(truncated)")
        assert problem.detail == expected_detail

    def test_Given_client_error_status_and_detail_exactly_at_the_log_limit__Then_whole_detail_logged(self):
        expected_detail = "a" * _LOGGED_DETAIL_LIMIT
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=_random_client_error_status_code(), detail=expected_detail)
        )

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert _only_handler_log_record(self.caplog).getMessage().endswith(f": {expected_detail}")

    def test_Given_client_error_status_and_detail_one_character_over_the_log_limit__Then_logged_detail_truncated_at_the_limit(
        self,
    ):
        detail = "a" * (_LOGGED_DETAIL_LIMIT + 1)
        _make_the_arbitrary_route_raise(
            self.mocker, HTTPException(status_code=_random_client_error_status_code(), detail=detail)
        )

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert (
            _only_handler_log_record(self.caplog)
            .getMessage()
            .endswith(f": {detail[:_LOGGED_DETAIL_LIMIT]}...(truncated)")
        )

    def test_Given_client_error_status_and_detail_whose_last_escape_straddles_the_log_limit__Then_logged_detail_truncated_before_that_escape(
        self,
    ):
        detail_before_the_escape = "a" * (_LOGGED_DETAIL_LIMIT - 1)
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(status_code=_random_client_error_status_code(), detail=f"{detail_before_the_escape}\n"),
        )

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert (
            _only_handler_log_record(self.caplog).getMessage().endswith(f": {detail_before_the_escape}...(truncated)")
        )

    def test_Given_client_error_raised_from_another_exception__Then_one_warning_line_naming_the_cause_without_traceback(
        self,
    ):
        expected_detail = str(uuid4())
        expected_cause = ValueError(str(uuid4()))
        self._make_route_raise_client_error_from(expected_cause, detail=expected_detail)

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        record = _only_handler_log_record(self.caplog)

        assert record.exc_info is None
        assert record.getMessage().endswith(f": {expected_detail} (caused by {expected_cause!r})")

    def test_Given_client_error_raised_from_a_cause_whose_repr_contains_control_characters__Then_one_warning_line_with_them_escaped_in_the_cause(
        self,
    ):
        cause_head, cause_tail = str(uuid4()), str(uuid4())

        class _ReprWithControlCharacters:
            def __repr__(self) -> str:
                return f"{cause_head}\n{cause_tail}\x1b"

        self._make_route_raise_client_error_from(ValueError(_ReprWithControlCharacters()), detail=str(uuid4()))

        _ = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        message = _only_handler_log_record(self.caplog).getMessage()

        assert f"(caused by ValueError({cause_head}\\n{cause_tail}\\x1b))" in message
        assert message.isprintable()

    @pytest.mark.parametrize(
        ("unsendable_name", "unsendable_value"),
        [
            pytest.param(f"X-{uuid4()}", f"{uuid4()}→", id="value-latin-1-cannot-encode"),
            pytest.param(f"X-{uuid4()}", f"{uuid4()}\n{uuid4()}", id="value-with-a-line-break"),
            pytest.param(f"X {uuid4()}", str(uuid4()), id="name-with-a-space"),
            pytest.param(f"X-{uuid4()}", f" {uuid4()}", id="value-starting-with-a-space"),
            pytest.param(f"X-{uuid4()}", f"{uuid4()} ", id="value-ending-in-a-space"),
            # HTTPException is annotated to take only strings, but nothing checks that when it is raised
            pytest.param(f"X-{uuid4()}", random.randint(1, 100), id="value-that-is-not-a-string"),
            pytest.param(f"X-{uuid4()}".encode(), str(uuid4()), id="name-that-is-not-a-string"),
        ],
    )
    def test_Given_an_exception_with_a_header_that_cannot_be_sent__Then_the_problem_keeps_its_status_and_detail__and_only_that_header_is_left_out__and_one_log_line_names_it(
        self, unsendable_name: str | bytes, unsendable_value: str | int
    ):
        expected_status_code = _random_client_error_status_code()
        expected_detail = str(uuid4())
        other_header_name = f"X-{uuid4()}"
        other_header_value = f"{uuid4()} {uuid4()}"  # a space is only refused at either end of a value
        _make_the_arbitrary_route_raise(
            self.mocker,
            HTTPException(
                status_code=expected_status_code,
                detail=expected_detail,
                headers={unsendable_name: unsendable_value, other_header_name: other_header_value},  # pyrefly: ignore[bad-assignment] # some cases raise a type HTTPException's annotation rules out, which nothing checks at runtime
            ),
        )

        response = self.client.request(_ARBITRARY_ROUTE_METHOD, _ARBITRARY_ROUTE)

        assert response.status_code == expected_status_code
        problem = ProblemDetails.model_validate(response.json())
        messages_naming_the_header = [
            record.getMessage() for record in self.caplog.records if repr(unsendable_name) in record.getMessage()
        ]

        assert problem.detail == expected_detail
        assert response.headers.get(other_header_name) == other_header_value
        assert [name for name in response.headers if name.startswith("x")] == [other_header_name.lower()]
        assert len(messages_naming_the_header) == 1
        # the value could be a secret, such as a malformed cookie, so the line ends with the name
        assert messages_naming_the_header[0].endswith(repr(unsendable_name))
        assert problem.trace_id in messages_naming_the_header[0]
        assert messages_naming_the_header[0].isprintable()


def test_When_a_body_with_more_than_one_invalid_value_is_sent__Then_one_warning_line_without_traceback_naming_request_status_trace_id_and_every_invalid_value(
    caplog: pytest.LogCaptureFixture,
):
    client = _client_for_an_app_with_a_body_route()
    first_invalid_value, second_invalid_value = str(uuid4()), str(uuid4())

    response = client.post(
        _BODY_ROUTE,
        json={_wire_name("item_count"): first_invalid_value, _wire_name("item_sizes"): [second_invalid_value]},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    problem = ValidationProblemDetails.model_validate(response.json())
    record = _only_handler_log_record(caplog)
    message = record.getMessage()

    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    assert message.startswith(
        f"{RequestValidationError.__name__} on POST {_BODY_ROUTE} [urn:uuid:{problem.trace_id}] "
        f"{status.HTTP_422_UNPROCESSABLE_CONTENT}: "
    )
    assert first_invalid_value in message
    assert second_invalid_value in message
    assert message.isprintable()


def test_Given_an_app_that_allows_one_origin_and_no_credentials__When_a_route_raises_an_http_exception_with_cors_headers_for_a_request_from_another_origin__Then_the_response_sends_no_cors_header__and_sends_the_other_header():
    path = f"/{uuid4()}"
    other_header_name = f"X-{uuid4()}"
    other_header_value = str(uuid4())
    app_with_one_origin = FastAPI()
    app_with_one_origin.add_middleware(
        CORSMiddleware, allow_origins=[f"https://{uuid4()}.example"], allow_credentials=False
    )

    @app_with_one_origin.get(path)
    def refuse() -> None:
        raise HTTPException(
            status_code=random_error_status_code_http_status_names(),
            headers={
                other_header_name: other_header_value,
                _in_random_letter_case("Access-Control-Allow-Origin"): "*",
                _in_random_letter_case("Access-Control-Allow-Credentials"): "true",
                _in_random_letter_case(f"Access-Control-{uuid4()}"): str(uuid4()),
            },
        )

    register_exception_handlers(app_with_one_origin)

    response = TestClient(app_with_one_origin).get(path, headers={"Origin": f"https://{uuid4()}.example"})

    assert response.headers.get(other_header_name) == other_header_value
    assert [name for name in response.headers if name.lower().startswith("access-control-")] == []


def test_When_a_websocket_route_raises_an_http_exception_before_accepting__Then_the_client_is_refused_with_its_status_problem_and_headers__and_one_log_line_names_the_route_and_trace_id(
    caplog: pytest.LogCaptureFixture,
):
    expected_status_code = random_error_status_code_http_status_names()
    expected_detail = str(uuid4())
    header_name = f"X-{uuid4()}"
    header_value = str(uuid4())
    websocket_app = _app_with_a_route_leaving_its_422_to_fastapi()

    @websocket_app.websocket(_WEBSOCKET_ROUTE)
    async def refuse() -> None:
        raise HTTPException(
            status_code=expected_status_code, detail=expected_detail, headers={header_name: header_value}
        )

    register_exception_handlers(websocket_app)

    with (
        pytest.raises(WebSocketDenialResponse) as denial,  # noqa: PT011 # it has no message; the response is asserted below
        TestClient(websocket_app).websocket_connect(_WEBSOCKET_ROUTE),
    ):
        pass

    response = denial.value
    problem = ProblemDetails.model_validate(response.json())
    message = _only_handler_log_record(caplog).getMessage()

    assert response.status_code == expected_status_code
    assert problem.status == expected_status_code
    assert problem.detail == expected_detail
    assert problem.instance == _WEBSOCKET_ROUTE
    assert response.headers.get(header_name) == header_value
    assert _WEBSOCKET_ROUTE in message
    assert problem.trace_id in message


def test_Given_separate_routes_serve_one_path__When_requested_with_a_method_none_of_them_answers__Then_405_allows_every_method_of_that_path__and_none_of_a_path_that_only_looks_similar():
    id_that_is_not_a_number = str(uuid4())
    shared_path_app = _app_with_a_route_leaving_its_422_to_fastapi()
    _ = shared_path_app.get(_ROUTE_WITH_ONE_PATH_PARAMETER)(_respond_with_nothing)
    _ = shared_path_app.post(_ROUTE_WITH_ONE_PATH_PARAMETER)(_respond_with_nothing)
    _ = shared_path_app.put(_ROUTE_WITH_ONE_PATH_PARAMETER.replace("}", ":int}"))(_respond_with_nothing)
    register_exception_handlers(shared_path_app)

    response = TestClient(shared_path_app).delete(
        _ROUTE_WITH_ONE_PATH_PARAMETER.format(thing_id=id_that_is_not_a_number)
    )

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(response.headers) == ["GET", "POST"]


def test_Given_a_mount_answers_a_405__When_an_app_route_has_the_path_left_after_the_mounts_prefix__Then_the_405_allows_only_the_methods_the_mount_named():
    path_in_the_mount = f"/{uuid4()}"
    mount_prefix = f"/{uuid4()}"
    mounting_app = _app_with_a_route_leaving_its_422_to_fastapi()
    _ = mounting_app.post(path_in_the_mount)(_respond_with_nothing)
    mounted_router = APIRouter()
    _ = mounted_router.get(path_in_the_mount)(_respond_with_nothing)
    mounting_app.mount(mount_prefix, mounted_router)
    register_exception_handlers(mounting_app)

    response = TestClient(mounting_app).delete(f"{mount_prefix}{path_in_the_mount}")

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(response.headers) == ["GET"]


def test_Given_the_app_is_mounted_in_another_app__When_requested_with_a_method_no_route_of_the_path_answers__Then_405_allows_every_method_of_that_path__and_none_of_a_route_that_only_matches_the_path_with_the_mounts_prefix():
    one_segment_path = f"/{uuid4()}"
    mount_prefix = f"/{uuid4()}"
    mounted_app = _app_with_a_route_leaving_its_422_to_fastapi()
    _ = mounted_app.get(one_segment_path)(_respond_with_nothing)
    _ = mounted_app.put(one_segment_path)(_respond_with_nothing)
    _ = mounted_app.post("/{first_segment}/{second_segment}")(_respond_with_nothing)
    register_exception_handlers(mounted_app)
    outer_app = FastAPI()
    outer_app.mount(mount_prefix, mounted_app)

    response = TestClient(outer_app).delete(f"{mount_prefix}{one_segment_path}")

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(response.headers) == ["GET", "PUT"]


def test_When_a_websocket_route_raises_a_405_before_accepting__Then_the_refusal_sends_the_allow_header_it_was_raised_with():
    expected_method = random.choice(("GET", "POST", "PUT"))
    websocket_app = _app_with_a_route_leaving_its_422_to_fastapi()

    @websocket_app.websocket(_WEBSOCKET_ROUTE)
    async def refuse() -> None:
        raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": expected_method})

    register_exception_handlers(websocket_app)

    with (
        pytest.raises(WebSocketDenialResponse) as denial,  # noqa: PT011 # it has no message; the response is asserted below
        TestClient(websocket_app).websocket_connect(_WEBSOCKET_ROUTE),
    ):
        pass

    assert denial.value.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(denial.value.headers) == [expected_method]


def test_Given_a_route_raises_a_405_itself__When_another_route_serves_the_same_path__Then_the_response_sends_the_allow_header_it_was_raised_with():
    path = f"/{uuid4()}"
    method_neither_route_answers = "PATCH"
    raising_app = _app_with_a_route_leaving_its_422_to_fastapi()

    @raising_app.get(path)
    def refuse() -> None:
        raise HTTPException(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": method_neither_route_answers}
        )

    _ = raising_app.post(path)(_respond_with_nothing)
    register_exception_handlers(raising_app)

    response = TestClient(raising_app).get(path)

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(response.headers) == [method_neither_route_answers]


def test_Given_the_app_an_included_router_and_a_nested_router_serve_one_path__When_requested_with_a_method_none_of_them_answers__Then_405_allows_every_method_of_that_path__and_none_of_the_same_path_under_another_prefix():
    path = f"{_ROUTER_PREFIX}{_NESTED_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}"
    nested_router = APIRouter()
    _ = nested_router.get(_ROUTE_WITH_ONE_PATH_PARAMETER)(_respond_with_nothing)
    outer_router = APIRouter()
    outer_router.include_router(nested_router, prefix=_NESTED_ROUTER_PREFIX)
    _ = outer_router.post(f"{_NESTED_ROUTER_PREFIX}{_ROUTE_WITH_ONE_PATH_PARAMETER}")(_respond_with_nothing)
    router_under_another_prefix = APIRouter()
    _ = router_under_another_prefix.patch(_ROUTE_WITH_ONE_PATH_PARAMETER)(_respond_with_nothing)
    including_app = _app_with_a_route_leaving_its_422_to_fastapi()
    including_app.include_router(outer_router, prefix=_ROUTER_PREFIX)
    including_app.include_router(router_under_another_prefix, prefix=_ROUTER_PREFIX)
    _ = including_app.put(path)(_respond_with_nothing)
    register_exception_handlers(including_app)

    response = TestClient(including_app).delete(path.format(thing_id=uuid4()))

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
    assert _allowed_methods(response.headers) == ["GET", "POST", "PUT"]
