"""Request outcomes and redacted network errors shared by the online checks."""

from __future__ import annotations

from enum import StrEnum


class FetchOutcome(StrEnum):
    """How one bounded request ended, using the strings shown in reports.

    Attributes:
        AVAILABLE: The server answered with a 2xx status.
        AUTHENTICATION_REQUIRED: The server answered 401.
        ACCESS_DENIED: The server answered 403.
        NOT_FOUND: The server answered 404.
        GONE: The server answered 410.
        RATE_LIMITED: The server answered 429, asking for fewer requests.
        UNAVAILABLE: Another error status, or the provider or network could not be reached.
        UNSAFE_TARGET: The request or a redirect led to a target that may not be contacted.
        MALFORMED: The reply could not be used.
        RESPONSE_LIMIT: The reply was larger than ``online_max_response_bytes``.
        REQUEST_LIMIT: The job's request budget was spent before this request.
        REDIRECT_LOOP: A redirect leads back to an address already visited.
        REDIRECT_LIMIT: The redirects exceeded ``online_max_redirects``.
        TIMEOUT: The provider did not answer in time.
        HOST_UNRESOLVED: The host name could not be resolved.
        TLS_FAILURE: The secure connection failed.
        IDENTIFIER_MISMATCH: The reply concerns a different identifier than the one asked for.
        INPUT_UNAVAILABLE: The entry's input cannot be used, so no request was made.
    """

    AVAILABLE = "available"
    AUTHENTICATION_REQUIRED = "authentication_required"
    ACCESS_DENIED = "access_denied"
    NOT_FOUND = "not_found"
    GONE = "gone"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    UNSAFE_TARGET = "unsafe_target"
    MALFORMED = "malformed"
    RESPONSE_LIMIT = "response_limit"
    REQUEST_LIMIT = "request_limit"
    REDIRECT_LOOP = "redirect_loop"
    REDIRECT_LIMIT = "redirect_limit"
    TIMEOUT = "timeout"
    HOST_UNRESOLVED = "host_unresolved"
    TLS_FAILURE = "tls_failure"
    IDENTIFIER_MISMATCH = "identifier_mismatch"
    INPUT_UNAVAILABLE = "input_unavailable"


class NetworkFailure(Exception):
    """A bounded failure with no provider bodies or credentials.

    Args:
        message: A safe explanation of why the request cannot continue.

    Attributes:
        outcome: How the request ended.
    """

    def __init__(self, outcome: FetchOutcome, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome
