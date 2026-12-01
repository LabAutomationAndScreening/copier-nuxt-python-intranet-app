import random
from http import HTTPStatus

from fastapi import status

_ERROR_STATUS_CODES = range(400, 600)  # the 4xx and 5xx classes


def random_error_status_code_http_status_names() -> int:
    """Pick any 4xx or 5xx code HTTPStatus names, except 422.

    A 422's problem lists validation issues, so the tests cover it in cases of its own.
    """
    return random.choice(
        [
            member.value
            for member in HTTPStatus
            if member.value in _ERROR_STATUS_CODES and member.value != status.HTTP_422_UNPROCESSABLE_CONTENT
        ]
    )


def random_error_status_code_http_status_does_not_name() -> int:
    named_codes = {member.value for member in HTTPStatus}
    return random.choice([code for code in _ERROR_STATUS_CODES if code not in named_codes])
