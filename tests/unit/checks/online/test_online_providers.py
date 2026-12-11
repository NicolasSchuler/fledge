"""Unit tests for DataCite, OpenAlex, DBLP providers, NET009 grounding and --emit-bib-edits."""

from __future__ import annotations

import asyncio
import json
import tomllib

from latexprep.checks.online.checks import check_online_references
from latexprep.checks.online.http_session import ExchangeRequest
from latexprep.checks.online.http_wire import Response
from latexprep.cli.bib_edits_export import render_bib_edits_toml
from latexprep.core.findings import Finding
from latexprep.core.options.online_options import OnlineOptions
from tests.online_support import (
    FakeTransport,
    crossref_reply,
    crossref_work,
    options,
    public_resolver,
)
from tests.support import ProjectTestCase


class OnlineProviderTests(ProjectTestCase):
    """Test DataCite, OpenAlex, DBLP providers, NET009 grounding and TOML edit export."""

    def run_providers(
        self, selected: OnlineOptions, transport: FakeTransport, *, include_doi: bool = False
    ) -> dict[str, Finding]:
        """Check one reference against fake responses and index its findings by rule.

        Args:
            selected: The providers and rules to exercise.
            transport: The simulated HTTP responses.
            include_doi: Whether the reference declares a DOI.

        Returns:
            The findings for the entry and the run summaries.
        """
        doi = ",doi={10.1234/example}" if include_doi else ""
        self.write(
            "refs.bib",
            "@article{key,title={A reference title},author={Smith, Ada},year={2024}" + doi + "}",
        )
        findings = asyncio.run(
            check_online_references(
                self.root, options=selected, resolver=public_resolver, transport=transport
            )
        )
        return {finding.rule: finding for finding in findings}

    def test_metadata_messages_and_failed_lookups_use_the_actual_provider(self) -> None:
        selected = options(online_metadata=True, online_providers=("datacite",))
        record = {"doi": "10.1234/example", "titles": [{"title": "A different title"}]}
        body = json.dumps({"data": {"attributes": record}}).encode()
        for reply in (Response(200, body=body), Response(404), Response(503)):
            with self.subTest(status=reply.status):
                result = self.run_providers(selected, FakeTransport(reply), include_doi=True)
                item = result["online.metadata"]
                self.assertEqual(item.details["provider"], "DataCite")
                self.assertIn("DataCite", item.message)
                self.assertNotIn("Crossref", item.message)
                self.assertNotIn("Crossref", item.suggestion or "")
                self.assertIn("DataCite", result["online.sharing"].message)
                self.assertIn("DataCite", str(result["online.requests"].details["provider"]))

    def test_candidate_source_is_the_provider_that_returned_the_match(self) -> None:
        selected = options(online_missing_doi=True, online_providers=("crossref", "openalex"))
        item = {"doi": "10.1234/example", "title": "A reference title"}
        transport = FakeTransport(
            [
                crossref_reply({"items": []}),
                Response(200, body=json.dumps({"results": [item]}).encode()),
            ]
        )
        result = self.run_providers(selected, transport)["online.missing_doi"]
        self.assertIn("OpenAlex", result.message)
        self.assertEqual(result.details["provider"], "OpenAlex")
        self.assertIn("api.openalex.org", str(result.details["source_url"]))

    def test_multiple_candidates_name_their_own_providers_and_lookup_urls(self) -> None:
        selected = options(online_missing_doi=True, online_providers=("crossref", "openalex"))
        match = {"doi": "10.1234/second", "title": "A reference title"}
        transport = FakeTransport(
            [
                crossref_reply({"items": [crossref_work()]}),
                Response(200, body=json.dumps({"results": [match]}).encode()),
            ]
        )
        result = self.run_providers(selected, transport)["online.missing_doi"]
        self.assertEqual(result.status, "inconclusive")
        self.assertIn("Crossref", result.message)
        self.assertIn("OpenAlex", result.message)
        candidates = result.details["candidates"]
        assert isinstance(candidates, list)
        self.assertIn("api.crossref.org", candidates[0]["source_url"])
        self.assertIn("api.openalex.org", candidates[1]["source_url"])

    def test_title_only_match_cannot_establish_authors_or_propose_an_edit(self) -> None:
        selected = options(online_missing_doi=True, online_grounding=True)
        transport = FakeTransport(crossref_reply({"items": [crossref_work(author=[])]}))
        result = self.run_providers(selected, transport)
        grounding = result["online.citation_grounding"]
        self.assertEqual(grounding.status, "inconclusive")
        self.assertTrue(grounding.incomplete)
        self.assertEqual(tomllib.loads(render_bib_edits_toml(list(result.values()))), {})

    def test_partial_search_keeps_the_missing_provider_and_never_exports_a_doi(self) -> None:
        selected = options(
            online_missing_doi=True,
            online_grounding=True,
            online_published_versions=True,
            online_providers=("crossref", "openalex"),
            online_max_requests=1,
        )
        for items in ([], [crossref_work()]):
            with self.subTest(match=bool(items)):
                transport = FakeTransport(crossref_reply({"items": items}))
                result = self.run_providers(selected, transport)
                self.assertEqual(len(transport.requests), 1)
                for rule in ("online.missing_doi", "online.citation_grounding"):
                    finding = result[rule]
                    self.assertEqual(finding.status, "inconclusive")
                    self.assertTrue(finding.incomplete)
                    self.assertEqual(finding.details["outcome"], "request_limit")
                    self.assertEqual(
                        finding.details["provider_outcomes"],
                        {"Crossref": "available", "OpenAlex": "request_limit"},
                    )
                self.assertEqual(tomllib.loads(render_bib_edits_toml(list(result.values()))), {})

    def test_failed_or_malformed_search_is_distinct_from_an_empty_response(self) -> None:
        for provider, label in (("openalex", "OpenAlex"), ("dblp", "DBLP")):
            selected = options(online_missing_doi=True, online_providers=(provider,))
            for response in (Response(503), Response(200, body=b"{}")):
                with self.subTest(provider=provider, status=response.status):
                    result = self.run_providers(selected, FakeTransport(response))
                    finding = result["online.missing_doi"]
                    self.assertEqual(finding.status, "inconclusive")
                    self.assertEqual(finding.details["provider"], label)
                    self.assertIn(label, finding.message)

    def test_openalex_notices_never_fall_back_to_an_unselected_provider(self) -> None:
        selected = options(online_notices=True, online_providers=("openalex",))
        for reply, status in (
            (Response(503), "inconclusive"),
            (Response(200, body=b'{"doi":"10.1234/example"}'), "inconclusive"),
            (Response(200, body=b'{"doi":"10.1234/example","is_retracted":false}'), "passed"),
            (Response(200, body=b'{"doi":"10.1234/example","is_retracted":true}'), "failed"),
        ):
            with self.subTest(reply=reply.body):
                transport = FakeTransport(reply)
                result = self.run_providers(selected, transport, include_doi=True)
                item = result["online.notices"]
                self.assertEqual([r.target.host for r in transport.requests], ["api.openalex.org"])
                self.assertEqual(item.status, status)
                self.assertEqual(item.details["provider"], "OpenAlex")

    def test_failed_openalex_lookup_is_visible_alongside_empty_crossref_notices(self) -> None:
        selected = options(online_notices=True, online_providers=("crossref", "openalex"))
        transport = FakeTransport(
            lambda request: (
                Response(503)
                if request.target.host == "api.openalex.org"
                else crossref_reply({"items": [], "total-results": 0})
            )
        )
        item = self.run_providers(selected, transport, include_doi=True)["online.notices"]
        self.assertTrue(item.incomplete)
        self.assertEqual(item.status, "inconclusive")
        self.assertIn("OpenAlex", item.message)

    def test_multi_provider_lookup_grounding_and_bib_edits_export(self) -> None:
        self.write(
            "main.tex",
            "\\documentclass{article}\\begin{document}"
            "\\cite{zen,retracted,dblp_ok,ghost}"
            "\\bibliography{refs}\\end{document}\n",
        )
        self.write(
            "refs.bib",
            "@misc{zen,title={Wrong Local Title},author={Ada Lovelace},year={2024},"
            "doi={10.5281/zenodo.12345}}\n"
            "@article{retracted,title={Retracted Study},author={Grace Hopper},year={2023},"
            "doi={10.1234/retracted.1}}\n"
            "@inproceedings{dblp_ok,title={Attention Is All You Need},author={Ashish Vaswani},"
            "year={2017}}\n"
            "@misc{ghost,title={Totally Nonexistent Hallucinated Paper Title 99999},"
            "author={Nobody Fake},year={2025}}\n",
        )

        datacite_body = json.dumps(
            {
                "data": {
                    "attributes": {
                        "doi": "10.5281/zenodo.12345",
                        "titles": [{"title": "Official Zenodo Dataset"}],
                        "creators": [{"familyName": "Lovelace"}],
                        "publicationYear": 2024,
                        "publisher": "Zenodo",
                    }
                }
            }
        ).encode("utf-8")
        openalex_retracted = json.dumps(
            {
                "doi": "https://doi.org/10.1234/retracted.1",
                "title": "Retracted Study",
                "authorships": [{"author": {"display_name": "Grace Hopper"}}],
                "publication_year": 2023,
                "primary_location": {"source": {"display_name": "Journal X"}},
                "is_retracted": True,
            }
        ).encode("utf-8")
        dblp_found = json.dumps(
            {
                "result": {
                    "hits": {
                        "hit": [
                            {
                                "info": {
                                    "title": "Attention Is All You Need.",
                                    "doi": "10.5555/3295222.3295349",
                                    "year": "2017",
                                    "type": "Conference and Workshop Papers",
                                    "authors": {"author": [{"text": "Ashish Vaswani"}]},
                                }
                            }
                        ]
                    }
                }
            }
        ).encode("utf-8")
        dblp_empty = json.dumps({"result": {"hits": {"hit": []}}}).encode("utf-8")

        def answer(request: ExchangeRequest) -> Response:
            host = request.target.host.lower()
            path = request.target.url
            if host == "api.crossref.org":
                if "query.bibliographic" in path:
                    return crossref_reply({"items": []})
                return Response(404, body=b"{}")
            if host == "api.openalex.org" and "search=" in path:
                return Response(200, body=b'{"results":[]}')
            if host == "api.datacite.org" and "zenodo" in path:
                return Response(200, body=datacite_body)
            if host == "api.openalex.org" and "retracted.1" in path:
                return Response(200, body=openalex_retracted)
            if host == "dblp.org":
                if "Attention" in path:
                    return Response(200, body=dblp_found)
                return Response(200, body=dblp_empty)
            return Response(404, body=b"{}")

        options = OnlineOptions(
            online=True,
            online_metadata=True,
            online_missing_doi=True,
            online_notices=True,
            online_grounding=True,
            online_providers=("crossref", "datacite", "openalex", "dblp"),
            online_provider_interval_seconds=0.1,
            online_max_requests=50,
        )
        findings = asyncio.run(
            check_online_references(
                self.root,
                "main.tex",
                options=options,
                resolver=public_resolver,
                transport=FakeTransport(answer),
            )
        )
        by_rule_key = {
            (f.rule, f.details.get("citation_key")): f
            for f in findings
            if f.details.get("citation_key")
        }
        # DataCite fallback caught the title mismatch on Zenodo DOI.
        zen_meta = by_rule_key[("online.metadata", "zen")]
        self.assertEqual(zen_meta.status, "failed")
        self.assertEqual(zen_meta.details["provider"], "DataCite")

        # OpenAlex retraction flag surfaced under NET005!
        ret_notice = by_rule_key[("online.notices", "retracted")]
        self.assertEqual(ret_notice.code, "NET005")
        self.assertEqual(ret_notice.status, "failed")
        self.assertEqual(ret_notice.details["provider"], "OpenAlex")

        # DBLP grounded Attention Is All You Need (passed) and flagged ghost (failed)!
        dblp_ground = by_rule_key[("online.citation_grounding", "dblp_ok")]
        self.assertEqual((dblp_ground.code, dblp_ground.status), ("NET009", "passed"))
        ghost_ground = by_rule_key[("online.citation_grounding", "ghost")]
        self.assertEqual((ghost_ground.code, ghost_ground.status), ("NET009", "failed"))

        # Reviewable TOML edit export produces valid [[bibliography_transform.field_edits]]
        # that round-trips cleanly through Fledge's own config loader (including expected_absent).
        toml_text = render_bib_edits_toml(findings)
        parsed = tomllib.loads(toml_text)
        edits = parsed["bibliography_transform"]["field_edits"]
        keys_fields = {(row["key"], row["field"]) for row in edits}
        self.assertIn(("zen", "title"), keys_fields)
        self.assertIn(("dblp_ok", "doi"), keys_fields)
        doi_row = next(row for row in edits if row["key"] == "dblp_ok" and row["field"] == "doi")
        self.assertTrue(doi_row.get("expected_absent"))

        from latexprep.workflow.config_loader import load_settings

        draft_path = self.root.parent / "draft-edits.toml"
        draft_path.write_text(toml_text, encoding="utf-8")
        loaded = load_settings(draft_path, {})
        self.assertGreaterEqual(len(loaded.bibliography_transform.field_edits), 2)

    def test_bib_edits_export_sanitizes_toml_rejects_ambiguous_and_preserves_venue_field(
        self,
    ) -> None:
        findings = [
            Finding(
                "online.metadata",
                "mismatch",
                status="failed",
                details={
                    "citation_key": "proc1",
                    "venue_field": "booktitle",
                    "comparisons": {
                        "venue": {
                            "matches": False,
                            "local": ["Old\x7fConf"],
                            "remote": ["New Conf"],
                        }
                    },
                },
            ),
            Finding(
                "online.missing_doi",
                "ambiguous",
                status="failed",
                details={
                    "citation_key": "ambig",
                    "outcome": "ambiguous_candidates",
                    "candidates": [
                        {"doi": "10.1000/a", "title_similarity": 0.99},
                        {"doi": "10.1000/b", "title_similarity": 0.99},
                    ],
                },
            ),
            Finding(
                "online.missing_doi",
                "non-doi",
                status="failed",
                details={
                    "citation_key": "nodoi",
                    "outcome": "candidate",
                    "candidates": [
                        {"doi": "https://openalex.org/W123", "title_similarity": 0.99},
                    ],
                },
            ),
        ]
        rendered = render_bib_edits_toml(findings)
        parsed = tomllib.loads(rendered)
        edits = parsed["bibliography_transform"]["field_edits"]
        self.assertEqual(len(edits), 1)
        self.assertEqual((edits[0]["key"], edits[0]["field"]), ("proc1", "booktitle"))
        self.assertEqual(edits[0]["expected"], "Old\x7fConf")

    def test_provider_parsers_malformed_shapes_and_title_tie_grounding(self) -> None:
        from latexprep.checks.online.crossref import CrossrefReplyError
        from latexprep.checks.online.http_session import OnlineClient
        from latexprep.checks.online.inputs import BibReferenceInput
        from latexprep.checks.online.providers import (
            check_citation_grounding,
            parse_datacite_work_reply,
            parse_dblp_search_reply,
            parse_openalex_search_reply,
            parse_openalex_work_reply,
        )

        # Malformed top-level JSON shapes raise CrossrefReplyError (never AttributeError).
        for parser in (
            parse_datacite_work_reply,
            parse_openalex_work_reply,
            parse_openalex_search_reply,
            parse_dblp_search_reply,
        ):
            with self.assertRaises(CrossrefReplyError):
                parser(b"[1, 2, 3]")

        # OpenAlex search parses DOI-less record into locator (not doi) and normalizes type.
        oa_search = json.dumps(
            {
                "results": [
                    {
                        "id": "https://openalex.org/W1",
                        "title": "Shared Paper Title",
                        "type": "article",
                        "publication_year": 2024,
                        "authorships": [{"author": {"display_name": "Bob Wrong"}}],
                    },
                    {
                        "id": "https://openalex.org/W2",
                        "doi": "https://doi.org/10.1000/match",
                        "title": "Shared Paper Title",
                        "type": "article",
                        "publication_year": 2024,
                        "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
                    },
                ]
            }
        ).encode("utf-8")
        cands = parse_openalex_search_reply(oa_search)
        self.assertEqual(cands[0].doi, "")
        self.assertEqual(cands[0].locator, "https://openalex.org/W1")
        self.assertEqual(cands[0].work_type, "journal-article")

        # Title tie evaluates author overlap across ALL close candidates (picks W2, not W1).
        ref = BibReferenceInput(
            key="tie",
            kind="article",
            path="refs.bib",
            line=1,
            values={"title": "Shared Paper Title", "author": "Ada Lovelace"},
            doi=None,
        )
        opts = OnlineOptions(
            online=True,
            online_grounding=True,
            online_providers=("openalex",),
            online_provider_interval_seconds=0.1,
        )

        async def run_ground(body: bytes):
            transport = FakeTransport(lambda _r: Response(200, body=body))
            client = OnlineClient(opts, resolver=public_resolver, transport=transport)
            return await check_citation_grounding(client, ref)

        grounded = asyncio.run(run_ground(oa_search))
        self.assertEqual(grounded.status, "passed")
        self.assertEqual(grounded.details["candidate_doi"], "10.1000/match")

        # Unparseable provider reply becomes inconclusive (never a clean "no match").
        broken = asyncio.run(run_ground(b"[not-an-object]"))
        self.assertEqual(broken.status, "inconclusive")

    def test_competing_doiless_candidate_malformed_work_and_dblp_only_preprint(self) -> None:
        # 1. A competing close DOI-less OpenAlex match blocks doi_edit_eligible on NET003.
        competing = json.dumps(
            {
                "results": [
                    {
                        "id": "https://openalex.org/W1",
                        "title": "A reference title",
                        "type": "article",
                        "publication_year": 2024,
                        "authorships": [{"author": {"display_name": "Ada Smith"}}],
                    },
                    {
                        "id": "https://openalex.org/W2",
                        "doi": "https://doi.org/10.1000/part2",
                        "title": "A reference title II",
                        "type": "article",
                        "publication_year": 2024,
                        "authorships": [{"author": {"display_name": "Ada Smith"}}],
                    },
                ]
            }
        ).encode("utf-8")
        opts_oa = options(online_missing_doi=True, online_providers=("openalex",))
        res_oa = self.run_providers(opts_oa, FakeTransport(Response(200, body=competing)))
        self.assertEqual(res_oa["online.missing_doi"].status, "inconclusive")
        self.assertFalse(res_oa["online.missing_doi"].details["doi_edit_eligible"])
        self.assertEqual(tomllib.loads(render_bib_edits_toml(list(res_oa.values()))), {})
        self.assertEqual(res_oa["online.requests"].details["job_requests"], 1)

        # 2. Crossref malformed JSON is NOT overwritten by a later OpenAlex 404.
        opts_multi = options(online_metadata=True, online_providers=("crossref", "openalex"))
        transport_bad = FakeTransport([Response(200, body=b"{not-json"), Response(404, body=b"{}")])
        res_bad = self.run_providers(opts_multi, transport_bad, include_doi=True)
        meta = res_bad["online.metadata"]
        self.assertEqual(meta.status, "inconclusive")
        self.assertEqual(meta.details["provider"], "Crossref")
        self.assertEqual(len(transport_bad.requests), 1)

        # 3. DBLP-only published_version falls through to DBLP title search for non-arXiv DOIs.
        self.write(
            "refs.bib",
            "@unpublished{pre,title={Preprint Study},author={Smith, Ada},year={2024},"
            "doi={10.1101/2024.01.01.000001}}\n",
        )
        dblp_pub = json.dumps(
            {
                "result": {
                    "hits": {
                        "hit": [
                            {
                                "info": {
                                    "title": "Preprint Study",
                                    "doi": "10.1000/published",
                                    "year": "2024",
                                    "type": "Journal Articles",
                                    "authors": {"author": [{"text": "Ada Smith"}]},
                                }
                            }
                        ]
                    }
                }
            }
        ).encode("utf-8")
        opts_dblp = options(online_published_versions=True, online_providers=("dblp",))
        findings = asyncio.run(
            check_online_references(
                self.root,
                options=opts_dblp,
                resolver=public_resolver,
                transport=FakeTransport(Response(200, body=dblp_pub)),
            )
        )
        by_rule = {f.rule: f for f in findings}
        pub = by_rule["online.published_version"]
        self.assertEqual(pub.details["provider"], "DBLP")
        self.assertEqual(pub.details["outcome"], "candidate")
