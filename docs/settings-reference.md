# Settings reference

This page lists every setting you can write in `fledge.toml` or in the `[tool.fledge]`
table of `pyproject.toml`. Find a setting by name to see its type, its default, the values
it accepts, the checks it affects and what it does.

The Default column shows Fledge's built-in default. A setting you leave out keeps that
default, unless a preset you use sets it. In the Default column, *unset* means that the
setting has no value until you give it one: the check it controls stays off, or Fledge
works the value out itself, as the description says.

To get something done, such as choosing a preset, selecting checks or setting a page
limit, start with [configuration](configuration.md). The [check catalogue](checks.md)
explains what each check looks for and how to fix its findings. The tables below are
generated from Fledge's code, so they match this version of Fledge.

```{note}
New after Fledge 0.4.0: this page follows the development version, so it lists
settings that 0.4.0 does not have, such as `[checks] advisory`, `missing_optional_tools`
and the `[prose_checks]` table. [Install the development version](installation.md#install-development-version)
to use them before the next release.
```

**Similar names, different checks.** A few settings look alike but belong to
different checks. They are independent: set whichever applies, or both with
different values.

- **`min_stroke_width_pt`** exists in two places. Under `[pdf_checks]` it enables
  `PDF213`, which reads the stroke width that MuPDF reports for each drawn stroke and
  scales it by the placement transform, but only where that transform is uniform;
  hairlines and nonuniform transforms are not measured. Under
  `[rendered_pdf_artwork]` and `[included_figure_artwork]` it enables `PDF309`, which
  measures the thickness of each straight segment perpendicular to its direction after
  a full affine transform, so it also catches a figure that was stretched in one
  direction (curves and text still need a uniform transform). `rendered_pdf_artwork`
  applies it to the final PDF and `included_figure_artwork` to each included PDF
  figure.
- **`require_embedded_fonts`** is a top-level setting that requires every font in the
  final PDF to be embedded (`PDF104`). **`require_embedded_figure_fonts`**, under
  `[pdf_checks]`, applies the same requirement to each PDF figure you include
  (`PDF212`).

% Begin generated settings: run scripts/generate_check_docs.py; do not edit by hand.

The top-level settings come first, then the 18 configuration tables in alphabetical order, then the 9 record schemas of nested tables. Former setting names that still work: `figure_artwork` (now `included_figure_artwork`), `format` (now `apply_formatting`), `pdf_artwork` (now `rendered_pdf_artwork`).

## Top-level settings

### General, build and runtime

Top-level workflow, execution, sandbox and import limits.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `match_source_pdf_metadata` | array of string | `[]` | — | `PDF207` | The source-document fields (`title`, `author`) that a PDF property must match. |
| `main` | string | *unset* | — | — | The main file; unset picks it when exactly one file declares a document class. |
| `layout` | `"preserve"` \| `"flat"` | `"preserve"` | — | — | The package layout. |
| `engine` | `"auto"` \| `"pdflatex"` \| `"xelatex"` \| `"lualatex"` | `"auto"` | — | — | The TeX engine, or `auto` to follow the main file's `% !TEX program` comment and otherwise build with pdfLaTeX. |
| `bibliography_backend` | `"auto"` \| `"bibtex"` \| `"biber"` | `"auto"` | — | — | The bibliography tool, or `auto`. |
| `apply_formatting` | boolean | `false` | — | `FMT002`, `FMT003`, `FMT004`, `FMT101` | Whether preparation applies the formatting (`--format`). |
| `normalize_doi` | boolean | `false` | — | — | Whether preparation normalizes DOIs. |
| `cleanup` | boolean | `true` | — | — | Whether preparation removes debris (`--no-cleanup` turns it off). |
| `jobs` | integer | *the number of CPUs, at most 4* | `1..64` | — | How many operations may run at once (`--jobs`); 1 runs them one after another. |
| `build_jobs` | integer | `1` | `1..64` | — | How many builds may overlap. |
| `render_jobs` | integer | *half the CPUs, between 1 and 4* | `1..64` | — | How many PDF pages may be rendered at once (`--render-jobs`). |
| `memory_mb` | integer | `2048` | `>= 256` | — | The memory shared by all running tools, in MiB. |
| `build_memory_mb` | integer | `1024` | `>= 128` | — | The memory of one build command, in MiB. |
| `timeout_seconds` | integer | `120` | `>= 1` | — | The time limit of one tool command, in seconds. |
| `job_timeout_seconds` | integer | `600` | `>= 1` | — | The deadline of the whole job, in seconds. |
| `max_temporary_bytes` | integer | `2_147_483_648` | `>= 1` | — | The temporary data the whole job may hold, in bytes. |
| `source_date_epoch` | integer | *unset* | `0..253_402_300_799` | — | A fixed source date for the builds, in seconds since the epoch; unset uses the time the job starts. |
| `max_files` | integer | `10_000` | `>= 1` | — | How many files and folders together an import may hold. |
| `max_bytes` | integer | `268_435_456` | `>= 1` | `PKG303` | The fallback of the two byte limits below. |
| `max_import_bytes` | integer | *unset* | `>= 1` | `PKG303` | The combined size of an import; unset follows `max_bytes`. |
| `max_generated_file_bytes` | integer | *unset* | `>= 1` | — | The size of any one file a tool writes or opens; unset follows `max_bytes`. |
| `max_depth` | integer | `32` | `>= 1` | — | How many folder levels an import may hold. |
| `max_pages` | integer | *unset* | `>= 1` | `PDF001` | The page limit of the document; unset means no limit. |
| `missing_optional_tools` | `"fail"` \| `"warn"` \| `"skip"` | `"fail"` | — | — | How to treat checks whose optional external tool (such as `qpdf`, `mutool`, `pdftohtml`, `verapdf` or `gs`) is not installed: `fail` (exit 4), `warn` (downgrade errors to warnings) or `skip` (record as an informational skipped note). |

### Formatting line layout

These formatting settings are written at the top level, not inside `[formatting_options]`.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `wrap_length` | integer | `80` | `20..1000` | `FMT001` | The line length tex-fmt wraps at (`--wraplen`). |
| `tab_size` | integer | `2` | `1..16` | `FMT001` | The indentation width tex-fmt uses (`--tabsize`). |

### Manuscript constraints

The constraints a manuscript must meet; an unset value is not checked.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `expected_document_class` | string | *unset* | — | `TEX101` | The document class the manuscript must declare. |
| `required_class_options` | array of string | `[]` | — | `TEX102` | The class options that must be declared. |
| `forbidden_class_options` | array of string | `[]` | — | `TEX102` | The class options that must not be declared. |
| `forbidden_packages` | array of string | `[]` | — | `TEX103` | The packages that must not be declared directly. |
| `require_abstract` | boolean | `false` | — | `TEX104` | Whether one nonempty abstract is required. |
| `abstract_min_words` | integer | *unset* | `>= 0` | `TEX105` | The fewest source words the abstract may have. |
| `abstract_max_words` | integer | *unset* | `>= 0` | `TEX105` | The most source words the abstract may have. |
| `keywords_min_count` | integer | *unset* | `>= 0` | `TEX106` | The fewest keyword phrases allowed. |
| `keywords_max_count` | integer | *unset* | `>= 0` | `TEX106` | The most keyword phrases allowed. |
| `required_sections` | array of string | `[]` | — | `TEX107` | The headings that must be present. |

### PDF inspection policies

The acceptance policies of the PDF inspection; an unset option enables nothing.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `expected_page_width_pt` | number | *unset* | `> 0` | `PDF101` | The expected page width; set together with the height. |
| `expected_page_height_pt` | number | *unset* | `> 0` | `PDF101` | The expected page height; set together with the width. |
| `page_size_tolerance_pt` | number | `1.0` | `>= 0` | `PDF101`, `PDF102` | How far a page size may differ from the expected one, and how far the page sizes may spread when they must be consistent. |
| `require_consistent_page_size` | boolean | `false` | — | `PDF102` | Whether every page must have the same size, within the tolerance. |
| `min_image_dpi` | number | *unset* | `> 0` | `PDF103` | The lowest effective resolution of a raster placement on both axes. |
| `exclude_image_masks` | boolean | `false` | — | `PDF103`, `PDF114`, `PDF115` | Whether `mask` and `smask` entries are excluded from raster resolution, distortion and encoding policies. |
| `require_embedded_fonts` | boolean | `false` | — | `PDF104` | Whether every reported font must be embedded. |
| `forbid_type3_fonts` | boolean | `false` | — | `PDF105` | Whether Type 3 fonts are forbidden. |
| `forbid_encryption` | boolean | `false` | — | `PDF106` | Whether the PDF must not be encrypted. |
| `forbid_forms` | boolean | `false` | — | `PDF107` | Whether the PDF must not hold a form. |
| `forbid_javascript` | boolean | `false` | — | `PDF108` | Whether the PDF must not hold JavaScript. |
| `forbid_attachments` | boolean | `false` | — | `PDF109` | Whether the PDF must not hold embedded files. |
| `allow_accessibility_associated_files` | boolean | `false` | — | `PDF109` | When `forbid_attachments` is enabled, allow PDF/UA-2 accessibility associated files (such as MathML `.xml` payloads). |
| `require_unicode_maps` | boolean | `false` | — | `PDF110` | Whether reported non-math fonts must carry a ToUnicode CMap. |
| `require_subset_fonts` | boolean | `false` | — | `PDF111` | Whether reported non-Type-3 fonts must be subsetted. |
| `allowed_font_families` | array of string | `[]` | — | `PDF112` | Font base-name prefixes/families allowed in the PDF. |
| `forbidden_font_families` | array of string | `[]` | — | `PDF112` | Font base-name prefixes/families forbidden in the PDF. |
| `min_pdf_version` | string | *unset* | — | `PDF113` | Minimum PDF version (such as `"1.4"`); unset means no minimum. |
| `max_pdf_version` | string | *unset* | — | `PDF113` | Maximum PDF version (such as `"1.7"`); unset means no maximum. |
| `max_image_aspect_distortion` | number | *unset* | `> 0` | `PDF114` | The largest allowed ratio of an image placement's higher effective DPI to its lower one; it must be greater than `1.0`, and unset means no limit. |
| `forbidden_image_encodings` | array of string | `[]` | — | `PDF115` | Disallowed `pdfimages` encoding names (such as `"jbig2"`, `"jpx"`). |
| `max_image_bpc` | integer | *unset* | `>= 1` | `PDF115` | Maximum allowed bits per component for raster images; unset means no limit. |
| `max_image_bytes` | integer | *unset* | `>= 1` | `PDF115` | Maximum allowed compressed stream size in bytes for one raster image; unset means no limit. |
| `max_image_dpi` | number | *unset* | `> 0` | `PDF115` | Maximum allowed effective DPI on either axis for a raster placement; unset means no limit. |

## Configuration tables

### `[bibliography_checks]`

Which offline bibliography checks run and how strictly.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `check_citation_coverage` | boolean | `true` | — | `BIB101` | Whether to resolve citation keys against the declared bibliography resources. |
| `check_uncited_entries` | boolean | `true` | — | `BIB102` | Whether to report entries that no citation reaches. |
| `all_roots` | boolean | `false` | — | `BIB101`, `BIB102`, `BIB103` | Whether citation usage is unioned across every root instead of taken from one root. |
| `required_fields` | array of [string, array of string] pairs | `[]` | — | `BIB103` | Pairs of an entry type (or `'*'`) and the fields it must have; a field may be alternatives such as `"doi\|url"`. |
| `doi_entry_types` | array of string | `[]` | — | `BIB104` | The entry types (or `'*'`) whose missing DOI is reported. |
| `check_page_ranges` | boolean | `true` | — | `BIB105` | Whether to check the syntax of page ranges. |
| `check_urls` | boolean | `true` | — | `BIB106` | Whether to check the syntax of URLs. |
| `check_capitalization` | boolean | `false` | — | `BIB107` | Whether to flag title capitalization that a style may lose. |
| `check_fuzzy_duplicates` | boolean | `false` | — | `BIB108` | Whether to look for entries with similar titles. |
| `fuzzy_duplicate_threshold` | number | `0.93` | `>0` and `<=1` | `BIB108` | The title similarity at or above which two entries are reported as possible duplicates, greater than 0 and at most 1. |
| `check_tex_escapes` | boolean | `false` | — | `BIB114` | Whether to flag unescaped TeX specials (`&`, `%`, `#`, `_`) in literal text fields and raw non-ASCII bytes under classic BibTeX. |
| `check_author_syntax` | boolean | `false` | — | `BIB115` | Whether to flag malformed `author`/`editor` name lists (literal `et al.`, semicolon/ampersand separators, dangling `and`, unbraced orgs). |
| `check_identifiers` | boolean | `false` | — | `BIB116` | Whether to validate ISBN-10, ISBN-13, and ISSN checksums. |
| `check_field_hygiene` | boolean | `false` | — | `BIB117` | Whether to flag placeholder years, quoted month names, empty fields, single-hyphen page ranges, over-braced whole titles, and reference-manager bloat fields. |
| `check_bibtex_ordering` | boolean | `false` | — | `BIB118` | Whether to flag classic single-pass BibTeX ordering errors (`crossref` parent before child and `@string` used before definition). |
| `validate_biber_datamodel` | boolean | `false` | — | `BIB119` | Whether to run `biber --tool --validate-datamodel` on selected `.bib` files (`BIB119`). |
| `biber_no_std_macros` | boolean | `false` | — | `BIB119` | Pass `--nostdmacros` to Biber datamodel validation so standard month macros are not implicitly predefined. |
| `biber_no_xname` | boolean | `false` | — | `BIB119` | Pass `--noxname` to Biber datamodel validation to disable extended name parsing heuristics. |
| `biber_extra_entry_types` | array of string | `[]` | — | `BIB119` | Additional lowercase entry types (such as `"software"` or `"dataset"`) synthesized into a temporary Fledge-owned Biber datamodel. |
| `biber_extra_fields` | array of string | `[]` | — | `BIB119` | Additional lowercase literal fields synthesized into a temporary Fledge-owned Biber datamodel for all entry types. |
| `max_references` | integer | *unset* | `>= 1` | `BIB120` | Maximum allowed count of cited/included bibliography entries (`BIB120`). |

### `[bibliography_transform]`

Which bibliography transformations to propose; all are off by default.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `format_entries` | boolean | `false` | — | `BIB201` | Whether to give the entries a lossless field layout. |
| `remove_fields` | array of string | `[]` | — | `BIB202` | The names of the fields to remove; relationship fields are not accepted. |
| `cited_only` | boolean | `false` | — | `BIB203` | Whether to remove the entries that no citation reaches. |
| `key_renames` | array of [string, string] pairs | `[]` | — | `BIB204` | Pairs of an old key and its new key. |
| `merge_keys` | array of [string, string] pairs | `[]` | — | `BIB204` | Pairs of a donor key and the target key that replaces it. |
| `field_edits` | array of [`FieldEdit`](#fieldedit) | `[]` | — | `BIB205` | Guarded edits of single bibliography fields. Expected and replacement are literal contents, including any TeX brace protection; `expected_absent = true` stands for an absent field, and `remove = true` removes the selected field. |
| `order_entries` | boolean | `false` | — | `BIB206` | Whether to sort each document's entries by key. |
| `strip_manager_fields` | boolean | `false` | — | `BIB202` | Whether to strip reference-manager bloat fields (`file`, `local-url`, `bdsk-file-*`, `mendeley-groups`, etc.) from copied `.bib` files. |

### `[build_checks]`

The opt-in checks over build evidence and their explicit policies.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `overfull_tolerance_pt` | number | *unset* | `>= 0` | `BLD101` | The largest overfull box allowed, in TeX points; unset skips the tolerance check. |
| `inventory_loaded_packages` | boolean | `false` | — | — | Whether to report every class and package file the build recorder observed. |
| `inventory_loaded_options` | boolean | `false` | — | `BLD301` | Whether the options of loaded packages are inventoried; a build that collected no option evidence then gets an unavailable finding. |
| `allowed_loaded_packages` | array of string | *unset* | — | `BLD102` | The class and package filenames the build may load; unset means no allowlist. |
| `forbidden_loaded_packages` | array of string | `[]` | — | `BLD102` | The class and package filenames the build must not load. |
| `required_loaded_packages` | array of string | `[]` | — | `BLD102` | The class and package filenames the build must load. |
| `minimum_package_dates` | array of [string, string] pairs | `[]` | — | `BLD103` | Pairs of a class or package filename and the earliest release date its header may declare. |
| `check_local_package_shadows` | boolean | `false` | — | `BLD104` | Whether to look up a system counterpart of every loaded local class or package. |
| `expected_texlive_year` | integer | *unset* | `1996..2100` | `BLD105` | The TeX Live release the build should use; unset only records the distribution. |
| `max_build_passes` | integer | `5` | `1..10` | — | Maximum latexmk compilation passes (1 to 10, default 5). |
| `bibtex_min_crossrefs` | integer | *unset* | `1..10_000` | — | Optional `-min-crossrefs` threshold passed to BibTeX (1 to 10000); unset keeps BibTeX's built-in default. |

### `[checks]`

Filter configured checks; selection never supplies missing options or consent.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `select` | array of string | `["ALL"]` | — | — | The selectors of the checks to run. |
| `ignore` | array of string | `[]` | — | — | The selectors of the checks to leave out. |
| `advisory` | array of string | `[]` | — | — | The selectors of the checks that run and are reported as warnings: a violation or an undecided result of one never blocks. |

### `[formatting_options]`

How tex-fmt is run and judged: exclusions, blank-line policy, and tex-fmt style knobs. `wrap_length` and `tab_size` are written at the top level, not in this table.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `exclude` | array of string | `[]` | — | `FMT102` | Glob patterns, relative to the project, of sources not to format. |
| `blank_lines` | `"formatter"` \| `"preserve"` \| `"collapse"` | `"formatter"` | — | `FMT103` | The blank-line policy: `formatter` leaves blank lines to tex-fmt, `preserve` rejects a proposal that moves a paragraph separator, and `collapse` keeps one blank line of every unprotected run. |
| `wrap` | boolean | *unset* | — | — | Whether tex-fmt wraps long lines (`wrap` in `tex-fmt.toml`); unset adopts the project `tex-fmt.toml` setting, which defaults to `true`. |
| `wrap_min` | integer | *unset* | `1..1000` | — | Minimum wrapped line length (`wrapmin` in `tex-fmt.toml`); unset lets tex-fmt derive it from `wrap_length`. |
| `use_tabs` | boolean | *unset* | — | — | Whether tex-fmt indents with tabs instead of spaces (`tabchar`); unset adopts the project `tex-fmt.toml` setting, which defaults to spaces. |
| `format_tables` | boolean | *unset* | — | — | Whether tex-fmt aligns `&` columns in tabular environments; unset adopts the project `tex-fmt.toml` setting, which defaults to `false`. |
| `lists` | array of string | `[]` | — | — | Extra list environment names added to tex-fmt's built-in list environments. |
| `verbatims` | array of string | `[]` | — | — | Extra verbatim/literal environment names left untouched by tex-fmt. |
| `no_indent_envs` | array of string | `[]` | — | — | Extra environment names whose bodies are not indented. |
| `wrap_chars` | array of string | `[]` | — | — | Extra single-character wrap breakpoints (such as CJK punctuation). |
| `use_project_config` | boolean | `true` | — | — | Whether to validate and adopt a project-root `tex-fmt.toml` using Fledge's strict style-only allowlist. |

### `[included_figure_artwork]`

Which artwork measurements run on a PDF, with the thresholds that judge them.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `detect_printer_marks` | boolean | `false` | — | `PDF301` | Whether to look for crop and registration mark candidates; requires `trim_regions` and `printer_mark_max_length_pt`. |
| `trim_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF301` | The trim region of a page, at most one per page. |
| `printer_mark_max_length_pt` | number | *unset* | `> 0` | `PDF301` | The longest stroke that can be part of a printer mark. |
| `printer_mark_exemptions` | array of integer | `[]` | — | `PDF301` | The pages that are not searched for printer marks. |
| `figure_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF302`, `PDF303` | The rendered regions whose whitespace and edge ink are measured. |
| `max_figure_whitespace_ratio` | number | *unset* | `0..1` | `PDF302` | The largest share of a figure region that may lie outside its ink box. |
| `figure_edge_band_pt` | number | *unset* | `> 0` | `PDF303` | The width of the band along a figure region's boundary in which ink is a candidate. |
| `drawing_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF304` | The regions that images and filled shapes must lie inside. |
| `check_clipping` | boolean | `false` | — | `PDF305` | Whether to look for images and filled shapes that cross a clip rectangle or the page. |
| `classify_artwork` | boolean | `false` | — | `PDF306` | Whether to inventory the raster and vector operations. |
| `artwork_category` | string | *unset* | — | `PDF307` | The declared category whose minimum DPI applies; it must be listed in `category_min_dpi`. |
| `category_min_dpi` | array of [string, number] pairs | `[]` | — | `PDF307` | The minimum image DPI of each category, as [category, DPI] pairs. |
| `classify_type3_glyphs` | boolean | `false` | — | `PDF308` | Whether to classify how Type 3 glyph programs paint. |
| `forbid_bitmap_type3_glyphs` | boolean | `false` | — | `PDF308` | Whether bitmap Type 3 glyphs violate the policy. |
| `min_stroke_width_pt` | number | *unset* | `> 0` | `PDF309` | The thinnest stroke allowed after placement. |
| `raster_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF310` | The regions measured for raster coverage; requires `min_raster_region_coverage`. |
| `min_raster_region_coverage` | number | *unset* | `>0` and `<=1` | `PDF310` | The raster coverage from which a region is a candidate; requires `raster_regions`. |
| `grayscale_preview` | boolean | `false` | — | `PDF311` | Whether to keep grayscale page previews for review. |
| `contrast_samples` | array of [`PdfContrastSample`](#pdfcontrastsample) | `[]` | — | `PDF312` | The foreground and background patches whose contrast is measured. |
| `required_color_space` | `"rgb"` \| `"cmyk"` | *unset* | — | `PDF313` | The color family painted operations must use; unset requires none. Grayscale satisfies either family. |
| `raster_dpi` | integer | `72` | `18..144` | `PDF302`, `PDF303`, `PDF311`, `PDF312` | The resolution of rendered pages. |
| `background_gray` | integer | `255` | `0..255` | `PDF302`, `PDF303` | The paper gray level, 0 to 255. |
| `ink_difference` | integer | `5` | `1..255` | `PDF302`, `PDF303` | The gray difference from the paper that counts as ink. |
| `geometry_tolerance_pt` | number | `0.5` | `>= 0` | `PDF304`, `PDF305`, `PDF309` | The slack of the geometric comparisons. |

### `[manuscript_checks]`

Which opt-in manuscript policies run, and the values they compare against.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `allowed_packages` | array of string | *unset* | — | `MAN001` | The direct packages the allowlist policy accepts; unset means no allowlist. An allowlist also produces the package inventory. |
| `inventory_packages` | boolean | `false` | — | — | Whether to report the direct package inventory. |
| `check_layout_manipulation` | boolean | `false` | — | `MAN002` | Whether to report layout override candidates. |
| `forbid_abstract_citations` | boolean | `false` | — | `MAN003` | Whether citation commands in the abstract fail. |
| `abstract_abbreviation_policy` | `"forbid"` \| `"define"` | *unset* | — | `MAN004` | `forbid` reports every uppercase abbreviation in the abstract, `define` only those without a definition candidate; unset switches the advisory off. |
| `abstract_abbreviation_exceptions` | array of string | `[]` | — | `MAN004` | Abbreviations the abstract policy never reports. |
| `max_heading_depth` | integer | *unset* | `-1..5` | `MAN005` | The deepest heading level allowed; unset means no limit. |
| `check_empty_sections` | boolean | `false` | — | `MAN006` | Whether to report section subtrees with no observable content. |
| `check_hardcoded_references` | boolean | `false` | — | `MAN007` | Whether to report hard-coded figure, table, section and equation numbers. |
| `required_metadata` | array of string | `[]` | — | `MAN008` | The metadata fields that must have a literal value. |
| `check_orcid` | boolean | `false` | — | `MAN009` | Whether to check the syntax and checksum of literal ORCID identifiers. |
| `required_declarations` | array of string | `[]` | — | `MAN010` | The names of the declarations that must be present as a nonempty section or `\declaration{name}{text}`. |
| `require_float_captions` | boolean | `false` | — | `MAN011` | Whether every figure and table needs a nonempty caption. |
| `require_float_labels` | boolean | `false` | — | `MAN012` | Whether every figure and table needs a label. |
| `check_float_label_order` | boolean | `false` | — | `MAN013` | Whether a float label must follow the caption. |
| `require_float_references` | boolean | `false` | — | `MAN014` | Whether every float needs an external reference. |
| `check_float_reference_order` | boolean | `false` | — | `MAN015` | Whether floats must be first referenced in source order. |
| `require_figure_descriptions` | boolean | `false` | — | `MAN016` | Whether every figure needs a usable `Description`. |
| `require_line_numbers` | boolean | `false` | — | `MAN017` | Whether literal line-number activation is required. |
| `forbid_line_numbers` | boolean | `false` | — | `MAN017` | Whether literal line-number activation is forbidden. |
| `forbid_output_drivers` | boolean | `false` | — | `MAN018` | Whether driver options such as `pdftex` on graphicx or hyperref, and packages that work with one driver only, are reported. |
| `require_document_metadata` | boolean | `false` | — | `MAN019` | Whether a `\DocumentMetadata` declaration with a language and tagging is required. |
| `check_template_boilerplate` | boolean | `false` | — | `MAN020` | Whether to scan active text for template placeholders and anonymization residue (`MAN020`). |
| `check_revision_colors` | boolean | `false` | — | `MAN021` | Whether to scan the document body for colored revision prose (`MAN021`). |
| `required_commands` | array of string | `[]` | — | `MAN022` | Command names (without leading backslash) that must appear in active source (`MAN022`). |
| `manuscript_min_words` | integer | *unset* | `>= 1` | `MAN023` | Minimum total word count enforced via `TeXcount` (`MAN023`). |
| `manuscript_max_words` | integer | *unset* | `>= 1` | `MAN023` | Maximum total word count enforced via `TeXcount` (`MAN023`). |
| `word_count_include_mode` | `"separate"` \| `"merge"` | `"separate"` | — | `MAN023` | Whether `TeXcount` counts included files separately (`"separate"`, `-inc`) or merges them in place (`"merge"`, `-merge`, allowing `%TC:ignore` around `\input`). |
| `word_count_weights` | array of integer | *unset* | — | `MAN023` | Seven nonnegative integer weights for `TeXcount` `-sum=w1,w2,w3,w4,w5,w6,w7` (text words, header words, caption/other words, header count, float count, inline math, display math); unset passes `-sum` with TeXcount's own weights. |
| `word_count_include_bibliography` | boolean | `false` | — | `MAN023` | Pass `-incbib` so `TeXcount` includes bibliography text. |
| `word_count_macro_rules` | array of [string, string] pairs | `[]` | — | `MAN023` | Pairs of a macro and its rule, written into a Fledge-owned `texcount -opt=...` file (for example `["todo", "[ignore]"]`). |
| `word_count_env_rules` | array of [string, string] pairs | `[]` | — | `MAN023` | Pairs of an environment and its state, written into a Fledge-owned `texcount -opt=...` file (for example `["algorithm", "ignore"]`). |
| `check_prose_typos` | boolean | `false` | — | `STY402` | Whether to lint extracted body prose with `prose_linter` (`STY402`, non-blocking suggestions; legacy alias for `prose_checks.linters`). |
| `prose_linter` | `"typos"` \| `"vale"` \| `"harper-cli"` \| `"hunspell"` \| `"proselint"` \| `"diction"` \| `"languagetool"` | `"typos"` | — | `STY402` | Optional prose linter tool (for example `"typos"`, `"vale"`, `"harper-cli"`, `"hunspell"`, `"proselint"`, `"diction"`, or `"languagetool"`). |
| `max_figures` | integer | *unset* | `>= 0` | `MAN024` | Maximum allowed number of figure environments (`MAN024`). |
| `max_tables` | integer | *unset* | `>= 0` | `MAN024` | Maximum allowed number of table environments (`MAN024`). |
| `max_floats` | integer | *unset* | `>= 0` | `MAN024` | Maximum allowed combined number of figures and tables (`MAN024`). |
| `chktex_disable_warnings` | array of integer | `[]` | — | `CHK001` | ChkTeX warning numbers to suppress (`-n<N>`) after any validated `.chktexrc`. |
| `chktex_enable_warnings` | array of integer | `[]` | — | `CHK001` | ChkTeX warning numbers to enable (`-w<N>`) after any validated `.chktexrc`. |
| `chktex_check_preamble` | boolean | *unset* | — | `CHK001` | Explicit override for ChkTeX preamble checking before `\begin{document}`: `true` passes `-H1`, `false` passes `-H0`, and unset preserves ChkTeX's default (or project `.chktexrc`). |
| `chktex_ignore_inline_suppressions` | boolean | `false` | — | `CHK001` | Pass `-L` so ChkTeX ignores inline `% chktex` / `% chktex-file` suppression comments. |
| `chktex_quote_style` | `"logical"` \| `"traditional"` | *unset* | — | `CHK001` | Optional ChkTeX `QuoteStyle` override (`"logical"` or `"traditional"`). |

### `[metadata_privacy]`

Selected source edits, and the identity terms that image metadata must not contain.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `edits` | array of [`MetadataEdit`](#metadataedit) | `[]` | — | `PRV101`, `PRV102` | The selected source metadata edits, at most one per file and field. |
| `image_identity_terms` | array of string | `[]` | — | `PRV103` | The identity terms that image metadata must not contain. |
| `strip_image_metadata` | boolean | `false` | — | `PRV106` | Whether `prepare` strips metadata chunks from copied PNG and JPEG figures (`PRV106`). |

### `[online_checks]`

Every remote check is opt-in and bounded; nothing is retried automatically.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `online` | boolean | `false` | — | `NET001`, `NET002`, `NET003`, `NET004`, `NET005`, `NET006`, `NET007`, `NET009`, `NET010` | Whether network access is allowed; it selects no check. |
| `online_doi_resolution` | boolean | `false` | — | `NET001` | Whether the `online.doi_resolution` check is selected. |
| `online_metadata` | boolean | `false` | — | `NET002` | Whether the `online.metadata` check is selected. |
| `online_missing_doi` | boolean | `false` | — | `NET003` | Whether the `online.missing_doi` check is selected. |
| `online_published_versions` | boolean | `false` | — | `NET004` | Whether the `online.published_version` check is selected. |
| `online_notices` | boolean | `false` | — | `NET005` | Whether the `online.notices` check is selected. |
| `online_reference_links` | boolean | `false` | — | `NET006` | Whether the `online.reference_link` check is selected. |
| `online_replication_links` | boolean | `false` | — | `NET007` | Whether the `online.replication_link` check is selected; it reads configured and source links instead of bibliography entries. |
| `online_grounding` | boolean | `false` | — | `NET009` | Whether the `online.citation_grounding` check searches configured providers to ground DOI-less bibliography entries. |
| `online_languagetool` | boolean | `false` | — | `NET010` | Whether the `online.languagetool` check (`NET010`) sends extracted body prose to LanguageTool Plus or an opt-in LanguageTool server. |
| `languagetool_dicts` | array of string | `[]` | — | `NET010` | Optional LanguageTool Plus personal dictionary names. |
| `languagetool_use_annotated_text` | boolean | `true` | — | `NET010` | Send LanguageTool's `data` annotated-text JSON so inline math and LaTeX commands do not trigger false grammar errors. |
| `languagetool_server_url` | string | *unset* | — | `NET010` | Explicit opt-in LanguageTool `/v2/check` URL (either a custom `https://` server or loopback `http://127.0.0.1:<port>/v2/check` / `http://localhost:<port>/v2/check`); defaults to LanguageTool Plus. |
| `languagetool_auto_detect_language` | boolean | `false` | — | `NET010` | Send `language=auto` to the LanguageTool HTTP API instead of `prose_checks.language`. |
| `languagetool_preferred_variants` | array of string | `[]` | — | `NET010` | Optional BCP-47 variant preferences (for example `["en-US", "de-DE"]`) sent as `preferredVariants` when `languagetool_auto_detect_language` is enabled. |
| `online_providers` | array of string | `["crossref"]` | — | `NET009` | Metadata providers queried by `online_grounding` (`crossref`, `dblp`, `openalex`, `datacite`). |
| `online_replication_urls` | array of string | `[]` | — | `NET007` | The configured links of the replication link check. |
| `online_contact_email` | string | *unset* | — | — | The contact address for Crossref's polite pool; unset sends no address. |
| `online_max_requests` | integer | `40` | `1..1000` | — | The request budget of the whole job. |
| `online_timeout_seconds` | integer | `10` | `1..60` | — | The request timeout, in seconds. |
| `online_max_redirects` | integer | `4` | `0..10` | — | The most redirects one request follows. |
| `online_max_response_bytes` | integer | `1_048_576` | `1024..4_194_304` | — | The largest reply accepted, in bytes. |
| `online_jobs` | integer | `2` | `1..8` | — | How many references and links are checked at once, at most. |
| `online_provider_interval_seconds` | number | `1.0` | `0.1..60` | — | The seconds between requests to one provider. |

### `[package]`

Extra project files to ship although the build does not read them.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `include` | array of string | `[]` | — | `PKG302` | The exact paths of the files, without repeats and without glob patterns. Paths are relative to the input project (or a document's source directory) and follow the flat filename map. |

### `[pdf_checks]`

Every opt-in measurement of the manuscript PDF; an unset option enables nothing.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `section_budgets` | array of [`PdfSectionBudget`](#pdfsectionbudget) | `[]` | — | `PDF201` | The page budgets of named page ranges. |
| `min_text_size_pt` | number | *unset* | `> 0` | `PDF202` | The smallest reported text size allowed anywhere. |
| `text_size_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF202` | Regions with a minimum text size of their own. |
| `printable_margins_pt` | 4-element array of number | *unset* | — | `PDF203` | The margins that text boxes are compared with, as [left, top, right, bottom] points. |
| `printable_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF203` | The regions that text boxes must lie inside. |
| `overlap_min_area_ratio` | number | *unset* | `>0` and `<=1` | `PDF204` | The intersection area ratio from which two text boxes are an overlap candidate. |
| `geometry_tolerance_pt` | number | `0.5` | `>= 0` | `PDF203`, `PDF204` | The slack allowed when a text box is compared with the edge of a region or margin. |
| `min_page_ink_ratio` | number | *unset* | `>0` and `<=1` | `PDF205` | The smallest share of a rendered page that ink must cover. |
| `sparse_page_exemptions` | array of integer | `[]` | — | `PDF205` | The pages exempt from the sparse page check. |
| `raster_dpi` | integer | `36` | `18..144` | `PDF205`, `PDF225` | The resolution of rendered pages. |
| `background_gray` | integer | `255` | `0..255` | `PDF205`, `PDF225` | The paper gray value, 0 to 255. |
| `ink_difference` | integer | `5` | `1..255` | `PDF205`, `PDF225` | The gray difference from the paper that counts as ink. |
| `required_metadata` | array of string | `[]` | — | `PDF206` | The PDF metadata fields that must be present and nonempty. |
| `expected_metadata` | array of [string, string] pairs | `[]` | — | `PDF207` | The expected value of each named metadata field, as [field, value] pairs. |
| `require_tagged` | boolean | `false` | — | `PDF208` | Whether the PDF must be reported as tagged. |
| `require_language` | boolean | `false` | — | `PDF209` | Whether the catalog must declare a language. |
| `expected_language` | string | *unset* | — | `PDF209` | The language tag the catalog must declare; unset accepts any tag. |
| `forbidden_annotation_types` | array of string | `[]` | — | `PDF210` | The annotation subtypes that must not occur, as PDF names without a leading slash. |
| `forbidden_action_types` | array of string | `[]` | — | `PDF211` | The action types that must not occur, as PDF names without a leading slash. |
| `min_stroke_width_pt` | number | *unset* | `> 0` | `PDF213` | The thinnest stroke allowed. |
| `allowed_color_spaces` | array of string | `[]` | — | `PDF214` | The color-space names that rendering may use. |
| `min_text_contrast` | number | *unset* | `1..21` | `PDF215` | The lowest contrast ratio of text against `contrast_background_rgb`; requires it. |
| `contrast_background_rgb` | 3-element array of number | *unset* | — | `PDF215` | The assumed uniform background, as [red, green, blue] components from 0 to 1. |
| `min_grayscale_luminance_difference` | number | *unset* | `>0` and `<=1` | `PDF216` | The smallest luminance difference between distinct colors of a page. |
| `require_embedded_figure_fonts` | boolean | `false` | — | `PDF212` | Whether the fonts of included PDF figures must be embedded. |
| `forbid_type3_figure_fonts` | boolean | `false` | — | `PDF212` | Whether included PDF figures must not use Type 3 fonts. |
| `forbid_bookmarks` | boolean | `false` | — | `PDF217` | Whether PDF bookmarks/outlines (`/Outlines`) are forbidden. |
| `require_bookmarks` | boolean | `false` | — | `PDF217` | Whether non-empty PDF bookmarks/outlines are required. |
| `forbid_transparency` | boolean | `false` | — | `PDF218` | Whether PDF transparency (`/CA`/`/ca < 1`, `/SMask`, non-Normal `/BM`) is forbidden. |
| `forbid_optional_content` | boolean | `false` | — | `PDF219` | Whether optional content layers (`/OCProperties`) are forbidden. |
| `forbid_signatures` | boolean | `false` | — | `PDF220` | Whether PDF digital signature fields/dictionaries are forbidden. |
| `check_link_destinations` | boolean | `false` | — | `PDF221` | Whether link annotations (GoTo destinations and URIs) are checked for broken/draft targets. |
| `forbid_link_borders` | boolean | `false` | — | `PDF222` | Whether visible link annotation border boxes are forbidden. |
| `check_pdf_structure_integrity` | boolean | `false` | — | `PDF223` | Whether `qpdf --check` structural validation runs. |
| `require_display_doc_title` | boolean | `false` | — | `PDF224` | Whether `/ViewerPreferences /DisplayDocTitle true` is required. |
| `require_xmp_info_sync` | boolean | `false` | — | `PDF224` | Whether XMP `dc:title`/`dc:creator` must match InfoDict. |
| `rendered_printable_margins_pt` | 4-element array of number | *unset* | — | `PDF225` | Margins `[left, top, right, bottom]` checked against rendered page ink via `pdftoppm`. |
| `rendered_margin_exempt_bands_pt` | 2-element array of number | `[0.0, 0.0]` | — | `PDF225` | `[top_pt, bottom_pt]` header/footer band heights exempt from rendered margin bleed checks. |
| `detect_invisible_text` | boolean | `false` | — | `PDF226` | Whether hidden, transparent, or micro-font text is flagged. |
| `min_visible_font_size_pt` | number | `2.0` | `> 0` | `PDF226` | Minimum font size in points below which traced text is flagged as micro-font text when `detect_invisible_text` is enabled. |
| `verapdf_profile` | string | *unset* | — | `PDF406` | ISO PDF/UA or PDF/A validation profile passed to optional veraPDF (such as `ua2`, `ua1`, `wt1r`, `2b`, or `4`); unset runs veraPDF only when `verapdf_profile_file` is set. |
| `verapdf_profile_file` | string | *unset* | — | `PDF406` | Optional path to a custom veraPDF XML validation profile passed via `--profile` (mutually exclusive with `verapdf_profile`). |
| `verapdf_max_failures_displayed` | integer | `10` | `1..1000` | `PDF406` | Maximum failed checks reported per rule by veraPDF (1 to 1000, default 10) to keep JSON output bounded. |
| `verapdf_memory_mb` | integer | `512` | `256..8192` | `PDF406` | Memory budget in MiB allocated to sandboxed veraPDF JVM runs (256 to 8192, default 512). |
| `max_ink_coverage_pct` | number | *unset* | `1..400` | `PDF227` | Maximum per-page CMYK total area ink coverage percentage measured via optional Ghostscript (1 to 400); unset means no limit. |
| `report_color_pages` | boolean | `false` | — | `PDF228` | Whether optional Ghostscript inventories pages using non-zero cyan, magenta, or yellow ink. |
| `ink_coverage_dpi` | integer | `75` | `36..300` | `PDF227`, `PDF228` | Ghostscript rendering DPI for `ink_cov` (36 to 300, default 75). |
| `ink_coverage_box` | `"crop"` \| `"media"` \| `"trim"` | `"crop"` | — | `PDF227`, `PDF228` | PDF page box measured by Ghostscript `ink_cov` (`"crop"`, `"media"`, or `"trim"`; default `"crop"`). |
| `ink_coverage_icc_profile` | string | *unset* | — | `PDF227`, `PDF228` | Optional `.icc` / `.icm` output color profile passed to Ghostscript `-sOutputICCProfile` as a frozen read-only input. |
| `forbid_rich_black_text` | boolean | `false` | — | `PDF229` | Whether MuPDF traces flag CMYK body text painted in rich black instead of pure black. |
| `forbid_white_overprint` | boolean | `false` | — | `PDF230` | Whether `qpdf` rejects reachable `ExtGState` dictionaries with overprint enabled (`/OP true` or `/op true`). |
| `check_stranded_headings` | boolean | `false` | — | `PDF231` | Whether `pdftohtml` text geometry flags heading-sized text isolated near the bottom of a page or column. |

### `[prose_checks]`

Configuration for multi-linter prose checks, readability and LanguageTool rules.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `linters` | array of `"typos"` \| `"vale"` \| `"harper-cli"` \| `"hunspell"` \| `"proselint"` \| `"diction"` \| `"languagetool"` | `[]` | — | `STY402` | Ordered local prose linters to run under `STY402`. |
| `language` | string | `"en-US"` | — | `NET010`, `STY402`, `STY403` | Primary BCP-47 language tag (for example `"en-US"`, `"en-GB"`, `"de-DE"`) mapped to every configured prose tool. |
| `accept_words` | array of string | `[]` | — | `STY402` | Academic jargon and proper nouns accepted across all local linters. |
| `accept_wordlists` | array of string | `[]` | — | `STY402` | Project-relative plain-text wordlist files (one term per line, `#` comments ignored). |
| `reject_words` | array of string | `[]` | — | `STY402` | Terms explicitly flagged by tools that support reject lists (Vale, Hunspell). |
| `use_project_configs` | boolean | `true` | — | `STY402` | Whether to adopt validated project-local `typos.toml`, `.vale.ini` and `proselint.json` files. |
| `vale_styles_path` | string | *unset* | — | `STY402` | Optional local directory containing offline Vale style packs. |
| `vale_styles` | array of string | `["Vale"]` | — | `STY402` | Vale styles to activate under `[*.txt]`; the default, `["Vale"]`, is the style built into Vale. |
| `vale_min_alert_level` | `"suggestion"` \| `"warning"` \| `"error"` | `"suggestion"` | — | `STY402` | Minimum Vale alert level to report. |
| `vale_rule_levels` | array of [string, string] pairs | `[]` | — | `STY402` | Explicit `[rule_pattern, level]` overrides layered into Vale. |
| `harper_ignore_rules` | array of string | `[]` | — | `STY402` | Harper rule names passed via `--ignore`. |
| `harper_only_rules` | array of string | `[]` | — | `STY402` | Harper rule names passed via `--only`. |
| `harper_enable_rules` | array of string | `[]` | — | `STY402` | Default-off Harper rule names enabled alongside standard rules. |
| `hunspell_dictionaries` | array of string | `[]` | — | `STY402` | Explicit Hunspell dictionary names (defaults from `language`, for example `"en_US"`). |
| `hunspell_dictionary_paths` | array of string | `[]` | — | `STY402` | Optional local directories holding `.dic`/`.aff` pairs staged into Hunspell's `DICPATH`. |
| `hunspell_warn_rare_words` | boolean | `false` | — | `STY402` | Pass `-r` to Hunspell to warn on rare dictionary words. |
| `typos_corrections` | array of [string, string] pairs | `[]` | — | `STY402` | Explicit `[wrong, right]` replacements layered into `typos.toml` `[default.extend-words]`. |
| `proselint_disabled_checks` | array of string | `[]` | — | `STY402` | Proselint check paths to disable in the staged config. |
| `proselint_enabled_checks` | array of string | `[]` | — | `STY402` | Proselint check paths to explicitly enable (child overrides parent disabled prefix). |
| `proselint_max_errors` | integer | `200` | `1..10_000` | `STY402` | Positive maximum findings limit written to proselint config. |
| `diction_beginner` | boolean | `false` | — | `STY402` | Pass `-b` (report common beginner mistakes) to GNU `diction`. |
| `diction_ignore_double_words` | boolean | `true` | — | `STY402` | Pass `-d` (skip repeated-word checks already covered by `STY308`) to GNU `diction`. |
| `diction_phrase_file` | string | *unset* | — | `STY402` | Optional project-relative custom phrase file for `diction`. |
| `diction_no_default_file` | boolean | `false` | — | `STY402` | Pass `-n` to GNU `diction` (requires `diction_phrase_file`). |
| `check_readability` | boolean | `false` | — | `STY403` | Whether to run GNU `style` readability analysis (`STY403`). |
| `style_max_sentence_words` | integer | *unset* | `1..1000` | `STY403` | Flag sentences longer than this word count (`style -l`). |
| `style_max_ari` | number | *unset* | `0..100` | `STY403` | Flag sentences with ARI above this threshold (`style -r`). |
| `style_max_passive_pct` | number | *unset* | `0..100` | `STY403` | Warn when overall document passive-voice percentage exceeds this limit (`0..100`). |
| `style_max_avg_sentence_words` | number | *unset* | `1..200` | `STY403` | Warn when document average sentence length exceeds this limit (`1..200`). |
| `style_report_passive` | boolean | `false` | — | `STY403` | Flag sentences using passive voice (`style -p`). |
| `style_report_nominalizations` | boolean | `false` | — | `STY403` | Flag sentences with nominalizations (`style -N`). |
| `style_report_metrics` | boolean | `true` | — | `STY403` | Emit the document readability summary finding when `STY403` runs. |
| `languagetool_mother_tongue` | string | *unset* | — | `NET010`, `STY402` | Optional native language tag for false-friend rules. |
| `languagetool_level` | `"default"` \| `"picky"` \| `"academic"` \| `"clarity"` \| `"professional"` \| `"creative"` \| `"customer"` \| `"jobapp"` \| `"objective"` \| `"elegant"` | `"default"` | — | `NET010`, `STY402` | LanguageTool strictness/style level (lowercase in HTTP API, automatically uppercased for offline CLI). |
| `languagetool_disabled_rules` | array of string | `[]` | — | `NET010`, `STY402` | LanguageTool rule IDs to disable. |
| `languagetool_enabled_rules` | array of string | `[]` | — | `NET010`, `STY402` | LanguageTool rule IDs to enable. |
| `languagetool_disabled_categories` | array of string | `[]` | — | `NET010`, `STY402` | LanguageTool category IDs to disable. |
| `languagetool_enabled_categories` | array of string | `[]` | — | `NET010`, `STY402` | LanguageTool category IDs to enable. |
| `languagetool_enabled_only` | boolean | `false` | — | `NET010`, `STY402` | Run only explicitly enabled LanguageTool rules/categories. |
| `languagetool_cli_memory_mb` | integer | `512` | `256..8192` | `STY402` | Memory lease (MiB) for optional offline LanguageTool CLI. |

### `[rendered_pdf_artwork]`

Which artwork measurements run on a PDF, with the thresholds that judge them.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `detect_printer_marks` | boolean | `false` | — | `PDF301` | Whether to look for crop and registration mark candidates; requires `trim_regions` and `printer_mark_max_length_pt`. |
| `trim_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF301` | The trim region of a page, at most one per page. |
| `printer_mark_max_length_pt` | number | *unset* | `> 0` | `PDF301` | The longest stroke that can be part of a printer mark. |
| `printer_mark_exemptions` | array of integer | `[]` | — | `PDF301` | The pages that are not searched for printer marks. |
| `figure_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF302`, `PDF303` | The rendered regions whose whitespace and edge ink are measured. |
| `max_figure_whitespace_ratio` | number | *unset* | `0..1` | `PDF302` | The largest share of a figure region that may lie outside its ink box. |
| `figure_edge_band_pt` | number | *unset* | `> 0` | `PDF303` | The width of the band along a figure region's boundary in which ink is a candidate. |
| `drawing_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF304` | The regions that images and filled shapes must lie inside. |
| `check_clipping` | boolean | `false` | — | `PDF305` | Whether to look for images and filled shapes that cross a clip rectangle or the page. |
| `classify_artwork` | boolean | `false` | — | `PDF306` | Whether to inventory the raster and vector operations. |
| `artwork_category` | string | *unset* | — | `PDF307` | The declared category whose minimum DPI applies; it must be listed in `category_min_dpi`. |
| `category_min_dpi` | array of [string, number] pairs | `[]` | — | `PDF307` | The minimum image DPI of each category, as [category, DPI] pairs. |
| `classify_type3_glyphs` | boolean | `false` | — | `PDF308` | Whether to classify how Type 3 glyph programs paint. |
| `forbid_bitmap_type3_glyphs` | boolean | `false` | — | `PDF308` | Whether bitmap Type 3 glyphs violate the policy. |
| `min_stroke_width_pt` | number | *unset* | `> 0` | `PDF309` | The thinnest stroke allowed after placement. |
| `raster_regions` | array of [`PdfRegion`](#pdfregion) | `[]` | — | `PDF310` | The regions measured for raster coverage; requires `min_raster_region_coverage`. |
| `min_raster_region_coverage` | number | *unset* | `>0` and `<=1` | `PDF310` | The raster coverage from which a region is a candidate; requires `raster_regions`. |
| `grayscale_preview` | boolean | `false` | — | `PDF311` | Whether to keep grayscale page previews for review. |
| `contrast_samples` | array of [`PdfContrastSample`](#pdfcontrastsample) | `[]` | — | `PDF312` | The foreground and background patches whose contrast is measured. |
| `required_color_space` | `"rgb"` \| `"cmyk"` | *unset* | — | `PDF313` | The color family painted operations must use; unset requires none. Grayscale satisfies either family. |
| `raster_dpi` | integer | `72` | `18..144` | `PDF302`, `PDF303`, `PDF311`, `PDF312` | The resolution of rendered pages. |
| `background_gray` | integer | `255` | `0..255` | `PDF302`, `PDF303` | The paper gray level, 0 to 255. |
| `ink_difference` | integer | `5` | `1..255` | `PDF302`, `PDF303` | The gray difference from the paper that counts as ink. |
| `geometry_tolerance_pt` | number | `0.5` | `>= 0` | `PDF304`, `PDF305`, `PDF309` | The slack of the geometric comparisons. |

### `[reporting]`

The explicit review decisions in the settings.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `suppressions` | array of [`ReviewRule`](#reviewrule) | `[]` | — | `RPT101`, `RPT102` | Decisions that suppress an advisory. |
| `accepted_exceptions` | array of [`ReviewRule`](#reviewrule) | `[]` | — | `RPT101`, `RPT102` | Decisions that accept a failure as a reviewed exception. |

### `[source_transforms]`

Which source transformations to propose; all are off by default.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `comment_policy` | `"retain"` \| `"private"` \| `"all"` | `"retain"` | — | `TEX201` | Which comment bodies to remove: none (`"retain"`), those with an edit marker or privacy keyword (`"private"`), or every one (`"all"`). |
| `merge_inputs` | boolean | `false` | — | `TEX202` | Whether to merge literal `\input` lines into the main source. |
| `inline_bibliography` | string | *unset* | — | `TEX203` | The project-relative `.bbl` file to inline for the `\bibliography` line; unset inlines nothing. |
| `filename_overrides` | array of [string, string] pairs | `[]` | — | `PKG201` | Pairs of project-relative paths, each a file and the name it takes in a flat layout. |
| `suppress_included_pdf_information` | boolean | `false` | — | `TEX204` | Whether to add a line at the start of the main source that sets `\pdfsuppressptexinfo` (pdfTeX) or `\pdfvariable suppressoptionalinfo` (LuaTeX), so that the built PDF does not carry each included PDF's information dictionary and file name. |
| `strip_dead_regions` | boolean | `false` | — | `TEX201` | Whether to strip `\begin{comment}...\end{comment}`, `\iffalse...\fi` and trailing text after `\end{document}`/`\endinput` from prepared source copies. |
| `dead_region_if_exceptions` | array of string | `[]` | — | `TEX201` | Conditional names (without leading backslash) excluded from dead-region stripping. |
| `emit_arxiv_readme` | boolean | `false` | — | `PKG202` | Whether `prepare` writes a deterministic `00README.json` declaring the main file and resolved TeX compiler in the prepared submission copy. |
| `optimize_pdf_figures` | boolean | `false` | — | `PKG203` | Whether `prepare` recompresses copied PDF figures via `qpdf`. |
| `pdf_figure_object_streams` | `"generate"` \| `"preserve"` \| `"disable"` | `"generate"` | — | `PKG203` | `qpdf` `--object-streams` policy (`"generate"`, `"preserve"`, or `"disable"` for strict PDF 1.4 / PDF/A-1b compatibility). |
| `pdf_figure_remove_unreferenced_resources` | boolean | `false` | — | `PKG203` | Pass `--remove-unreferenced-resources=yes` to `qpdf` when optimizing PDF figures. |
| `pdf_figure_strip_metadata` | boolean | `false` | — | `PKG203` | Pass `--remove-info --remove-metadata` to `qpdf` when optimizing PDF figures. |
| `optimize_raster_figures` | boolean | `false` | — | `PKG203` | Whether `prepare` optimizes copied PNG/JPEG figures (lossless PNG recompression, optional downscaling, optional alpha-safe PNG-to-JPEG). |
| `raster_max_dimension_px` | integer | *unset* | `>= 1` | `PKG203` | Optional maximum pixel width/height when downscaling rasters. |
| `raster_allowlist` | array of string | `[]` | — | `PKG203` | Optional relative paths restricting which raster figures are optimized. |
| `convert_opaque_png_to_jpeg` | boolean | `false` | — | `PKG203` | Whether opaque PNGs may be converted to JPEG when smaller. |
| `raster_jpeg_quality` | integer | `88` | `1..100` | `PKG203` | JPEG compression quality for ImageMagick (1 to 100, default 88). |
| `raster_strip_metadata` | boolean | `false` | — | `PKG203` | Strip EXIF/XMP/comment and PNG textual metadata chunks while preserving ICC color profiles (via ImageMagick plus PNG chunk filtering). |
| `raster_colorspace` | `"sRGB"` \| `"Gray"` | *unset* | — | `PKG203` | Optional target colorspace (`"sRGB"` or `"Gray"`) for ImageMagick. |
| `convert_svg_to_pdf` | boolean | `false` | — | `PKG203` | Whether `prepare` converts copied SVG figures to PDF via Inkscape. |
| `svg_export_pdf_version` | `"1.4"` \| `"1.5"` | `"1.5"` | — | `PKG203` | Target PDF version for Inkscape SVG export (`"1.4"` or `"1.5"`). |
| `svg_export_text_to_path` | boolean | `false` | — | `PKG203` | Pass `--export-text-to-path` to Inkscape when exporting SVGs. |
| `svg_export_area` | `"page"` \| `"drawing"` | `"page"` | — | `PKG203` | Export bounds for Inkscape (`"page"` or `"drawing"`). |
| `svg_export_dpi` | integer | `300` | `72..1200` | `PKG203` | Rasterization DPI for filtered SVG elements in Inkscape (72 to 1200, default 300). |
| `externalize_tikz` | boolean | `false` | — | `PKG203` | Whether `prepare` configures TikZ externalization in staged copies. |

### `[structure_checks]`

The PDF structure checks to run and the headings to expect. This table also sets the command that opens an author record and the commands each record must contain.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `heading_expectations` | array of [`HeadingExpectation`](#headingexpectation) | `[]` | — | `PDF401` | The headings to expect. |
| `require_structure_tree` | boolean | `false` | — | `PDF405` | Whether the PDF must have a structure tree. |
| `check_table_structure` | boolean | `false` | — | `PDF402` | Whether to check tagged tables. |
| `check_link_structure` | boolean | `false` | — | `PDF403` | Whether to check Link tags against link annotations. |
| `require_figure_alt` | boolean | `false` | — | `PDF404` | Whether every tagged Figure needs alternative text. |
| `check_structure_references` | boolean | `false` | — | `PDF405` | Whether to check parent links and marked-content references. |
| `author_command` | string | `"author"` | — | `MAN201` | The record-opening command, without the backslash. |
| `required_author_fields` | array of string | `[]` | — | `MAN201` | The associated commands, without the backslash, that each record must contain; an empty list disables the check. |

### `[submission_checks]`

Which submission-bundle checks run, and the values they compare against. This table also sets which checks of the shipped .bbl run, and what the receiving service does itself.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `identity_terms` | array of string | `[]` | — | `PRV001`, `PRV002`, `PRV008`, `PRV105` | Literal identity terms to scan the bundle for. |
| `scan_identity_hints` | boolean | `false` | — | `PRV003` | Whether to flag possible identifying language. |
| `scan_secrets` | boolean | `false` | — | `PRV004` | Whether to scan for credential-shaped values. |
| `scan_private_comments` | boolean | `false` | — | `PRV005` | Whether to scan TeX comments for private notes. |
| `scan_dead_regions` | boolean | `false` | — | `PRV008` | Whether to scan dead TeX regions (`\begin{comment}`, `\iffalse...\fi`, and trailing text after `\end{document}`). |
| `check_shell_escape` | boolean | `false` | — | `PRV006` | Whether to flag literal shell-execution constructs. |
| `filename_max_length` | integer | *unset* | `>= 1` | `PKG101` | The longest file basename allowed, in characters; unset means no limit. |
| `filename_allowed_characters` | string | *unset* | — | `PKG102` | The literal characters a file basename may use; unset means no character policy. |
| `allowed_extensions` | array of string | `[]` | — | `PKG103` | The dot-prefixed final extensions the bundle may contain; empty for no extension policy. |
| `required_deliverables` | array of [string, string] pairs | `[]` | — | `PKG104` | Pairs of a project-relative path and the kind of file expected there: `file`, `pdf`, `zip` or `text`. |
| `max_archive_bytes` | integer | *unset* | `>= 1` | `PKG105` | The largest compressed archive allowed, in bytes; unset means no limit. |
| `report_unused_assets` | boolean | `false` | — | `PKG106` | Whether to list assets outside the selected dependency graph. |
| `template_references` | array of [string, string] pairs | `[]` | — | `PKG107` | Pairs of a project-relative path and the reference file to compare it with. |
| `identity_term_matching` | `"word"` \| `"substring"` | `"word"` | — | `PRV001`, `PRV002`, `PRV008` | Whether identity terms match whole words or inside words. |
| `check_bbl_coverage` | boolean | `false` | — | `BIB109` | Whether to compare the shipped .bbl's keys with the citations. |
| `require_bbl` | boolean | `false` | — | `TEX009` | Whether a missing .bbl is a warning instead of a scope note. |
| `biblatex_bbl_format_version` | string | *unset* | — | `BIB110` | The biblatex .bbl format version the target service expects, as on the second line of a biblatex .bbl; unset skips the format check. |
| `venue_runs_bibliography_tools` | boolean | `true` | — | `TEX009` | Whether the receiving service runs BibTeX or Biber when no .bbl is uploaded. When it does not, preparation ships the .bbl its verified build generated, and a missing .bbl is a warning, as with `require_bbl`. |
| `venue_runs_index_tools` | boolean | `true` | — | `TEX012` | Whether the receiving service runs makeindex and makeglossaries. When it does not, as at arXiv, a missing generated index or glossary file is a warning; preparation ships the ones its build generated either way. |
| `venue_engines` | array of `"pdflatex"` \| `"xelatex"` \| `"lualatex"` | `[]` | — | `TEX013` | The engines the receiving service compiles with; empty when not known. A document built with another engine gets a warning. |
| `extra_editing_commands` | array of string | `[]` | — | `TEX002` | Additional project-specific editing macro names (without leading backslash) to flag under `TEX002`. |

### `[workflow]`

The `workflow` settings table: several documents, repeated baselines, tolerance.

| Setting | Type | Default | Constraints | Checks | Description |
| --- | --- | --- | --- | --- | --- |
| `documents` | array of [`DocumentOptions`](#documentoptions) | `[]` | — | `PKG301` | The documents of the job, at most 32; their names must differ, ignoring case. Without documents the job prepares the single document selected by `main` or found in the project. |
| `baseline_runs` | integer | `1` | `1..5` | `CMP101` | How many times to build the unmodified source to confirm the build is repeatable. |
| `comparison` | [`ComparisonOptions`](#comparisonoptions) | default [`ComparisonOptions`](#comparisonoptions) | — | `CMP003` | How much a rendered page may differ from its reference. |

## Nested record schemas

Settings that hold tables of their own, such as `[workflow.comparison]` or `[[workflow.documents]]`, use the record schemas below.

### ComparisonOptions

How much a rendered page may differ from its reference before it counts as changed.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `channel_tolerance` | integer | `0` | `0..255` | The per-pixel difference of a color channel (0 to 255) that is still treated as equal. |
| `max_changed_pixel_ratio` | number | `0.0` | `0..1` | The share of a page's pixels (0 to 1) that may differ. |

```toml
[workflow.comparison]
channel_tolerance = 0
max_changed_pixel_ratio = 0.0
```

### DocumentOptions

One document of a multi-document job: where it lives, how to build it, what to ship.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `name` | string | *required* | — | The label of the document's stages and files in reports: 1 to 64 letters, digits, underscores or hyphens, starting with a letter or digit. |
| `main` | string | *required* | — | The document's root `.tex` file, relative to `source_directory`. |
| `source_directory` | string | `"."` | — | The directory that holds the document's sources; it may be `.`. |
| `include` | array of string | `[]` | — | Patterns, without repeats and relative to `source_directory`, that narrow which of its files the document's build may read and ship; empty allows every file. Each pattern must match a file, and one must match the main file. The build still decides what ships; `[package] include` adds extra files. |
| `engine` | `"pdflatex"` \| `"xelatex"` \| `"lualatex"` | *unset* | — | The TeX engine that overrides the job's engine for this document. |
| `reference_pdf` | string | *unset* | — | The PDF the document's build is compared with. |

```toml
[[workflow.documents]]
name = "main"
main = "main.tex"
source_directory = "."
include = []
```

### FieldEdit

One guarded edit of a bibliography field.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `key` | string | *required* | — | The citation key of the entry to edit. |
| `field` | string | *required* | — | The lowercase name of the field to edit. |
| `expected` | string | *unset* | — | The current literal value the edit expects; leave it unset and write `expected_absent = true` when the field must be absent. |
| `replacement` | string | *unset* | — | The new literal value; leave it unset and write `remove = true` to remove the field. |

```toml
[[bibliography_transform.field_edits]]
key = "knuth1984"
field = "title"
expected = "The TeXbook"
replacement = "The {TeX}book"
# Use expected_absent = true when adding a missing field, or remove = true to delete.
```

### HeadingExpectation

One configured heading: the line of text expected on a page.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `page` | integer | *required* | `1..5000` | The page, from 1, on which the heading is expected. |
| `title` | string | *required* | — | The heading's title. |
| `number` | string | *required* | — | The heading's number, which precedes the title; it may be empty. |

```toml
[[structure_checks.heading_expectations]]
page = 1
number = "1"
title = "Introduction"
```

### MetadataEdit

One explicit replacement of a metadata declaration in a TeX source file.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `path` | string | *required* | — | The project-relative path of the TeX source file. |
| `field` | `"title"` \| `"author"` \| `"email"` \| `"affiliation"` \| `"hypersetup.pdftitle"` \| `"hypersetup.pdfauthor"` \| `"hypersetup.pdfsubject"` \| `"hypersetup.pdfkeywords"` | *required* | — | The metadata field to replace. |
| `expected_before` | string | *required* | — | The exact text the declaration must hold. |
| `replacement` | string | *required* | — | The text that replaces it. |

```toml
[[metadata_privacy.edits]]
path = "main.tex"
field = "hypersetup.pdfauthor"
expected_before = "Jane Author"
replacement = "Anonymous"
```

### PdfContrastSample

User-selected foreground/background patches, with no inferred text semantics.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `name` | string | *required* | — | The name of the sample in findings. |
| `foreground` | [`PdfRegion`](#pdfregion) | *required* | — | The foreground patch. |
| `background` | [`PdfRegion`](#pdfregion) | *required* | — | The background patch, on the same page as `foreground`. |
| `minimum_ratio` | number | *required* | `1..21` | The lowest acceptable contrast ratio. |
| `max_channel_spread` | integer | `0` | `0..255` | How much a color channel may vary within a patch; 0 requires homogeneous patches. |

```toml
[[rendered_pdf_artwork.contrast_samples]]
name = "caption"
minimum_ratio = 4.5
foreground = { name = "fg", page = 1, left_pt = 72, top_pt = 100, right_pt = 90, bottom_pt = 110 }
background = { name = "bg", page = 1, left_pt = 92, top_pt = 100, right_pt = 110, bottom_pt = 110 }
```

### PdfRegion

A named rectangle in top-left PDF points on one page.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `name` | string | *required* | — | The name of the region in findings. |
| `page` | integer | *required* | `>= 1` | The 1-based page number. |
| `left_pt` | number | *required* | `>= 0` | The left edge. |
| `top_pt` | number | *required* | `>= 0` | The top edge. |
| `right_pt` | number | *required* | `>= 0` | The right edge, right of `left_pt`. |
| `bottom_pt` | number | *required* | `>= 0` | The bottom edge, below `top_pt`. |
| `min_text_size_pt` | number | *unset* | `> 0` | The smallest text size allowed in the region; every text size region needs one, and other regions ignore it. |

```toml
[[pdf_checks.text_size_regions]]
name = "figure-1"
page = 2
left_pt = 72
top_pt = 120
right_pt = 540
bottom_pt = 360
min_text_size_pt = 8.0
```

### PdfSectionBudget

A page budget for one named, inclusive page range of the PDF.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `name` | string | *required* | — | The name of the section in findings. |
| `start_page` | integer | *required* | `>= 1` | The first page of the range. |
| `end_page` | integer | *required* | `>= 1` | The last page of the range, not before `start_page`. |
| `max_pages` | integer | *required* | `>= 1` | The page budget of the section. |

```toml
[[pdf_checks.section_budgets]]
name = "main-body"
start_page = 1
end_page = 8
max_pages = 8
```

### ReviewRule

An exact diagnostic code and optional conjunctive location constraints.

| Field | Type | Default | Constraints | Description |
| --- | --- | --- | --- | --- |
| `code` | string | *required* | — | The exact registered check code a finding must carry. |
| `reason` | string | *required* | — | The nonempty explanation of the decision. |
| `path` | string | *unset* | — | The literal project-relative path a finding must name. |
| `line_start` | integer | *unset* | `>= 1` | The first selected line; requires `path`. |
| `line_end` | integer | *unset* | `>= 1` | The last selected line. |
| `page_start` | integer | *unset* | `>= 1` | The first selected page. |
| `page_end` | integer | *unset* | `>= 1` | The last selected page. |
| `stage` | string | *unset* | — | The stage a finding must come from. |
| `document` | string | *unset* | — | The document a finding must belong to. |

```toml
[[reporting.suppressions]]
code = "BLD006"
path = "main.tex"
line_start = 42
reason = "Intentional wide URL in footnote"
```

% End generated settings.
