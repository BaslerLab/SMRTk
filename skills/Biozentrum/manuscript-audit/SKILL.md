---
name: manuscript-audit
description: >-
  Perform a comprehensive pre-submission or post-review resubmission audit of a
  scientific manuscript package (main manuscript text in DOCX/LaTeX/PDF, main and
  supplementary figure PDFs/images, tables, spreadsheets, video legends, and optional
  reviewer rebuttal or cover letter). Checks reference/citation integrity and abstract
  support, figure/panel/table/video callout completeness and ordering, orphan Methods,
  panel-by-panel figure-vs-legend fidelity, quantitative/statistical data consistency
  across text, graphs, and Excel/CSV source data, dilution/recipe arithmetic,
  nomenclature/italics/unit uniformity, and rebuttal-vs-manuscript alignment, then
  generates three synchronized deliverables: (1) MANUSCRIPT_AUDIT_REPORT.html,
  (2) <stem>_AUDITED.docx with native Word Track Changes and Margin Comments, and
  (3) <stem>_AUDITED.pdf with native PDF highlight rectangles and sticky-note comments.
---

# Scientific Manuscript Pre-Submission & Resubmission Audit

Use this skill to perform a rigorous, end-to-end quality and internal-consistency audit of a scientific manuscript before **initial submission** or **post-review resubmission**. For the detailed catalog of domain-agnostic failure modes across all check categories, read [references/checklist.md](./references/checklist.md).

---

## Canonical Deliverable Naming Contract & 4-Stage Pipeline (READ FIRST)

Every audit **must** produce these three synchronized deliverables using **exact canonical filenames** (never `*_annotated.*`, `*_edited.*`, or `audit_report.html`):
1. **`MANUSCRIPT_AUDIT_REPORT.html`** — Self-contained HTML report with base64-embedded high-DPI figure crops, verbatim `[P#]` quotes, and drop-in fixes (built via [scripts/build_html_report.py](./scripts/build_html_report.py)).
2. **`<original_stem>_AUDITED.docx`** — One annotated `.docx` copy for **every** source `.docx` file in the package (Main Manuscript, Rebuttal Letter, Supplementary Tables/Text; pass `--no-counterpart Cover_letter.docx` to `verify_deliverables.py` only if a secondary file had zero issues), containing native Word Track Changes (`<w:del>`/`<w:ins>`) and anchored Margin Comments (via [scripts/annotate_docx.py](./scripts/annotate_docx.py)).
3. **`<original_stem>_AUDITED.pdf`** — One annotated `.pdf` copy for **every** figure `.pdf` file in the package (Main Figures, Expanded View / Supplementary Figures; if a standalone figure PDF has 0 visual defects, run `annotate_pdf.py Fig.pdf Fig_AUDITED.pdf --verified-stamp "Audited: no visual defects detected"`), containing native `/Subtype /Square` highlight boxes and `/Subtype /Text` sticky notes (via [scripts/annotate_pdf.py](./scripts/annotate_pdf.py)).

### Mandatory 4-Stage Execution Pipeline
Set `SKILL_DIR` to the folder containing this `SKILL.md` and run all scripts from `SKILL_DIR/scripts/` (never re-implement extraction, DOCX XML editing, PDF annotation, or HTML generation from scratch):

```bash
# STAGE 1 — Parallel Deterministic Discovery & Triage (~3–10 sec):
python3 "$SKILL_DIR/scripts/run_phase1.py" . --out-dir scratch_audit

# STAGE 2 — Visual Figure Grid Rendering & High-DPI Panel Cropping:
python3 "$SKILL_DIR/scripts/render_figs.py" render Main_Figures.pdf scratch_audit/pages --dpi 200 --prefix main --grid
python3 "$SKILL_DIR/scripts/render_figs.py" batch-crop scratch_audit/crops_spec.json --dpi 400 --units px --ref-dpi 200

# STAGE 3 — Preflight Validation & Synchronized Deliverable Compilation:
python3 "$SKILL_DIR/scripts/preflight_edits.py" \
  --docx Manuscript.docx:scratch_audit/text_edits.json \
  --pdf Main_Figures.pdf:scratch_audit/main_fig_anns.json \
  --report scratch_audit/report_spec.json \
  --manuscript-txt scratch_audit/manuscript_indexed.txt --autofix-para
python3 "$SKILL_DIR/scripts/build_html_report.py" scratch_audit/report_spec.json MANUSCRIPT_AUDIT_REPORT.html \
  --manuscript-txt scratch_audit/manuscript_indexed.txt
python3 "$SKILL_DIR/scripts/annotate_docx.py" Manuscript.docx Manuscript_AUDITED.docx scratch_audit/text_edits.json
python3 "$SKILL_DIR/scripts/annotate_pdf.py" Main_Figures.pdf Main_Figures_AUDITED.pdf scratch_audit/main_fig_anns.json

# STAGE 4 — Mandatory On-Disk Deliverable Verification (MUST print OVERALL STATUS: PASS):
python3 "$SKILL_DIR/scripts/verify_deliverables.py" --dir .
```

---

## Core Guardrails for All Harnesses & Smaller/Local Models

1. **Never Read `.docx` or `.pdf` as Raw Binary/Text & Never Use `/tmp/`**: Keep all intermediate files in `./scratch_audit/`. Never overwrite original manuscript files.
2. **Never Skip Any Figure Page or Crop Blindly**: Visually inspect every rendered page (`main_1.png..main_N.png`, `supp_1.png..supp_N.png`). Always read `@200dpi_px=[x0, y0, x1, y1]` from `scratch_audit/07_pdf_page_text_*.log`, `render_figs.py find-text`, or the red pixel rulers on `*_grid.png` before cropping or annotating. `batch-crop` automatically generates `scratch_audit/crops/contact_sheet.png` and warns if any crop border slices through dark text (`!! [CROP BORDER-INK SLICING WARNING]`); inspect `contact_sheet.png` and re-crop with `--pad 20` if any label is clipped.
3. **Verify Page-to-Figure Alignment Before Annotating Multi-Page PDFs**: Always check `07_pdf_page_text_*.log` (and `scratch_audit/figure_page_map.txt` when wrapping `.docx` media into `Wrapped_Figures.pdf`) to confirm which 1-indexed PDF page contains `Figure N` or `Figure SN` so annotations never land on the wrong page (off-by-one shift).
4. **Never Paraphrase Quotes or Type `.docx` Targets from Memory**: Always pass `"quote_para": "P38"` (or `"Rebuttal:P7"`, `"Cover:P3"`, `"Supp:P12"`) with `"verbatim_quote": ""` in `report_spec.json` so `build_html_report.py` auto-fetches the exact verbatim text from `*_indexed.txt`. If you place quoted `"..."` manuscript substrings inside `"issue"` or `"fix"`, copy them character-for-character from `manuscript_indexed.txt` (`preflight_edits.py` verifies inline quotes even when `verbatim_quote` is empty). Prefix your own calculated check numbers in prose with `~` or `≈` so `verify_quotes.py` recognizes them as derived values.
5. **Reconcile `must_review_checklist.json` Without Tunnel Vision**:
   - Check `== ANALYZER HEALTH & SELF-CHECK ==` and `== EXPECTED DELIVERABLES MANIFEST ==` at the top of `scratch_audit/phase1_triage_summary.txt` first.
   - Reconcile every deterministic alert in `scratch_audit/must_review_checklist.json` (which groups repetitive formatting/panel items cleanly by category) so deterministic `[P#]` findings are never dropped during synthesis.
   - **Do NOT treat `must_review_checklist.json` as an exhaustive list of all manuscript defects**: automated regex logs only cover ~50% of errors. You must perform independent scientific reading of the prose, Word/PDF tables, figure panels, and `scratch_audit/citation_verification_digest.txt`.
6. **Deep Citation-vs-Abstract Verification & Unresolved DOI Rule**:
   - Read `scratch_audit/citation_verification_digest.txt` (which contains **full, untruncated abstracts** for every cited reference alongside its citing `[P#]` sentences) and `03_deep_ref_audit.log` (`SECTION 3: CITATION-TO-REFERENCE REVIEW QUEUE`). Even when an abstract shares general topic words, check: (a) **polarity/direction of effect** (`activates/promotes` vs. `inhibits/dispensable/independent of`, remembering that a knockout/deletion mutant or pharmacological inhibitor showing a defect *supports* a positive requirement for the wild-type gene/target), (b) **experimental organism/system** (e.g., mouse vs. human clinical tissue, or wrong species), (c) **specific numbered paralog/isoform/strain** (e.g., `Stat5a` vs. `Stat5b`), (d) **clause-level placement** in multi-clause sentences, and (e) **primary discovery vs. review attribution**.
   - **Never Guess Author Names for Raw Inline DOIs**: If prose contains a raw DOI (`10.xxxx/...`) not resolved in `03_deep_ref_audit.log` or `extracted_refs.csl.json`, instruct the authors to replace the DOI with `(Author et al., Year)`—never guess an author name from memory. Ignore `[NOTE — FUZZY TITLE MATCH IN DIFFERENT VENUE / LOW OVERLAP]` metadata notes.
7. **Visual Chart-Reading & Microscopy Guardrails (Prevent Visual False Positives)**:
   - **Ridgeline / Stacked Histograms**: Vertically stacked distributions (`0.5 h, 1 h, 2 h, 3 h`) use `y` to separate conditions and `x` for intensity—never misread vertical stacking order as a quantitative change in `y`.
   - **Bipartite Crossing-Line / Slopegraph Plots**: In paired two-column line plots connecting left-column values to right-column values across a central gap, **never rely solely on line color** (which may encode significance or category); trace each line **geometrically from its left endpoint to its right endpoint** to verify whether trajectories cross or increase/decrease.
   - **45°-Rotated X-Axis Tick Labels**: Trace the **top-right corner** of each angled label straight up into its bar column and verify total bars == total labels before flagging alignment.
   - **Concentration / Titration Wedges (`◢` / `◣`)**: Wide base = highest concentration; narrow tip = lowest concentration (`wide -> narrow = high -> low`). Always check numeric doses printed below the lanes.
   - **Replicate Dots on Error-Bar Caps & Small-`n` Bar Heights**: Crop bar/dot plots at `400 dpi` before counting replicate dots (a dot on an error-bar cap can blend in at 200 DPI) and verify that the bar height (mean/median) lies between the plotted dots.
   - **Control Channels (`PHASE`, `DIC`, `Brightfield`, `DAPI`) & Multi-Row `Merge` Montages**: Inspect structural/control channels across all doses/conditions (watching for cell lysis or blank fields) and verify that every row in a multi-row `Merge` montage includes the same composite layers (watching for any `Merge` panel with a pure-black background missing the DIC/brightfield layer).
8. **Mandatory Declaration & Reviewer Reply Preservation**: Never delete the body paragraph of mandatory declarations (`Data availability`, `Code availability`, `Author contributions`, `Competing interests`, `Funding`) when removing a duplicate heading. In a Rebuttal Letter, never apply Track Changes (`"replacement"`) to the Reviewer's prompt paragraph, and never emit `"No action for authors"` defect cards for host/tool limitations.
9. **Dominant Document Nomenclature & Cross-Spec Sync**: Replace 1x identifier typos with the dominant spelling (`>=3x`) in the manuscript. Ensure numerical values and correction directions in `report_spec.json` (`fix`) match `text_edits.json` and `*_fig_anns.json` (`preflight_edits.py` checks cross-spec numerical consistency).
10. **Windows PowerShell / WSL & Context Compaction Recovery**: Under PowerShell/WSL, write `.sh`/`.py` scripts to `scratch_audit/` instead of quoting inline `bash -c "..."`. If conversation history compacts mid-audit, run `ls -la scratch_audit/ scratch_audit/crops/` and read `phase1_triage_summary.txt`, `must_review_checklist.json`, and `report_spec.json` to resume cleanly.

---

## Step 0 — Environment Check & Pure-Python Fallbacks

All text, DOCX, XLSX, XFA PDF, citation, callout, consistency, preflight, and deliverable scripts use **100% Python 3 standard library** (`zero external dependencies`). Full-page PDF rendering (`render_figs.py render` / `crop`) uses `Pillow` + any one of `PyMuPDF` (`fitz`), `pypdfium2`, `pdftoppm`/`pdftocairo`, `gs`, or `magick` (auto-discovered across system and `.venv`/`conda`/`homebrew` environments).

```bash
mkdir -p scratch_audit
python3 "$SKILL_DIR/scripts/render_figs.py" check-env
```
If `STATUS: PARTIAL` is printed in an air-gapped environment without `pip`/`apt`, use `python3 "$SKILL_DIR/scripts/render_figs.py" extract-embedded Main_Figures.pdf scratch_audit/embedded` to extract embedded JPEG/PNG panels using pure Python stdlib.

---

## Step 1 & Step 2 — Run `run_phase1.py` & Review Automated Logs

Run the single-command parallel Phase 1 orchestrator first:
```bash
python3 "$SKILL_DIR/scripts/run_phase1.py" . --out-dir scratch_audit
```
`run_phase1.py` auto-discovers all `.docx`, `.xlsx`/`.csv`/`.zip`, `.pdf` (including PDF-formatted Supplementary Information and Adobe XFA Reporting Summaries), and video files, producing:
- `scratch_audit/manuscript_indexed.txt`, `rebuttal_indexed.txt`, `cover_indexed.txt`, `supp_*_indexed.txt`, `extracted_refs.csl.json`, and `01_docx_formatting.log` (via `docx2txt.py`).
- `scratch_audit/02_ref_audit.log` (`ref_audit.py`): Reference numbering (`1..N`, `S1..SN`) or Author–Year/Zotero inventory, citation style/placement, duplicate references, truncated entries, missing volume/page/eLocator IDs (cross-checked against embedded CSL-JSON by DOI and title), ALL-CAPS titles, and uncapitalized/over-capitalized taxonomic binomials (`Escherichia Coli`, `Proteus Mirabilis`).
- `scratch_audit/03_deep_ref_audit.log` & `citation_verification_digest.txt` (`deep_ref_audit.py`): Embedded CSL-JSON + cached Crossref/PubMed/EuropePMC abstract verification, functional polarity check (handling loss-of-function/mutant subjects), experimental organism/context check, numbered paralog/isoform swaps (e.g., `Stat5a` vs. `Stat5b`), chronological anachronisms, retractions, and published Versions of Record for preprints.
- `scratch_audit/04_callout_audit.log` (`callout_audit.py`): Figure/Panel/Table/Video/Box callout order, uncited panels, multi-panel figures lacking panel letters (`A, B, C`), Legend Completeness Matrix (`n`, error bars, statistical test, scale bars), Figure-to-Table pairing mismatches/asymmetries (`FIGURE-TO-TABLE PAIRING MISMATCH` / `ASYMMETRY`), and Orphan Methods vs. Missing Methods coverage.
- `scratch_audit/05_consistency_audit.log` (`consistency_audit.py`): Duplicate words, grammar/merge collisions (`has have`, `in in vitro models`), abbreviation lifecycle, SI/unit & Unicode/Greek symbol hygiene (`Δ` vs. `∆`, `ϐ`/`ϒ`, `Y-tubulin`), dilution/concentration arithmetic (`!! [DILUTION / CONCENTRATION ARITHMETIC MISMATCH]`), per-paragraph stripped power-of-10 superscripts (`106` vs. `10^6`), XML `<w:i/>` gene vs. Roman protein italics consistency, physical quantity/unit mismatches (`fringes/S` vs. `S`), threshold precision drift (`>0.55` vs. `>0.555`), Strain/Construct Table `<gene>-<reporter>` fusion checks against legends/prose, Word `[TABLE N]` `k (P%)` arithmetic, Cross-Section (`Abstract ↔ Results ↔ Discussion`) comparator, Author Contributions vs. byline, Submission-Readiness triggers, and Rebuttal/Cover Letter checks.
- `scratch_audit/06_xlsx_and_xfa_audit.log` (`xlsx_audit.py`): Workbook/CSV/ZIP inventory, `[Row Header Labels in Col A]`, `[Replicate Column Count per Condition]` (flagging missing replicate columns), `[Named Category Rows]` (including auto-joined companion CSVs like `Label_info.csv + Data_for_plot.csv`), `n / mean / SD / SEM / median` + `Paired(B-A)` series, manuscript `mean ± SD/SEM` and category `%` cross-checks, and Adobe XFA Reporting Summary field cross-checks.
- `scratch_audit/07_pdf_page_text_*.log` (`render_figs.py page-text --compare-text`): Per-page figure labels, `@200dpi` dimensions (plus `[RASTER CONTENT BBOX @200dpi_px]` on 0-vector-word pages), axis tick sequence anomalies, PDF-vs-DOCX identifier/word/2-word-phrase (`exponential pase`) typo diffs with `@200dpi_px` coordinates, per-panel fluorescent reporter maps (`mNG` vs. `mGL`), in-figure vs. legend statistical/metric conflicts (`!! [FIGURE-VS-LEGEND METRIC/STAT MISMATCH]`, e.g., `mean` vs. `median`, `PSMs` vs. `protein groups`), and multi-row `Merge` channel checks.
- `scratch_audit/08_video_audit.log` & `videos/*_storyboard.jpg` (`render_figs.py video`): Video container metadata (FPS, duration, frame count, resolution, audio tracks) and timestamped storyboards.
- `scratch_audit/phase1_triage_summary.txt` & `must_review_checklist.json`.

Read `phase1_triage_summary.txt`, `citation_verification_digest.txt`, and `manuscript_indexed.txt` in full.

---

## Step 3 & Step 4 — Render Figure Grids, Perform 12-Point Visual Audit & Batch-Crop Evidence

1. **Render Full-Page Figure Grids at `200 dpi`**:
   - **Standalone Figure PDFs**:
     ```bash
     python3 "$SKILL_DIR/scripts/render_figs.py" render Main_Figures.pdf scratch_audit/pages --dpi 200 --prefix main --grid
     python3 "$SKILL_DIR/scripts/render_figs.py" render Supplementary_Figures.pdf scratch_audit/pages --dpi 200 --prefix supp --grid
     ```
   - **Figures Embedded in `.docx` (`scratch_audit/ms_media/`) or Separate Image Files**:
     `run_phase1.py` automatically wraps `.docx` media into `scratch_audit/Wrapped_Figures.pdf` and writes `scratch_audit/figure_page_map.txt`. Render `Wrapped_Figures.pdf` with `--grid`.
   - **No Figure Artwork Provided (`Case 3D`)**: Report the missing figure files in `MANUSCRIPT_AUDIT_REPORT.html` and pass `--no-figures-in-package` to `verify_deliverables.py`.

2. **Inspect Every Rendered Page Against the 12-Point Visual Checklist**:
   - **(1) Title & Prose-vs-Legend Panel Alignment**: Verify figure title accuracy and check that Results prose, Figure Legend, and artwork assign the same panel letters `(A, B, C...)`.
   - **(2) Visual Elements & Panel Letters**: Verify all cartoons, insets, boxes, arrows, and symbols are explained in the legend, and flag multi-panel figures missing panel letters (`A, B, C`) in the artwork or legend.
   - **(3) Arrows/ROIs & Channel/Reporter Labels**: Confirm arrows point to the claimed structures and in-figure fluorescent tags (`GFP`, `mNG`, `mGL`, `mCherry`) match the panel legend and Strain Table.
   - **(4) Scale Bars**: Check presence, legibility, and legend values for both overview and inset scale bars (`callout_audit.py` `ScaleBar: 1x/5p (CHECK!)`).
   - **(5) Multi-Row / Multi-Column Layout & `Merge` Strip Parity**: Verify shared layout descriptions and confirm every `Merge` row includes the brightfield/DIC + fluorescence layers.
   - **(6) Sample Size (`n`), Replicate Dots & Cohort Counts**: Count plotted dots (at `400 dpi`) and bars/rows against stated `n` / `N` and `.xlsx` replicate columns.
   - **(7) Error Bars & Central Tendency**: Confirm `mean ± SD`, `mean ± SEM`, or `median ± IQR` is stated and matches `.xlsx` source data.
   - **(8) Statistical Tests & Symbols**: Check test names, sidedness (`n >= 3` for parametric tests), and unused/undefined `*` symbols.
   - **(9) Axis Labels, Tick Sequences, Colorbars & Bipartite Plots**: Check in-figure spelling, monotonic/geometric axis ticks, colorbar orientation, 45°-rotated label bar parity, and bipartite endpoint-to-endpoint line trajectories.
   - **(10) Cross-Legend Parameter Consistency**: Compare concentrations, time windows, temperatures, and thresholds across main legends, supplementary legends, and Methods.
   - **(11) Schematic Logic & Domain/Stoichiometry Boundaries**: Verify pathway arrows, stoichiometries, and residue/domain numbers against Results text.
   - **(12) Image, Gel, Blot & Curve Integrity**: Check for accidental panel/band/curve duplication, mirroring, unlabeled MW markers, or undisclosed splicing.

3. **Batch-Crop High-DPI (`400 dpi`) Evidence Images**:
   ```bash
   python3 "$SKILL_DIR/scripts/render_figs.py" batch-crop scratch_audit/crops_spec.json --dpi 400 --units px --ref-dpi 200
   ```
   `crops_spec.json` can be either a JSON array `[ {"pdf": "Main_Figures.pdf", "page": 1, "box": [x0, y0, x1, y1], "out": "scratch_audit/crops/fig1a.jpg"}, ... ]` or an object `{"pdf": "Main_Figures.pdf", "out_dir": "scratch_audit/crops", "crops": [...]}`. `batch-crop` automatically saves `scratch_audit/crops/contact_sheet.png`. Inspect `contact_sheet.png` to confirm every crop cleanly frames its target panel without slicing axis labels or headers.

---

## Step 5 & Step 6 — Quantitative Triangulation & Rebuttal/Cover Letter Audit

1. **Text ↔ Figure ↔ `.xlsx`/`.csv` Source Data**: Cross-check every prose count, percentage, fold change, and `mean ± SD/SEM` against Main Figures, Supplementary Figures, Word `[TABLE N]` cells, and `06_xlsx_and_xfa_audit.log` (including `[Row Header Labels]`, `[Replicate Column Count per Condition]`, `[Named Category Rows]`, and XFA Reporting Summary fields).
2. **Equations, Dilutions & Methods Parity**: Verify `<m:oMath>` equations and symbol definitions, stock-to-working dilution arithmetic, physical unit/quantity plausibility, and bidirectional Methods ↔ Results/Figures coverage.
3. **Rebuttal & Cover Letter Cross-Audit *(When Present)***: Check `05_consistency_audit.log` Sections 6–7 for unfulfilled promises (`"will change"`), Main-vs-Supplement location contradictions, shifted line-number citations (`+N` spacer drift), stale Figure/Table/Video callouts, operational threshold definitions given only in the rebuttal, and uncaptioned embedded rebuttal images (`scratch_audit/rebuttal_media/`).

---

## Step 7 & Step 8 — Canonical JSON Schemas, Preflight Validation & Final Verification

### 7.1 Canonical JSON Schemas

1. **`scratch_audit/report_spec.json`** (initialize via `python3 "$SKILL_DIR/scripts/build_html_report.py" --init-template scratch_audit/report_spec.json`):
   ```json
   {
     "title": "Pre-Submission / Resubmission Manuscript Audit Report",
     "subtitle": "Manuscript Title",
     "mode": "First Submission Mode",
     "files_audited": ["Manuscript.docx", "Main_Figures.pdf"],
     "summary_table": [
       {"area": "1. Bibliography & Citations", "status": "ISSUES FOUND", "summary": "Summary..."}
     ],
     "sections": [
       {
         "id": "sec-1",
         "title": "1. Section Title",
         "intro": "Section intro.",
         "findings": [
           {
             "id": "F1.1",
             "severity": "CRITICAL",
             "category": "Category Label",
             "title": "Short finding title",
             "location": "Main Text [P38] & Figure 5C",
             "quote_para": "P38",
             "verbatim_quote": "",
             "issue": "Detailed explanation (use ~ or ≈ before calculated check numbers).",
             "fix": "Exact drop-in replacement text or concrete action required.",
             "images": [{"path": "scratch_audit/crops/fig5c.jpg", "caption": "Figure 5C crop."}]
           }
         ]
       }
     ],
     "verified_items": ["All panel letters (A–E) match between figure PDFs and legends."]
   }
   ```
   *(Set `"quote_para": "P38"`, `"Rebuttal:P7"`, `"Cover:P3"`, or `"Supp:P12"` and leave `"verbatim_quote": ""` empty so `build_html_report.py` auto-populates exact quotes.)*

2. **`scratch_audit/text_edits.json`** (for `annotate_docx.py`; include `"replacement"` for Track Changes or omit for Margin Comment only; `"para"` accepts `34`, `"P34"`, `"P4.13"`, or `"T1"`):
   ```json
   [
     {
       "para": "P34",
       "target": "exact substring in paragraph P34",
       "replacement": "corrected substring",
       "severity": "MAJOR",
       "category": "Nomenclature",
       "comment": "Explanation anchored as a Word margin comment."
     }
   ]
   ```

3. **`scratch_audit/main_fig_anns.json`** (for `annotate_pdf.py`; coordinates in `@200dpi` pixels from `*_grid.png` or `07_pdf_page_text_*.log`):
   ```json
   [
     {
       "id": "F2.1",
       "page": 5,
       "panel": "Figure 5C",
       "severity": "CRITICAL",
       "box": [540, 1285, 1130, 1745],
       "title": "Short defect title",
       "issue": "Explanation of visual/quantitative discrepancy.",
       "fix": "Concrete instruction to fix the figure."
     }
   ]
   ```

### 7.2 Run `preflight_edits.py`, Compile Deliverables & Run `verify_deliverables.py`

1. **Preflight-validate all JSON specs** (verifies `.docx` targets, `.pdf` box bounds and page-to-figure alignment, `report_spec.json` quotes/images, cross-spec numerical consistency, cross-deliverable `[P#]` sync, and `must_review_checklist.json` coverage):
   ```bash
   python3 "$SKILL_DIR/scripts/preflight_edits.py" \
     --docx Manuscript.docx:scratch_audit/text_edits.json \
     --pdf Main_Figures.pdf:scratch_audit/main_fig_anns.json \
     --report scratch_audit/report_spec.json \
     --manuscript-txt scratch_audit/manuscript_indexed.txt \
     --rebuttal-txt scratch_audit/rebuttal_indexed.txt \
     --cover-txt scratch_audit/cover_indexed.txt \
     --autofix-para
   ```
2. **Fix any `[MISS]` or `[FAIL]`**, then run `build_html_report.py`, `annotate_docx.py` (for every `.docx`), and `annotate_pdf.py` (for every figure `.pdf`) using the exact `MANUSCRIPT_AUDIT_REPORT.html`, `<stem>_AUDITED.docx`, and `<stem>_AUDITED.pdf` filenames.
3. **Run Mandatory On-Disk Verification**:
   ```bash
   python3 "$SKILL_DIR/scripts/verify_deliverables.py" --dir .
   ```
   Do **not** finish until `verify_deliverables.py` prints `OVERALL STATUS: PASS`.
