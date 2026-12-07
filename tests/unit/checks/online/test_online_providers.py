"""Unit tests for DataCite, OpenAlex, DBLP providers, NET009 grounding and --emit-bib-edits."""

from __future__ import annotations

import asyncio
import json
import tomllib

from latexprep.checks.online.checks import check_online_references
from latexprep.checks.online.http_session import ExchangeRequest
from latexprep.checks.online.http_wire import Response
from latexprep.cli.bib_edits_export import render_bib_edits_toml
from latexprep.core.options.online_options import OnlineOptions
from tests.online_support import FakeTransport, public_resolver
from tests.support import ProjectTestCase


class OnlineProviderTests(ProjectTestCase):
    """Test DataCite, OpenAlex, DBLP providers, NET009 grounding and TOML edit export."""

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
                return Response(404, body=b"{}")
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
        from latexprep.core.findings import Finding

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
