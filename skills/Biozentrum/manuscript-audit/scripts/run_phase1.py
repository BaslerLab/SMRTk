#!/usr/bin/env python3
"""
run_phase1.py — Parallel Phase 1 Pre-Audit Orchestrator for Manuscript Audit
=============================================================================
Runs the entire deterministic Phase 1 triage pipeline in a single command
(cutting 15–20 sequential tool turns down to 1 turn and ~3–8 seconds wall-clock):

  1. Discovers all `.docx`, `.pdf`, `.xlsx`, standalone figure images (`.png`/`.jpg`/`.tif`),
     and supplementary video files / `.zip` movie archives in the target directory.
  2. Extracts indexed text (`manuscript_indexed.txt`, `rebuttal_indexed.txt`,
     `cover_indexed.txt`, `supp_*.txt`), formatting audits (`--audit-format`),
     and embedded Mendeley/Zotero CSL-JSON (`--extract-csl`) via `docx2txt.py`.
  3. Runs all deterministic audit scripts in parallel via `ThreadPoolExecutor`:
       - `ref_audit.py`
       - `deep_ref_audit.py --auto`
       - `callout_audit.py`
       - `consistency_audit.py`
       - `xlsx_audit.py --compare-text` (including XFA PDF Reporting Summaries)
       - `render_figs.py page-text --compare-text` (across all figure PDFs)
       - `render_figs.py video --compare-text` (if videos or movie `.zip` files exist)
  4. Optionally wraps standalone figure images (`wrap-images`) if no figure PDF exists,
     and renders 200 DPI `--grid` PNGs (`--render-grids`) into `scratch_audit/figs/`.
  5. Writes individual logs to `scratch_audit/*.log` AND a consolidated
     `scratch_audit/phase1_triage_summary.txt`, printing all high-priority `!!`
     and `[FAIL]` alerts directly to stdout.

Usage:
  python3 run_phase1.py <input_dir> [--out-dir scratch_audit] [--dpi 200] [--render-grids] [--offline]
"""
import os
import re
import sys
import json
import time
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def opt(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def _natural_sort_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def _classify_docx_files(docx_paths):
    """Classify .docx files in input_dir into (main_ms, rebuttal, cover, supp_list)."""
    main_ms = None
    rebuttal = None
    cover = None
    supp_list = []

    scored_main = []
    for p in docx_paths:
        bn = os.path.basename(p).lower()
        if "_audited" in bn or bn.startswith("~$"):
            continue
        if any(k in bn for k in ("rebuttal", "response", "reviewer", "point-by-point", "letter_to_rev")):
            if rebuttal is None:
                rebuttal = p
            else:
                supp_list.append(p)
        elif "cover" in bn and "letter" in bn:
            if cover is None:
                cover = p
            else:
                supp_list.append(p)
        elif any(k in bn for k in ("reagent", "table", "supp", "movie", "video", "legend", "si_", "appendix")):
            supp_list.append(p)
        else:
            scored_main.append((os.path.getsize(p), p))

    if scored_main:
        scored_main.sort(key=lambda x: -x[0])
        main_ms = scored_main[0][1]
        for _, extra_p in scored_main[1:]:
            supp_list.append(extra_p)
    elif supp_list:
        supp_list.sort(key=lambda p: -os.path.getsize(p))
        main_ms = supp_list.pop(0)

    return main_ms, rebuttal, cover, supp_list


def _run_cmd(label, cmd_list, log_path=None):
    t0 = time.time()
    p = subprocess.run(cmd_list, capture_output=True, text=True, errors="replace")
    out = (p.stdout or "") + ("\n" + p.stderr if p.stderr else "")
    dt = time.time() - t0
    if log_path:
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(out)
    return label, p.returncode, out, dt


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)

    inp_dir = sys.argv[1]
    if not os.path.isdir(inp_dir):
        sys.exit(f"ERROR: Input directory not found: {inp_dir}")

    out_dir = opt("--out-dir", "scratch_audit")
    dpi = int(opt("--dpi", "200"))
    render_grids = "--render-grids" in sys.argv
    offline = "--offline" in sys.argv
    os.makedirs(out_dir, exist_ok=True)

    all_files = [
        os.path.join(inp_dir, fn)
        for fn in sorted(os.listdir(inp_dir), key=_natural_sort_key)
        if os.path.isfile(os.path.join(inp_dir, fn)) and not fn.startswith("~$") and "_audited" not in fn.lower()
    ]

    docx_files = [p for p in all_files if p.lower().endswith(".docx")]
    docx_stems_clean = {
        re.sub(r"[^a-z0-9]", "", os.path.splitext(os.path.basename(p))[0].lower())
        for p in docx_files
    }
    raw_pdf_files = [p for p in all_files if p.lower().endswith(".pdf")]
    pdf_files = []
    skipped_pdf_twins = []
    for p in raw_pdf_files:
        p_stem_clean = re.sub(r"[^a-z0-9]", "", os.path.splitext(os.path.basename(p))[0].lower())
        if p_stem_clean in docx_stems_clean:
            skipped_pdf_twins.append(os.path.basename(p))
        else:
            pdf_files.append(p)
    xlsx_files = [p for p in all_files if p.lower().endswith(".xlsx")]
    img_files = [p for p in all_files if os.path.splitext(p)[1].lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")]
    vid_or_zip = [
        p for p in all_files
        if os.path.splitext(p)[1].lower() in (".mp4", ".mov", ".avi", ".mkv", ".webm")
        or (p.lower().endswith(".zip") and any(k in os.path.basename(p).lower() for k in ("movie", "video", "supp", "ev", "sv")))
    ]

    main_docx, reb_docx, cov_docx, supp_docxs = _classify_docx_files(docx_files)
    if not main_docx:
        sys.exit(f"ERROR: No manuscript .docx file found in {inp_dir}")

    print(f"=== PHASE 1 PRE-AUDIT ORCHESTRATOR: {inp_dir} -> {out_dir} ===")
    print(f"  Main DOCX       : {os.path.basename(main_docx)}")
    if reb_docx:
        print(f"  Rebuttal DOCX   : {os.path.basename(reb_docx)}")
    if cov_docx:
        print(f"  Cover DOCX      : {os.path.basename(cov_docx)}")
    if supp_docxs:
        print(f"  Companion DOCXs : {', '.join(os.path.basename(p) for p in supp_docxs)}")
    print(f"  PDFs ({len(pdf_files)})       : {', '.join(os.path.basename(p) for p in pdf_files) or 'none'}")
    if skipped_pdf_twins:
        print(f"  Skipped PDF twin(s) of DOCX: {', '.join(skipped_pdf_twins)}")
    print(f"  Excel (.xlsx)   : {len(xlsx_files)} file(s)")
    print(f"  Images / Videos : {len(img_files)} image(s), {len(vid_or_zip)} video/zip file(s)")

    # Step 1: Extract indexed texts, embedded media, and CSL-JSON
    ms_txt = os.path.join(out_dir, "manuscript_indexed.txt")
    csl_json = os.path.join(out_dir, "extracted_refs.csl.json")
    ms_media_dir = os.path.join(out_dir, "ms_media")
    docx2txt_py = os.path.join(SCRIPT_DIR, "docx2txt.py")

    p_ms = subprocess.run(
        [sys.executable, docx2txt_py, main_docx, "--indexed", "--extract-csl", csl_json, "--media", "--outdir", ms_media_dir],
        capture_output=True,
        text=True,
        errors="replace",
    )
    with open(ms_txt, "w", encoding="utf-8") as f:
        f.write(p_ms.stdout)
    ms_text_content = p_ms.stdout or ""

    reb_txt = None
    if reb_docx:
        reb_txt = os.path.join(out_dir, "rebuttal_indexed.txt")
        reb_media_dir = os.path.join(out_dir, "rebuttal_media")
        p_reb = subprocess.run(
            [sys.executable, docx2txt_py, reb_docx, "--indexed", "--media", "--outdir", reb_media_dir],
            capture_output=True,
            text=True,
            errors="replace",
        )
        with open(reb_txt, "w", encoding="utf-8") as f:
            f.write(p_reb.stdout)

    cov_txt = None
    if cov_docx:
        cov_txt = os.path.join(out_dir, "cover_indexed.txt")
        p_cov = subprocess.run([sys.executable, docx2txt_py, cov_docx, "--indexed"], capture_output=True, text=True, errors="replace")
        with open(cov_txt, "w", encoding="utf-8") as f:
            f.write(p_cov.stdout)

    supp_txts = []
    docx_supp_txts = []
    supp_csls = {}
    for idx_s, s_docx in enumerate(supp_docxs, 1):
        stem_s = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(os.path.basename(s_docx))[0])
        st_path = os.path.join(out_dir, f"supp_{idx_s}_{stem_s}_indexed.txt")
        scsl_path = os.path.join(out_dir, f"supp_{idx_s}_{stem_s}_refs.csl.json")
        p_s = subprocess.run(
            [sys.executable, docx2txt_py, s_docx, "--indexed", "--extract-csl", scsl_path],
            capture_output=True,
            text=True,
            errors="replace",
        )
        with open(st_path, "w", encoding="utf-8") as f:
            f.write(p_s.stdout)
        supp_txts.append(st_path)
        docx_supp_txts.append(st_path)
        if os.path.isfile(scsl_path):
            supp_csls[st_path] = scsl_path

    # Also extract indexed text from any PDF-formatted Supplementary Information (e.g., Supplementary_Information.pdf)
    # ONLY when it contains prose/tables/methods or supplementary legends NOT already present in manuscript_indexed.txt.
    # Never pass PDF-derived supp_pdf_*_indexed.txt into render_figs.py page-text --extra-txt (prevents PDF self-comparison).
    render_figs_py = os.path.join(SCRIPT_DIR, "render_figs.py")
    supp_docx_stems = {re.sub(r"[^a-z0-9]", "", os.path.splitext(os.path.basename(p))[0].lower()) for p in supp_docxs}
    ms_has_supp_legends = bool(
        re.search(
            r"^\s*\[P\d+\]\s*(?:\*\*)?(?:Supplementary|Supplemental|Supp\.?|Expanded\s+View|Extended\s+Data)\s+(?:Figure|Fig\.?)\s+(?:EV|ED|S)?1\b",
            ms_text_content,
            re.I | re.M,
        )
    )
    for idx_sp, sp_pdf in enumerate(pdf_files, 1):
        bn_low = os.path.basename(sp_pdf).lower()
        if any(k in bn_low for k in ("reporting-summary", "reporting_summary", "checklist")):
            continue
        if any(k in bn_low for k in ("supp", "si_", "si.", "extended", "appendix")):
            pdf_stem_clean = re.sub(r"[^a-z0-9]", "", os.path.splitext(bn_low)[0])
            if pdf_stem_clean in supp_docx_stems:
                continue
            if any(k in bn_low for k in ("figure", "figs", "fig_")) and ms_has_supp_legends:
                continue
            stem_sp = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(os.path.basename(sp_pdf))[0])
            sp_txt_path = os.path.join(out_dir, f"supp_pdf_{idx_sp}_{stem_sp}_indexed.txt")
            subprocess.run(
                [sys.executable, render_figs_py, "pdf-to-indexed-txt", sp_pdf, "--out", sp_txt_path],
                capture_output=True,
                text=True,
                errors="replace",
            )
            if os.path.isfile(sp_txt_path):
                sp_content = open(sp_txt_path, encoding="utf-8", errors="replace").read()
                has_prose_or_tables = bool(
                    re.search(r"\b(?:Supplementary\s+(?:Table|Methods?|Note|Text|References?|Discussion)|Table\s+S\d+)\b", sp_content, re.I)
                )
                has_fig_legends = bool(
                    re.search(r"\b(?:Supplementary\s+(?:Figure|Fig\.?)|Figure\s+S\d+)\b", sp_content, re.I)
                )
                if len(sp_content.split()) >= 80 and (has_prose_or_tables or (has_fig_legends and not ms_has_supp_legends)):
                    supp_txts.append(sp_txt_path)
                else:
                    try:
                        os.remove(sp_txt_path)
                    except OSError:
                        pass

    # Step 2: Run docx_formatting first (<0.2s) on main_docx AND companion .docx files so consistency_audit can consume its line-drift report
    fmt_log = os.path.join(out_dir, "01_docx_formatting.log")
    _, fmt_rc, fmt_out, fmt_dt = _run_cmd(
        "docx_formatting",
        [sys.executable, docx2txt_py, main_docx, "--audit-format"],
        None,
    )
    companion_docxs_for_fmt = [p for p in ([reb_docx, cov_docx] + supp_docxs) if p]
    for c_docx in companion_docxs_for_fmt:
        _, c_rc, c_out, c_dt = _run_cmd(
            f"docx_formatting_{os.path.basename(c_docx)}",
            [sys.executable, docx2txt_py, c_docx, "--audit-format"],
            None,
        )
        fmt_dt += c_dt
        if c_out.strip():
            fmt_out += f"\n\n=== COMPANION DOCX FORMAT AUDIT: {os.path.basename(c_docx)} ===\n" + c_out.strip() + "\n"
    with open(fmt_log, "w", encoding="utf-8") as f:
        f.write(fmt_out)

    # Launch parallel Phase 1 audit tasks
    tasks = []
    tasks.append((
        "ref_audit",
        [sys.executable, os.path.join(SCRIPT_DIR, "ref_audit.py"), ms_txt, "--docx", main_docx],
        os.path.join(out_dir, "02_ref_audit.log"),
    ))
    main_digest_path = os.path.join(out_dir, "citation_verification_digest.txt")
    deep_ref_cmd = [
        sys.executable,
        os.path.join(SCRIPT_DIR, "deep_ref_audit.py"),
        ms_txt,
        "--auto",
        "--docx",
        main_docx,
        "--digest-out",
        main_digest_path,
    ]
    if os.path.isfile(csl_json):
        deep_ref_cmd.extend(["--csl", csl_json])
    if offline:
        deep_ref_cmd.append("--offline")
    tasks.append((
        "deep_ref_audit",
        deep_ref_cmd,
        os.path.join(out_dir, "03_deep_ref_audit.log"),
    ))

    # Also run ref_audit and deep_ref_audit on any companion .docx that has its own References section (writing to a separate digest file!)
    for idx_s, st_path in enumerate(supp_txts, 1):
        st_content = open(st_path, encoding="utf-8", errors="replace").read()
        if re.search(r"^\s*\[P\d+\]\s*(?:\*\*)?(?:Supplementary\s+|Supplemental\s+)?References\b", st_content, re.I | re.M):
            tasks.append((
                f"supp_{idx_s}_ref_audit",
                [sys.executable, os.path.join(SCRIPT_DIR, "ref_audit.py"), st_path],
                os.path.join(out_dir, f"02b_supp_{idx_s}_ref_audit.log"),
            ))
            supp_digest_path = os.path.join(out_dir, f"supp_{idx_s}_citation_digest.txt")
            s_deep_cmd = [
                sys.executable,
                os.path.join(SCRIPT_DIR, "deep_ref_audit.py"),
                st_path,
                "--auto",
                "--digest-out",
                supp_digest_path,
            ]
            if st_path in supp_csls:
                s_deep_cmd.extend(["--csl", supp_csls[st_path]])
            if offline:
                s_deep_cmd.append("--offline")
            tasks.append((
                f"supp_{idx_s}_deep_ref_audit",
                s_deep_cmd,
                os.path.join(out_dir, f"03b_supp_{idx_s}_deep_ref_audit.log"),
            ))

    callout_cmd = [sys.executable, os.path.join(SCRIPT_DIR, "callout_audit.py"), ms_txt] + supp_txts
    callout_cmd.extend(["--supp-files", inp_dir])
    tasks.append((
        "callout_audit",
        callout_cmd,
        os.path.join(out_dir, "04_callout_audit.log"),
    ))

    cons_cmd = [sys.executable, os.path.join(SCRIPT_DIR, "consistency_audit.py"), ms_txt] + supp_txts
    cons_cmd.extend(["--docx", main_docx])
    if reb_txt:
        cons_cmd.extend(["--rebuttal", reb_txt])
    if cov_txt:
        cons_cmd.extend(["--cover-letter", cov_txt])
    if os.path.isfile(fmt_log):
        cons_cmd.extend(["--format-audit", fmt_log])
    tasks.append((
        "consistency_audit",
        cons_cmd,
        os.path.join(out_dir, "05_consistency_audit.log"),
    ))

    tsv_out_dir = os.path.join(out_dir, "xlsx_tsv")
    tasks.append((
        "xlsx_and_xfa_audit",
        [sys.executable, os.path.join(SCRIPT_DIR, "xlsx_audit.py"), inp_dir, "--manuscript-txt", ms_txt, "--out-tsv", tsv_out_dir],
        os.path.join(out_dir, "06_xlsx_and_xfa_audit.log"),
    ))

    render_figs_py = os.path.join(SCRIPT_DIR, "render_figs.py")
    fig_pdfs = [
        p for p in pdf_files
        if "reporting-summary" not in os.path.basename(p).lower() and "checklist" not in os.path.basename(p).lower()
    ]
    if not fig_pdfs:
        if img_files:
            wrapped_pdf = os.path.join(out_dir, "Wrapped_Figures.pdf")
            subprocess.run([sys.executable, render_figs_py, "wrap-images"] + img_files + [wrapped_pdf, "--dpi", str(dpi)], capture_output=True)
            if os.path.isfile(wrapped_pdf):
                fig_pdfs.append(wrapped_pdf)
                map_lines = ["=== WRAPPED FIGURES PAGE MAP (STANDALONE IMAGES) ==="]
                for p_idx, im_p in enumerate(img_files, 1):
                    map_lines.append(f"  Page {p_idx} <- {os.path.basename(im_p)}")
                with open(os.path.join(out_dir, "figure_page_map.txt"), "w", encoding="utf-8") as mf:
                    mf.write("\n".join(map_lines) + "\n")
        elif os.path.isdir(ms_media_dir):
            emb_imgs = [
                os.path.join(ms_media_dir, fn)
                for fn in sorted(os.listdir(ms_media_dir), key=_natural_sort_key)
                if os.path.splitext(fn)[1].lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
            ]
            if emb_imgs:
                wrapped_pdf = os.path.join(out_dir, "Wrapped_Figures.pdf")
                subprocess.run([sys.executable, render_figs_py, "wrap-images", ms_media_dir, wrapped_pdf, "--dpi", str(dpi)], capture_output=True)
                if os.path.isfile(wrapped_pdf):
                    fig_pdfs.append(wrapped_pdf)
                    ms_lines = ms_text_content.splitlines()
                    img_to_caption = {}
                    for l_idx, ln in enumerate(ms_lines):
                        for m_im in re.finditer(r"\[IMAGE:\s*([^\]]+)\]", ln):
                            im_name = m_im.group(1).strip()
                            cap_match = None
                            for k_off in (0, 1, -1, 2, -2, 3):
                                k_ln = l_idx + k_off
                                if 0 <= k_ln < len(ms_lines):
                                    m_cap = re.search(
                                        r"(\[(?:P\d+|T\d+[^\]]*)\])\s*(?:\*\*)?((?:(?:Supplementary|Supplemental|Supp\.?|Expanded\s+View|Extended\s+Data)\s+)?(?:Figure|Fig\.?|Scheme)\s+(?:EV|ED|S)?\d+[^\n]{0,95})",
                                        ms_lines[k_ln],
                                        re.I,
                                    )
                                    if m_cap:
                                        cap_match = f"{m_cap.group(1)} {m_cap.group(2).strip()}"
                                        break
                            img_to_caption[im_name] = cap_match or f"(near line {l_idx + 1})"
                    map_lines = ["=== WRAPPED FIGURES PAGE MAP (EMBEDDED DOCX MEDIA) ==="]
                    for p_idx, im_p in enumerate(emb_imgs, 1):
                        bn_im = os.path.basename(im_p)
                        cap_info = img_to_caption.get(bn_im, "(unmapped embedded media)")
                        map_lines.append(f"  Page {p_idx} <- {bn_im} <- {cap_info}")
                    with open(os.path.join(out_dir, "figure_page_map.txt"), "w", encoding="utf-8") as mf:
                        mf.write("\n".join(map_lines) + "\n")

    for idx_fp, fp in enumerate(fig_pdfs, 1):
        pt_cmd = [sys.executable, render_figs_py, "page-text", fp, "--compare-text", ms_txt]
        for st in docx_supp_txts:
            pt_cmd.extend(["--extra-txt", st])
        tasks.append((
            f"pdf_page_text_{idx_fp}_{os.path.basename(fp)}",
            pt_cmd,
            os.path.join(out_dir, f"07_pdf_page_text_{idx_fp}.log"),
        ))

    if vid_or_zip:
        tasks.append((
            "video_audit",
            [sys.executable, render_figs_py, "video", inp_dir, os.path.join(out_dir, "videos"), "--manuscript-txt", ms_txt],
            os.path.join(out_dir, "08_video_audit.log"),
        ))

    if render_grids and fig_pdfs:
        for idx_fp, fp in enumerate(fig_pdfs, 1):
            stem_fp = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(os.path.basename(fp))[0])
            tasks.append((
                f"render_grids_{stem_fp}",
                [sys.executable, render_figs_py, "render", fp, os.path.join(out_dir, "figs", stem_fp), "--dpi", str(dpi), "--grid"],
                os.path.join(out_dir, f"09_render_grids_{idx_fp}.log"),
            ))

    results = {}
    t_start = time.time()
    with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
        futs = {pool.submit(_run_cmd, lbl, cmd, lp): lbl for lbl, cmd, lp in tasks}
        for fut in as_completed(futs):
            lbl, rc, out, dt = fut.result()
            results[lbl] = (rc, out, dt)

    total_dt = time.time() - t_start
    summary_path = os.path.join(out_dir, "phase1_triage_summary.txt")
    high_priority_lines = []

    # Check Case 3D: manuscript cites Figure 1..N or defines Figure legends, but 0 figure PDFs or images exist
    if not fig_pdfs and re.search(r"\b(?:Figure|Fig\.)\s*1\b", ms_text_content, re.I):
        pkg_msg = (
            "!! [PACKAGE COMPLETENESS GAP — CASE 3D: NO FIGURE ARTWORK FILES FOUND] "
            "The manuscript text cites/defines Figures, but 0 figure PDFs, 0 standalone image files, "
            "and 0 embedded DOCX images exist in the submission package! Report this missing figure artwork "
            "as a CRITICAL package-completeness finding and skip visual Step 3/4 rendering."
        )
        high_priority_lines.append(("package_check", pkg_msg))

    # Build Analyzer Health & Self-Check status
    all_task_Order = [("docx_formatting", None, fmt_log)] + tasks
    failed_analyzers = []
    health_lines = ["== ANALYZER HEALTH & SELF-CHECK =="]
    for lbl, _, _ in all_task_Order:
        rc, out, dt = (fmt_rc, fmt_out, fmt_dt) if lbl == "docx_formatting" else results.get(lbl, (-1, "", 0.0))
        status_str = "PASS" if rc == 0 else f"FAIL (rc={rc})"
        health_lines.append(f"  - {lbl:<36s}: {status_str} ({dt:.2f}s)")
        if rc != 0:
            failed_analyzers.append((lbl, rc))
            high_priority_lines.insert(
                0,
                (lbl, f"!! [ANALYZER CRASH / NON-ZERO EXIT rc={rc}] Task '{lbl}' exited with rc={rc}; inspect log for traceback!"),
            )
    if not failed_analyzers:
        health_lines.append("  All Phase 1 analyzers exited cleanly (rc=0).")

    # Build explicit EXPECTED DELIVERABLES MANIFEST so the auditor knows every required output upfront
    deliv_lines = ["== EXPECTED DELIVERABLES MANIFEST =="]
    deliv_lines.append("  1. Unified HTML Audit Report (*_Audit_Report.html) via `build_html_report.py`")
    all_src_docx_stems = set()
    for d_path in [main_docx, reb_docx, cov_docx] + supp_docxs:
        if d_path and os.path.isfile(d_path):
            stem_d = os.path.splitext(os.path.basename(d_path))[0]
            all_src_docx_stems.add(stem_d.lower())
            deliv_lines.append(f"  2. Annotated DOCX: `{stem_d}_AUDITED.docx` (from `{os.path.basename(d_path)}` via `annotate_docx.py`)")
    for p_path in pdf_files:
        bn_p = os.path.basename(p_path)
        stem_p = os.path.splitext(bn_p)[0]
        low_p = bn_p.lower()
        if any(k in low_p for k in ("reporting-summary", "reporting_summary", "checklist", "wrapped_figures", "guideline", "certificate")):
            deliv_lines.append(f"  - [SKIP PDF ANNOTATION]: `{bn_p}` (XFA form / reporting checklist — audit in HTML report only)")
        elif stem_p.lower() in all_src_docx_stems:
            deliv_lines.append(f"  - [SKIP PDF ANNOTATION]: `{bn_p}` (same-stem PDF twin of `{stem_p}.docx` — annotate `.docx` instead; only annotate `.pdf` if it has unique figure artwork)")
        else:
            deliv_lines.append(f"  3. Annotated PDF : `{stem_p}_AUDITED.pdf` (from `{bn_p}` via `annotate_pdf.py`)")

    seen_flags = set()
    must_review_items = []
    with open(summary_path, "w", encoding="utf-8") as sf:
        sf.write(f"=== CONSOLIDATED PHASE 1 TRIAGE SUMMARY ({inp_dir}, completed in {total_dt:.2f}s) ===\n\n")
        sf.write("\n".join(health_lines) + "\n\n")
        sf.write("\n".join(deliv_lines) + "\n\n")
        if os.path.isfile(os.path.join(out_dir, "figure_page_map.txt")):
            sf.write(open(os.path.join(out_dir, "figure_page_map.txt"), encoding="utf-8").read().strip() + "\n\n")
        if high_priority_lines:
            for lbl, hln in high_priority_lines:
                sf.write(f"[{lbl}] {hln}\n\n")
        for lbl, _, _ in all_task_Order:
            rc, out, dt = (fmt_rc, fmt_out, fmt_dt) if lbl == "docx_formatting" else results.get(lbl, (-1, "", 0.0))
            sf.write(f"\n{'=' * 78}\n## TASK: {lbl} (rc={rc}, {dt:.2f}s)\n{'=' * 78}\n")
            sf.write(out.strip() + "\n")
            for ln in out.splitlines():
                s_ln = ln.strip()
                if s_ln.startswith(("NOTE:", "Note:", "TIP:", "Tip:", "#", "===")):
                    continue
                if s_ln.startswith(("!!", "[FAIL]", "[WARN]", "[CONFLICT]", "\u26a0\ufe0f", "? [UNCITED")) and s_ln not in seen_flags:
                    seen_flags.add(s_ln)
                    high_priority_lines.append((lbl, s_ln))
                    s_low = s_ln.lower()
                    # Populate must_review_checklist.json with high-confidence deterministic alerts
                    if any(
                        kw in s_low
                        for kw in (
                            "uncited figure:",
                            "uncited panel:",
                            "uncited table:",
                            "uncited video:",
                            "cited out of numerical order",
                            "out-of-order panel",
                            "panels cited out of alphabetical order",
                            "has no figure legend",
                            "only defines panels",
                            "defines no panel letters",
                            "multi-panel figure without panel letters",
                            "orphan methods",
                            "figure-to-table pairing mismatch",
                            "figure-to-table pairing asymmetry",
                            "legend-to-table condition mismatch",
                            "dangling box",
                            "doi conflict",
                            "retracted",
                            "truncated / missing",
                            "truncated / bare author",
                            "truncated volume-only reference",
                            "incomplete reference",
                            "missing article title",
                            "missing journal",
                            "missing page numbers",
                            "missing 4-digit publication year",
                            "all-caps title",
                            "capitalized species epithet",
                            "year mismatch",
                            "directional / polarity conflict",
                            "experimental context",
                            "numbered paralog",
                            "suspected swapped citations",
                            "xfa contradiction",
                            "xfa field misplacement",
                            "rebuttal",
                            "unclosed",
                            "surplus",
                            "power-of-10",
                            "optical resolution",
                            "equation variable",
                            "threshold precision drift",
                            "hybrid / misnamed",
                            "pdf-vs-docx id mismatch",
                            "suspected in-figure typo",
                            "suspected in-figure phrase typo",
                            "figure-vs-legend reporter mismatch",
                            "figure-vs-legend metric/stat mismatch",
                            "construct reporter mismatch",
                            "table-to-legend genotype mismatch",
                            "high-confidence source-data mismatch",
                            "uneven or legend-mismatched replicate",
                            "font encoding / symbol corruption",
                            "unicode symbol mix",
                            "non-standard greek symbol",
                            "latin-for-greek symbol",
                            "greek/latin symbol mix",
                            "dilution / concentration arithmetic mismatch",
                            "editorial placeholder",
                            "probable copy-pasted figure legend",
                            "merged-cell concatenation",
                        )
                    ):
                        ptags = re.findall(r"\[(?:P\d+(?:\.\d+)?|T\d+[^\]]*|Table\s*\d+[^\]]*|Row\s*\d+)\]", s_ln)
                        figs = re.findall(r"\b(?:Supplementary\s+|Expanded\s+View\s+|Extended\s+Data\s+)?(?:Figure|Fig\.?|Table|Video|Movie|Box)\s+(?:EV|ED|S)?\d+[A-Za-z]?\b", s_ln, re.I)
                        refs = re.findall(r"\bRef(?:erence)?\s*#?\[?\d+\]?", s_ln, re.I)
                        all_anchors = sorted(set(ptags + figs + refs))
                        first_para = next((p.strip("[]") for p in ptags if p.startswith("[P") or p.startswith("[T")), "")

                        # Group repetitive systemic items (e.g. uncited panels of same figure, or >1 truncated/missing-page refs)
                        group_key = None
                        if "uncited panel:" in s_low and figs:
                            base_fig = re.sub(r"[A-Za-z]$", "", figs[0])
                            group_key = f"{lbl}::uncited_panel::{base_fig.lower()}"
                        elif lbl.startswith("ref_audit") and any(k in s_low for k in ("truncated", "missing page", "incomplete reference", "missing article title", "missing 4-digit", "capitalized species epithet", "all-caps title")):
                            for k in ("truncated", "missing page", "incomplete reference", "missing article title", "missing 4-digit", "capitalized species epithet", "all-caps title"):
                                if k in s_low:
                                    group_key = f"{lbl}::{k}"
                                    break

                        if group_key:
                            existing = next((it for it in must_review_items if it.get("_group_key") == group_key), None)
                            if existing is not None:
                                existing["anchors"] = sorted(set(existing["anchors"] + all_anchors))
                                existing["count"] = existing.get("count", 1) + 1
                                if len(existing["summary"]) < 320:
                                    existing["summary"] += f" ; {s_ln[:100]}"
                                    existing["alert"] = existing["summary"]
                                continue

                        must_review_items.append({
                            "id": f"MR-{len(must_review_items) + 1:03d}",
                            "source": lbl,
                            "summary": s_ln[:240],
                            "alert": s_ln[:240],
                            "para": first_para,
                            "anchors": all_anchors,
                            "count": 1,
                            "_group_key": group_key,
                        })

    for it in must_review_items:
        it.pop("_group_key", None)

    mr_path = os.path.join(out_dir, "must_review_checklist.json")
    with open(mr_path, "w", encoding="utf-8") as mf:
        json.dump(must_review_items, mf, indent=2, ensure_ascii=False)

    print("\n" + "\n".join(health_lines))
    print(f"\n=== PHASE 1 COMPLETED IN {total_dt:.2f}s — {len(high_priority_lines)} HIGH-PRIORITY FLAG(S), {len(must_review_items)} MUST-REVIEW ITEM(S) ===")
    for lbl, hln in high_priority_lines[:80]:
        print(f"  [{lbl}] {hln}")
    if len(high_priority_lines) > 80:
        print(f"  ... (+{len(high_priority_lines) - 80} more flag(s) in {summary_path})")
    print(f"\nFull consolidated triage log saved to: {summary_path}")
    print(f"Must-review deterministic checklist saved to: {mr_path}")


if __name__ == "__main__":
    main()
