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
from latexprep.checks.online.http_session import ExchangeRequest, OnlineClient
from latexprep.checks.online.http_wire import Response
from latexprep.checks.online.languagetool import check_online_languagetool
from latexprep.checks.online.outcomes import FetchOutcome, NetworkFailure
from latexprep.checks.online.public_url import (
    parse_languagetool_url,
    parse_public_url,
    require_loopback_ip,
)
from latexprep.core.errors import SettingsError
from latexprep.core.options.online_options import OnlineOptions, parse_languagetool_endpoint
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
        self.assertEqual(lt_findings[0].details["matched_text"], "teh")

        # Credentials must never leak into any finding or redacted report output.
        serialized = json.dumps(redact_data([asdict(f) for f in findings]))
        self.assertNotIn("alice@example.edu", serialized)
        self.assertNotIn("super-secret-api-key", serialized)

    def test_languagetool_language_mismatch_and_early_stop_on_finding_cap(self) -> None:
        long_para = " ".join(["Word"] * 60) + ".\n\n"
        tex = "\\documentclass{article}\n\\begin{document}\n" + long_para * 2 + "\\end{document}\n"
        calls = 0

        async def cap_transport(_req: ExchangeRequest) -> Response:
            nonlocal calls
            calls += 1
            matches = [
                {
                    "offset": i * 5,
                    "length": 4,
                    "message": f"Issue {i}",
                    "rule": {"id": f"RULE_{i}", "issueType": "style", "category": {"id": "STYLE"}},
                }
                for i in range(55)
            ]
            reply = {
                "language": {"detectedLanguage": {"code": "de-DE"}},
                "matches": matches,
            }
            return Response(200, (), json.dumps(reply).encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, tex)
            from unittest.mock import patch

            with patch("latexprep.checks.online.languagetool.DEFAULT_MAX_CHUNK_UTF16", 350):
                findings = asyncio.run(
                    check_online_references(
                        root,
                        "main.tex",
                        options=OnlineOptions(
                            online=True,
                            online_languagetool=True,
                            languagetool_server_url="http://127.0.0.1:8081/v2/check",
                        ),
                        transport=cap_transport,
                        prose_context=OnlineProseContext(
                            options=ProseCheckOptions(language="en-US"),
                            env={},
                        ),
                    )
                )
        # Stopped after chunk 1 without sending chunk 2; emitted mismatch & limit notes.
        self.assertEqual(calls, 1)
        lt = [f for f in findings if f.rule == "online.languagetool"]
        outcomes = {f.details.get("outcome") for f in lt}
        self.assertIn("language_mismatch", outcomes)
        self.assertIn("finding_limit_reached", outcomes)
        self.assertTrue(
            any(f.incomplete and f.details.get("outcome") == "finding_limit_reached" for f in lt)
        )

    def test_languagetool_auto_detect_language_and_preferred_variants(self) -> None:
        tex = "\\documentclass{article}\n\\begin{document}\nHello world.\n\\end{document}\n"
        captured_fields: list[dict[str, list[str]]] = []

        async def capture(request: ExchangeRequest) -> Response:
            captured_fields.append(parse_qs(request.body.decode("utf-8")))
            return Response(200, (), b'{"matches": []}')

        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(tmp, tex)
            asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(
                        online=True,
                        online_languagetool=True,
                        languagetool_server_url="http://127.0.0.1:8081/v2/check",
                        languagetool_auto_detect_language=True,
                        languagetool_preferred_variants=("en-US", "de-DE"),
                    ),
                    transport=capture,
                    prose_context=OnlineProseContext(env={}),
                )
            )
        self.assertEqual(captured_fields[0]["language"], ["auto"])
        self.assertEqual(captured_fields[0]["preferredVariants"], ["en-US,de-DE"])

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
            "http://lt.example.org/v2/check",
            "https://user:secret@lt.example.org/v2/check",
        ):
            with self.subTest(bad=bad_url):
                with self.assertRaises(ValueError) as invalid:
                    parse_languagetool_endpoint(bad_url)
                with self.assertRaises(SettingsError) as setting:
                    OnlineOptions(languagetool_server_url=bad_url)
                with self.assertRaises(NetworkFailure) as failure:
                    parse_languagetool_url(bad_url)
                self.assertEqual(failure.exception.outcome, FetchOutcome.UNSAFE_TARGET)
                self.assertEqual(str(setting.exception), str(invalid.exception))
                self.assertEqual(str(failure.exception), str(invalid.exception))
                self.assertNotIn("secret", str(invalid.exception))

    def test_languagetool_form_fields_errors_and_empty_body_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(
                tmp,
                "\\documentclass{article}\n\\begin{document}\n"
                "We test short text here.\n\\end{document}\n",
            )
            env = {
                "FLEDGE_LANGUAGETOOL_USERNAME": "alice@example.edu",
                "FLEDGE_LANGUAGETOOL_API_KEY": "secret-key",
            }
            # 1. Incomplete credentials (only username set).
            res = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(online=True, online_languagetool=True),
                    resolver=_public_resolver,
                    transport=lambda _r: asyncio.sleep(0, result=Response(200, (), b"{}")),
                    prose_context=OnlineProseContext(
                        env={"FLEDGE_LANGUAGETOOL_USERNAME": "only-user"}
                    ),
                )
            )
            lt = [f for f in res if f.rule == "online.languagetool"]
            self.assertEqual(lt[0].details["outcome"], "credentials_incomplete")

            # 2. All optional POST form fields + plain-prose mode + short_message + incomplete.
            captured_fields: list[dict[str, list[str]]] = []

            async def full_transport(req: ExchangeRequest) -> Response:
                fields = parse_qs(req.body.decode("utf-8"))
                captured_fields.append(fields)
                reply = {
                    "matches": [
                        {
                            "offset": 3,
                            "length": 4,
                            "message": "Full detailed explanation",
                            "shortMessage": "Short hint",
                            "rule": {"id": "STYLE_X", "issueType": "style"},
                        }
                    ],
                    "warnings": {"incompleteResults": True, "incompleteReason": "timeout"},
                }
                return Response(200, (), json.dumps(reply).encode("utf-8"))

            full_prose = ProseCheckOptions(
                language="en-US",
                accept_wordlists=("missing_list.txt",),
                languagetool_mother_tongue="de",
                languagetool_disabled_rules=("R1",),
                languagetool_enabled_rules=("R2",),
                languagetool_disabled_categories=("C1",),
                languagetool_enabled_categories=("C2",),
            )
            res2 = asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(
                        online=True,
                        online_languagetool=True,
                        languagetool_use_annotated_text=False,
                        languagetool_dicts=("d1",),
                    ),
                    resolver=_public_resolver,
                    transport=full_transport,
                    prose_context=OnlineProseContext(options=full_prose, env=env),
                )
            )
            self.assertEqual(captured_fields[0]["motherTongue"], ["de"])
            self.assertEqual(captured_fields[0]["disabledRules"], ["R1"])
            self.assertEqual(captured_fields[0]["enabledRules"], ["R2"])
            self.assertEqual(captured_fields[0]["disabledCategories"], ["C1"])
            self.assertEqual(captured_fields[0]["enabledCategories"], ["C2"])
            self.assertEqual(captured_fields[0]["dicts"], ["d1"])
            lt2 = [f for f in res2 if f.rule == "online.languagetool"]
            self.assertTrue(any(f.suggestion == "Full detailed explanation" for f in lt2))
            self.assertTrue(any(f.details.get("outcome") == "incomplete_results" for f in lt2))
            self.assertTrue(any(f.details.get("outcome") == "wordlist_warning" for f in lt2))

            # 2b. enabledOnly=true works with enabled rules/categories.
            eo_prose = ProseCheckOptions(
                languagetool_enabled_rules=("R2",),
                languagetool_enabled_only=True,
            )
            asyncio.run(
                check_online_references(
                    root,
                    "main.tex",
                    options=OnlineOptions(online=True, online_languagetool=True),
                    resolver=_public_resolver,
                    transport=full_transport,
                    prose_context=OnlineProseContext(options=eo_prose, env=env),
                )
            )
            self.assertEqual(captured_fields[-1]["enabledOnly"], ["true"])

            # 3. HTTP 413 and malformed JSON responses.
            for resp, expected_outcome in (
                (Response(413, (), b"too big"), "payload_too_large"),
                (Response(200, (), b"{not-json"), FetchOutcome.MALFORMED.value),
            ):

                async def fixed_transport(_req: ExchangeRequest, r: Response = resp) -> Response:
                    return r

                res_err = asyncio.run(
                    check_online_references(
                        root,
                        "main.tex",
                        options=OnlineOptions(online=True, online_languagetool=True),
                        resolver=_public_resolver,
                        transport=fixed_transport,
                        prose_context=OnlineProseContext(env=env),
                    )
                )
                lt_err = [f for f in res_err if f.rule == "online.languagetool"]
                self.assertEqual(lt_err[0].details["outcome"], expected_outcome)

            # 4. Direct check_online_languagetool with document=None, empty body & uncertainty.
            client = OnlineClient(
                OnlineOptions(online=True, online_languagetool=True),
                resolver=_public_resolver,
                transport=full_transport,
            )
            none_res = asyncio.run(check_online_languagetool(client, None, env=env))
            self.assertEqual(none_res[0].details["outcome"], "input_unavailable")

            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            empty_root = _make_project(
                str(empty_dir),
                "\\documentclass{article}\n\\begin{document}\n\\end{document}\n",
            )
            empty_doc = reuse_or_analyse(empty_root, "main.tex", None).expanded
            empty_res = asyncio.run(check_online_languagetool(client, empty_doc, env=env))
            self.assertEqual(empty_res[0].status, "skipped")

            unc_dir = Path(tmp) / "unc"
            unc_dir.mkdir()
            unc_root = _make_project(
                str(unc_dir),
                "\\documentclass{article}\n\\begin{document}\n\\input{gone}\n\\end{document}\n",
            )
            unc_doc = reuse_or_analyse(unc_root, "main.tex", None).expanded
            unc_res = asyncio.run(check_online_languagetool(client, unc_doc, env=env))
            self.assertEqual(unc_res[0].details["outcome"], "input_coverage_incomplete")

    def test_languagetool_skips_synthetic_matches_nested_dead_and_padding_confidence(self) -> None:
        from latexprep.checks.online.languagetool import _chunk_visible_char_count
        from latexprep.core.languagetool_schema import PlainProseChunk

        env = {
            "FLEDGE_LANGUAGETOOL_USERNAME": "alice@example.edu",
            "FLEDGE_LANGUAGETOOL_API_KEY": "secret-key",
        }
        # 1. Nested \iffalse inside live \else never leaks into annotated or plain payloads,
        # and wholly synthetic matches inside $x$ are dropped without consuming the finding cap.
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_project(
                tmp,
                "\\documentclass{article}\n\\begin{document}\n"
                "\\iffalse OUTER \\else See $x$ for teh \\iffalse INNER_SECRET \\fi end.\\fi\n"
                "\\end{document}\n",
            )
            for annotated in (True, False):
                captured: list[str] = []

                async def synth_transport(
                    req: ExchangeRequest,
                    *,
                    is_annotated: bool = annotated,
                    sink: list[str] = captured,
                ) -> Response:
                    fields = parse_qs(req.body.decode("utf-8"))
                    payload = fields["data"][0] if is_annotated else fields["text"][0]
                    sink.append(payload)
                    if is_annotated:
                        doc = reuse_or_analyse(root, "main.tex", None).expanded
                        assert doc is not None
                        raw = doc.text[doc.body_start :]
                        x_pos = raw.index("$x$")
                        teh_pos = raw.index("teh")
                        matches = [
                            {
                                "offset": x_pos,
                                "length": 3,
                                "message": "Synthetic math match",
                                "rule": {"id": "SYNTH_MATH"},
                            },
                            {
                                "offset": teh_pos,
                                "length": 3,
                                "message": "Real typo",
                                "rule": {"id": "REAL_TYPO"},
                            },
                        ]
                    else:
                        x_pos = payload.index("X")
                        teh_pos = payload.index("teh")
                        matches = [
                            {
                                "offset": x_pos,
                                "length": 1,
                                "message": "Synthetic plain math",
                                "rule": {"id": "SYNTH_PLAIN"},
                            },
                            {
                                "offset": teh_pos,
                                "length": 3,
                                "message": "Real typo",
                                "rule": {"id": "REAL_TYPO"},
                            },
                        ]
                    reply = {
                        "matches": matches,
                        "language": {
                            "detectedLanguage": {"code": "de-DE", "confidence": 0.4},
                        },
                    }
                    return Response(200, (), json.dumps(reply).encode("utf-8"))

                findings = asyncio.run(
                    check_online_references(
                        root,
                        "main.tex",
                        options=OnlineOptions(
                            online=True,
                            online_languagetool=True,
                            languagetool_use_annotated_text=annotated,
                        ),
                        resolver=_public_resolver,
                        transport=synth_transport,
                        prose_context=OnlineProseContext(env=env),
                    )
                )
                self.assertNotIn("OUTER", captured[0])
                self.assertNotIn("INNER_SECRET", captured[0])
                lt = [f for f in findings if f.rule == "online.languagetool"]
                self.assertEqual([f.details.get("rule_id") for f in lt], ["REAL_TYPO"])

        # 2. _chunk_visible_char_count ignores blanking spaces and placeholder spans.
        padded = PlainProseChunk(
            base_offset=0,
            text="Hi" + " " * 250 + "X" * 30 + "no",
            placeholder_spans=((252, 282),),
        )
        self.assertEqual(_chunk_visible_char_count(padded), 4)
