"""Check which online findings become reviewable DOI additions."""

from __future__ import annotations

import tomllib
from unittest.mock import patch

from click.testing import CliRunner

from latexprep.cli import cli
from latexprep.cli.bib_edits_export import render_bib_edits_toml
from latexprep.core.findings import Finding
from tests.online_support import FakeTransport, crossref_reply, crossref_work, public_resolver
from tests.support import ProjectTestCase


class BibliographyEditTests(ProjectTestCase):
    """Keep ambiguous or incomplete online evidence out of review drafts."""

    def test_only_a_supported_doi_reaches_the_review_draft(self) -> None:
        paper = self.write_project(
            {
                "fledge.toml": "[online_checks]\nonline_missing_doi = true\n",
                "refs.bib": (
                    "@article{entry,title={A reference title},author={Smith, Ada},year={2024}}"
                ),
            }
        )
        for case, items, permitted in (
            ("supported", [crossref_work()], True),
            ("other-author", [crossref_work(author=[{"family": "Jones"}])], False),
            ("other-year", [crossref_work(issued={"date-parts": [[2001]]})], False),
            ("ambiguous", [crossref_work(), crossref_work(DOI="10.1234/other")], False),
        ):
            draft = self.root / f"{case}.toml"
            transport = FakeTransport(crossref_reply({"items": items}))
            with (
                self.subTest(case=case),
                patch(
                    "latexprep.checks.online.http_session.JobResolver", return_value=public_resolver
                ),
                patch("latexprep.checks.online.http_session.exchange", new=transport),
            ):
                result = CliRunner().invoke(
                    cli,
                    [
                        "bib",
                        "check",
                        str(paper),
                        "--online",
                        "--emit-bib-edits",
                        str(draft),
                        "--json",
                    ],
                )
                self.assertIn(result.exit_code, (0, 1, 3), result.output)
                self.assertEqual(len(transport.requests), 1)
                values = tomllib.loads(draft.read_text(encoding="utf-8"))
                if permitted:
                    [edit] = values["bibliography_transform"]["field_edits"]
                    self.assertEqual(edit["replacement"], "10.1234/example")
                    self.assertTrue(edit["expected_absent"])
                else:
                    self.assertEqual(values, {})

    def test_incomplete_or_conflicting_candidates_never_pick_the_first_doi(self) -> None:
        def candidate(doi: str, *, incomplete: bool = False) -> Finding:
            """Produce a high-similarity candidate for a single citation key."""
            return Finding(
                "online.missing_doi",
                "candidate",
                status="failed",
                incomplete=incomplete,
                details={
                    "citation_key": "entry",
                    "outcome": "candidate",
                    "doi_edit_eligible": True,
                    "candidates": [{"doi": doi, "title_similarity": 1.0}],
                },
            )

        for findings in (
            [candidate("10.1234/one", incomplete=True)],
            [candidate("10.1234/one"), candidate("10.1234/two")],
        ):
            with self.subTest(count=len(findings)):
                self.assertEqual(tomllib.loads(render_bib_edits_toml(findings)), {})

    def test_published_version_is_excluded_and_provider_comment_is_single_line(self) -> None:
        published = Finding(
            "online.published_version",
            "published version",
            status="failed",
            details={
                "citation_key": "preprint",
                "outcome": "candidate",
                "doi_edit_eligible": True,
                "candidates": [{"doi": "10.1234/pub", "title_similarity": 1.0}],
            },
        )
        self.assertEqual(tomllib.loads(render_bib_edits_toml([published])), {})
        hostile_provider = Finding(
            "online.metadata",
            "mismatch",
            status="failed",
            details={
                "citation_key": "entry",
                "provider": "Crossref\n[[injected]]\nkey = 'evil'",
                "comparisons": {
                    "title": {"matches": False, "local": ["Old"], "remote": ["New"]},
                },
            },
        )
        rendered = render_bib_edits_toml([hostile_provider])
        parsed = tomllib.loads(rendered)
        self.assertEqual(list(parsed), ["bibliography_transform"])
        self.assertNotIn("\n[[injected]]", rendered)
