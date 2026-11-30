import random
from http import HTTPStatus


def random_error_status_code_http_status_does_not_name() -> int:
    named_codes = {member.value for member in HTTPStatus}
    return random.choice([code for code in range(400, 600) if code not in named_codes])
