import json
import logging
import re
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from http import HTTPStatus
from typing import Any
from typing import get_args
from urllib.parse import quote

import structlog
from fastapi import FastAPI
from fastapi import Request
from fastapi import WebSocket
from fastapi import params
from fastapi import status
from fastapi.dependencies.models import Dependant  # 'dependant' is FastAPI's term  # spellchecker:disable-line
from fastapi.dependencies.utils import get_flat_params
from fastapi.dependencies.utils import get_validation_alias
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from fastapi.routing import RouteContext
from fastapi.routing import iter_route_contexts
from fastapi.utils import is_body_allowed_for_status_code
from pydantic import MISSING
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import JsonValue
from pydantic.fields import FieldInfo
from pydantic.json_schema import JsonDict
from pydantic_core import ErrorDetails
from starlette.convertors import StringConvertor
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.routing import Match
from starlette.routing import compile_path
from uuid_utils import uuid7

from .camel_case_model import CamelCaseModel
from .openapi_schema_simplifier import collapse_nullable_anyof

logger = logging.getLogger(__name__)


LOWEST_STATUS_CODE = 100
HIGHEST_STATUS_CODE = 599
_HTTP_STATUS_SCHEMA: dict[str, JsonValue] = {
    "format": "int32",
    "minimum": LOWEST_STATUS_CODE,
    "maximum": HIGHEST_STATUS_CODE,
}


PROBLEM_JSON_MEDIA_TYPE = "application/problem+json"
EXAMPLE_TRACE_ID = "0193b5e2-4c1f-7a8d-9e3b-2f6c8d1a5b74"
# The request the schema's examples describe is to the health check, the one route every app has.
_EXAMPLE_INSTANCE = "/api/healthcheck"
TRACE_ID_LOG_FIELD = "trace_id"


class ProblemDetails(CamelCaseModel):
    """RFC 9457 problem details describing an error response.

    Returned (as application/problem+json) for error responses so clients and codegen tools such as Kiota
    have a consistent, machine-readable error shape.
    """

    type: str = Field(
        default="about:blank", examples=["about:blank"], description="A URI reference identifying the problem type."
    )
    title: str = Field(
        examples=["Internal Server Error"], description="A short, human-readable summary of the problem."
    )
    status: int = Field(
        json_schema_extra=_HTTP_STATUS_SCHEMA, examples=[500], description="The HTTP status code for this problem."
    )
    # The vendor extension lets Kiota use this as the exception message.
    detail: str = Field(
        ...,
        json_schema_extra={"x-ms-primary-error-message": True},
        examples=["An unexpected error occurred."],
        description="A human-readable explanation specific to this occurrence of the problem.",
    )
    instance: str = Field(
        examples=[_EXAMPLE_INSTANCE],
        description="The path of the request that met this problem, without its query string.",
    )
    error_type: str = Field(examples=["ValueError"], description="The internal exception class name.")
    trace_id: str = Field(
        examples=[EXAMPLE_TRACE_ID],
        description="Identifies this occurrence in the server's logs: search them for it to find what led to the problem.",
    )


class ParameterLocation(StrEnum):
    """Where in the request a parameter is sent, spelled as OpenAPI's parameter `in` spells it."""

    QUERY = "query"
    PATH = "path"
    HEADER = "header"
    COOKIE = "cookie"


# The validation issue the schema's examples describe: the one every app's health check answers when its prependV query
# parameter isn't a boolean.
_EXAMPLE_ISSUE_DETAIL = "Input should be a valid boolean, unable to interpret input"
_EXAMPLE_ISSUE_CODE = "bool_parsing"
_EXAMPLE_ISSUE_PARAMETER = "prependV"
_EXAMPLE_ISSUE_LOCATION = ParameterLocation.QUERY


class ValidationIssue(CamelCaseModel):
    """One reason a request failed validation, and where in the request it is."""

    detail: str = Field(
        description="What is wrong with the value, in words a person can act on.",
        examples=[_EXAMPLE_ISSUE_DETAIL],
    )
    code: str = Field(
        description="A machine-readable reason for the issue, from Pydantic's error types; more may be added.",
        examples=[_EXAMPLE_ISSUE_CODE],
    )
    pointer: str | MISSING = Field(
        default=MISSING,
        description=(
            "Where the invalid value is in the JSON request body, as a JSON Pointer (RFC 6901) in URI fragment form; "
            "`#` is the whole body. Present only for an issue in the body."
        ),
        examples=["#/items/2"],
    )
    parameter: str | MISSING = Field(
        default=MISSING,
        description="The name of the invalid query, path, header or cookie parameter. Present only with `in`.",
        examples=[_EXAMPLE_ISSUE_PARAMETER],
    )
    location: ParameterLocation | MISSING = Field(
        default=MISSING,
        alias="in",
        description="Where the invalid parameter is sent, spelled as OpenAPI's parameter `in`. Present only with `parameter`.",
        examples=[_EXAMPLE_ISSUE_LOCATION],
    )


def _add_validation_problem_example(schema: JsonDict) -> None:
    """Give the schema an example of what the validation handler sends, built the way the handler builds it.

    The example sits on the schema rather than on each operation's 422, so it describes the type without claiming every
    route can fail the way it shows; Swagger still builds each operation's 422 sample from it, instead of from
    ProblemDetails' field examples, which describe a 500.
    """
    issues = [
        ValidationIssue(
            detail=_EXAMPLE_ISSUE_DETAIL,
            code=_EXAMPLE_ISSUE_CODE,
            parameter=_EXAMPLE_ISSUE_PARAMETER,
            location=_EXAMPLE_ISSUE_LOCATION,
        )
    ]
    problem = ProblemDetails(
        title=VALIDATION_PROBLEM_TITLE,
        status=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=_validation_summary(issues),
        instance=_EXAMPLE_INSTANCE,
        error_type=RequestValidationError.__name__,
        trace_id=EXAMPLE_TRACE_ID,
    )
    schema["examples"] = [_with_validation_issues(problem, issues).model_dump(mode="json", by_alias=True)]


class ValidationProblemDetails(ProblemDetails):
    """RFC 9457 problem details for a request that failed validation, listing each invalid value."""

    model_config = ConfigDict(json_schema_extra=_add_validation_problem_example)

    errors: list[ValidationIssue] = Field(
        description=(
            "Each invalid value in the request. Empty when the route itself rejected the request rather than "
            "its validation finding an invalid value."
        )
    )


def should_show_error_details() -> bool:
    return True  # pragma: no cover # TODO: implement and test the ability to specify via config, CLI, and envvar whether to show error details, and set the default to False


def _short(msg: str, max_len: int = 2000) -> str:
    return msg if len(msg) <= max_len else msg[:max_len] + "...(truncated)"


def _short_single_line(msg: str, max_len: int = 2000) -> str:
    escaped = ""
    for char in msg:
        if char.isprintable():
            piece = char
        else:
            piece = char.encode("unicode_escape").decode("ascii")
        if len(escaped) + len(piece) > max_len:
            return escaped + "...(truncated)"
        escaped += piece
    return escaped


_ENTRY_ROOT_PATH_STATE_FIELD = "root_path_on_entry"


def _methods_of_the_requested_path(*, app: FastAPI, request: Request | WebSocket) -> set[str]:
    if isinstance(request, WebSocket):
        return set()
    # Routes leave root_path out of the path they match, and a mount inside this app adds its prefix to it. The scope's
    # app_root_path doesn't undo that when this app is itself mounted: it belongs to the outermost app.
    scope = {**request.scope, "root_path": getattr(request.state, _ENTRY_ROOT_PATH_STATE_FIELD)}
    methods: set[str] = set()
    for route_context in iter_route_contexts(app.routes):
        match, _ = route_context.matches(scope)
        if match is Match.FULL:  # this route or mount took the request, so it chose the Allow of the 405 it raised
            return set()
        if match is Match.PARTIAL:  # the route serves the path, but not with the request's method
            assert route_context.methods is not None, f"Expected route {route_context.path} to have methods"
            methods |= route_context.methods
    return methods


# starlette annotates HTTPException.detail as str, but FastAPI's subclass widens it to Any, so a route can raise one
# carrying a dict or list. RFC 9457 requires detail to be a string, and JSON keeps such a payload readable where str()
# would give a Python repr.
def _detail_as_text(detail: object) -> str:
    if isinstance(detail, str):
        return detail
    # the route's status matters more than how its detail reads, so a detail that can't be encoded must not raise
    try:
        # without an encoder of its own, an exception would lose its message and become {}
        return json.dumps(jsonable_encoder(detail, custom_encoder={Exception: str}), ensure_ascii=False)
    except Exception:  # noqa: BLE001 # what the encoder raises depends on the detail, from AssertionError to RecursionError
        try:
            return repr(detail)
        except Exception:  # noqa: BLE001 # repr runs the detail's own code, which can raise anything too
            return f"<{type(detail).__name__} that could not be encoded>"


@dataclass(frozen=True, kw_only=True)
class _Occurrence:
    trace_id: str
    method: str
    path: str


def _occurrence_of(request: Request | WebSocket) -> _Occurrence:
    if isinstance(request, WebSocket):
        # _bind_trace_id only runs for HTTP requests, so a WebSocket has no trace ID yet
        # TODO: give a WebSocket its trace ID before routing, so the lines its route logs carry it too
        return _Occurrence(trace_id=str(uuid7()), method="WebSocket", path=request.url.path)
    trace_id = getattr(request.state, TRACE_ID_LOG_FIELD)
    assert isinstance(trace_id, str), f"Expected the request's trace ID to be a string, got {type(trace_id)}"
    return _Occurrence(trace_id=trace_id, method=request.method, path=request.url.path)


async def _bind_trace_id(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Give the request a trace ID that every log line it writes carries, and that its problem details report.

    The ID is bound to structlog's context for the rest of the request, so `trace_id` lands on each log line
    and searching the logs for it finds everything the request did. It is also stored on `request.state`,
    where the exception handlers read it: Starlette runs the catch-all 500 handler outside user middleware,
    after this binding has ended, but the request's state outlives it.

    The root path is stored there too, because this runs before routing, which can change it.
    """
    trace_id = str(uuid7())
    setattr(request.state, TRACE_ID_LOG_FIELD, trace_id)
    setattr(request.state, _ENTRY_ROOT_PATH_STATE_FIELD, request.scope.get("root_path", ""))
    with structlog.contextvars.bound_contextvars(**{TRACE_ID_LOG_FIELD: trace_id}):
        return await call_next(request)


class NotAStatusCodeError(ValueError):
    def __init__(self, status_code: int) -> None:
        super().__init__(
            f"{status_code} is not an HTTP status code: they range from {LOWEST_STATUS_CODE} to {HIGHEST_STATUS_CODE}"
        )


UNNAMED_STATUS_PROBLEM_TITLE = "HTTP Error"
VALIDATION_PROBLEM_TITLE = "Validation Error"


def problem_title(status_code: int) -> str:
    """Title a problem with its HTTP status phrase, as RFC 9457 suggests for a problem whose type is about:blank.

    A status code HTTPStatus has no phrase for (a route may raise any code, such as 499) gets a generic title instead.
    A code outside 100-599 is no status code at all, so it raises: a typo such as 4040 in problem_response() fails
    when the app is imported rather than documenting a response no server can send. The phrase is the running Python's: 3.13 moved 413, 414, 416 and 422 to RFC 9110's wording ("Unprocessable
    Content" rather than 3.12's "Unprocessable Entity"), so those titles change with a Python upgrade. RFC 9457 tells
    clients not to parse a title, so nothing pins the older wording. The handlers and the problem examples documented in the OpenAPI schema both title problems through this, so
    the documented examples state the same title as the responses routes actually send.
    """
    if status_code < LOWEST_STATUS_CODE:
        raise NotAStatusCodeError(status_code)
    if status_code > HIGHEST_STATUS_CODE:
        raise NotAStatusCodeError(status_code)
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return UNNAMED_STATUS_PROBLEM_TITLE


def _problem(*, title: str, status_code: int, detail: str, occurrence: _Occurrence, exc_type: str) -> ProblemDetails:
    return ProblemDetails(
        title=title,
        status=status_code,
        detail=detail,
        instance=occurrence.path,
        error_type=exc_type,
        trace_id=occurrence.trace_id,
    )


def _with_validation_issues(problem: ProblemDetails, issues: list[ValidationIssue]) -> ValidationProblemDetails:
    return ValidationProblemDetails.model_validate({**problem.model_dump(), "errors": issues})


def problem_model_for(status_code: int) -> type[ProblemDetails]:
    """Pick the schema a problem with this status follows.

    A 422 always lists its validation issues, even when it has none to list (one a route raises itself), so
    clients can read `errors` without first checking that it is there.
    """
    if status_code == status.HTTP_422_UNPROCESSABLE_CONTENT:
        return ValidationProblemDetails
    return ProblemDetails


def listing_its_validation_issues(problem: ProblemDetails) -> ProblemDetails:
    if problem_model_for(problem.status) is ValidationProblemDetails:
        return _with_validation_issues(problem, [])
    return problem


WHOLE_BODY_POINTER = "#"
WHOLE_BODY_LOCATION_LABEL = "request body"


def _body_pointer(error: ErrorDetails) -> str:
    """Locate a body validation error as a JSON Pointer (RFC 6901) in URI fragment form, such as `#/items/2`.

    After "body", FastAPI's `loc` is the path to the value: field names under the camelCase names the client
    sent, and list indexes. A missing body has no path, so the pointer is `#`, the whole body. So is unparsable
    JSON (Pydantic's `json_invalid`), whose `loc` carries a character offset into the text instead of a path.
    """
    if error["type"] == "json_invalid":
        return WHOLE_BODY_POINTER
    return WHOLE_BODY_POINTER + "".join(f"/{_pointer_token(part)}" for part in error["loc"][1:])


# RFC 3986 lets a URI fragment hold these unencoded besides the unreserved characters (which quote() never encodes).
# "/" is left out: inside a token it is part of a key, so RFC 6901 has already escaped it as ~1.
_URI_FRAGMENT_SAFE_CHARACTERS = "!$&'()*+,;=:@?"


def _pointer_token(part: int | str) -> str:
    """Write one step of a body path as a JSON Pointer reference token in URI fragment form.

    RFC 6901 escapes "~" as ~0 and "/" as ~1 (in that order, so an escaped "/" isn't read back as "~" then "1"),
    so a key holding either is one step rather than several; the URI fragment then percent-encodes what it can't
    hold, such as a space. Field names and list indexes come through unchanged.
    """
    escaped = str(part).replace("~", "~0").replace("/", "~1")
    return quote(escaped, safe=_URI_FRAGMENT_SAFE_CHARACTERS)


def _validation_issue(error: ErrorDetails) -> ValidationIssue:
    """Describe one of FastAPI's request validation errors by where it is in the request.

    FastAPI locates an error with a `loc` whose first element says which part of the request it is in: "body"
    for the JSON body, else the parameter's OpenAPI `in` (query, path, header or cookie), followed by the
    parameter's name as the client sent it.
    """
    location = error["loc"][0]
    if location == "body":
        return ValidationIssue(detail=error["msg"], code=error["type"], pointer=_body_pointer(error))
    return ValidationIssue(
        detail=error["msg"], code=error["type"], parameter=str(error["loc"][1]), location=ParameterLocation(location)
    )


def _validation_summary(issues: list[ValidationIssue]) -> str:
    """Summarize a failed validation in one line: where the first problem is, what it is, and how many more follow.

    Kiota surfaces a problem's `detail` as the exception message, so this is the line a UI shows the user; the
    full list is in `errors`. A body issue is located by its pointer without the leading "#/" (`items/2`), a
    parameter by its name.
    """
    first_issue = issues[0]
    if first_issue.pointer is MISSING:
        first_location = first_issue.parameter
    elif first_issue.pointer == WHOLE_BODY_POINTER:
        first_location = WHOLE_BODY_LOCATION_LABEL
    else:
        first_location = first_issue.pointer.removeprefix(f"{WHOLE_BODY_POINTER}/")
    summary = f"{first_location}: {first_issue.detail}"
    further_issue_count = len(issues) - 1
    if further_issue_count > 0:
        summary += f" (and {further_issue_count} more)"
    return summary


# An exception can carry these when its headers come from another response, such as an upstream server's. They hold only
# for that response (a client told that the problem is gzipped can't read it), and uvicorn sends its own Date and Server.
_HEADERS_THAT_ONLY_HOLD_FOR_ANOTHER_RESPONSE = frozenset(
    {
        "connection",
        "content-digest",
        "content-disposition",
        "content-encoding",
        "content-language",
        "content-length",
        # not content-location, which RFC 9110 has a 304 send
        "content-md5",
        "content-type",
        "date",
        "digest",
        "keep-alive",
        "repr-digest",
        "server",
        "trailer",
        "transfer-encoding",
    }
)

# What RFC 9110 allows in a header, limited to what Starlette can encode (latin-1). uvicorn breaks off the whole response
# over a header that isn't allowed, so the client would lose the problem too.
_SENDABLE_HEADER_NAME = re.compile(r"[-!#$%&'*+.^_`|~0-9A-Za-z]+")
_SENDABLE_HEADER_VALUE = re.compile(r"(?![\t ])[\t -~\x80-\xff]*(?<![\t ])")


def _can_be_sent(*, name: object, value: object) -> bool:
    for text, sendable in ((name, _SENDABLE_HEADER_NAME), (value, _SENDABLE_HEADER_VALUE)):
        if not isinstance(text, str):
            return False
        if sendable.fullmatch(text) is None:
            return False
    return True


def _add_exception_headers(headers: Mapping[str, str], *, response: Response, log_prefix: str) -> None:
    for name, value in headers.items():
        if not _can_be_sent(name=name, value=value):
            # the value could be a secret, such as a malformed cookie, so only the name is logged
            logger.warning(
                f"{log_prefix} left out a header whose name or value HTTP doesn't allow: {_short_single_line(repr(name))}"
            )
            continue
        name_in_lower_case = name.lower()
        if name_in_lower_case.startswith("access-control-"):
            continue  # only the app's own CORS setup decides which origins can read a response
        if name_in_lower_case in _HEADERS_THAT_ONLY_HOLD_FOR_ANOTHER_RESPONSE:
            continue
        response.headers.append(name, value)


class ExceptionHandler:
    def __init__(self, app: FastAPI):
        super().__init__()
        self._app = app
        generator: CORSMiddleware | None = None
        for m in app.user_middleware:
            assert isinstance(m.cls, type), f"Expected middleware class to be a type, got {type(m.cls)}"
            if issubclass(m.cls, CORSMiddleware):
                generator = CORSMiddleware(
                    app,
                    **m.kwargs,  # pyrefly: ignore[bad-argument-type] # pyrefly doesn't like kwargs, but we're just passing them through to Starlette
                )
            else:
                continue  # pragma: no cover # not worth testing a longer list right now

        if generator is None:
            raise NotImplementedError("CORS Middleware not found, cannot set CORS headers on exception responses")

        # TODO: consider if more dynamic headers would need to be used for some complex CORS setups
        self._cors_headers = generator.simple_headers

    def handle_http_exception(self, request: Request | WebSocket, exc: Exception) -> Response:
        assert isinstance(exc, HTTPException), f"Expected HTTPException, got {type(exc)}"
        occurrence = _occurrence_of(request)
        detail = _detail_as_text(exc.detail)
        message = f"{exc.__class__.__name__} on {occurrence.method} {occurrence.path} [urn:uuid:{occurrence.trace_id}]"
        # A 4xx is an expected client-facing outcome: the status and detail say everything a traceback would, and a
        # client retrying one every few seconds would otherwise fill the rotated log files with identical tracebacks.
        if exc.status_code < status.HTTP_500_INTERNAL_SERVER_ERROR:
            cause = ""
            if exc.__cause__ is not None:
                # FastAPI raises a 400 "error parsing the body" from whatever failed while reading the request body,
                # except invalid JSON (that becomes a 422 RequestValidationError); the repr keeps the root cause on
                # the same line instead of logging a traceback for every such request
                cause = f" (caused by {_short_single_line(repr(exc.__cause__))})"
            logger.warning(f"{message} {exc.status_code}: {_short_single_line(detail)}{cause}")
        else:
            logger.warning(message, exc_info=exc)
        problem = _problem(
            title=problem_title(exc.status_code),
            status_code=exc.status_code,
            detail=detail,
            occurrence=occurrence,
            exc_type=exc.__class__.__name__,
        )
        if is_body_allowed_for_status_code(exc.status_code):
            response = self._json_response(listing_its_validation_issues(problem))
        else:
            response = Response(status_code=exc.status_code, headers=self._cors_headers)
        if exc.headers is not None:
            _add_exception_headers(exc.headers, response=response, log_prefix=message)
        if exc.status_code == status.HTTP_405_METHOD_NOT_ALLOWED:
            # Starlette names the methods of only the first route that serves the path. The set is empty when the
            # exception came from inside a route or mount instead, and then the Allow it was raised with stays.
            methods = _methods_of_the_requested_path(app=self._app, request=request)
            if len(methods) > 0:
                response.headers["Allow"] = ", ".join(sorted(methods))
        return response

    def register(self):
        self._app.add_exception_handler(HTTPException, self.handle_http_exception)
        self._app.add_exception_handler(RequestValidationError, self.handle_validation_exception)
        self._app.add_exception_handler(Exception, self.handle_unhandled_exception)

    def _json_response(self, problem: ProblemDetails) -> Response:
        content = json.dumps(problem.model_dump(by_alias=True, mode="json"), ensure_ascii=False)
        return Response(
            status_code=problem.status,
            # UTF-8 can't encode a lone surrogate; backslashreplace writes it as \ud800, which is also its JSON escape
            content=content.encode("utf-8", errors="backslashreplace"),
            media_type=PROBLEM_JSON_MEDIA_TYPE,
            headers=self._cors_headers,
        )

    def handle_validation_exception(self, request: Request, exc: Exception) -> Response:
        assert isinstance(exc, RequestValidationError), f"Expected RequestValidationError, got {type(exc)}"
        occurrence = _occurrence_of(request)
        message = f"{exc.__class__.__name__} on {occurrence.method} {occurrence.path} [urn:uuid:{occurrence.trace_id}]"
        logger.warning(f"{message} {status.HTTP_422_UNPROCESSABLE_CONTENT}: {_short_single_line(str(exc))}")
        validation_issues = [_validation_issue(error) for error in exc.errors()]
        problem = _problem(
            title=VALIDATION_PROBLEM_TITLE,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=_validation_summary(validation_issues),
            occurrence=occurrence,
            exc_type=exc.__class__.__name__,
        )
        return self._json_response(_with_validation_issues(problem, validation_issues))

    def handle_unhandled_exception(self, request: Request, exc: Exception) -> Response:
        occurrence = _occurrence_of(request)
        logger.error(
            f"Unhandled {exc.__class__.__name__} on {occurrence.method} {occurrence.path} [urn:uuid:{occurrence.trace_id}]",
            exc_info=exc,
        )

        msg = _short(str(exc)) if should_show_error_details() else "An unexpected error occurred."
        problem = _problem(
            title=problem_title(status.HTTP_500_INTERNAL_SERVER_ERROR),
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=msg,
            occurrence=occurrence,
            exc_type=exc.__class__.__name__,
        )
        return self._json_response(problem)


_COMPONENT_REF_TEMPLATE = "#/components/schemas/{model}"


def component_ref(model: type[BaseModel]) -> str:
    return _COMPONENT_REF_TEMPLATE.format(model=model.__name__)


def _schema_ref(model: type[BaseModel]) -> dict[str, JsonValue]:
    return {"$ref": component_ref(model)}


def _add_problem_schemas(schemas: dict[str, dict[str, JsonValue]]) -> None:
    _ = schemas.setdefault(
        ProblemDetails.__name__, ProblemDetails.model_json_schema(ref_template=_COMPONENT_REF_TEMPLATE)
    )
    validation_problem_schema = ValidationProblemDetails.model_json_schema(ref_template=_COMPONENT_REF_TEMPLATE)
    for name, definition in validation_problem_schema.pop("$defs").items():
        _ = schemas.setdefault(name, definition)
    _ = schemas.setdefault(ValidationProblemDetails.__name__, validation_problem_schema)


def _documents_problem_json(response: dict[str, JsonValue]) -> bool:
    """Whether an operation's response is already documented as problem details.

    FastAPI documents the 422 it generates as application/json. A 422 a route declares with problem_response() is
    already application/problem+json, with the route's own description and examples, which replacing it would lose.
    A 422 a route declares with no content (just a description) documents no body at all, so FastAPI adds none.
    """
    content = response.get("content")
    if not isinstance(content, dict):
        return False
    if PROBLEM_JSON_MEDIA_TYPE in content:
        return True
    return False


def _document_unprocessable_content(responses: dict[str, JsonValue], *, can_answer_unprocessable_content: bool) -> None:
    """Document the 422 an operation can answer with, or drop the one FastAPI generated for an operation that can't.

    FastAPI adds a 422 to every operation that validates its input, unless the route declares its own. Kept, the 422's
    content is replaced with the ValidationProblemDetails the validation handler actually sends, while the rest of a
    422 the route declares (its description, say) stays as declared; a 422 the route declares with problem_response()
    already documents problem details, with its own description and examples, so it stays as is.
    """
    unprocessable_content = str(status.HTTP_422_UNPROCESSABLE_CONTENT)
    if unprocessable_content not in responses:
        return
    if not can_answer_unprocessable_content:
        del responses[unprocessable_content]
        return
    response = responses[unprocessable_content]
    assert isinstance(response, dict), f"Expected the response object to be a dict, got {type(response)}"
    if _documents_problem_json(response):
        return
    response["content"] = {PROBLEM_JSON_MEDIA_TYPE: {"schema": _schema_ref(ValidationProblemDetails)}}


def _document_error_responses(responses: dict[str, JsonValue], *, can_answer_unprocessable_content: bool) -> None:
    """Document the problem details an operation can answer with, beyond the responses its route declares.

    Every operation can also fail with a 500, and Kiota wants a `default` catch-all; no route declares either, so both
    are added.
    """
    _document_unprocessable_content(responses, can_answer_unprocessable_content=can_answer_unprocessable_content)
    _ = responses.setdefault(
        str(status.HTTP_500_INTERNAL_SERVER_ERROR),
        {
            "description": "Internal Server Error",
            "content": {PROBLEM_JSON_MEDIA_TYPE: {"schema": _schema_ref(ProblemDetails)}},
        },
    )
    _ = responses.setdefault(
        "default",
        {"description": "Error", "content": {PROBLEM_JSON_MEDIA_TYPE: {"schema": _schema_ref(ProblemDetails)}}},
    )


def _path_parameter_cannot_fail(field_info: params.Path, *, name: str, path_convertors: Mapping[str, object]) -> bool:
    """Whether a path parameter is valid whatever the matched path segment holds.

    A path parameter is always present once the route matches, and validating it as a plain `str` can't fail, as long
    as the route's path leaves it to the default string converter: any other converter (`{thing_id:int}`) hands
    validation an int, float or UUID, which a `str` field rejects. `name` is the one FastAPI reads the value under (its
    validation alias, else its alias); a name that matches no segment of the path is never supplied, so it fails.
    """
    if field_info.annotation is not str:
        return False
    if name not in path_convertors:
        return False
    if isinstance(path_convertors[name], StringConvertor):
        return True
    return False


def _parameter_outside_the_path_cannot_fail(field_info: FieldInfo) -> bool:
    """Whether a parameter read from the query string, a header or a cookie is valid whatever is sent.

    It fails when it is required and left out, so only an optional one validated as `str` or `str | None` can't fail:
    left out, it takes its default.
    """
    if field_info.is_required():
        return False
    if field_info.annotation is str:
        return True
    if field_info.annotation == str | None:
        return True
    return False


def _takes_a_parameter_model(
    route_dependency: Dependant,  # 'dependant' is FastAPI's term  # spellchecker:disable-line
) -> bool:
    """Whether a route or any of its dependencies reads a query, header or cookie parameter model.

    This reads each dependency's own parameters, before get_flat_params() swaps a model for its fields: a model with
    no fields leaves nothing behind once swapped.
    """
    to_visit = [route_dependency]
    while len(to_visit) > 0:
        current = to_visit.pop()
        for field in [*current.query_params, *current.header_params, *current.cookie_params]:
            if _names_a_model(field.field_info.annotation):
                return True
        to_visit.extend(current.dependencies)
    return False


def _names_a_model(annotation: object) -> bool:
    """Whether an annotation is a pydantic model or holds one, as `Model | None` does.

    FastAPI unwraps `Model | None` before swapping the model for its fields, so a model anywhere in the annotation
    counts.
    """
    if isinstance(annotation, type):
        if issubclass(annotation, BaseModel):
            return True
        return False
    for argument in get_args(annotation):
        if _names_a_model(argument):
            return True
    return False


# TODO: if inferring this keeps missing ways an input can fail, fall back to an explicit opt-out instead: a route marks
# itself through openapi_extra (e.g. {"x-no-validation-error": True}), which FastAPI merges into the generated
# operation, and custom_openapi() drops the marker and the 422 for marked operations only. That would replace this
# inference and its reliance on FastAPI internals (iter_route_contexts, get_flat_params, get_validation_alias, the
# dependency tree's parameter lists, and Starlette's compile_path).
def _inputs_cannot_fail_validation(route_context: RouteContext) -> bool:
    """Whether every value a route validates, including its dependencies' parameters, is valid whatever is sent.

    A request body can always fail, if only by being malformed JSON. A path parameter can't fail when it is a plain
    `str` its route's path doesn't convert, and a parameter from elsewhere in the request only when it is an optional
    plain string. Any constraint or validator attached through `Annotated` (a length limit, a pattern, an
    AfterValidator) lands in the field's metadata and can fail, even one that leaves the parameter's OpenAPI schema a
    plain string, which is why this reads the route's dependency tree rather than the generated schema.

    A parameter model (`Annotated[Filters, Query()]`, or `Filters | None`) keeps the 422 whatever its fields:
    get_flat_params() swaps every model for the model's own fields, which drops the model-level rules that can reject
    input its fields don't show (`extra="forbid"`, a model validator), so models are looked for before that swap.
    TODO: a model of only optional plain-string fields with no model-level rules can't fail either, yet keeps its 422.
    Telling it apart means checking every rule a model can carry, so keeping the 422 for every model is the
    conservative choice until such a model is common enough to be worth that.
    """
    if route_context.body_field is not None:
        return False
    path = route_context.path
    assert path is not None, f"Expected APIRoute {route_context.name} to have a path"
    _, _, path_convertors = compile_path(path)
    if _takes_a_parameter_model(route_context.dependant):  # 'dependant' is FastAPI's term  # spellchecker:disable-line
        return False
    for field in get_flat_params(route_context.dependant):  # 'dependant' is FastAPI's term  # spellchecker:disable-line
        field_info = field.field_info
        if len(field_info.metadata) > 0:
            return False
        if isinstance(field_info, params.Path):
            if not _path_parameter_cannot_fail(
                field_info, name=get_validation_alias(field), path_convertors=path_convertors
            ):
                return False
        elif not _parameter_outside_the_path_cannot_fail(field_info):
            return False
    return True


type PathTemplate = str
type LowercaseHttpMethod = str
type OperationKey = tuple[PathTemplate, LowercaseHttpMethod]


def _operations_never_answering_unprocessable_content(app: FastAPI) -> set[OperationKey]:
    """Find the operations whose 422 FastAPI generated, but whose inputs can never fail validation.

    A route that declares its own 422 is left out even when its inputs can't fail: it raises that 422 itself, after
    checking its input on its own.

    `app.routes` holds a single entry for each router passed to include_router(), so the routes are read through
    iter_route_contexts(), which expands each router into its routes with their prefixed paths, as get_openapi() does.
    Each route's responses and dependencies are read from its context too, since the context adds those passed to
    include_router() to the route's own.
    """
    operations: set[OperationKey] = set()
    for route_context in iter_route_contexts(app.routes):
        if not isinstance(route_context.original_route, APIRoute):
            continue
        if status.HTTP_422_UNPROCESSABLE_CONTENT in route_context.responses:
            continue
        if str(status.HTTP_422_UNPROCESSABLE_CONTENT) in route_context.responses:
            continue
        if _inputs_cannot_fail_validation(route_context):
            path_format = route_context.path_format
            assert path_format is not None, f"Expected APIRoute {route_context.name} to have a path"
            methods = route_context.methods
            # Starlette's Route allows methods to be None, but APIRoute defaults it to GET
            assert methods is not None, f"Expected APIRoute {path_format} to have its methods set"
            for method in methods:
                operations.add((path_format, method.lower()))
    return operations


def custom_openapi(app: FastAPI) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # this wraps FastAPI's get_openapi(), which is annotated as returning dict[str, Any]
    """Modify the OpenAPI schema to be more explicit about the generic errors that any route can throw.

    This helps with codegen tools such as Kiota.

    An operation whose inputs can never fail validation (no body, path parameters that are plain strings left to the
    default path converter, and only optional plain-string parameters elsewhere) documents no 422, since it never sends
    one. A route that checks its input itself and raises a 422 declares that response with problem_response(), which
    keeps it documented.
    """
    if app.openapi_schema is not None:  # don't regenerate the schema on subsequent API calls if it's already been done
        return app.openapi_schema
    oas = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
        description=app.description,
        tags=app.openapi_tags,
        servers=app.servers,
    )

    # get_openapi() is annotated as returning dict[str, Any], so every value walked out of it is an implicit
    # Any. These annotations state the shape the OpenAPI spec guarantees, which is the only way to keep the
    # rest of this function type-checked.
    schemas: dict[str, dict[str, JsonValue]] = oas.setdefault("components", {}).setdefault("schemas", {})
    _add_problem_schemas(schemas)
    # FastAPI documents each 422 a route doesn't declare itself with these; each such 422 is redocumented as
    # ValidationProblemDetails (what the validation handler sends), leaving them unreferenced. FastAPI generates them
    # whenever any route validates input without declaring its own 422, and every app has one, the health check's
    # query parameter, so they are always present here even when other routes declare their own 422.
    del schemas["HTTPValidationError"]
    del schemas["ValidationError"]

    operations_never_answering_unprocessable_content = _operations_never_answering_unprocessable_content(app)
    paths: dict[PathTemplate, dict[str, dict[str, JsonValue]]] = oas.get("paths", {})
    for path, methods in paths.items():
        for method, op in list(methods.items()):
            if method not in ("get", "put", "post", "delete", "options", "head", "patch", "trace"):
                continue  # pragma: no cover # Most schemas we create will only have those types of methods, so this line will never be hit.  But there are others that are possible (it seems), such as summary/description/servers
            assert "responses" in op, (
                f"Expected FastAPI to have generated a responses object for the {method} operation"
            )
            responses = op["responses"]
            assert isinstance(responses, dict), f"Expected the responses object to be a dict, got {type(responses)}"
            _document_error_responses(
                responses,
                can_answer_unprocessable_content=(path, method) not in operations_never_answering_unprocessable_content,
            )

    collapse_nullable_anyof(oas)

    app.openapi_schema = oas
    return oas


def register_exception_handlers(app: FastAPI) -> None:
    handler = ExceptionHandler(app)
    handler.register()
    app.add_middleware(BaseHTTPMiddleware, dispatch=_bind_trace_id)
    app.openapi = partial(custom_openapi, app)  # pyrefly: ignore[method-assign] # replacing app.openapi is how FastAPI documents installing a custom schema generator
