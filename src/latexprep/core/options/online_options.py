"""Settings of the online checks, and the vocabulary that every online module shares.

This module owns ``OnlineOptions`` (every remote check is opt-in and bounded), the
``FetchOutcome`` that names how a request ended, and ``NetworkFailure``, the way a
transport layer says why a request cannot continue. It performs no request. A failure
never escapes the online modules as an exception: ``online_http_session`` turns it into
a ``Fetch`` and ``online_checks`` into a finding.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar
from urllib.parse import SplitResult, quote, urlsplit, urlunsplit

from ... import __version__
from ..errors import SettingsError
from .option_config import (
    Bounds,
    TextFormat,
    require_text,
    require_unique_strings,
    validate_scalars,
)

# The only host that receives the contact address; Crossref's polite pool needs it there.
CROSSREF_HOST = "api.crossref.org"
_EMAIL = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+"
)
# Crossref's polite pool keys on a contact address inside the product comment.
# What a report shows in place of a configured contact address.
CONTACT_EMAIL_PLACEHOLDER = "<set>"
PRODUCT = f"fledge/{__version__}"
DEFAULT_USER_AGENT = f"{PRODUCT} (explicit reference checks)"
# Inclusive (low, high) bounds of the integer options, also quoted in messages.
OPTION_BOUNDS = {
    "online_max_requests": (1, 1000),
    "online_timeout_seconds": (1, 60),
    "online_max_redirects": (0, 10),
    "online_max_response_bytes": (1024, 4_194_304),
    "online_jobs": (1, 8),
}
# Seconds between requests to one provider.
_PROVIDER_INTERVAL_BOUNDS = Bounds(0.1, 60)
_MAX_REPLICATION_URLS = 1000
# The longest email address that SMTP can route (RFC 5321).
_MAX_EMAIL_CHARACTERS = 254
# Supported remote metadata providers (all explicit opt-in; Crossref is the default).
ONLINE_PROVIDERS: tuple[str, ...] = ("crossref", "dblp", "openalex", "datacite")
_PROVIDER_PATTERN = re.compile(r"crossref|dblp|openalex|datacite")
_LANGUAGETOOL_DICT_PATTERN = re.compile(r"[^,\r\n\t]{1,64}")
_LANGUAGE_VARIANT_PATTERN = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})+")
_MAX_LANGUAGETOOL_URL_CHARACTERS = 512
_MAX_HOST_CHARACTERS = 253
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_STANDARD_PORTS = {"http": 80, "https": 443}
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Names that never resolve on the public internet, or only inside a private network.
RESERVED_DNS_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home",
    ".onion",
    ".test",
    ".invalid",
    ".example",
)
# Special-use blocks whose is_global classification differs across supported Python
# releases, including embedded-IPv4 transition routes.
_SPECIAL_IPV6_NETWORKS = tuple(
    ipaddress.IPv6Network(prefix)
    for prefix in (
        "64:ff9b::/96",
        "64:ff9b:1::/48",
        "2002::/16",
        "2001::/23",
        "3fff::/20",
        "5f00::/16",
    )
)
_SPECIAL_IPV4_NETWORKS = tuple(
    ipaddress.IPv4Network(prefix) for prefix in ("192.0.0.0/24", "192.88.99.0/24")
)
# Each selectable check's option and rule, in catalogue order (NET001-NET010).
CHECK_RULES = {
    "online_doi_resolution": "online.doi_resolution",
    "online_metadata": "online.metadata",
    "online_missing_doi": "online.missing_doi",
    "online_published_versions": "online.published_version",
    "online_notices": "online.notices",
    "online_reference_links": "online.reference_link",
    "online_replication_links": "online.replication_link",
    "online_grounding": "online.citation_grounding",
    "online_languagetool": "online.languagetool",
}
# The check that reads configured and source links instead of bibliography entries.
SOURCE_LINK_CHECK = "online_replication_links"
# Online checks that do not read bibliography entries.
NON_BIBLIOGRAPHY_CHECKS = frozenset({SOURCE_LINK_CHECK, "online_languagetool"})


def is_public_ip_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return whether ``address`` is globally routable and not in any special-use range."""
    mapped = getattr(address, "ipv4_mapped", None)
    checked = mapped or address
    special = (
        isinstance(address, ipaddress.IPv6Address)
        and any(address in network for network in _SPECIAL_IPV6_NETWORKS)
    ) or (
        isinstance(checked, ipaddress.IPv4Address)
        and any(checked in network for network in _SPECIAL_IPV4_NETWORKS)
    )
    return not (
        not checked.is_global
        or special
        or checked.is_multicast
        or checked.is_reserved
        or checked.is_loopback
        or checked.is_link_local
        or checked.is_unspecified
        or getattr(address, "scope_id", None)
    )


def _is_dns_name(host: str) -> bool:
    """Return whether ``host`` is a dotted name of valid DNS labels within the length limit."""
    return (
        "." in host
        and len(host) <= _MAX_HOST_CHARACTERS
        and all(_DNS_LABEL.fullmatch(label) for label in host.split("."))
    )


def _validate_port(parts: SplitResult, default_port: int) -> int:
    """Return the validated TCP port of ``parts`` or ``default_port``."""
    port = parts.port
    if port is None:
        return default_port
    if not 1 <= port <= 65535:
        raise ValueError("port out of range")
    return port


def _languagetool_host_port(hostname: str, parts: SplitResult) -> tuple[str, int, bool]:
    """Validate host, scheme, and port for a LanguageTool endpoint."""
    scheme = parts.scheme.lower()
    host = hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if not host or "%" in host:
        raise ValueError("invalid host")
    if host in _LOOPBACK_HOSTS:
        return host, _validate_port(parts, _STANDARD_PORTS[scheme]), True
    if scheme != "https":
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "Remote LanguageTool servers must use https:// (plain http:// is allowed "
            "only for loopback hosts)",
        )
    if host.endswith(RESERVED_DNS_SUFFIXES):
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET, "Reserved or local DNS names are forbidden"
        )
    port = _validate_port(parts, _STANDARD_PORTS["https"])
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _is_dns_name(host):
            raise ValueError("invalid dns name") from None
    else:
        if not is_public_ip_address(address):
            raise NetworkFailure(
                FetchOutcome.UNSAFE_TARGET,
                "Private, local, reserved or multicast network targets are forbidden",
            )
    return host, port, False


def _split_clean_languagetool_url(url: str) -> tuple[SplitResult, str, str]:
    """Verify text cleanliness, scheme, credentials and absence of query/fragment."""
    if (
        not isinstance(url, str)
        or not url
        or len(url) > _MAX_LANGUAGETOOL_URL_CHARACTERS
        or any(ord(char) < 33 or ord(char) == 127 for char in url)
        or "\\" in url
    ):
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL contains unsupported whitespace, controls or escapes",
        )
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        hostname = parts.hostname
    except ValueError as error:
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL must be a clean https:// URL or a loopback http:// URL",
        ) from error
    if scheme not in _STANDARD_PORTS or not hostname:
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL must be an https:// URL or a loopback "
            "http://127.0.0.1:<port>/... or http://localhost:<port>/... URL",
        )
    if parts.username is not None or parts.password is not None:
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL must not contain embedded credentials; use "
            "FLEDGE_LANGUAGETOOL_USERNAME and FLEDGE_LANGUAGETOOL_API_KEY for LanguageTool Plus",
        )
    if parts.query or parts.fragment:
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL must not include a query string or fragment",
        )
    return parts, scheme, hostname


def parse_languagetool_endpoint(url: str) -> tuple[str, str, str, int, str, bool]:
    """Validate and normalize an explicit opt-in LanguageTool endpoint URL.

    Shared single source of truth for both :class:`OnlineOptions` validation and the
    online transport layer. Returns ``(normalized_url, scheme, host, port, path, is_loopback)``.

    Raises:
        NetworkFailure: ``url`` is malformed, carries credentials or query/fragment parts,
            uses plain ``http://`` for a non-loopback host, uses a reserved suffix, or
            targets a non-public IP literal.
    """
    parts, scheme, hostname = _split_clean_languagetool_url(url)
    try:
        host, port, is_loopback = _languagetool_host_port(hostname, parts)
    except (ValueError, UnicodeError) as error:
        raise NetworkFailure(
            FetchOutcome.UNSAFE_TARGET,
            "LanguageTool server URL must be a clean https:// URL or a loopback http:// URL",
        ) from error
    authority = f"[{host}]" if ":" in host else host
    if port != _STANDARD_PORTS[scheme]:
        authority = f"{authority}:{port}"
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    normalized = urlunsplit((scheme, authority, path, "", ""))
    return normalized, scheme, host, port, path, is_loopback


def _validate_languagetool_server_url(value: str | None) -> None:
    """Validate an explicit opt-in ``languagetool_server_url`` setting."""
    if value is None:
        return
    require_text(
        "languagetool_server_url",
        value,
        expected="an https:// URL or loopback http://127.0.0.1:<port>/... URL",
        max_length=_MAX_LANGUAGETOOL_URL_CHARACTERS,
    )
    try:
        parse_languagetool_endpoint(value)
    except NetworkFailure as error:
        raise SettingsError(str(error), ("languagetool_server_url",)) from error


def option_maximum(option: str) -> int:
    """Return the largest value ``option`` accepts, for messages that say how to raise it."""
    return OPTION_BOUNDS[option][1]


class FetchOutcome(StrEnum):
    """How one bounded request ended; the values are the reported outcome strings.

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


@dataclass(frozen=True, slots=True)
class OnlineOptions:
    """Every remote check is opt-in and bounded; nothing is retried automatically.

    ``online_max_requests`` caps the whole job, not each check. Its default of 40
    is reached quickly by an ordinary bibliography: one DOI resolution, metadata
    lookup, notice query or URL probe each spend one request, so a project with
    more references than the remaining budget reports ``request_limit`` for the
    unvisited entries instead of silently treating them as verified. Raise it
    deliberately (up to 1000) when complete reference coverage is required.

    ``online_contact_email`` is sent only in the User-Agent request header to
    api.crossref.org, for Crossref's polite pool; every other host receives the plain
    product User-Agent. It never enters a finding, detail or report field. The report
    records the setting as ``CONTACT_EMAIL_PLACEHOLDER`` when an address is set, so a
    shared report, HTML file or diagnostics bundle shows that one was used but not whose.

    Construction raises ``SettingsError`` when a setting has the wrong type or lies outside
    its bounds, the replication links are not distinct nonempty strings or are too many, or
    the contact address is not one simple email address.

    Attributes:
        FIELD_BOUNDS: The bounds :func:`validate_scalars` applies to the integer limits and
            the provider interval.
        online: Whether network access is allowed; it selects no check.
        online_doi_resolution: Whether the ``online.doi_resolution`` check is selected.
        online_metadata: Whether the ``online.metadata`` check is selected.
        online_missing_doi: Whether the ``online.missing_doi`` check is selected.
        online_published_versions: Whether the ``online.published_version`` check is selected.
        online_notices: Whether the ``online.notices`` check is selected.
        online_reference_links: Whether the ``online.reference_link`` check is selected.
        online_replication_links: Whether the ``online.replication_link`` check is selected;
            it reads configured and source links instead of bibliography entries.
        online_grounding: Whether the ``online.citation_grounding`` check searches configured
            providers to ground DOI-less bibliography entries.
        online_languagetool: Whether the ``online.languagetool`` check (``NET010``) sends
            extracted body prose to LanguageTool Plus or an opt-in LanguageTool server.
        languagetool_dicts: Optional LanguageTool Plus personal dictionary names.
        languagetool_use_annotated_text: Send LanguageTool's ``data`` annotated-text JSON
            so inline math and LaTeX commands do not trigger false grammar errors.
        languagetool_server_url: Explicit opt-in LanguageTool ``/v2/check`` URL (either a
            custom ``https://`` server or loopback ``http://127.0.0.1:<port>/v2/check`` /
            ``http://localhost:<port>/v2/check``); defaults to LanguageTool Plus.
        languagetool_auto_detect_language: Send ``language=auto`` to the LanguageTool HTTP
            API instead of ``prose_checks.language``.
        languagetool_preferred_variants: Optional BCP-47 variant preferences (for example
            ``["en-US", "de-DE"]``) sent as ``preferredVariants`` when
            ``languagetool_auto_detect_language`` is enabled.
        online_providers: Metadata providers queried by ``online_grounding`` (``crossref``,
            ``dblp``, ``openalex``, ``datacite``).
        online_replication_urls: The configured links of the replication link check.
        online_contact_email: The contact address for Crossref's polite pool; unset sends
            no address.
        online_max_requests: The request budget of the whole job.
        online_timeout_seconds: The request timeout, in seconds.
        online_max_redirects: The most redirects one request follows.
        online_max_response_bytes: The largest reply accepted, in bytes.
        online_jobs: How many references and links are checked at once, at most.
        online_provider_interval_seconds: The seconds between requests to one provider.
    """

    FIELD_BOUNDS: ClassVar[dict[str, Bounds]] = {
        **{name: Bounds(low, high) for name, (low, high) in OPTION_BOUNDS.items()},
        "online_provider_interval_seconds": _PROVIDER_INTERVAL_BOUNDS,
    }

    online: bool = False
    online_doi_resolution: bool = False
    online_metadata: bool = False
    online_missing_doi: bool = False
    online_published_versions: bool = False
    online_notices: bool = False
    online_reference_links: bool = False
    online_replication_links: bool = False
    online_grounding: bool = False
    online_languagetool: bool = False
    languagetool_dicts: tuple[str, ...] = ()
    languagetool_use_annotated_text: bool = True
    languagetool_server_url: str | None = None
    languagetool_auto_detect_language: bool = False
    languagetool_preferred_variants: tuple[str, ...] = ()
    online_providers: tuple[str, ...] = ("crossref",)
    online_replication_urls: tuple[str, ...] = ()
    online_contact_email: str | None = None
    online_max_requests: int = 40
    online_timeout_seconds: int = 10
    online_max_redirects: int = 4
    online_max_response_bytes: int = 1_048_576
    online_jobs: int = 2
    online_provider_interval_seconds: float = 1.0

    def __post_init__(self) -> None:
        validate_scalars(self)
        require_unique_strings(
            "online_providers",
            self.online_providers,
            item_format=TextFormat(
                _PROVIDER_PATTERN, "one of 'crossref', 'dblp', 'openalex', 'datacite'"
            ),
            max_items=len(ONLINE_PROVIDERS),
        )
        if not self.online_providers:
            raise SettingsError(
                "online_providers must name at least one provider", ("online_providers",)
            )
        require_unique_strings(
            "languagetool_dicts",
            self.languagetool_dicts,
            item_format=TextFormat(
                _LANGUAGETOOL_DICT_PATTERN,
                "a LanguageTool dictionary name without commas or control characters",
            ),
            max_items=16,
        )
        _validate_languagetool_server_url(self.languagetool_server_url)
        require_unique_strings(
            "languagetool_preferred_variants",
            self.languagetool_preferred_variants,
            item_format=TextFormat(
                _LANGUAGE_VARIANT_PATTERN,
                "a BCP-47 language variant tag (for example 'en-US' or 'de-DE')",
            ),
            max_items=16,
        )
        if self.languagetool_preferred_variants and not self.languagetool_auto_detect_language:
            raise SettingsError(
                "languagetool_preferred_variants requires languagetool_auto_detect_language",
                ("languagetool_preferred_variants", "languagetool_auto_detect_language"),
            )
        require_unique_strings(
            "online_replication_urls",
            self.online_replication_urls,
            max_items=_MAX_REPLICATION_URLS,
            allow_surrounding_whitespace=True,
        )
        require_text(
            "online_contact_email",
            self.online_contact_email,
            expected="one simple email address",
            pattern=_EMAIL,
            max_length=_MAX_EMAIL_CHARACTERS,
            allow_none=True,
        )

    @property
    def user_agent(self) -> str:
        """The User-Agent header value for Crossref; the only place a contact address is used."""
        email = self.online_contact_email
        return f"{PRODUCT} (mailto:{email})" if email else DEFAULT_USER_AGENT

    def user_agent_for(self, host: str) -> str:
        """Return the User-Agent for ``host``: the contact address goes to Crossref's API alone."""
        return self.user_agent if host == CROSSREF_HOST else DEFAULT_USER_AGENT

    @property
    def selected_rules(self) -> list[str]:
        """Rules of the selected checks, whether or not network access is allowed."""
        return [rule for name, rule in CHECK_RULES.items() if getattr(self, name)]

    @property
    def reads_bibliography(self) -> bool:
        """Whether a selected check requests bibliography entries."""
        return any(
            getattr(self, name) for name in CHECK_RULES if name not in NON_BIBLIOGRAPHY_CHECKS
        )


class NetworkFailure(Exception):
    """A bounded, redacted failure; never contains provider bodies or credentials.

    Args:
        message: Why the request cannot continue; it becomes the exception's text.

    Attributes:
        outcome: How the request ended.
    """

    def __init__(self, outcome: FetchOutcome, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome
