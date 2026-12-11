# Fledge architecture

Architecture based on [the requirements](requirements.md). The application uses Python with a CLI, a shared application core, and isolated tool execution. A later web interface calls the same job API; its deployment model remains open. [How Fledge works](docs/workflow.md) describes what each command does, and [What a pass does not cover](docs/limitations.md) the LaTeX that Fledge reads and what it does not check. The [module map](docs/modules.md) assigns every module of the `latexprep` subpackage hierarchy to one of its vertical layers and horizontally isolated slices and states its responsibility; [Code layout](#code-layout) below relates those layers to the components described here.

## Component diagram

Solid arrows show calls or access; return values are omitted. Dotted arrows identify the later web interface and optional network lookup. The core boxes are modules within one application.

```mermaid
flowchart TB
    cli["CLI"]
    web["Web interface — later"]
    settings["User settings"]

    subgraph core ["Shared application core"]
        jobs["Job runner: dependency scheduler, budgets, progress, cancellation"]
        project["Project discovery and workspace"]
        checks["Source, bibliography and PDF checks"]
        changes["Change planning and transformations"]
        verification["Packaging and verification gate"]
        reporting["Findings, diffs and reports"]

        jobs --> project
        jobs --> checks
        jobs --> changes
        jobs --> verification
        jobs --> reporting
    end

    cli -->|"Job requests and decisions"| jobs
    web -.->|"Same job API"| jobs
    settings -->|"Generic constraints and operations"| jobs

    input["Folder or ZIP; optional reference PDF"]
    workspace[("Per-job files: snapshot, staging, fresh extractions")]
    input -->|"Read only"| project
    project -->|"Owns file lifecycle"| workspace

    subgraph tools ["Restricted local tool execution"]
        runner["Tool adapters and process runner"]
        buildTools["LaTeX and bibliography engines"]
        formatTools["tex-fmt and bibliography cleanup tools"]
        pdfTools["PDF inspection and rendering"]
        runner --> buildTools
        runner --> formatTools
        runner --> pdfTools
    end

    checks -->|"Analyze"| runner
    changes -->|"Transform staging"| runner
    verification -->|"Build and compare"| runner

    metadata["Bibliographic metadata lookup — opt-in"]
    checks -.->|"Selected reference fields only"| metadata

    packages["Prepared sources, ZIP packages and PDFs"]
    reports["Terminal, compact, JSON, HTML and CI reports"]
    verification -->|"Release after required checks pass"| packages
    reporting -->|"Every outcome"| reports
```

The job runner supplies each module with the selected roots, effective settings, appropriate workspace paths, and accumulated results. Preparation changes sources only in staging. Checkers return findings and transformations return changes. The workflow decides whether a package is ready.

## Module responsibilities

| Module | Responsibility |
| --- | --- |
| Job runner | Validate configuration; schedule ready tasks within resource budgets; expose progress and cancellation; collect decisions and final status |
| Project discovery and workspace | Safely import ZIPs, preserve the input snapshot, discover roots and dependencies, manage isolated working directories |
| Checkers | Inspect source, references, metadata and PDF output; keep execution status, severity and evidence type separate |
| Change planning and transformations | Build a reviewable change plan; flatten paths with collision-safe renaming; format, clean bibliography and remove selected files |
| Packaging and verification | Build baselines and prepared copies, compare PDFs, write candidate packages, rebuild fresh extractions, control release |
| Reporting | Collect findings, path mappings, diffs and verification results for terminal, compact, JSON, HTML and CI output; a later web adapter reuses the same results |
| Tool adapters and process runner | Translate structured operations into bounded local tool invocations; capture diagnostics; enforce restricted file access and no network |

Build orchestration may use `latexmk` with the selected TeX engine and BibTeX/Biber. `tex-fmt` and bibliography tools sit behind adapters. PDF inspection and rendering use the Poppler command-line tools (`pdfinfo`, `pdftotext`, `pdftoppm`, `pdffonts` and related), with optional qpdf and MuPDF (`mutool`) adapters for object-level and drawing evidence. Internal path rewriting owns dependency-aware flattening. Third-party cleanup tools operate only within the selected change plan.

## Code layout

`latexprep` is organized as a two-dimensional subpackage architecture with strict vertical layering and horizontal slice isolation: a module imports only from its own layer and the layers below it, `workspace`/`tex`/`runtime` are mutually isolated peer layers, the eight `checks/*` slices are horizontally isolated, and `cli` calls `workflow` solely through `latexprep.workflow`. An architecture test (`tests/architecture/test_module_boundaries.py`) reads every import statement and fails on an upward import, on a cross-slice or peer-layer import, on a cycle, on private-module leakage, on `click` or `rich` outside `cli`, and on `pygls` outside `cli.lsp_server`.

| Layer | Components | Examples |
| --- | --- | --- |
| `cli` (+ `__main__`) | CLI, exit-code mapping, terminal, compact, JSON, HTML and CI reports, and the language server for editors | `cli.app`, `cli.exit_codes`, `cli.report_formats`, `cli.terminal_report`, `cli.html_report`, `cli.ci_annotations`, `cli.lsp_server` |
| `workflow` | Job runner: task scheduling, document runs, multi-document runs, staging, verification gate, publication and public facade | `workflow.job_runner`, `workflow.scheduler`, `workflow.document_run`, `workflow.multi_document`, `workflow.job_execution`, `workflow.staging`, `workflow.package_verification`, `workflow.publication`, `workflow.check_policy` |
| `transforms` | Copy-only source, bibliography, metadata and flat-layout transformations | `transforms.source_transform`, `transforms.bibliography_transform`, `transforms.flat_layout`, `transforms.metadata_source_edits` |
| `checks.*` | Eight isolated check slices (`bibliography`, `manuscript`, `pdf`, `submission`, `online`, `style`, `chktex`, `build`) | `checks.bibliography.checks`, `checks.pdf.measurements`, `checks.pdf.tools`, `checks.pdf.job_sessions`, `checks.online.http_session` |
| `build` | Isolated `latexmk` builds, engine selection, Biber toolchain sealing, LuaLaTeX font caches, build logs and `tex-fmt` formatting | `build.latexmk_build`, `build.biber_toolchain`, `build.font_cache`, `build.loaded_options`, `build.formatting` |
| `workspace` \| `tex` \| `runtime` | Three mutually isolated peer layers: project/ZIP import & presets, TeX/BibTeX source analysis, and restricted process/sandbox execution | `workspace.project`, `tex.tex_lexer`, `tex.source_graph`, `runtime.runner`, `runtime.sandbox` |
| `core` (+ `options`, `rules`) | Pure domain models, findings, reports (`Report` and `RedactedReport`), package inventory models, rules and triggers, validated settings, option schemas, resource budgets and cancellation | `core.findings`, `core.report`, `core.package_inventory`, `core.rules.rule_definition`, `core.rules.rules`, `core.settings`, `core.resource_budget`, `core.cancellation` |
| Package root (`__init__`) | Version metadata, silent library logger and lazy PEP 562 UI-independent public library facade | `latexprep` |

The layers refine the component diagram: checkers return findings and transformations return changes, so neither depends on `workflow`; `runtime` and `build` sit below `checks` because a check asks for a tool run through `runtime.command_runner.CommandRunner` and never starts a process itself; and `core.resource_budget` and `core.cancellation` live in `core` so lower layers share them without depending on `workflow`. Renderers consume a pre-redacted `RedactedReport` produced at the job boundary (`redact_report`) and never depend on or mutate a raw `Report`. Process exit-code mapping (`cli.exit_codes`) lives in `cli`, separated from the domain `Outcome` enum. Check-selection projection (`workflow.check_policy`) and catalogue classification (`workflow.rule_catalogue`) derive opt-in activation and option resets dynamically from `Rule.triggers` in `core.rules` instead of maintaining parallel check-to-setting tables.

## Preparation lifecycle

This view shows the required stage boundaries inside the job runner. Independent tasks within a stage may run concurrently, as described under parallel execution. The component diagram above shows ownership and dependencies.

```mermaid
flowchart TB
    importProject["Import folder or ZIP into an immutable snapshot"]
    baseline["Discover dependencies; build and check baseline"]
    plan["Plan enabled changes; resolve required decisions"]
    transform["Prepare staging: flatten paths, format, clean bibliography"]
    rebuild["Rebuild staging; rerun checks; compare with baseline"]
    preserved{"Required checks and preservation accepted?"}
    package["Write candidate source packages"]
    extract["Extract each exact package into a fresh workspace"]
    verify["Rebuild assigned roots; compare PDFs; inspect package"]
    ready{"All required package checks passed?"}
    deliver["Release prepared sources, ZIP packages and PDFs"]
    diagnostics["Report findings, diffs and unresolved decisions"]

    importProject --> baseline
    baseline -->|"Build succeeded"| plan
    baseline -->|"Failed or incomplete"| diagnostics
    plan -->|"Enabled changes resolved"| transform
    plan -->|"Decision or unsupported mapping"| diagnostics
    transform -->|"Completed"| rebuild
    transform -->|"Failed or incomplete"| diagnostics
    rebuild --> preserved
    preserved -->|"Yes"| package
    preserved -->|"No or inconclusive"| diagnostics
    package --> extract
    extract --> verify
    verify --> ready
    ready -->|"Yes"| deliver
    ready -->|"No or incomplete"| diagnostics
    deliver --> diagnostics
```

Once flat layout is enabled, supported file moves, collision renaming and reference updates run automatically. An unresolved mapping produces a precise finding. Merging all LaTeX content into one file remains a separate optional transformation.

Each separately delivered source package contains its own dependencies and is rebuilt independently. A supplementary dataset that is not a TeX document receives file and layout checks. When supplied, the reference PDF is compared separately with the original-source build and the final package build.

Every stage can produce diagnostics. A baseline failure still permits source inspection and proposed patches, but prevents a verified preparation result. Dry runs stop at the plan; explicitly requested diagnostic exports remain visibly unverified. Accepted exceptions are reported separately from a clean pass.

## Parallel execution

The Job Runner owns a bounded dependency scheduler. Each submission has a directed acyclic graph of tasks: a task can start when its prerequisite conditions are met and the required execution capacity is available. The first release uses one coordinating process, a bounded worker pool, and restricted tool subprocesses. Scheduling remains independent of the CLI so the web interface can reuse it later.

Each task declares its prerequisite results, input state, output locations, resource needs, timeout, and whether it is required for the requested result. Distinguish dependencies requiring successful artifacts from reporting and cleanup tasks requiring only completion; diagnostics must still run after failures. The scheduler rejects invalid dependencies and reports an unsatisfiable resource request instead of waiting indefinitely. Check logic stays in the checkers; the scheduler manages readiness, capacity, completion and cancellation.

### Tasks that can overlap

| Work | Parallel execution | Required boundary |
| --- | --- | --- |
| Source and bibliography checks | Run alongside baseline compilation | Read the immutable input snapshot |
| Independent document builds | Build different roots concurrently | Separate build directories; explicit dependencies for cross-document inputs |
| PDF and figure checks | Inspect fonts, metadata, geometry and figures concurrently | Consume a completed, immutable PDF from a successful build |
| Metadata lookups | Query independent references concurrently | Separate network client with provider-specific limits and request deduplication |
| Formatting | Compute changes for independent files concurrently | Workers produce patches or temporary outputs; the coordinator applies them |
| Flattening and citation-key changes | Apply as coordinated, ordered transformations | Complete project-wide mappings before any dependent operation starts |
| Final package verification | Rebuild independent source packages concurrently | Fresh extraction and isolated build directories for each package |

The initial analysis graph illustrates how compilation can overlap with source checks:

```mermaid
flowchart TB
    snapshot["Immutable project snapshot"]
    source["Source checks"]
    bibliography["Bibliography checks"]
    baseline["Baseline build"]
    fonts["Font and PDF checks"]
    figures["Figure checks"]
    join["Collect results and observed dependencies"]
    plan["Resolve change plan"]
    transform["Apply ordered transformations"]
    frozen["Freeze prepared sources"]
    verification["Rebuild, compare and verify packages"]

    snapshot --> source
    snapshot --> bibliography
    snapshot --> baseline
    baseline -->|"Successful build"| fonts
    baseline -->|"Successful build"| figures
    source --> join
    bibliography --> join
    fonts --> join
    figures --> join
    join --> plan
    plan -->|"Required decisions resolved"| transform
    transform --> frozen
    frozen --> verification
```

This graph shows the successful path; failure and incomplete-result handling follows the lifecycle above. Early source findings can be displayed immediately, but pruning and reference rewrites must wait for the required build, citation-usage and dependency evidence. Independently computed findings that depend on compiled evidence must be reconciled before the plan is applied.

### Resource budgets and workspace ownership

Use a shared CPU and memory budget, with additional concurrency limits for builds, PDF rendering and other expensive subprocesses. Network requests have their own bounded concurrency and provider rate limits. Account for subprocesses that create their own workers; separate pools must not each assume that all machine resources are available. A serial execution mode must remain available for diagnosis and equivalence checks.

Every build owns its temporary files, output directory and generated bibliography. Passes within one TeX/BibTeX/Biber build remain ordered by the build adapter. Cross-document inputs create explicit dependencies; a separately delivered package cannot obtain a missing dependency from another package's verification workspace.

One coordinator owns changes to each staging tree. Workers may compute disjoint formatting outputs in parallel, but they do not rename or rewrite shared project files independently. Apply the complete flattening map and cross-file citation changes in ordered phases. Run formatting before removing formatter directives. Readers and builds must never observe a partially transformed tree; freeze the prepared source state before rebuilding and packaging.

Parse source, bibliography and PDF content once per relevant input state where practical, then share immutable results explicitly with compatible checkers. `AnalysedSource` reuses one literal source analysis across checks, and `PdfJobSessions` (`pdf_job_scope`, owned by `JobExecution` and passed explicitly as a parameter rather than through implicit `ContextVar` state) shares frozen PDFs, memoized read-only Poppler/qpdf/mutool measurements, and page-render SHA-256 digests (`PageDigests`) for the life of one job, keyed by resolved path, size and modification time, and releases all state when the scope ends. Do not share mutable parser or PDF handles across workers unless the library supports it. Associate results with the input state, settings and tool versions that produced them, and invalidate dependent work when those inputs change. Kept `TEXMFVAR` and read-only TeX font caches (`font_cache`, `ToolRunner.keep_tex_cache`) avoid rebuilding font caches across passes while final archive verification still uses a fresh extraction without reused project build outputs.

### Results and failures

Workers return structured findings, artifacts and progress events to the Job Runner. `TaskReporter` collects task results, build evidence and typed `PackageInventory` models (`core.package_inventory`) into a `Report`, and sorts final findings by stable keys such as document, path/page, location and rule name. Before rendering, `redact_report` produces a credential-redacted `RedactedReport` snapshot (failing closed to a withheld `Outcome.ERROR` report if redaction limits are exceeded), which every presentation format renders without mutating raw job state. Domain `Outcome` values remain independent of CLI process exit codes, which `cli.exit_codes` maps cleanly (`0` passed/planned, `1` advisories, `2` accepted exceptions, `3` blocked, `4` error, `64` usage error, `70` internal error, `130` cancelled). Worker completion order may affect live progress but must not affect final conclusions, filename mappings or package contents. Timing and event-order information remain separate from deterministic findings.

A failed task prevents tasks requiring its successful output from running; independent checks and diagnostic collection may finish. An optional lookup failure does not cancel local analysis, while a required incomplete check prevents a successful preparation result. Cancellation stops queued work and the relevant subprocess trees, releases resource reservations, preserves diagnostics, and prevents incomplete packages from being released. A suspended review decision must not hold CPU or build slots.

For a future web service, queue submissions through the same scheduler with service-wide resource limits and fair allocation between jobs. Per-job limits alone are insufficient when several users submit projects simultaneously. Each job keeps its own workspace and cancellation scope. Selecting a distributed queue or remote workers is unnecessary for the first release.

The ordered chain of baseline build, transformations, prepared build and final-package rebuild remains. Choose concurrency defaults from representative project timings and peak memory measurements; no particular speedup is assumed.

## Boundaries

- **Input preservation:** Preparation leaves originals and the imported snapshot unchanged. Only an explicit `twin sync --apply` requests in-place prose edits. That workflow stages its candidate, checks for concurrent saves, backs up originals and rolls back failed writes. Tools receive only the job paths needed for their operation and declared toolchain resources.
- **Execution:** builds, formatting and PDF tooling run under resource and file-access limits. Shell escape and network access are disabled by default; imported executable configuration is not trusted implicitly. The sandbox layer (`sandbox`) exposes generic `SandboxBackend` isolation (`SeatbeltSandbox`, `BubblewrapSandbox`) with generic `SealedExecutable` and read-only tree grants, decoupled from tool-specific logic. On macOS, `biber_toolchain` prepares Biber's self-extracting universal binary as a runtime-owned, sealed single-architecture slice and warmed read-only payload inside the job's `.toolchain` directory and registers it through `ToolRunner.register_sealed_executable`; execution is granted only for that sealed copy, never for files in a writable workspace.
- **Network:** optional metadata lookup uses a separate bounded client outside the build sandbox. It receives only enabled reference fields and never gains access to arbitrary manuscript files.
- **Policy:** the application evaluates generic constraints supplied by the user. It contains no maintained publisher or venue profile catalog.
- **Interface:** structured job requests, progress, review decisions, findings and artifacts are shared by CLI and future web adapters. The language server (`fledge lsp`) is a second adapter inside the `cli` layer: for each document an editor opens or saves it sends the job request of `fledge inspect` for that document's project, one job at a time, and maps the redacted report to diagnostics (`cli.lsp_project`, `cli.lsp_diagnostics`, `cli.lsp_server`). A remote web deployment must add upload isolation, access control and retention controls before accepting projects.

The implementation uses Python 3.11 or later, an async coordinator, bounded task scheduling, and external LaTeX/Poppler/tex-fmt adapters. The CLI uses Click for commands and Rich for terminal reports, with compact and JSON output for agent handoff and automation, plus HTML and CI annotations. The language server uses pygls, an optional dependency that only `cli.lsp_server` imports. Preparation, analysis and verification remain reusable independently of the interface. A central catalogue (`rules` and data-only `*_rules.py` modules built on `Rule` and `SettingTrigger` in `rule_definition`) assigns stable check codes, links every code to behavioral unit tests and clean cases, and declares activating triggers consumed directly by `check_policy` and `rule_catalogue`. Static checks run Ruff (lint, formatting and Google-style docstrings), `pyrefly` across `src/latexprep` and `tests`, strict Sphinx documentation builds, and automated import-layer enforcement (`tests/architecture/test_module_boundaries.py`). Restricted execution uses macOS sandbox-exec or Linux Bubblewrap; unavailable isolation blocks builds. Every pull request runs a live Linux Bubblewrap smoke test (`live-linux-smoke` on Ubuntu 24.04), and manual and weekly CI runs execute the full live integration suites (`live-macos` and `live-linux` across both Ubuntu apt TeX Live and current TUG TeX Live).
