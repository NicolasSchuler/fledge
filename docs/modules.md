---
nosearch: true
---

# Module map

Fledge organizes `latexprep` into a two-dimensional subpackage architecture with strict
vertical layering and horizontal slice isolation. Look here before adding a module to
decide where it belongs and what it may import.

```text
cli (+ __main__)     command line, exit codes and report renderers (click / rich)
     |
workflow             job runner, scheduler, pipelines, policies and public facade
     |
transforms           copy-only source, bibliography, metadata and layout edits
     |
checks.*             8 isolated slices: bibliography, manuscript, pdf, submission,
                     online, style, chktex, build (zero cross-slice imports)
     |
build                latexmk builds, engines, Biber/font-cache, logs and formatting
     |
workspace | tex | runtime   three peer layers (each imports only core; zero cross-imports)
     |
core (+ options, rules)     pure domain models, settings, option schemas and rule catalogue
     |
root (__init__)             version metadata, silent logger and lazy public library facade
```

A module imports from its own layer and from layers below it, never from a layer above.
In addition: `workspace`, `tex` and `runtime` never import from one another; none of the
eight `checks/*` subpackages imports from any sibling `checks/*` subpackage; `_private`
modules and symbols are confined to their own subpackage; only `cli` imports `click` or
`rich`; and `cli` calls `workflow` solely through `latexprep.workflow` public exports.
These rules are enforced by `tests/architecture/test_module_boundaries.py` against `tests/module_layers.py`.

Module docstrings state each responsibility in more detail, and
the [contributor guide](development.md) describes how the subpackages work together.

## Package root

The top-level package marker: version metadata, silent library logger and lazy public library facade. (1 module)

| Module | Responsibility |
| --- | --- |
| `__init__` | Fledge: LaTeX submission preparation with an interface-independent core |

## Core domain, options and rules

Pure domain vocabulary, findings, reports, validated settings and option schemas, rule catalogues, limits, safety helpers and binary media readers. Imports only itself and the package root. (75 modules)

| Module | Responsibility |
| --- | --- |
| `core.__init__` | Core domain models, findings, reports, safety guards and shared utilities |
| `core._twin_reports` | Report and sync outcome records for `fledge twin` commands |
| `core.cancellation` | Cooperative cancellation: owned workers that finish before a cancellation propagates |
| `core.check_selection` | Validated public check selectors, independent of checker configuration |
| `core.defects` | Telling expected failures from defects, and describing a defect without any paths |
| `core.documentation_links` | Where the hosted documentation lives, for messages that send a researcher to it |
| `core.errors` | Expected failures that carry an actionable message, and the kinds callers tell apart |
| `core.execution_records` | Typed records of the `Report.execution` entries that jobs write and renderers show |
| `core.file_safety` | Safe file reads and writes shared by the build and output paths |
| `core.file_scan` | Bounded scans of supplied project files: an inventory and a byte budget for reading them |
| `core.finding_text` | Wording and bookkeeping shared by the checks that build findings |
| `core.finding_weight` | How hard a check hits when it does not pass: one mapping from outcome to severity |
| `core.findings` | Findings: one check's result, and the constructors for findings that no check produces |
| `core.languagetool_schema` | Shared LanguageTool JSON response parser, UTF-16 offset map and prose chunker |
| `core.limits` | Unit constants and the limits that more than one module shares |
| `core.measurement_findings` | Findings for configured PDF measurements: three-state outcomes that never pass by omission |
| `core.options.__init__` | Typed option dataclasses and TOML parsing helpers for Fledge settings |
| `core.options.author_record_options` | Validated option schema for explicit preamble author-record contracts |
| `core.options.bbl_options` | Validated option schema for shipped generated-bibliography (`.bbl`) checks |
| `core.options.bibliography_options` | Settings of the offline bibliography checks, validated when they are constructed |
| `core.options.bibliography_transform_options` | Validated option schema for explicit bibliography transformations |
| `core.options.build_check_options` | Validated option schema for opt-in build evidence checks (`[build_checks]`) |
| `core.options.formatting_options` | Validated option schema for TeX formatting (`[formatting_options]`) |
| `core.options.manuscript_check_options` | The `[manuscript_checks]` settings: which opt-in manuscript policies run |
| `core.options.manuscript_constraint_options` | Validated option schema for top-level manuscript declaration constraints |
| `core.options.metadata_privacy` | Options of the metadata privacy checks: selected source edits and identity terms |
| `core.options.online_options` | Settings, endpoint validation and address safety rules for opt-in online checks |
| `core.options.option_config` | Strict TOML conversion for grouped, immutable checker options, and the checks they share |
| `core.options.pdf_artwork_options` | Artwork policy options and the rules they switch on (no measurement code) |
| `core.options.pdf_check_options` | The option schema of the configured PDF measurements, and which checks it enables |
| `core.options.pdf_inspection_options` | Validated option schema for top-level PDF inspection acceptance policies |
| `core.options.prose_check_options` | Validated option schema for `[prose_checks]` linters, wordlists, readability and LanguageTool rules |
| `core.options.reporting_options` | Validated option schema for explicit scoped review decisions (`[reporting]`) |
| `core.options.source_transform_options` | Validated option schema for opt-in source transformations (`[source_transforms]`) |
| `core.options.structure_options` | Validated option schema for PDF structure checks (`[structure_checks]`) |
| `core.options.submission_options` | The `[submission_checks]` settings: what to scan a submission bundle for, and how |
| `core.options.workflow_options` | Options for packaging several documents and for comparing PDFs, independent of any publisher |
| `core.package_inventory` | Pure domain models for package content inventories |
| `core.path_safety` | Relative-path validation and containment checks for paths from settings, archives and tools |
| `core.pdf_previews` | Optional, bounded PNG previews kept outside serializable job reports |
| `core.png_support` | PNG framing shared by the encoder, the validator and the two readers (a leaf module) |
| `core.raster_pixels` | Bounded PNM raster reading and pixel analysis in C-speed stdlib byte operations (a leaf module) |
| `core.redaction` | Bounded credential redaction for complete, JSON/asdict-shaped report trees |
| `core.report` | The report a job produces, with its outcome, changes and sanitized serialization |
| `core.resource_budget` | Atomic CPU, memory and tool-class reservations shared by every expensive job operation |
| `core.rules.__init__` | Check rule definitions, families and the public rule catalogue |
| `core.rules.bibliography_check_rules` | Data-only catalogue entries for configurable offline bibliography checks |
| `core.rules.bibliography_transform_rules` | Data-only catalogue entries for explicit, atomic bibliography transformations |
| `core.rules.build_check_rules` | Data-only catalogue for checks over build and recorder evidence |
| `core.rules.chktex_rules` | Data-only catalogue entry for the optional chktex lint, whose warnings are suggestions |
| `core.rules.core_rules` | Data-only catalogue for the original source, packaging, build, PDF and comparison checks |
| `core.rules.loaded_options_rules` | Data-only catalogue for actual post-document kernel option evidence |
| `core.rules.manuscript_check_rules` | Data-only catalogue for explicitly selected manuscript structure checks |
| `core.rules.metadata_privacy_rules` | Data-only privacy entries for selected metadata edits and figure metadata scans |
| `core.rules.online_check_rules` | Data-only catalogue entries for explicitly selected remote reference checks |
| `core.rules.pdf_artwork_rules` | Data-only catalogue for explicit artwork measurements and review candidates |
| `core.rules.pdf_check_rules` | Data-only catalogue for optional PDF measurements and object policies |
| `core.rules.pdf_rule_names` | The names of the `pdf.*` rules reported for the manuscript PDF and its input figures |
| `core.rules.reporting_rules` | Data-only entries for explicit review and diagnostic reporting safeguards |
| `core.rules.rule_definition` | The shape of one catalogued check; data-only `*_rules.py` modules build these |
| `core.rules.rules` | Stable public check codes, descriptions, and behavioral test associations |
| `core.rules.runtime_rules` | Data-only catalogue for explicit build backend verification |
| `core.rules.source_graph_rules` | Data-only catalogue for the literal source graph |
| `core.rules.source_transform_rules` | Data-only diagnostic catalogue for explicitly selected source preparation |
| `core.rules.structure_rules` | Data-only catalogue for explicit author and PDF structure checks |
| `core.rules.style_rules` | Data-only catalogue for the style suggestions of the `STY` family |
| `core.rules.submission_check_rules` | Data-only catalogue entries for configurable local submission checks |
| `core.rules.submission_readiness_rules` | Data-only catalogue for cheap submission-readiness checks and their opt-in policies |
| `core.rules.workflow_rules` | Data-only catalogue for document packages and repeat builds |
| `core.setting_choices` | Closed sets of values that settings accept |
| `core.settings` | Validated `Settings` schema, defaults and TOML table mapping |
| `core.text_edits` | Offset-based text edits, byte-order-mark restoration and unified diffs of proposals |
| `core.text_safety` | Making untrusted text harmless for one output channel |
| `core.tiff_support` | Read the TIFF header shared by metadata scans and EXIF edits |
| `core.twin_model` | Versioned domain models, manifest JSON serialization and sync report records for prose twins |

## Workspace and archives

Project discovery, bounded snapshot import, ZIP validation, reproducible archive writing, presets and publication folders. Depends only on `core` (isolated from `tex` and `runtime`). (9 modules)

| Module | Responsibility |
| --- | --- |
| `workspace.__init__` | Project staging, archive validation, presets and settings discovery |
| `workspace.config_discovery` | Finding and reading the settings file of a job |
| `workspace.import_budget` | The limits that bound a project import, and the running count of what an import has used |
| `workspace.presets` | Opt-in example settings files shipped as package data |
| `workspace.project` | Copy a project folder or ZIP archive into a new, bounded, link-free snapshot |
| `workspace.project_archive` | Write a staged project folder as a reproducible submission ZIP archive |
| `workspace.project_names` | Names inside a project: normalization, collisions, portability and excluded metadata |
| `workspace.publication_folders` | The folders publication writes: the output marker, ownership checks and safe moves |
| `workspace.zip_validation` | Checks that make a ZIP archive safe to extract, before and while its entries are read |

## TeX and BibTeX source analysis

Bounded TeX and BibTeX lexers, literal source graph, expanded document view, citation graph, literal metadata readers and shared `.bib` readers. Depends only on `core` (isolated from `workspace` and `runtime`). (36 modules)

| Module | Responsibility |
| --- | --- |
| `tex.__init__` | Bounded LaTeX and BibTeX source lexing, graph resolution and expansion |
| `tex._twin_lex` | Low-level inline LaTeX scanning and escaping helpers for prose-twin projection |
| `tex._twin_metadata` | Aux numbering, zero-argument macro and BibTeX author extraction for prose twins |
| `tex.analysed_source` | One project's literal source analysis, built once and shared by the checks that read it |
| `tex.bibliography_files` | Finding and reading the .bib files of a project, within byte and count budgets |
| `tex.bibliography_preprints` | Whether a bibliography entry is a preprint, in the forms that common tools export |
| `tex.bibliography_venues` | Venue names of bibliography entries: how one is written, and the name it stands for |
| `tex.bibtex_layout` | Where the pieces of a parsed .bib entry sit in its text, and edits that cut them out |
| `tex.bibtex_names` | Family names in a BibTeX `author` field, read with BibTeX's own name syntax |
| `tex.bibtex_syntax` | Bounded BibTeX syntax reader shared by bibliography checks, transformations and lookups |
| `tex.citation_graph` | Literal citations, bibliography declarations and styles of one selected manuscript |
| `tex.comment_markers` | Words that mark unfinished work or a private note in manuscript text and comments |
| `tex.dead_regions` | Locate dead TeX regions (`\begin{comment}`, `\iffalse...\fi`, trailing text) for scanning and stripping |
| `tex.expanded_document` | The selected literal source graph read as one expanded document |
| `tex.inline_suppressions` | Suggestions silenced in the sources by a `% fledge: ignore CODE` comment |
| `tex.literal_metadata` | Literal manuscript metadata and `\DocumentMetadata` extraction from expanded TeX |
| `tex.literal_text` | Literal TeX text without expansion: shared command tables and plain-text reading |
| `tex.manuscript_vocabulary` | The command and environment vocabularies the opt-in manuscript policies share |
| `tex.package_headers` | Literal release metadata of the class and package files a build loaded |
| `tex.project_files` | The files of a project as the source graph inventories them, and how their names compare |
| `tex.prose_projection` | Aligned body-prose, clean-prose and annotated markup projections of an expanded TeX document |
| `tex.source_analysis` | Inspecting a project's sources without editing them: roots, dependencies and lint |
| `tex.source_command_checks` | Judging the commands of one parsed source: which ones the literal subset cannot follow |
| `tex.source_file_commands` | Which LaTeX commands read a project file, and how each names its file |
| `tex.source_findings` | Where the source graph records what it could not establish, and the wording it shares |
| `tex.source_graph` | Literal dependency graph of a LaTeX project, built on the bounded lexical subset |
| `tex.source_loading` | Reading one project source and lexing it, within the byte and command budgets |
| `tex.source_resolution` | Turning the file name in a command into the project file TeX would read |
| `tex.tex_commands` | TeX source vocabularies: file suffixes, math markers and command families |
| `tex.tex_comments` | Comments of a TeX source with their line numbers, and the private notes among them |
| `tex.tex_lexer` | Bounded lexical subset of LaTeX shared by source inspection, checks and transformations |
| `tex.tex_protected_regions` | Regions of TeX source that a tool must leave exactly as written |
| `tex.tex_spans` | Offset spans of the lexical subset: definitions, conditionals and where commands run |
| `tex.twin_projection` | Lossless LaTeX-to-twin inline projection and character-level provenance maps for `.txt` and `.md` |
| `tex.twin_segments` | Multi-file unmasked prose block segmentation and `.aux` numbering extraction over expanded TeX |
| `tex.uncertainty_reasons` | Why a literal declaration may not take effect where it is written |

## Restricted runtime and sandboxes

Fail-closed sandboxed subprocess execution, Seatbelt and Bubblewrap backends, process accounting, resource monitors and tool discovery. Depends only on `core` (isolated from `workspace`, `tex` and `build`). (12 modules)

| Module | Responsibility |
| --- | --- |
| `runtime.__init__` | Sandboxed external tool execution, process supervision and toolchain probing |
| `runtime.command_runner` | The port that checks use to run external tools, and the values it exchanges |
| `runtime.jvm_launcher` | Resolve JVM-backed CLI tools (LanguageTool, veraPDF) into direct, bounded and sandbox-safe OpenJDK invocations |
| `runtime.process_control` | Starting and stopping child processes so that none outlives a cancelled launcher |
| `runtime.process_table` | How the platform lists processes, and which registered command each one belongs to |
| `runtime.resource_monitor` | Process, memory and storage accounting for restricted tool commands |
| `runtime.runner` | Fail-closed local tool execution |
| `runtime.sandbox` | Restricted execution backends: macOS Seatbelt and Linux Bubblewrap |
| `runtime.tool_launch` | What every tool command starts with: resource-limit wrapper, environment and refusal check |
| `runtime.tool_versions` | Reading what a tool printed when asked for its version |
| `runtime.toolchain` | Locate installed tools and the system and distribution resources they may read |
| `runtime.toolchain_help` | Installation guidance when the TeX toolchain a build needs is missing |

## TeX build orchestration

Isolated `latexmk` builds, engine selection, Biber and LuaLaTeX font-cache preparation, build logs, recorder traces, loaded kernel options and `tex-fmt` formatting. (20 modules)

| Module | Responsibility |
| --- | --- |
| `build.__init__` | LaTeX compilation, bibliography backends, font caches and formatting |
| `build._texfmt_configuration` | Strict allowlist validator and clean synthesizer for project `tex-fmt.toml` |
| `build.biber_toolchain` | A sealed single-architecture Biber that macOS Seatbelt may execute |
| `build.bibliography_controls` | Which bibliography backend a build's fresh control files require |
| `build.build_bibliography` | Bibliography backends in one build: when to prepare Biber, and what the controls require |
| `build.build_dependencies` | Bounded fresh build evidence: the recorder trace and latexmk's rule database |
| `build.build_failure_help` | Next steps for build failures that Fledge's own restrictions cause |
| `build.build_fonts` | Fonts that a XeLaTeX or LuaLaTeX build loaded from this computer rather than the project |
| `build.build_log` | Findings from the bounded final-pass log of a LaTeX build and its bibliography tool's log |
| `build.build_recorder` | What the TeX recorder shows one build read, judged for build checks |
| `build.build_result` | What one isolated build returns: its findings, evidence and the report entries |
| `build.build_workspace` | The disposable workspace of one build: a bounded copy of the source and an output folder |
| `build.engine_selection` | Which TeX engine builds a document, and why; and what a project's latexmkrc would change |
| `build.font_cache` | A sealed per-job luaotfload font database that LuaLaTeX builds read instead of rebuilding it |
| `build.formatting` | Explicit tex-fmt adapter; computes patches without modifying the input |
| `build.generated_files` | Generated files that TeX reads back, what each holds and the tool that writes it |
| `build.latexmk_build` | Isolated latexmk builds of one main file, with fresh and bounded build evidence |
| `build.latexmk_command` | The latexmk command line of one build and the fixed Perl configuration it carries |
| `build.loaded_options` | Bounded post-document LaTeX kernel option evidence from disposable builds |
| `build.tex_installation` | Ask the TeX installation which files it holds, through `kpsewhich` under isolation |

## Isolated check slices

Eight horizontally isolated check slices (`bibliography`, `manuscript`, `pdf`, `submission`, `online`, `style`, `chktex`, `build`). No slice may import from any sibling check slice, and `_private` modules are confined to their own subpackage. (107 modules)

| Module | Responsibility |
| --- | --- |
| `checks.__init__` | Domain-specific check subpackages for manuscripts, PDFs, bibliographies and bundles |
| `checks.bibliography.__init__` | Bibliography integrity, citation matching, duplicate and style checks |
| `checks.bibliography._duplicates` | Search for entries that probably describe the same work |
| `checks.bibliography._field_checks` | Checks of the fields inside each bibliography entry |
| `checks.bibliography._hygiene` | Deterministic `.bib` hygiene checks: TeX escapes, authors, ISBN/ISSN, fields and BibTeX ordering |
| `checks.bibliography._results` | How the offline bibliography checks word and order their findings |
| `checks.bibliography.biber_datamodel` | Opt-in sandboxed `biber --tool --validate-datamodel` checks (`BIB119`) |
| `checks.bibliography.checks` | Offline citation coverage and field checks over a manuscript's declared bibliography |
| `checks.bibliography.index` | The entries of a set of .bib documents: their keys, aliases, relationships and reach |
| `checks.bibliography.integrity` | Offline integrity checks of the .bib files themselves |
| `checks.bibliography.styles` | The string macros that BibTeX styles define, so that they are not reported as undefined |
| `checks.bibliography.suggestions` | Optional advice about the entries of the .bib files: preprints, repeated DOIs and venues |
| `checks.build.__init__` | Build log, warning, overfull box and loaded-package policy checks |
| `checks.build.build_checks` | Explicit checks over complete build evidence, including transitive packages |
| `checks.chktex.__init__` | Optional ChkTeX linter integration, configuration and output parsing |
| `checks.chktex._configuration` | A project's `.chktexrc`: read it within bounds and refuse what is unsafe for chktex |
| `checks.chktex._output` | The warnings chktex printed, read strictly from the output format Fledge gives it |
| `checks.chktex.lint` | The optional chktex lint: chktex's warnings about a document's sources, as suggestions |
| `checks.manuscript.__init__` | Manuscript structure, constraint, metadata, float and author-record checks |
| `checks.manuscript._abstract_checks` | Citations and uppercase abbreviations in the abstract (`MAN003`, `MAN004`) |
| `checks.manuscript._built_names` | The names that a definition builds at run time instead of writing them out |
| `checks.manuscript._camera_ready_checks` | Camera-ready manuscript policies: boilerplate (`MAN020`), revision colors (`MAN021`), commands (`MAN022`) |
| `checks.manuscript._float_checks` | Captions, labels, references and descriptions of figures and tables (`MAN011` to `MAN016`) |
| `checks.manuscript._float_parts` | The spans inside a float whose captions and labels are not the float's own |
| `checks.manuscript._float_references` | The references to figures and tables, and the text a float check could not read |
| `checks.manuscript._heading_checks` | Heading depth, empty sections and required declarations (`MAN005`, `MAN006`, `MAN010`) |
| `checks.manuscript._layout_checks` | Layout override candidates (`MAN002`) and required or forbidden line numbers (`MAN017`) |
| `checks.manuscript._package_checks` | The direct package inventory, the allowlist (`MAN001`) and fixed output drivers (`MAN018`) |
| `checks.manuscript._reference_checks` | Hard-coded figure, table, section and equation numbers in prose (`MAN007`) |
| `checks.manuscript.author_records` | Explicit, user-configured author-record contracts in the literal preamble |
| `checks.manuscript.constraints` | Configurable constraints on the literal declarations of one selected source graph |
| `checks.manuscript.metadata_checks` | Metadata, ORCID identifiers and accessibility metadata (`MAN008`, `MAN009`, `MAN019`) |
| `checks.manuscript.policy_kernel` | What every opt-in manuscript policy shares: the reading, the outcome and the finding |
| `checks.manuscript.scan` | Literal declarations collected from the selected source graph, and the counts made of them |
| `checks.manuscript.structure_checks` | Opt-in, publisher-neutral checks of literal manuscript structures |
| `checks.manuscript.word_count` | Opt-in sandboxed TeXcount manuscript word-count checks (`MAN023`) |
| `checks.online.__init__` | Opt-in online citation, URL and Crossref verification checks |
| `checks.online.checks` | Explicit, bounded online reference checks; no rewriting or implicit networking |
| `checks.online.comparison` | Comparing a bibliography entry with the Crossref record of its DOI |
| `checks.online.crossref` | The Crossref REST API as the online checks use it: request URLs and typed replies |
| `checks.online.findings` | How the outcome of an online request reads in a report: findings, reasons and next steps |
| `checks.online.http_session` | Bounded requests to public hosts: connection, pacing, budget, redirects and caching |
| `checks.online.http_wire` | The HTTP/1.1 bytes of one request and its bounded response |
| `checks.online.inputs` | What an online check may send: bibliography entries and source links, bounded |
| `checks.online.languagetool` | Opt-in LanguageTool Plus and explicit server API prose check (`NET010`) |
| `checks.online.outcomes` | Request outcomes and redacted network errors shared by the online checks |
| `checks.online.pinned_dns` | Resolving a host name to public addresses without letting a slow resolver stall a job |
| `checks.online.providers` | Multi-provider remote metadata adapters (DBLP, OpenAlex, DataCite) and DOI-less citation grounding |
| `checks.online.public_url` | Which URLs and network addresses an online check may request, and how they are shown |
| `checks.pdf.__init__` | Built-PDF inventory, geometry, artwork, structure and visual comparison checks |
| `checks.pdf._artwork_drawings` | Artwork findings measured from the MuPDF trace of painted drawings |
| `checks.pdf._artwork_rendered` | Rendered-pixel artwork measurements: figure whitespace, edge ink, previews and contrast |
| `checks.pdf._artwork_trace` | MuPDF trace geometry: painted drawings with their placement, extent and active clip |
| `checks.pdf._inventory_policies` | Policies over Poppler inventories and qpdf evidence of associated MathML files |
| `checks.pdf._object_policies` | Bookmarks, transparency, OCGs, signatures, link integrity/borders, qpdf --check and XMP sync |
| `checks.pdf._print_and_conformance` | Optional veraPDF conformance, Ghostscript ink coverage/color pages, rich-black text and overprint |
| `checks.pdf._printer_marks` | Printer-mark candidates: short crop and registration strokes outside a trim region |
| `checks.pdf._rendered_margin_checks` | Rendered full-page margin-bleed detection with optional header/footer band exemptions |
| `checks.pdf._structure_tree` | The tagged structure tree of a PDF, read from qpdf's object data |
| `checks.pdf._type3_glyphs` | Type 3 glyph programs: do declared glyphs paint images, vector shapes, or both? |
| `checks.pdf.artwork` | Opt-in advisory artwork measurements of one PDF, composed from the artwork modules |
| `checks.pdf.comparison` | Bounded rendered and extracted-text comparison of two PDFs, with optional previews |
| `checks.pdf.geometry` | Page geometry, color and render-size arithmetic shared by the PDF measurements |
| `checks.pdf.inventory` | Bounded single-PDF inspection and explicitly configured acceptance policies |
| `checks.pdf.job_sessions` | The frozen PDFs, remembered measurements and page-render digests that one job shares |
| `checks.pdf.measurements` | Optional, bounded PDF measurements with explicit evidence boundaries |
| `checks.pdf.object_checks` | Catalog-language, annotation and action policies read from qpdf's object data |
| `checks.pdf.page_renders` | Render and compare the pages of two PDFs: page ranges per process, remembered digests |
| `checks.pdf.paint_checks` | Stroke-width, color-space, text-contrast and grayscale-separation measurements |
| `checks.pdf.qpdf_graph` | Read access to a PDF's objects through qpdf's JSON version 2 output |
| `checks.pdf.sparse_page_checks` | Sparse-page measurement: how much of each rendered page carries ink |
| `checks.pdf.structure_checks` | Bounded tagged-PDF structure observations and the structure option schema |
| `checks.pdf.text_geometry_checks` | Text size, printable bounds and overlap from Poppler text boxes with optional MuPDF refinement |
| `checks.pdf.tool_output` | Parsers for the text and XML that Poppler and MuPDF print about a PDF |
| `checks.pdf.tools` | Running PDF tools: argument builders, frozen inputs, sessions and measurements |
| `checks.style.__init__` | Opt-in LaTeX style suggestions for obsolete macros, references and typography |
| `checks.style._prose_adapters` | Sandboxed prose-linter adapters for `typos`, `harper-cli`, `vale` and `hunspell` |
| `checks.style._prose_config` | Shared wordlists, language mapping and allowlisted config staging for local prose linters |
| `checks.style._prose_extra_adapters` | Sandboxed adapters for `proselint`, GNU `diction`, GNU `style` and offline `languagetool` CLI |
| `checks.style._prose_postprocess` | Language gating, placeholder filtering and fair bounded selection for local prose linters |
| `checks.style._vale_config` | Offline `.vale.ini` and style-tree staging with fail-closed column-0 YAML validation |
| `checks.style.academic_prose` | Academic LaTeX prose suggestions (`STY316`, `STY404`-`STY406`) |
| `checks.style.editorial` | Editorial polish style suggestions (`STY204`, `STY308`-`STY315`) |
| `checks.style.obsolete` | Obsolete packages, package options and commands (`STY101`, `STY102`) |
| `checks.style.prose_lint` | Opt-in local prose linting (`STY402`) and GNU `style` readability analysis (`STY403`) |
| `checks.style.references` | Cross-reference suggestions: unused labels, doubled names, `\ref` to equations (`STY2xx`) |
| `checks.style.suggestions` | Optional style suggestions about the manuscript sources: the `STY` family |
| `checks.style.support` | What the style suggestions share: the prose view of a document and the finding per occurrence |
| `checks.style.typography` | Typography suggestions over the prose of the document body (`STY301` to `STY307`) |
| `checks.submission.__init__` | Submission bundle, privacy, readiness, BBL and figure metadata checks |
| `checks.submission._dead_regions` | Dead-region privacy scan over `\begin{comment}`, `\iffalse...\fi` and trailing text (`PRV008`) |
| `checks.submission._definitions` | The definitions of a project that may change what a submission field says |
| `checks.submission._scan_findings` | Findings for the matches of a submission scan, and the wording they share |
| `checks.submission._source_hygiene` | Package conflicts, distorted graphics, unnumbered labels, tabular footnotes and invisible Unicode |
| `checks.submission.bbl_checks` | Shipped generated bibliography (.bbl): presence, citation coverage and biblatex format |
| `checks.submission.bundle_checks` | Bounded, local submission-policy checks; never edit sources or execute TeX |
| `checks.submission.content_scan` | The single pass over every supplied file that finds identity terms, secrets and notes |
| `checks.submission.cross_doc_and_arxiv` | Cross-document `xr`/`xr-hyper` checks (`TEX021`) and arXiv `00README` validation/emission (`PKG009`) |
| `checks.submission.extra_image_metadata` | Read SVG, EPS, TIFF and WebP metadata for privacy checks |
| `checks.submission.figure_color_space` | The color space of raster figures against the family a venue requires (`PDF313`) |
| `checks.submission.generated_file_checks` | Shipped generated index, glossary and nomenclature files, and lists a build never got |
| `checks.submission.image_metadata` | Bounded scan of figure metadata for identity terms and home-folder paths |
| `checks.submission.image_metadata_decoders` | Bounded decoders of PNG and JPEG metadata blocks |
| `checks.submission.metadata_compare` | Compare extracted manuscript submission fields against a portal metadata JSON file |
| `checks.submission.pdf_metadata_reader` | Read PDF metadata for submission and privacy checks |
| `checks.submission.readiness_checks` | Cheap, deterministic submission-readiness checks over the literal source graph |
| `checks.submission.submission_text` | Bounded, source-only submission fields; unresolved content remains visible |

## Copy-only transformations

Copy-only source, bibliography, metadata, flat-layout, prose-twin and cleanup transformations over staged project copies. (18 modules)

| Module | Responsibility |
| --- | --- |
| `transforms.__init__` | Source, metadata, bibliography and project-layout transformations |
| `transforms._edits` | Operations of a bibliography proposal that need only the .bib files |
| `transforms._figure_references` | Resolve graphics references and check rewrites against project files |
| `transforms._keys` | Operations of a bibliography proposal that depend on the manuscript's citations |
| `transforms._proposal` | What a bibliography proposal is, and the helpers that its operations share |
| `transforms._twin_alignment` | Paragraph-resilient block alignment handling splits, merges, insertions and deletions |
| `transforms._twin_docx` | Bounded stdlib `.docx` XML paragraph reader for optional Grammarly Web export readback |
| `transforms._twin_tier3` | Context-bound Tier-3 block rewrite reconstruction for twin reconciliation |
| `transforms._twin_verify` | Post-patch verification of patched LaTeX sources in an independent snapshot |
| `transforms.bibliography_transform` | Explicit, atomic bibliography proposals for a supported literal source graph |
| `transforms.figure_optimization` | Copy-only figure optimization, SVG export and TikZ externalization in staging copies |
| `transforms.flat_layout` | Planning a flat layout: every shipped file at the top level, references rewritten to match |
| `transforms.image_metadata_edits` | Strip metadata from copied PNG and JPEG figures while preserving orientation |
| `transforms.metadata_source_edits` | Explicit literal metadata edits in copied TeX sources, and the final PDF recheck |
| `transforms.project_cleanup` | Propose the debris of a staged project that a submission should not contain |
| `transforms.source_transform` | Opt-in, copy-only source transformations for a bounded literal TeX subset |
| `transforms.twin_export` | Build sidecar manifests with source SHA-256 digests and render `.txt` or `.md` prose twins |
| `transforms.twin_sync` | Four-tier twin-to-LaTeX reconciliation, unified diffs and post-patch parse verification |

## Workflow orchestration

Job lifecycle, task scheduler, multi-document runs, PDF pipeline, staging, verification, publication, settings loading, check/review policies and `doctor` diagnostics. Exposes a public package facade for `cli`. (34 modules)

| Module | Responsibility |
| --- | --- |
| `workflow.__init__` | Workflow orchestration facade: jobs, settings loading, diagnostics and rule metadata |
| `workflow._twin_paths` | Validate input paths, confine active pointers and keep destinations disjoint |
| `workflow._twin_writes` | Stage twin files together and restore earlier contents on publication failure |
| `workflow.check_policy` | Project selected checks onto their activation options before dispatch |
| `workflow.config_loader` | Loading and layering validated settings from presets, files, TOML text and overrides |
| `workflow.coverage_hints` | Opt-in checks that a run did not perform because its settings left them off |
| `workflow.doctor` | Bounded setup diagnostics using application-owned sources and normal isolation |
| `workflow.document_backends` | Adapt build and PDF requests and require complete comparison evidence |
| `workflow.document_builds` | Schedule the baseline build and run staged rebuilds and repeats |
| `workflow.document_run` | One project's run: import, analysis, baseline, staged transformations and a verified package |
| `workflow.document_tasks` | Shared stage names, source results and verification inputs for one document |
| `workflow.job_context` | The request, settings and resources every stage of one job shares |
| `workflow.job_execution` | The resource budget, restricted runner, private workspace and deadline of one job |
| `workflow.job_report` | How a job's findings become its outcome: stage tags, blocking, check selection and review |
| `workflow.job_runner` | Application workflow entry point. Interfaces submit jobs; the job owns mutations and release |
| `workflow.main_selection` | Choosing the main file of a project: the configured one, else the only candidate root |
| `workflow.multi_document` | Several explicitly selected documents of one project, each checked and packaged independently |
| `workflow.optional_tool_tasks` | Optional external source-analysis tool tasks (`chktex`, `biber`, `texcount`, prose linters) |
| `workflow.package_inputs` | Select project inputs for one observed build, without modifying the source tree |
| `workflow.package_inventory` | Reconcile selection evidence with observed package files and existing ZIP sizes |
| `workflow.package_verification` | The last steps of preparation: archive the sources, rebuild from the ZIP, run final checks |
| `workflow.pdf_pipeline` | Run the configured PDF check groups together, for a source project or a lone PDF |
| `workflow.pdf_tasks` | Build baseline and final PDF tasks with their comparison prerequisites |
| `workflow.progress` | Document-scoped stage events and an adapter for string callbacks |
| `workflow.publication` | Publish verified packages, previews and reports into directories outside the input |
| `workflow.review_policy` | Explicit scoped review decisions: accepted exceptions and suppressed advisories |
| `workflow.rule_catalogue` | Classify registered checks and name their enabling settings for the CLI and docs |
| `workflow.scheduler` | Dependency scheduling of job tasks under the shared resource budget |
| `workflow.source_tasks` | Schedule source and submission checks for the original and the extracted tree |
| `workflow.staging` | Staging copies of an imported project: document selection, transformations and flattening |
| `workflow.standalone_checks` | Checks of one aspect without the build workflow: a PDF, the bibliography or formatting |
| `workflow.task_findings` | The findings that say how a scheduled task ended, and the contract readers rely on |
| `workflow.task_reporting` | How the tasks, builds and input selections of one document enter its report |
| `workflow.twin` | Job lifecycle for twin export, status, read-only patch, atomic apply, copies and build gating |

## Command line and report renderers

The `fledge` CLI entry points, exit codes, option helpers, terminal/compact/HTML/CI renderers, diagnostic bundles and logging. The only layer that may import `click` or `rich`, calling `workflow` solely through its public facade. (36 modules)

| Module | Responsibility |
| --- | --- |
| `__main__` | Run the command line when the package is executed as `python -m latexprep` |
| `cli.__init__` | Command-line interface, terminal rendering and report formatting for Fledge |
| `cli._previews` | The PDF-differences section of the HTML report: before and after page images |
| `cli._prose_report` | Compact prose section, repeated unknown-word digest and readability line across report formats |
| `cli._regions` | SVG diagrams of the page regions a PDF finding reports, for the HTML report |
| `cli._text` | Escaping of report values for the HTML renderers, and the links of check codes |
| `cli.app` | The `fledge` command line: commands, options and exit codes |
| `cli.bib_edits_export` | Export reviewable `[[bibliography_transform.field_edits]]` TOML drafts from online findings |
| `cli.ci_annotations` | GitHub Actions workflow annotations for a report, one escaped command per line |
| `cli.cli_completion` | Shell completion of check codes and main files for the `fledge` command line |
| `cli.cli_inputs` | Common command-line mistakes, turned into what was meant or into a clear usage error |
| `cli.cli_options` | The options, help layout and examples of the `fledge` commands |
| `cli.command_options` | Click option helpers and failure handling shared by the command adapters |
| `cli.command_settings` | The options of a job command and how they are layered into `Settings` |
| `cli.compact_report` | The compact report: short plain records for scripts and coding agents |
| `cli.diagnostic_bundle` | Explicitly unverified diagnostic ZIP exports of sanitized reports and diffs |
| `cli.diagnostic_logging` | Opt-in diagnostic log lines on stderr, for people reporting or investigating a problem |
| `cli.doctor_command` | CLI adapter for bounded local setup diagnostics |
| `cli.exit_codes` | Process exit codes for CLI commands and job outcomes |
| `cli.finding_evidence` | The place of a finding and the evidence excerpt reports show for it |
| `cli.finding_view` | One display view per finding, shared by every report renderer |
| `cli.html_report` | The offline HTML report: escaped evidence and no executable or remote resources |
| `cli.init_command` | `fledge init`: write a starter or preset fledge.toml without prompting |
| `cli.lsp_command` | `fledge lsp`: start the language server, or say how to install what it needs |
| `cli.lsp_diagnostics` | Editor diagnostics for a report: which findings an editor shows, where and how prominently |
| `cli.lsp_project` | The project a document belongs to in an editor, and one check of that project |
| `cli.lsp_server` | The language server: checks on open and save, one at a time, published as diagnostics |
| `cli.operational_titles` | The titles reports show for operational results, which have no catalogue entry |
| `cli.report_files` | Saving the report files a command was asked for |
| `cli.report_formats` | Report output formats, their registry and the dispatch commands use to write a final report |
| `cli.rule_catalogue_view` | Terminal views of the check catalogue: the list of checks and the explanation of one |
| `cli.submission_text_command` | CLI adapter for source-only submission text export |
| `cli.terminal_console` | The Rich consoles every command prints through |
| `cli.terminal_progress` | Progress on stderr: one live line on a terminal, phase-level lines when redirected |
| `cli.terminal_report` | The Rich terminal report, and plain rendering of it for tests and embedding |
| `cli.twin_command` | `fledge twin` CLI group (`export`, `sync`, `status`), diff rendering and exit codes |
