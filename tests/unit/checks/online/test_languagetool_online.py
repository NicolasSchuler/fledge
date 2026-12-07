"""Unit tests for LanguageTool Plus / explicit server API check (``NET010``)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from urllib.parse import parse_qs

from latexprep.checks.online.checks import OnlineProseContext, check_online_references
from latexprep.checks.online.http_session import ExchangeRequest
from latexprep.checks.online.http_wire import Response
from latexprep.checks.online.public_url import (
    parse_languagetool_url,
    parse_public_url,
    require_loopback_ip,
)
from latexprep.core.errors import SettingsError
from latexprep.core.options.online_options import FetchOutcome, NetworkFailure, OnlineOptions
from latexprep.core.options.prose_check_options import ProseCheckOptions
from latexprep.core.redaction import redact_data
from latexprep.tex.analysed_source import reuse_or_analyse


async def _public_resolver(host: str, port: int) -> tuple[str, ...]:
    """Deterministic fake public resolver for unit tests."""
    del host, port
    return ("93.184.216.34",)


def _make_project(tmp: str, tex: str) -> Path:
    root = Path(tmp)
    (root / "main.tex").write_text(tex, encoding="utf-8")
    return root


class LanguageToolOnlineTests(unittest.TestCase):
    """Exercise ``online.languagetool`` (``NET010``), loopback servers and ``NET008``."""

    def test_languagetool_plus_annotated_check_and_mapping(self) -> None:
        tex = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\section{Intro}\n"
            "We test \\emph{teh} formula $\\alpha$ with \U0001d465 and customterm.\n"
            "\\end{document}\n"
        )
        captured: list[ExchangeRequest] = []

        async def fake_transport(request: ExchangeRequest) -> Response:
            captured.append(request)
            fields = parse_qs(request.body.decode("utf-8"))
            self.assertEqual(fields["inputLogging"], ["no"])
            self.assertEqual(fields["username"], ["alice@example.edu"])
            self.assertEqual(fields["apiKey"], ["super-secret-api-key"])
            self.assertEqual(fields["level"], ["academic"])
            self.assertEqual(fields["language"], ["en-US"])
            self.assertEqual(fields["dicts"], ["my-lab"])
            data = json.loads(fields["data"][0])
            raw = "".join(e.get("text") or e.get("markup") or "" for e in data["annotation"])
            teh_pos = len(raw[: raw.index("teh")].encode("utf-16-le")) // 2
            custom_pos = len(raw[: raw.index("customterm")].encode("utf-16-le")) // 2
            reply = {
                "software": {"version": "6.5", "premium": True},
                "matches": [
                    {
                        "offset": teh_pos,
                        "length": 3,
                        "message": "Possible spelling mistake found.",
                        "shortMessage": "Spelling mistake",
                        "replacements": [{"value": "the"}],
                        "rule": {
                            "id": "MORFOLOGIK_RULE_EN_US",
                            "issueType": "misspelling",
                            "isPremium": True,
                            "category": {"id": "TYPOS"},
                        },
                    },
                    {
                        "offset": custom_pos,
                        "length": len("customterm"),
                        "message": "Possible spelling mistake found.",
                        "shortMessage": "Spelling mistake",
                        "replacements": [],
                        "rule": {
                            "id": "MORFOLOGIK_RULE_EN_US",
                            "issueType": "misspelling",
                            "category": {"id": "TYPOS"},
                        },
                    },
                ],
            }
            return Response(200, (), json.dumps(reply).encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, tex)
            options = OnlineOptions(
                online=True,
                online_languagetool=True,
                languagetool_dicts=("my-lab",),
                online_provider_interval_seconds=0.1,
            )
            prose_opts = ProseCheckOptions(
                language="en-US",
                languagetool_level="academic",
                accept_words=("customterm",),
            )
            findings = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    resolver=_public_resolver,
                    transport=fake_transport,
                    prose_context=OnlineProseContext(
                        options=prose_opts,
                        env={
                            "FLEDGE_LANGUAGETOOL_USERNAME": "alice@example.edu",
                            "FLEDGE_LANGUAGETOOL_API_KEY": "super-secret-api-key",
                        },
                    ),
                )
            )

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].method, "POST")
        self.assertFalse(captured[0].allow_loopback)

        # NET008 explicitly discloses manuscript prose sharing with inputLogging=no.
        sharing = [f for f in findings if f.rule == "online.sharing"]
        self.assertEqual(len(sharing), 1)
        self.assertIn("extracted body prose", sharing[0].message)
        self.assertIn("inputLogging=no", sharing[0].message)
        self.assertIn("api.languagetoolplus.com", sharing[0].message)

        # customterm is filtered by accept_words; teh maps to exact line 4 of main.tex.
        lt_findings = [f for f in findings if f.rule == "online.languagetool"]
        self.assertEqual(len(lt_findings), 1)
        self.assertEqual(lt_findings[0].status, "failed")
        self.assertEqual(lt_findings[0].severity, "warning")
        self.assertEqual(lt_findings[0].path, "main.tex")
        self.assertEqual(lt_findings[0].line, 4)
        self.assertEqual(lt_findings[0].details["replacements"], ["the"])

        # Credentials must never leak into any finding or redacted report output.
        serialized = json.dumps(redact_data([asdict(f) for f in findings]))
        self.assertNotIn("alice@example.edu", serialized)
        self.assertNotIn("super-secret-api-key", serialized)

    def test_explicit_loopback_server_url_works_without_credentials(self) -> None:
        tex = "\\documentclass{article}\n\\begin{document}\nHello world.\n\\end{document}\n"
        captured: list[ExchangeRequest] = []

        async def fake_transport(request: ExchangeRequest) -> Response:
            captured.append(request)
            fields = parse_qs(request.body.decode("utf-8"))
            self.assertNotIn("username", fields)
            self.assertNotIn("apiKey", fields)
            return Response(200, (), json.dumps({"matches": []}).encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, tex)
            options = OnlineOptions(
                online=True,
                online_languagetool=True,
                languagetool_server_url="http://127.0.0.1:8081/v2/check",
            )
            findings = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    transport=fake_transport,
                    prose_context=OnlineProseContext(env={}),
                )
            )

        self.assertEqual(len(captured), 1)
        self.assertTrue(captured[0].allow_loopback)
        self.assertEqual(captured[0].address, "127.0.0.1")
        self.assertEqual(captured[0].target.port, 8081)
        lt = [f for f in findings if f.rule == "online.languagetool"]
        self.assertEqual(len(lt), 1)
        self.assertEqual(lt[0].status, "passed")

    def test_missing_credentials_403_short_circuit_redirect_refusal_and_bib_exclusion(self) -> None:
        tex = "\\documentclass{article}\n\\begin{document}\nHello world.\n\\end{document}\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, tex)
            options = OnlineOptions(online=True, online_languagetool=True)
            # 1. Missing env credentials on default LanguageTool Plus endpoint.
            missing = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    resolver=_public_resolver,
                    prose_context=OnlineProseContext(env={}),
                )
            )
            lt_missing = [f for f in missing if f.rule == "online.languagetool"]
            self.assertEqual(lt_missing[0].status, "inconclusive")
            self.assertEqual(lt_missing[0].details["outcome"], "credentials_missing")

            # 2. HTTP 403 returns inconclusive auth warning.
            async def forbidden_transport(_req: ExchangeRequest) -> Response:
                return Response(403, (), b"")

            denied = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    resolver=_public_resolver,
                    transport=forbidden_transport,
                    prose_context=OnlineProseContext(
                        env={
                            "FLEDGE_LANGUAGETOOL_USERNAME": "u",
                            "FLEDGE_LANGUAGETOOL_API_KEY": "k",
                        }
                    ),
                )
            )
            lt_denied = [f for f in denied if f.rule == "online.languagetool"]
            self.assertEqual(lt_denied[0].status, "inconclusive")
            self.assertEqual(lt_denied[0].details["http_status"], 403)

            # 3. 302 redirect on POST is refused (never leaks credentials).
            async def redirect_transport(_req: ExchangeRequest) -> Response:
                return Response(302, (("location", "https://evil.example/steal"),), b"")

            redir = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    resolver=_public_resolver,
                    transport=redirect_transport,
                    prose_context=OnlineProseContext(
                        env={
                            "FLEDGE_LANGUAGETOOL_USERNAME": "u",
                            "FLEDGE_LANGUAGETOOL_API_KEY": "k",
                        }
                    ),
                )
            )
            lt_redir = [f for f in redir if f.rule == "online.languagetool"]
            self.assertEqual(lt_redir[0].status, "inconclusive")
            self.assertEqual(lt_redir[0].details["outcome"], FetchOutcome.UNSAFE_TARGET.value)

            # 4. fledge bib check disables prose checks cleanly.
            excluded = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=options,
                    prose_context=OnlineProseContext(enabled=False),
                )
            )
            self.assertEqual(excluded, [])

    def test_loopback_url_policy_stays_strict_and_public_url_unchanged(self) -> None:
        target, is_loopback = parse_languagetool_url("http://127.0.0.1:8081/v2/check")
        self.assertTrue(is_loopback)
        self.assertEqual((target.host, target.port), ("127.0.0.1", 8081))

        pub_target, pub_loopback = parse_languagetool_url(
            "https://api.languagetoolplus.com/v2/check"
        )
        self.assertFalse(pub_loopback)
        self.assertEqual(pub_target.host, "api.languagetoolplus.com")

        # parse_public_url still forbids loopback & non-standard ports!
        with self.assertRaises(NetworkFailure):
            parse_public_url("http://127.0.0.1:8081/v2/check")
        for unsafe_ip in ("10.0.0.1", "192.168.1.5", "169.254.169.254", "93.184.216.34"):
            with self.assertRaises(NetworkFailure):
                require_loopback_ip(unsafe_ip)
        self.assertEqual(require_loopback_ip("127.0.0.1"), "127.0.0.1")
        self.assertEqual(require_loopback_ip("::1"), "::1")

    def test_ambient_plus_credentials_never_sent_to_custom_or_loopback_servers(self) -> None:
        tex = "\\documentclass{article}\n\\begin{document}\nHello world.\n\\end{document}\n"
        ambient_env = {
            "FLEDGE_LANGUAGETOOL_USERNAME": "alice@example.edu",
            "FLEDGE_LANGUAGETOOL_API_KEY": "secret-plus-key",
        }
        for url in (
            "https://custom-lt.example.org/v2/check",
            "http://127.0.0.1:8081/v2/check",
        ):
            with self.subTest(url=url), tempfile.TemporaryDirectory() as tmp:
                root = _make_project(tmp, tex)
                seen_bodies: list[dict[str, list[str]]] = []

                async def capture_transport(
                    request: ExchangeRequest,
                    bucket: list[dict[str, list[str]]] = seen_bodies,
                ) -> Response:
                    bucket.append(parse_qs(request.body.decode("utf-8")))
                    return Response(200, (), json.dumps({"matches": []}).encode("utf-8"))

                options = OnlineOptions(
                    online=True,
                    online_languagetool=True,
                    languagetool_server_url=url,
                )
                asyncio.run(
                    check_online_references(
                        root,
                        "main.tex",
                        options=options,
                        resolver=_public_resolver,
                        transport=capture_transport,
                        prose_context=OnlineProseContext(env=ambient_env),
                    )
                )
                self.assertEqual(len(seen_bodies), 1)
                self.assertNotIn("username", seen_bodies[0])
                self.assertNotIn("apiKey", seen_bodies[0])

    def test_missing_body_opener_uncertainty_stale_analysis_wordlists_and_bad_offsets(self) -> None:
        env = {
            "FLEDGE_LANGUAGETOOL_USERNAME": "u",
            "FLEDGE_LANGUAGETOOL_API_KEY": "k",
        }
        # 1. Missing \begin{document} refuses upload so preamble (\author) never leaks.
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(
                tmp, "\\documentclass{article}\n\\author{Private Author}\nSome text.\n"
            )
            called = False

            async def fail_if_called(_req: ExchangeRequest) -> Response:
                nonlocal called
                called = True
                return Response(200, (), b'{"matches": []}')

            findings = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(online=True, online_languagetool=True),
                    resolver=_public_resolver,
                    transport=fail_if_called,
                    prose_context=OnlineProseContext(env=env),
                )
            )
            self.assertFalse(called)
            lt = [f for f in findings if f.rule == "online.languagetool"]
            self.assertEqual(lt[0].status, "inconclusive")
            self.assertTrue(lt[0].incomplete)
            self.assertEqual(lt[0].details["outcome"], "body_boundary_unknown")

        # 2. Stale analysed source from paper B is rejected/re-analysed for paper A;
        # missing \input suppresses a clean pass; shared accept_wordlists filter spellings.
        with tempfile.TemporaryDirectory() as tmp:
            root_a = Path(tmp) / "paper_a"
            root_b = Path(tmp) / "paper_b"
            root_a.mkdir()
            root_b.mkdir()
            (root_a / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\n"
                "PaperA uses myjargon.\n\\input{missing_chapter}\n\\end{document}\n",
                encoding="utf-8",
            )
            (root_a / "terms.txt").write_text("myjargon\n", encoding="utf-8")
            (root_b / "main.tex").write_text(
                "\\documentclass{article}\n\\begin{document}\nSecretPaperB.\n\\end{document}\n",
                encoding="utf-8",
            )
            stale_b = reuse_or_analyse(root_b, "main.tex", None)
            sent_texts: list[str] = []

            async def inspect_transport(request: ExchangeRequest) -> Response:
                fields = parse_qs(request.body.decode("utf-8"))
                payload = fields["text"][0]
                sent_texts.append(payload)
                pos = len(payload[: payload.index("myjargon")].encode("utf-16-le")) // 2
                reply = {
                    "matches": [
                        {
                            "offset": pos,
                            "length": len("myjargon"),
                            "message": "Spelling mistake",
                            "rule": {
                                "id": "MORFOLOGIK_RULE_EN_US",
                                "issueType": "misspelling",
                                "category": {"id": "TYPOS"},
                            },
                        }
                    ]
                }
                return Response(200, (), json.dumps(reply).encode("utf-8"))

            with self.assertRaises(ValueError):
                asyncio.run(
                    check_online_references(
                        root_a,
                        "main.tex",
                        options=OnlineOptions(
                            online=True,
                            online_languagetool=True,
                            languagetool_use_annotated_text=False,
                        ),
                        resolver=_public_resolver,
                        transport=inspect_transport,
                        analysed=stale_b,
                        prose_context=OnlineProseContext(
                            options=ProseCheckOptions(accept_wordlists=("terms.txt",)),
                            env=env,
                        ),
                    )
                )
            self.assertEqual(sent_texts, [])

            findings = asyncio.run(
                check_online_references(
                    root_a,
                    "main.tex",
                    options=OnlineOptions(
                        online=True,
                        online_languagetool=True,
                        languagetool_use_annotated_text=False,
                    ),
                    resolver=_public_resolver,
                    transport=inspect_transport,
                    prose_context=OnlineProseContext(
                        options=ProseCheckOptions(accept_wordlists=("terms.txt",)),
                        env=env,
                    ),
                )
            )
            self.assertEqual(len(sent_texts), 1)
            self.assertIn("PaperA", sent_texts[0])
            self.assertNotIn("SecretPaperB", sent_texts[0])
            sharing = next(f for f in findings if f.rule == "online.sharing")
            self.assertIn("blanked locally", sharing.message)
            lt = [f for f in findings if f.rule == "online.languagetool"]
            self.assertTrue(any(f.status == "inconclusive" and f.incomplete for f in lt))
            self.assertFalse(any(f.status == "passed" for f in lt))

        # 3. Out-of-range UTF-16 match offset yields malformed inconclusive, not EOF clamp.
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(
                tmp, "\\documentclass{article}\n\\begin{document}\nShort.\n\\end{document}\n"
            )

            async def oob_transport(_req: ExchangeRequest) -> Response:
                reply = {"matches": [{"offset": 99999, "length": 3, "message": "Bad"}]}
                return Response(200, (), json.dumps(reply).encode("utf-8"))

            findings = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(online=True, online_languagetool=True),
                    resolver=_public_resolver,
                    transport=oob_transport,
                    prose_context=OnlineProseContext(env=env),
                )
            )
            lt = [f for f in findings if f.rule == "online.languagetool"]
            self.assertEqual(lt[0].status, "inconclusive")
            self.assertEqual(lt[0].details["outcome"], FetchOutcome.MALFORMED.value)

    def test_online_options_and_public_url_agree_on_languagetool_endpoints(self) -> None:
        for ok_url in (
            "http://localhost.:8081/v2/check",
            "http://127.0.0.1:8081/v2/check",
            "http://[::1]:8081/v2/check",
            "https://api.languagetoolplus.com/v2/check",
        ):
            with self.subTest(ok=ok_url):
                OnlineOptions(languagetool_server_url=ok_url)
                parse_languagetool_url(ok_url)
        for bad_url in (
            "https://10.0.0.5/v2/check",
            "http://127.0.0.1:0/v2/check",
            "http://127.0.0.1:65536/v2/check",
            "https://[::1",
            "https://lt.internal/v2/check",
        ):
            with self.subTest(bad=bad_url):
                with self.assertRaises(SettingsError):
                    OnlineOptions(languagetool_server_url=bad_url)
                with self.assertRaises(NetworkFailure):
                    parse_languagetool_url(bad_url)
