---
paths:
  - "backend/**/*.py"
  # In the template repository itself, the same sources sit under template/, where a directory or file name can carry Jinja tags and a .jinja suffix.
  - "template/*backend*/**/*.py*"
---
# FastAPI

- Use `fastapi.status` constants (e.g., `status.HTTP_204_NO_CONTENT`) instead of raw integers for status codes
- All HTTP request and response payloads must use camelCase field names in JSON. Use Pydantic's `alias_generator=to_camel` with `populate_by_name=True` on models so that Python code uses snake_case internally while the wire format uses camelCase.
- Declare a field that may be left out but is never null as `X | MISSING = MISSING` (`from pydantic import MISSING`), and check it with `is not MISSING`. Don't use `X | SkipJsonSchema[None]` for this: it hides null from the OpenAPI schema but still accepts it.
- When a route raises an `HTTPException` for a specific status code, document it in the route decorator's `responses` parameter using `fastapi.status` constants: `responses={status.HTTP_404_NOT_FOUND: {"description": "Resource not found", "content": {"application/problem+json": {"example": {"detail":"ID xyz was not found"},"schema": {"$ref": "#/components/schemas/ProblemDetails"}}}}}`. This ensures the OpenAPI schema reflects all possible responses, not just the success case.
- Do not apply the keyword-only parameter rule (`*`) to FastAPI route function parameters — FastAPI resolves them via dependency injection and the functions are never called directly from Python code, so keyword-only syntax has no effect.
- The prohibition of one-line docstrings does not apply to docstrings that become OpenAPI schema text (component-schema models and route handlers).
