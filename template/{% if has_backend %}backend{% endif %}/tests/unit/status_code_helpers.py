import random
from http import HTTPStatus

from fastapi import status


def random_error_status_code() -> int:
    return random.choice(
        (
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_403_FORBIDDEN,
            status.HTTP_409_CONFLICT,
            status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    )


def random_error_status_code_http_status_does_not_name() -> int:
    named_codes = {member.value for member in HTTPStatus}
    return random.choice([code for code in range(400, 600) if code not in named_codes])
