"""Lexical work shared by preflight and graph loading, with independent reader limits."""

from unittest.mock import patch

from latexprep.tex import source_loading
from latexprep.tex.analysed_source import AnalysedSourceCache
from latexprep.tex.source_analysis import discover_roots
from latexprep.tex.source_findings import FOREIGN_ENCODING_RULE, GraphFindings
from latexprep.tex.source_graph import SourceGraph
from latexprep.tex.source_loading import LoadBudget, SourceScans, load_source
from latexprep.tex.source_resolution import installation_query
from latexprep.tex.tex_lexer import MAX_COMMANDS, MAX_TOTAL_SOURCE_BYTES, ParseLimitExceeded
from tests.support import ProjectTestCase


class SourceScanTests(ProjectTestCase):
    """Reuse only a successful scan of the same text in the same project."""

    def test_discovery_lookup_and_graph_scan_each_file_once(self) -> None:
        self.write("main.tex", "\\documentclass{article}\n\\input{a}\\input{missing}")
        self.write("a.tex", "% \\ignored\n\\section{Test} \\verb|\\input{other}|")
        cache = AnalysedSourceCache()
        with patch.object(
            source_loading, "scan_commands", wraps=source_loading.scan_commands
        ) as scan:
            self.assertEqual(discover_roots(self.root, scans=cache.scans), ["main.tex"])
            self.assertEqual(scan.call_count, 2)
            query = installation_query(self.root, scans=cache.scans)
            self.assertEqual(query.candidates, ["missing.tex"])
            shared = cache.get(self.root, "main.tex").graph
            self.assertEqual(scan.call_count, 2)
            cache.clear()
            fresh = cache.get(self.root, "main.tex").graph
            self.assertEqual(scan.call_count, 4)
        self.assertEqual(shared.sources, fresh.sources)
        self.assertEqual(shared.findings, fresh.findings)
        self.assertEqual(shared.dependencies, fresh.dependencies)

    def test_changed_text_other_trees_and_mutable_lists_are_independent(self) -> None:
        scans = SourceScans()
        path = self.root / "paper.tex"
        with patch.object(
            source_loading, "scan_commands", wraps=source_loading.scan_commands
        ) as scan:
            scans.scan(path, r"\first").commands.clear()
            scans.scan(path, r"\first").commands.clear()
            self.assertEqual(scans.scan(path, r"\first").commands[0].name, "first")
            self.assertEqual(scans.scan(path, r"\second").commands[0].name, "second")
            scans.scan(self.root / "selected" / path.name, r"\first")
            self.assertEqual(scan.call_count, 3)

    def test_budget_and_encoding_still_apply_to_cached_text(self) -> None:
        scans = SourceScans()
        text = "\\section{Café au lait}"
        path = self.write("main.tex", text.encode("utf-8-sig"))
        scans.scan(path, text)
        findings = GraphFindings([], [])
        budget = LoadBudget()
        parsed = load_source(path.name, path, budget, findings, scans=scans)
        assert parsed is not None
        self.assertTrue(parsed.bom)
        self.assertEqual((budget.source_bytes, budget.commands), (path.stat().st_size, 1))
        self.write("main.tex", text.encode("latin-1"))
        foreign = load_source(path.name, path, budget, findings, scans=scans)
        assert foreign is not None
        self.assertTrue(foreign.foreign)
        self.assertFalse(foreign.bom)
        self.assertEqual(findings.uncertainties[-1].rule, FOREIGN_ENCODING_RULE)
        budget.commands = MAX_COMMANDS
        self.assertIsNone(load_source(path.name, path, budget, findings, scans=scans))
        self.assertEqual(findings.uncertainties[-1].rule, "source.command_limit")
        budget.source_bytes = MAX_TOTAL_SOURCE_BYTES
        self.assertIsNone(load_source(path.name, path, budget, findings, scans=scans))
        self.assertEqual(findings.uncertainties[-1].rule, "source.size_limit")

    def test_parse_errors_are_reported_again_by_the_graph(self) -> None:
        path = self.write("main.tex", r"\section{unclosed")
        scans = SourceScans()
        with self.assertRaises(ParseLimitExceeded):
            scans.scan(path, path.read_text())
        self.assertEqual(discover_roots(self.root, scans=scans), [])
        graph = SourceGraph.build(self.root, path.name, scans=scans)
        self.assertIn(path.name, graph.unparsed)
        self.assertTrue(graph.uncertainties)

    def test_exceeding_retention_limit_does_not_change_results(self) -> None:
        scans = SourceScans()
        path = self.root / "paper.tex"
        with (
            patch.object(source_loading, "MAX_SOURCE_BYTES", 5),
            patch.object(
                source_loading, "scan_commands", wraps=source_loading.scan_commands
            ) as scan,
        ):
            self.assertEqual(scans.scan(path, r"\section{X}"), scans.scan(path, r"\section{X}"))
            self.assertEqual(scan.call_count, 2)
