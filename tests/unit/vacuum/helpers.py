import json
import subprocess
from functools import cache
from pathlib import Path
from typing import Any
from typing import NamedTuple

import pytest
from faker import Faker
from jinja2 import Environment

from extensions.context import ContextUpdater

_TEMPLATE_CONFIG_DIR = Path(__file__).resolve().parents[3] / "template" / ".config"

# The baseline's one resource. Its name and its parameter's name are arbitrary: any plural kebab-case resource with a
# snake_case, resource-qualified id passes the naming rules. Fixed only because no generator reliably produces names
# that do.
COLLECTION_PATH = "/devices"
ITEM_PATH_PARAMETER = "device_id"
ITEM_PATH = f"{COLLECTION_PATH}/{{{ITEM_PATH_PARAMETER}}}"

type SpecPath = tuple[str | int, ...]  # keys, and indexes into arrays


def _pinned_vacuum_version() -> str:
    # The same version the rendered project's vacuum-openapi pre-commit hook installs.
    version = ContextUpdater(Environment(autoescape=True)).hook({})["vacuum_openapi_version"]
    assert isinstance(version, str)
    return version


@cache
def _vacuum_binary() -> str:
    # `npx` checks the registry on every call (seconds each); resolving the installed binary once per session and
    # calling it directly makes each lint take a fraction of a second.
    completed = subprocess.run(  # noqa: S603 # fixed npx command; only the version varies, and it comes from this repository's own extensions/context.py
        ["npx", "-y", "-p", f"@quobix/vacuum@{_pinned_vacuum_version()}", "which", "vacuum"],  # noqa: S607 # npx is resolved from PATH like every other Node tool in this devcontainer
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


class Finding(NamedTuple):
    rule_id: str
    path: SpecPath


def _random_semver(faker: Faker) -> str:
    return f"{faker.random_int(0, 99)}.{faker.random_int(0, 99)}.{faker.random_int(0, 99)}"


def _body(faker: Faker, *, media_type: str) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
    """Build a request body or response with a description and one media type.

    The description is there because request-body-description and response-body-description require one, the object
    schema because response-body-is-object requires one, and the example because request-body-example and
    response-body-example require one. The description's and the example's contents are arbitrary.
    """
    return {
        "description": faker.sentence(),
        "content": {media_type: {"schema": {"type": "object"}, "example": {faker.word(): faker.word()}}},
    }


def _baseline_spec(faker: Faker) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # cases mutate nested keys (spec["info"]["version"] = ...); with JsonValue each level is a union including str/list/None, so every nested assignment fails type-checking
    tag = faker.word()
    return {
        "openapi": "3.1.0",  # the version FastAPI emits
        "info": {"title": faker.sentence(), "version": _random_semver(faker), "description": faker.sentence()},
        "tags": [{"name": tag, "description": faker.sentence()}],
        "paths": {
            ITEM_PATH: {
                "get": {
                    # unique because operation-operationId-unique flags two operations that share an id
                    "operationId": faker.unique.word(),
                    "tags": [tag],
                    "parameters": [
                        {
                            "name": ITEM_PATH_PARAMETER,
                            "in": "path",
                            "required": True,  # OpenAPI requires every path parameter to be
                            "description": faker.sentence(),
                            "schema": {"type": "string"},  # string-ids requires identifiers to be strings
                        }
                    ],
                    "responses": {
                        "200": _body(faker, media_type="application/json"),
                        # path-parameter-operations-document-404 requires a 404 on a path with a parameter, and the
                        # error-response rules require it to be problem+json.
                        "404": _body(faker, media_type="application/problem+json"),
                    },
                },
            },
            COLLECTION_PATH: {
                # The request body rules need an operation that takes a body, which no-body-on-get-or-delete rules
                # out for a GET; any of POST, PUT or PATCH would do.
                "post": {
                    "operationId": faker.unique.word(),
                    "tags": [tag],
                    "requestBody": _body(faker, media_type="application/json"),
                },
            },
        },
    }


def _run_vacuum(*, spec: dict[str, Any], tmp_path: Path) -> list[Finding]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
    spec_path = tmp_path / "openapi.json"
    # vacuum locates each finding from its line and column, so a single-line document attributes every finding to
    # whichever node it maps line 1 to.
    _ = spec_path.write_text(json.dumps(spec, indent=2))
    completed = subprocess.run(  # noqa: S603 # fixed vacuum command; only the spec path varies, and it is generated by the test
        [
            _vacuum_binary(),
            "lint",
            "--no-banner",
            "--no-style",
            "--format",
            "json",
            "-f",
            str(_TEMPLATE_CONFIG_DIR / "vacuum-functions"),
            "-r",
            str(_TEMPLATE_CONFIG_DIR / "vacuum-ruleset.yaml"),
            str(spec_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return [Finding(rule_id=result["code"], path=tuple(result["path"])) for result in json.loads(completed.stdout)]


class GivenBaselineSpec:
    """Base for test classes whose cases start from a fresh _baseline_spec() in `self.spec` and lint it.

    A subclass is named for what it tests (e.g. `TestPathParamSnakeCase`); inheriting from this class states the Given.
    pytest collects only `Test`-prefixed classes, so this base never runs on its own.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path: Path, faker: Faker) -> None:
        self.tmp_path = tmp_path
        self.faker = faker
        self.spec = _baseline_spec(faker)

    def add_operationless_path(self, path: str) -> None:
        # With no operations, the only things a rule can read are the path string and its parameters' names, so
        # rules about those fire without operation-level rules (operationId, tags, responses) firing alongside them.
        self.spec["paths"][path] = {}

    @property
    def item_get_operation(self) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
        operation = self.spec["paths"][ITEM_PATH]["get"]
        assert isinstance(operation, dict)
        return operation

    @property
    def collection_post_operation(self) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
        operation = self.spec["paths"][COLLECTION_PATH]["post"]
        assert isinstance(operation, dict)
        return operation

    def json_response(self) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
        return _body(self.faker, media_type="application/json")

    def problem_json_response(self) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
        return _body(self.faker, media_type="application/problem+json")

    def add_item_get_response(self, *, code: str) -> SpecPath:
        """Add a response under `code` to the baseline item's GET, for rules that judge the status code alone.

        The response has a problem+json body, which passes the error-response rules on a 4xx or 5xx and
        response-media-type-json on any code, so only rules about the code itself can fire. Returns the response's
        path in the spec.
        """
        self.item_get_operation["responses"][code] = self.problem_json_response()
        return ("paths", ITEM_PATH, "get", "responses", code)

    def run_vacuum(self) -> list[Finding]:
        return _run_vacuum(spec=self.spec, tmp_path=self.tmp_path)

    def random_camel_case_name(self) -> str:
        return f"{self.faker.word()}{self.faker.word().capitalize()}"

    def random_snake_case_name(self) -> str:
        return f"{self.faker.word()}_{self.faker.word()}"

    def random_non_json_media_type(self) -> str:
        # No text/* media type is JSON, so any of them lies outside both application/json and application/problem+json.
        return self.faker.mime_type("text")

    def query_parameter(self, *, name: str) -> dict[str, Any]:  # pyrefly: ignore[explicit-any] # matches _baseline_spec
        # Only the name varies between cases; the description and the string type are arbitrary, present so that no
        # other rule fires.
        return {"name": name, "in": "query", "description": self.faker.sentence(), "schema": {"type": "string"}}

    def rename_item_path_parameter(self, *, new_name: str) -> str:
        """Rename the baseline item's path parameter, in its declaration and in the path template.

        Returns the item's new path.
        """
        new_path = ITEM_PATH.replace(f"{{{ITEM_PATH_PARAMETER}}}", f"{{{new_name}}}")
        path_item = self.spec["paths"].pop(ITEM_PATH)
        path_item["get"]["parameters"][0]["name"] = new_name
        self.spec["paths"][new_path] = path_item
        return new_path
