#!/usr/bin/env python3
"""Preflight validator for DOCX edit specs, PDF annotation specs, and HTML report specs.

Runs in <1 second BEFORE generating deliverables to catch:
  1. DOCX `para` + `target` misses (using `annotate_docx.py`'s exact `<w:sdt>`-aware matcher),
     automatically reporting the true `[P#]` if a target is in a neighboring paragraph
     (and updating `EDITS.json` in place when `--autofix-para` is passed).
  2. PDF annotation schema or page-bound errors (`ANNS.json` vs `INPUT.pdf`).
  3. HTML `report_spec.json` errors: unresolved `quote_para` IDs, non-verbatim `verbatim_quote`
     strings (preventing mid-audit note drift), and missing `images[].path` crop files.

Zero external dependencies (uses Python 3 standard library only).

Usage:
  preflight_edits.py \\
    [--docx Text.docx:scratch_audit/text_edits.json] \\
    [--pdf Main-figure.pdf:scratch_audit/main_fig_anns.json] \\
    [--report scratch_audit/report_spec.json] \\
    [--manuscript-txt scratch_audit/manuscript_indexed.txt] \\
    [--rebuttal-txt scratch_audit/rebuttal_indexed.txt] \\
    [--autofix-para]
"""
import sys
import os
import re
import json
import zipfile
import xml.etree.ElementTree as ET

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from annotate_docx import (
    wtag,
    iter_body_blocks,
    get_para_full_text,
    get_para_subline_ranges,
    _find_target_span,
    validate_and_normalize_edits,
    _best_fuzzy_hint,
    norm_typo,
    is_meaningful_replacement,
)
from annotate_pdf import (
    parse_pdf_structure,
    validate_and_normalize_pdf_anns,
)
from build_html_report import (
    load_indexed_paragraphs,
    load_extra_para_maps,
    normalize_report_spec,
)


_MANDATORY_DECL_PAT = re.compile(
    r"^\s*(?:data\s+and\s+materials\s+availability|data\s+availability|code\s+availability|competing\s+interests?|conflicts?\s+of\s+interest|author\s+contributions?|funding|ethics\s+(?:statement|declarations?))\s*[.:]?\s*$",
    re.I,
)


def collect_flag_values(flag):
    vals = []
    i = 1
    while i < len(sys.argv):
        if sys.argv[i] == flag:
            i += 1
            while i < len(sys.argv) and not sys.argv[i].startswith("--"):
                vals.append(sys.argv[i])
                i += 1
        else:
            i += 1
    return vals


_DOCX_COVERED_PARAS = set()
_LOADED_PDF_ANNS = []
_PDF_ANNOTATED_PAGES = {}


def _resolve_scratch_file(base_dir, rel_name):
    """Locate `rel_name` inside `base_dir` (e.g. directory of report_spec.json) or fallback `scratch_audit/`."""
    if base_dir:
        c1 = os.path.join(base_dir, rel_name)
        if os.path.exists(c1):
            return c1
    c2 = os.path.join("scratch_audit", rel_name)
    if os.path.exists(c2):
        return c2
    if os.path.exists(rel_name):
        return rel_name
    return c1 if base_dir else c2


def _extract_location_p_numbers(loc_str):
    """Extract all paragraph numbers referenced inside `loc_str`, supporting `[P13]`, `[P13, P14, P56]`, and ranges `[P37–P38]`."""
    if not loc_str:
        return []
    out = []
    # Expand P-ranges like P37-P38 or P37–39
    for m_rng in re.finditer(r"\bP(\d+)\s*[\u2013\u2014-]\s*P?(\d+)\b", loc_str):
        a, b = int(m_rng.group(1)), int(m_rng.group(2))
        if 0 < a <= b and (b - a) <= 25:
            for k in range(a, b + 1):
                s_k = str(k)
                if s_k not in out:
                    out.append(s_k)
    for m_p in re.finditer(r"\bP(\d+(?:\.\d+)?)\b", loc_str):
        tok = m_p.group(1)
        if tok not in out:
            out.append(tok)
    return out


def preflight_docx_pair(docx_path, edits_json_path, autofix=False):
    print(f"=== PREFLIGHT DOCX EDITS: {os.path.basename(edits_json_path)} -> {os.path.basename(docx_path)} ===")
    if not os.path.isfile(docx_path):
        print(f"  [FAIL] DOCX file not found: {docx_path}")
        return False
    if not os.path.isfile(edits_json_path):
        print(f"  [FAIL] Edits JSON file not found: {edits_json_path}")
        return False

    raw_edits = json.load(open(edits_json_path, encoding="utf-8"))
    edits = validate_and_normalize_edits(raw_edits, edits_json_path)

    with zipfile.ZipFile(docx_path, "r") as zin:
        doc_root = ET.fromstring(zin.read("word/document.xml"))
    body = doc_root.find(wtag("body"))

    top_paras = {}
    tbl_paras = {}
    all_paras = []
    p_idx = 0
    t_idx = 0
    for child in iter_body_blocks(body):
        if child.tag == wtag("p"):
            p_idx += 1
            top_paras[p_idx] = child
            all_paras.append((f"[P{p_idx}]", p_idx, child))
        elif child.tag == wtag("tbl"):
            t_idx += 1
            tbl_paras[t_idx] = []
            for p_cell in child.findall(f".//{wtag('p')}"):
                tbl_paras[t_idx].append(p_cell)
                all_paras.append((f"[TABLE {t_idx}]", None, p_cell))

    all_paras_2tuple = [(lbl, el) for lbl, _, el in all_paras]
    para_texts_by_idx = {pid: get_para_full_text(el) for _, pid, el in all_paras if pid is not None}

    exact_hits = 0
    relocated_hits = 0
    misses = 0
    guardrail_errors = 0
    n_track_changes = 0
    n_comment_only = 0
    modified_json = False

    _id_tok_re = re.compile(r"\b(?:[A-Z][a-z]{2}[A-Z](?:-[A-Za-z0-9]+)?|[A-Z]{2,6}\d{1,5}[A-Za-z0-9-]*)\b")

    for idx, edit in enumerate(edits, 1):
        target = edit["target"]
        repl = edit.get("replacement")
        comment_str = edit.get("comment") or ""
        cat_str = (edit.get("category") or "").lower()
        is_tc = is_meaningful_replacement(target, repl)
        if is_tc:
            n_track_changes += 1
        else:
            n_comment_only += 1
        target_p = edit.get("para")
        target_sub = edit.get("para_sub")
        target_tbl = edit.get("para_tbl")
        occ = int(edit.get("occurrence") or 1)
        if target_p is not None:
            _DOCX_COVERED_PARAS.add(f"P{target_p}")
        if target_tbl is not None:
            _DOCX_COVERED_PARAS.add(f"T{target_tbl}")

        # Guardrail 1: Block destructive deletion of mandatory journal declaration paragraphs
        # (Allow word-level or phrase-level typo fixes inside declaration paragraphs, e.g., 'ProteomicsXchange' -> 'ProteomeXchange')
        if is_tc and target_p is not None and target_p in para_texts_by_idx:
            cur_p_txt = para_texts_by_idx[target_p].strip()
            prev_p_txt = para_texts_by_idx.get(target_p - 1, "").strip()
            is_destructive_del = (len(repl.strip()) == 0) or (
                len(target.strip()) > 30 and len(repl.strip()) < 0.3 * len(target.strip())
            )
            if is_destructive_del:
                if _MANDATORY_DECL_PAT.match(prev_p_txt) or _MANDATORY_DECL_PAT.match(cur_p_txt) or re.match(
                    r"^\s*(?:data\s+availability|code\s+availability|competing\s+interests?|author\s+contributions?)\b",
                    cur_p_txt,
                    re.I,
                ):
                    guardrail_errors += 1
                    print(
                        f"  [FAIL] Item #{idx} (para={target_p}): destructive deletion of mandatory journal declaration "
                        f"paragraph ('{cur_p_txt[:70]}...')! Never delete Data/Code availability or declaration body text — "
                        f"merge duplicate headings or use a comment-only annotation."
                    )

        # Semantic Guardrail 3: Block Track Changes on [REVIEWER] text or when comment states "No change to manuscript"
        if is_tc:
            cur_p_txt_check = para_texts_by_idx.get(target_p, "").strip() if target_p is not None else ""
            prev_p_txt_check = para_texts_by_idx.get((target_p or 0) - 1, "").strip() if target_p is not None else ""
            is_rebuttal_doc = any(k in os.path.basename(docx_path).lower() for k in ("rebuttal", "response", "reviewer"))
            is_reviewer_prompt_para = (
                re.search(r"^\s*\[?REVIEWER\s*#?\d+", target, re.I)
                or re.match(r"^\s*\[?REVIEWER\s*#?\d+", cur_p_txt_check, re.I)
                or (
                    is_rebuttal_doc
                    and re.match(r"^\s*\[?REVIEWER\s*#?\d+\s*:?\s*$", prev_p_txt_check, re.I)
                    and not re.match(r"^\s*(?:Response|Answer|Author|Reply|We\s+)\b", cur_p_txt_check, re.I)
                )
            )
            if is_reviewer_prompt_para:
                guardrail_errors += 1
                print(
                    f"  [FAIL] Item #{idx} (para={target_p}): Track Change modifies a Reviewer comment paragraph! "
                    f"Never alter the Reviewer's words — use a comment-only annotation (omit 'replacement')."
                )
            if re.search(r"\bno\s+(?:text\s+)?change\s+(?:to\s+manuscript|needed|required)\b", comment_str, re.I):
                guardrail_errors += 1
                print(
                    f"  [FAIL] Item #{idx} (para={target_p}): comment states '{comment_str[:60]}' ('No change'), "
                    f"but 'replacement' modifies the text! Omit 'replacement' for comment-only items."
                )

            # Guardrail 5: Block accidental mutation of biological/gene/protein/strain identifiers not mentioned in comment
            t_ids = set(_id_tok_re.findall(target))
            r_ids = set(_id_tok_re.findall(repl))
            dropped_ids = t_ids - r_ids
            added_ids = r_ids - t_ids
            if dropped_ids and added_ids and comment_str:
                comm_low = comment_str.lower()
                for did in sorted(dropped_ids):
                    for aid in sorted(added_ids):
                        if did.lower() not in comm_low and aid.lower() not in comm_low and "nomenclature" not in cat_str:
                            # Check if did and aid are distinct identifiers (not just hyphen/case normalization)
                            if re.sub(r"[^a-z0-9]", "", did.lower()) != re.sub(r"[^a-z0-9]", "", aid.lower()):
                                guardrail_errors += 1
                                print(
                                    f"  [FAIL] Item #{idx} (para={target_p}): Track Change mutates identifier '{did}' -> '{aid}', "
                                    f"which is NOT mentioned in 'comment' ('{comment_str[:65]}')! Fix the accidental transcription typo in 'replacement'."
                                )

            # Guardrail 6: Block inverted parenthesis edits that worsen paragraph parenthesis balance
            if target_p is not None and target_p in para_texts_by_idx:
                p_orig = para_texts_by_idx[target_p]
                old_imb = abs(p_orig.count("(") - p_orig.count(")"))
                if target in p_orig:
                    p_new = p_orig.replace(target, repl, 1)
                    new_imb = abs(p_new.count("(") - p_new.count(")"))
                    if new_imb > old_imb and (target.count(")") != repl.count(")") or target.count("(") != repl.count("(")):
                        guardrail_errors += 1
                        print(
                            f"  [FAIL] Item #{idx} (para={target_p}): Replacement worsens parenthesis balance in [P{target_p}] "
                            f"(before: {p_orig.count('(')} '(' vs {p_orig.count(')')} ')'; after: {p_new.count('(')} '(' vs {p_new.count(')')} ')')! "
                            f"Verify whether ')' should be ADDED rather than deleted."
                        )

        if target_p is not None and target_p in top_paras:
            p_el = top_paras[target_p]
            p_txt = get_para_full_text(p_el)
            if target_sub is not None and target_sub >= 1:
                sub_ranges = get_para_subline_ranges(p_el)
                if target_sub <= len(sub_ranges):
                    s_lo, s_hi = sub_ranges[target_sub - 1]
                    if _find_target_span(p_txt[s_lo:s_hi], target, occurrence=occ) is not None:
                        exact_hits += 1
                        continue
            if _find_target_span(p_txt, target, occurrence=occ) is not None:
                exact_hits += 1
                continue

        if target_tbl is not None and target_tbl in tbl_paras:
            if any(_find_target_span(get_para_full_text(c), target, occurrence=occ) is not None for c in tbl_paras[target_tbl]):
                exact_hits += 1
                continue

        # Search across all paragraphs in document
        found_locs = []
        for lbl, pid, p_el in all_paras:
            p_txt = get_para_full_text(p_el)
            if _find_target_span(p_txt, target) is not None:
                found_locs.append((lbl, pid))

        if found_locs:
            first_lbl, first_pid = found_locs[0]
            if first_pid is not None:
                _DOCX_COVERED_PARAS.add(f"P{first_pid}")
            all_lbls = ", ".join(l for l, _ in found_locs[:5])
            if target_p is None and first_lbl.startswith("[TABLE"):
                exact_hits += 1
                print(f"  [TABLE HIT] Item #{idx}: matched in {first_lbl}: '{target[:65]}'")
            else:
                relocated_hits += 1
                print(f"  [RELOCATED] Item #{idx}: spec had para={target_p}, but target matched in {all_lbls}: '{target[:65]}'")
                if autofix and first_pid is not None and idx - 1 < len(raw_edits):
                    raw_edits[idx - 1]["para"] = first_pid
                    modified_json = True
        else:
            misses += 1
            hint = _best_fuzzy_hint(target, target_p, top_paras, all_paras_2tuple)
            print(f"  [MISS]      Item #{idx} (para={target_p}): '{target[:75]}'")
            print(f"              -> Hint: {hint}")

    if modified_json:
        with open(edits_json_path, "w", encoding="utf-8") as f:
            json.dump(raw_edits, f, indent=2, ensure_ascii=False)
        print(f"  [AUTOFIX] Updated relocated 'para' indices in {edits_json_path}")

    print(
        f"  Summary: {exact_hits} exact [P#]/[TABLE] match(es), {relocated_hits} relocated match(es) "
        f"(still applied by annotate_docx.py), {misses} miss(es), {guardrail_errors} guardrail error(s) out of {len(edits)} item(s) "
        f"({n_track_changes} Track Change replacement(s), {n_comment_only} comment-only item(s))."
    )
    if len(edits) > 0 and n_track_changes == 0:
        print(
            "  [WARN] 0 items have a 'replacement' value != 'target' (all items are comment-only). "
            "If you intended Track Changes (<w:del>/<w:ins>), provide 'replacement' on text-fix items."
        )
    return misses == 0 and guardrail_errors == 0


def preflight_pdf_pair(pdf_path, anns_json_path, ms_txt_path=None):
    print(f"\n=== PREFLIGHT PDF ANNOTATIONS: {os.path.basename(anns_json_path)} -> {os.path.basename(pdf_path)} ===")
    if not os.path.isfile(pdf_path):
        print(f"  [FAIL] PDF file not found: {pdf_path}")
        return False
    if not os.path.isfile(anns_json_path):
        print(f"  [FAIL] Annotations JSON file not found: {anns_json_path}")
        return False

    info = parse_pdf_structure(open(pdf_path, "rb").read())
    raw_anns = json.load(open(anns_json_path, encoding="utf-8"))
    norm_anns = validate_and_normalize_pdf_anns(
        raw_anns, len(info["page_obj_nums"]), info["page_mediaboxes"], "px", 200.0, anns_json_path
    )
    pdf_bn = os.path.basename(pdf_path)
    _PDF_ANNOTATED_PAGES.setdefault(pdf_bn, set())
    for a in norm_anns:
        _LOADED_PDF_ANNS.append((pdf_bn, a))
        if a.get("page"):
            _PDF_ANNOTATED_PAGES[pdf_bn].add(int(a["page"]))

    # Check figure_page_map.txt or sequential figure-per-page alignment
    scratch_dir = os.path.dirname(os.path.abspath(anns_json_path))
    fig_map_path = _resolve_scratch_file(scratch_dir, "figure_page_map.txt")
    fig_page_map = {}
    if os.path.isfile(fig_map_path):
        for ln in open(fig_map_path, encoding="utf-8", errors="replace"):
            m_fp = re.search(r"Page\s+(\d+)\b.*?\b((?:Supplementary\s+|Extended\s+Data\s+|Expanded\s+View\s+)?(?:Figure|Fig\.?)\s*(?:EV|ED|S)?\d+)", ln, re.I)
            if m_fp:
                fig_num_tok = re.sub(r"\s+", " ", m_fp.group(2).strip()).lower()
                fig_page_map[fig_num_tok] = int(m_fp.group(1))

    is_supp_pdf = any(k in pdf_bn.lower() for k in ("supp", "extended", "expanded", "si_"))
    for idx_a, a in enumerate(norm_anns, 1):
        pnum = int(a.get("page") or 1)
        panel_str = (a.get("panel") or "") + " " + (a.get("title") or "")
        m_pan_fig = re.search(r"\b(Supplementary\s+Figure|Figure|Fig\.?)\s*(S|EV|ED)?(\d+)\b", panel_str, re.I)
        if m_pan_fig:
            is_s = bool(m_pan_fig.group(2)) or ("supp" in m_pan_fig.group(1).lower())
            f_idx = int(m_pan_fig.group(3))
            canon_key = f"figure {'s' if is_s else ''}{f_idx}"
            if fig_page_map and canon_key in fig_page_map and fig_page_map[canon_key] != pnum:
                print(
                    f"  [WARN] PDF Annotation #{idx_a}: panel='{a.get('panel')}' specifies {m_pan_fig.group(0)}, "
                    f"which is on Page {fig_page_map[canon_key]} in figure_page_map.txt, NOT Page {pnum}!"
                )
            elif not fig_page_map and len(info["page_obj_nums"]) <= 12:
                # In standard 1-figure-per-page Main or Supplementary PDFs, check if Figure [S]k is placed on page k-1 or k+1
                if ((is_supp_pdf and is_s) or (not is_supp_pdf and not is_s)) and abs(f_idx - pnum) == 1:
                    print(
                        f"  [WARN] PDF Annotation #{idx_a}: panel='{a.get('panel')}' ({m_pan_fig.group(0)}) is assigned to "
                        f"Page {pnum} of {pdf_bn} ({len(info['page_obj_nums'])} pp.) — verify that Page {pnum} is not off by 1!"
                    )

    if not ms_txt_path:
        cand_ms = _resolve_scratch_file(scratch_dir, "manuscript_indexed.txt")
        if os.path.isfile(cand_ms):
            ms_txt_path = cand_ms
    ms_norm = ""
    if ms_txt_path and os.path.isfile(ms_txt_path):
        ms_norm = re.sub(r"\s+", " ", norm_typo(open(ms_txt_path, encoding="utf-8", errors="replace").read())).lower()

    quote_errs = 0
    if ms_norm:
        for idx_a, a in enumerate(norm_anns, 1):
            c_txt = a.get("comment") or ""
            for m_q in re.finditer(r"(?:legend|manuscript|text)\s+(?:states|reads|says|describes)\s*[:,-]?\s*[\"']([^\"']{30,})[\"']", c_txt, re.I):
                q_cand = re.sub(r"\s+", " ", norm_typo(m_q.group(1))).strip().lower()
                if q_cand not in ms_norm:
                    quote_errs += 1
                    print(
                        f"  [FAIL] PDF Annotation #{idx_a} (page={a.get('page')}): attributes fabricated quote to manuscript/legend: "
                        f"\"{m_q.group(1)[:75]}...\" (not found in {ms_txt_path})!"
                    )

    n_boxed = sum(1 for a in norm_anns if a.get("box") is not None)
    n_page = sum(1 for a in norm_anns if a.get("box") is None)
    if quote_errs > 0:
        print(f"  Summary: FAIL — {quote_errs} fabricated manuscript/legend quote(s) in {anns_json_path}.")
        return False
    print(f"  Summary: PASS — {len(norm_anns)} valid annotation(s) ({n_boxed} box-anchored, {n_page} page-level) across {len(info['page_obj_nums'])} PDF page(s).")
    if len(norm_anns) > 0 and n_boxed == 0:
        print(
            "  [WARN] All PDF annotations are page-level sticky notes (0 bounding boxes). "
            "To draw colored highlight rectangles around figure panels, provide \"box\": [x0, y0, x1, y1]."
        )
    return True


def preflight_report_spec(spec_path, ms_txt_path, reb_txt_path, extra_txt_paths=None, cover_txt_path=None):
    print(f"\n=== PREFLIGHT HTML REPORT SPEC: {os.path.basename(spec_path)} ===")
    if not os.path.isfile(spec_path):
        print(f"  [FAIL] Report spec file not found: {spec_path}")
        return False

    scratch_dir = os.path.dirname(os.path.abspath(spec_path))
    if not ms_txt_path:
        cand_ms = _resolve_scratch_file(scratch_dir, "manuscript_indexed.txt")
        if os.path.isfile(cand_ms):
            ms_txt_path = cand_ms
    if not reb_txt_path:
        cand_reb = _resolve_scratch_file(scratch_dir, "rebuttal_indexed.txt")
        if os.path.isfile(cand_reb):
            reb_txt_path = cand_reb
    if not cover_txt_path:
        cand_cov = _resolve_scratch_file(scratch_dir, "cover_indexed.txt")
        if os.path.isfile(cand_cov):
            cover_txt_path = cand_cov
    # Auto-discover supp_*_indexed.txt in scratch_dir
    extra_txt_paths = list(extra_txt_paths or [])
    for s_dir in ({scratch_dir, "scratch_audit"} if scratch_dir else {"scratch_audit"}):
        if s_dir and os.path.isdir(s_dir):
            for fn in sorted(os.listdir(s_dir)):
                if fn.startswith("supp_") and fn.endswith("_indexed.txt"):
                    full_s = os.path.join(s_dir, fn)
                    if full_s not in extra_txt_paths:
                        extra_txt_paths.append(full_s)

    ms_paras = load_indexed_paragraphs(ms_txt_path)
    reb_paras = load_indexed_paragraphs(reb_txt_path)
    extra_para_maps = load_extra_para_maps(cover_txt_path, extra_txt_paths)
    extra_texts = []
    for pmap in extra_para_maps.values():
        if pmap:
            extra_texts.append(" ".join(pmap.values()))
    for ep in (extra_txt_paths or []):
        ep_file = ep.split("=", 1)[1] if "=" in ep else ep
        if os.path.isfile(ep_file):
            ep_paras = load_indexed_paragraphs(ep_file)
            if ep_paras:
                extra_texts.append(" ".join(ep_paras.values()))
            else:
                extra_texts.append(open(ep_file, encoding="utf-8", errors="replace").read())
    ms_full_norm = norm_typo(" ".join(ms_paras.values())).lower() if ms_paras else ""
    reb_full_norm = norm_typo(" ".join(reb_paras.values())).lower() if reb_paras else ""
    extra_full_norm = norm_typo(" ".join(extra_texts)).lower() if extra_texts else ""

    raw_spec_str = open(spec_path, encoding="utf-8").read()
    raw_spec = json.loads(raw_spec_str)
    spec = normalize_report_spec(raw_spec)

    errors = 0
    skipped = 0
    total_f = 0
    referenced_imgs = set()
    crop_dirs = set()
    cand_crops_dir = _resolve_scratch_file(scratch_dir, "crops")
    if os.path.isdir(cand_crops_dir):
        crop_dirs.add(os.path.abspath(cand_crops_dir))

    # Check for unreplaced <<REPLACE:...>> template placeholders
    leftover_ph = re.findall(r"<<REPLACE:[^>]*>>", raw_spec_str)
    if leftover_ph:
        errors += len(leftover_ph)
        print(
            f"  [FAIL] {len(leftover_ph)} unreplaced template placeholder(s) found in {spec_path}: "
            f"{leftover_ph[:4]}"
        )

    for sec in spec.get("sections", []):
        sec_title_low = (sec.get("title") or "").lower()
        for f in sec.get("findings", []):
            total_f += 1
            fid = f.get("id", f"#{total_f}")
            f_title = f.get("title") or ""
            f_fix = f.get("fix") or ""
            qpara = f.get("quote_para", "")
            vquote = f.get("verbatim_quote", "").strip()
            loc_low = (f.get("location") or "").lower()
            vq_low = vquote.lower()

            # Block findings that are purely host tool limitations ("No action for authors")
            if re.search(r"\bno\s+action\s+(?:required\s+|needed\s+)?for\s+(?:the\s+)?authors\b", f_fix, re.I) or (
                re.search(r"\btool\s+limitation\b", f_title, re.I) and re.search(r"\bno\s+action\b", f_fix, re.I)
            ):
                errors += 1
                print(
                    f"  [FAIL] Finding {fid} ('{f_title[:55]}'): Do not create a numbered manuscript defect card for a "
                    f"host/audit-tool limitation ('No action for authors'). Document host environment notes in the "
                    f"Section 'intro' or 'verified_items' instead!"
                )

            if "img" in f and not f.get("images"):
                print(
                    f"  [WARN] Finding {fid}: uses legacy 'img'/'img_caption' keys; auto-normalized to 'images': "
                    f"[{{\"path\": ..., \"caption\": ...}}]."
                )

            is_reb_ref = (
                qpara.lower().startswith("rebuttal:")
                or any(k in loc_low or k in sec_title_low for k in ("rebuttal", "reviewer", "response to"))
            )
            is_external_non_ms = (
                ":" in qpara
                or any(
                    k in loc_low or k in sec_title_low or k in vq_low
                    for k in (
                        "cover letter", ".xlsx", "excel", "checklist", "source_data", "source data",
                        "table ev", "supplementary table", "movie", "video", ".pdf", "panel ",
                        "axis", "label", "scale bar", "legend file", "reporting summary",
                    )
                )
            )

            if qpara:
                if ":" in qpara:
                    pfx, pid = qpara.split(":", 1)
                    pfx_low = pfx.strip().lower()
                    pid = pid.strip()
                    if pfx_low in ("rebuttal", "reb", "response"):
                        if not reb_paras:
                            skipped += 1
                            print(f"  [SKIP] Finding {fid}: quote_para '{qpara}' skipped (--rebuttal-txt not provided)")
                        elif pid not in reb_paras:
                            errors += 1
                            print(f"  [FAIL] Finding {fid}: quote_para '{qpara}' not found in {reb_txt_path}")
                    elif pfx_low in extra_para_maps:
                        if pid not in extra_para_maps[pfx_low]:
                            errors += 1
                            print(f"  [FAIL] Finding {fid}: quote_para '{qpara}' not found in '{pfx_low}' indexed text")
                    else:
                        skipped += 1
                        print(f"  [SKIP] Finding {fid}: quote_para '{qpara}' skipped (external prefix '{pfx_low}')")
                else:
                    if ms_paras and qpara not in ms_paras:
                        if reb_paras and qpara in reb_paras:
                            errors += 1
                            print(
                                f"  [FAIL] Finding {fid}: quote_para '{qpara}' is in {reb_txt_path}, not {ms_txt_path} — "
                                f"prefix with 'Rebuttal:{qpara}'!"
                            )
                        else:
                            errors += 1
                            print(f"  [FAIL] Finding {fid}: quote_para '{qpara}' not found in {ms_txt_path}")
                    elif ms_paras and qpara in ms_paras:
                        # Check if finding 'location' explicitly names a completely different [P#] than quote_para
                        m_loc_p = _extract_location_p_numbers(f.get("location") or "")
                        if m_loc_p and qpara.startswith("P"):
                            qp_num_s = qpara[1:]
                            qp_base_s = qp_num_s.split(".")[0]
                            if qp_num_s not in m_loc_p and qp_base_s not in m_loc_p:
                                try:
                                    min_dist = min(abs(float(qp_num_s) - float(lp)) for lp in m_loc_p)
                                    if min_dist > 2.0:
                                        errors += 1
                                        print(
                                            f"  [FAIL] Finding {fid}: location specifies {[f'P{x}' for x in m_loc_p]} "
                                            f"but 'quote_para' is '{qpara}' ('{ms_paras[qpara][:60]}...')! Align quote_para with location."
                                        )
                                except ValueError:
                                    pass

            if vquote and (ms_full_norm or reb_full_norm or extra_full_norm):
                vq_clean = re.sub(r"\s+", " ", norm_typo(vquote)).strip().lower()
                ms_space = re.sub(r"\s+", " ", ms_full_norm)
                reb_space = re.sub(r"\s+", " ", reb_full_norm)
                ext_space = re.sub(r"\s+", " ", extra_full_norm)
                if vq_clean not in ms_space and vq_clean not in reb_space and vq_clean not in ext_space:
                    if is_external_non_ms or (is_reb_ref and not reb_paras):
                        skipped += 1
                        print(f"  [SKIP] Finding {fid}: external/figure/table quote skipped: \"{vquote[:65]}...\"")
                    else:
                        errors += 1
                        print(
                            f"  [FAIL] Finding {fid}: verbatim_quote does not match ground-truth text "
                            f"(use 'quote_para' instead of manual quotes to prevent note drift!): \"{vquote[:80]}...\""
                        )
            elif not vquote and (ms_full_norm or reb_full_norm or extra_full_norm):
                # When verbatim_quote is empty, check any explicit manuscript/legend quote inside 'issue'
                issue_str = f.get("issue") or ""
                ms_space = re.sub(r"\s+", " ", ms_full_norm)
                reb_space = re.sub(r"\s+", " ", reb_full_norm)
                ext_space = re.sub(r"\s+", " ", extra_full_norm)
                for m_iq in re.finditer(r"(?:legend|manuscript|text)\s+(?:states|reads|says|describes)\s*[:,-]?\s*[\"']([^\"']{15,})[\"']", issue_str, re.I):
                    iq_clean = re.sub(r"\s+", " ", norm_typo(m_iq.group(1))).strip().lower()
                    if iq_clean not in ms_space and iq_clean not in reb_space and iq_clean not in ext_space:
                        print(
                            f"  [WARN] Finding {fid}: 'issue' attributes unverified quote to manuscript/legend: "
                            f"\"{m_iq.group(1)[:75]}\" (not found verbatim in source text — verify before reporting!)."
                        )

            no_ffmpeg_in_log = False
            v_log_path = _resolve_scratch_file(scratch_dir, "04_video_storyboard.log")
            if os.path.isfile(v_log_path):
                v_log = open(v_log_path, encoding="utf-8", errors="replace").read()
                if "VIDEO AUDIT GAP — NO FFMPEG" in v_log:
                    no_ffmpeg_in_log = True

            for img in f.get("images", []):
                ipath = img.get("path", "")
                icap = img.get("caption", "") or ""
                if not ipath or not os.path.isfile(ipath):
                    errors += 1
                    print(f"  [FAIL] Finding {fid}: image file not found on disk: '{ipath}'")
                else:
                    abs_ip = os.path.abspath(ipath)
                    bn_low = os.path.basename(abs_ip).lower()
                    referenced_imgs.add(abs_ip)
                    cdir_ip = os.path.dirname(abs_ip)
                    crop_dirs.add(cdir_ip)
                    # Guardrail: Block attaching a static figure crop (e.g. figS3b.jpg) to a Video/Movie finding
                    if re.match(r"^fig(?:ure)?[_-]?(?:ev|ed|s)?\d+", bn_low) and not any(k in bn_low for k in ("video", "movie", "frame", "storyboard")):
                        if re.search(r"\b(?:video|movie)\s*(?:ev|ed|s)?\s*\d+\b", f_title + " " + loc_low, re.I) and not re.search(r"\bfig(?:ure)?\.?\s*(?:ev|ed|s)?\d+", f_title + " " + loc_low, re.I):
                            errors += 1
                            print(
                                f"  [FAIL] Finding {fid} ('{f_title[:50]}'): attaches figure crop '{os.path.basename(abs_ip)}' "
                                f"to a Video/Movie finding! Do not misattribute static figure crops as video frames."
                            )
                    if no_ffmpeg_in_log and re.search(r"\bframe\s+extracted\s+from\s+(?:video|movie)\b", icap, re.I) and "_frame_" not in bn_low:
                        errors += 1
                        print(
                            f"  [FAIL] Finding {fid}: image caption claims '{icap[:65]}', but ffmpeg was not available and "
                            f"'{os.path.basename(abs_ip)}' is not an extracted video frame!"
                        )
                    # Check if ipath is an older version (e.g. *_v1.jpg) when a newer *_v2.jpg / *_v3.jpg exists in cdir_ip
                    m_ver = re.match(r"^(.+)_v(\d+)(\.[a-zA-Z0-9]+)$", os.path.basename(abs_ip))
                    if m_ver and os.path.isdir(cdir_ip):
                        base_stem, cur_v, ext_s = m_ver.group(1), int(m_ver.group(2)), m_ver.group(3)
                        newer_vers = []
                        for cand_fn in os.listdir(cdir_ip):
                            mv2 = re.match(r"^" + re.escape(base_stem) + r"_v(\d+)" + re.escape(ext_s) + r"$", cand_fn, re.I)
                            if mv2 and int(mv2.group(1)) > cur_v:
                                newer_vers.append(cand_fn)
                        if newer_vers:
                            print(
                                f"  [WARN] Finding {fid} references older crop '{os.path.basename(abs_ip)}', "
                                f"but newer re-crop(s) {sorted(newer_vers)} exist in {cdir_ip}! "
                                f"Update 'images[].path' to the latest crop if you re-cropped it."
                            )

    # Collect base stems of referenced images so intermediate *_v1 / *_v2 iterations of referenced crops aren't flagged as orphans
    ref_base_stems = set()
    for r_ip in referenced_imgs:
        bn = os.path.splitext(os.path.basename(r_ip))[0].lower()
        ref_base_stems.add(re.sub(r"_v\d+$", "", bn))

    # Check for orphaned crop images in crop_dirs
    for cdir in sorted(crop_dirs):
        if not os.path.isdir(cdir) or os.path.basename(cdir).lower() in ("quads", "grid", "pages"):
            continue
        orphans = []
        for fn in sorted(os.listdir(cdir)):
            low = fn.lower()
            if not low.endswith((".jpg", ".jpeg", ".png")):
                continue
            if (
                low.startswith(("contact_sheet", "page_", "verify_", "test_", "debug_", "quad_"))
                or "_grid." in low
                or "_frame_" in low
            ):
                continue
            abs_f = os.path.abspath(os.path.join(cdir, fn))
            if abs_f not in referenced_imgs:
                stem_no_v = re.sub(r"_v\d+$", "", os.path.splitext(low)[0])
                if stem_no_v in ref_base_stems or any(r_s.startswith(stem_no_v + "_") or stem_no_v.startswith(r_s + "_") for r_s in ref_base_stems):
                    continue
                orphans.append(fn)
        if orphans:
            more_sfx = f" (+ {len(orphans) - 8} more)" if len(orphans) > 8 else ""
            print(
                f"  [WARN] {len(orphans)} unreferenced crop/storyboard image(s) in {cdir}: {', '.join(orphans[:8])}{more_sfx}. "
                f"Ensure every visual finding crop is embedded in report_spec.json 'images'."
            )

    # Cross-Spec Consistency Check (report_spec.json <-> fig_anns.json)
    if _LOADED_PDF_ANNS:
        _num_unit_re = re.compile(r"\b(\d+\.\d+)\s*(?:\+/-|\u00b1)?\s*(?:\d+\.\d+\s*)?(nm|\u00b5m|\u03bcm|um|mm|\u00c5|mM|\u00b5M|nM|%)\b")
        ann_by_id = {}
        for _, pa in _LOADED_PDF_ANNS:
            aid = (pa.get("id") or "").strip()
            if aid:
                ann_by_id.setdefault(aid, []).append(pa)
        for sec in spec.get("sections", []):
            for f in sec.get("findings", []):
                fid = (f.get("id") or "").strip()
                if fid and fid in ann_by_id:
                    r_fix = f.get("fix") or ""
                    r_nums = {(m.group(1), m.group(2)) for m in _num_unit_re.finditer(r_fix)}
                    for pa in ann_by_id[fid]:
                        a_fix = (pa.get("fix") or "") + " " + (pa.get("comment") or "")
                        # Extract numbers after "restate/change/replace ... as/to"
                        for m_to in re.finditer(r"(?:restate|change|replace|correct|should\s+read|write)\b[^.;]{0,45}?['\"]?(\d+\.\d+)\s*(?:\+/-|\u00b1)?\s*(?:\d+\.\d+\s*)?(nm|\u00b5m|\u03bcm|um|mm|\u00c5|mM|\u00b5M|nM|%)", a_fix, re.I):
                            a_val, a_unit = m_to.group(1), m_to.group(2)
                            same_unit_r = [rv for rv, ru in r_nums if ru == a_unit]
                            if same_unit_r and a_val not in same_unit_r:
                                errors += 1
                                print(
                                    f"  [FAIL] CROSS-SPEC NUMERICAL CONTRADICTION on Finding {fid}: report_spec.json recommends "
                                    f"'{same_unit_r[0]} {a_unit}' while PDF annotation recommends '{a_val} {a_unit}'! Align both specs."
                                )

    # Cross-check Phase 1 must_review_checklist.json & DOCX-vs-HTML parity
    # Scope report_paras to primary quote_para and bracketed [P#] / [T#] in location (never incidental prose mentions in 'issue')
    report_paras = set()
    report_all_text = raw_spec_str.lower()
    for sec in spec.get("sections", []):
        for f in sec.get("findings", []):
            qp = (f.get("quote_para") or "").strip()
            if qp and ":" not in qp:
                base_qp = qp.split(".")[0]
                if base_qp.startswith(("P", "T")):
                    report_paras.add(base_qp)
            loc_str = f.get("location") or ""
            if not any(k in loc_str.lower() for k in ("rebuttal", "cover letter", "supplement", "table s")):
                for mp in _extract_location_p_numbers(loc_str):
                    report_paras.add(f"P{mp.split('.')[0]}")
                for mt in re.findall(r"\[(?:T|Table\s*)(\d+)", loc_str, re.I):
                    report_paras.add(f"T{mt}")

    if _DOCX_COVERED_PARAS:
        unsynced_p = sorted(
            [p for p in report_paras if (p.startswith("P") or p.startswith("T")) and p not in _DOCX_COVERED_PARAS],
            key=lambda s: (0 if s.startswith("P") else 1, int(s[1:]) if s[1:].isdigit() else 9999),
        )
        if unsynced_p:
            more_p = f" (+ {len(unsynced_p) - 15} more)" if len(unsynced_p) > 15 else ""
            print(
                f"  [WARN: CROSS-DELIVERABLE SYNC GAP] {len(unsynced_p)} primary manuscript anchor(s) (quote_para / location [P#]/[T#]) in {os.path.basename(spec_path)} "
                f"have 0 corresponding Track Changes or Margin Comments in text_edits.json: {', '.join(unsynced_p[:15])}{more_p}. "
                f"Add DOCX edits/comments for primary defect anchors so the Word deliverable matches the HTML report!"
            )

    checklist_json_p = _resolve_scratch_file(scratch_dir, "must_review_checklist.json")
    if os.path.isfile(checklist_json_p):
        try:
            mr_items = json.load(open(checklist_json_p, encoding="utf-8"))
            unaddressed_mr = []
            for mr in mr_items:
                mr_id = (mr.get("id") or "").lower()
                if mr_id and mr_id in report_all_text:
                    continue
                anchors = mr.get("anchors") or []
                if not anchors and mr.get("para"):
                    anchors = [f"[{mr['para']}]"]
                summary_txt = mr.get("summary") or mr.get("alert") or ""
                if not anchors:
                    continue
                covered = False
                for a in anchors:
                    a_clean = a.strip("[]")
                    if a_clean in report_paras or a_clean in _DOCX_COVERED_PARAS or a.lower() in report_all_text or a_clean.lower() in report_all_text:
                        covered = True
                        break
                if not covered:
                    unaddressed_mr.append(f"{mr.get('id', 'MR')} {anchors[:3]} ({mr.get('source', '')}): {summary_txt[:85]}")
            if unaddressed_mr:
                more_mr = f" (+ {len(unaddressed_mr) - 10} more)" if len(unaddressed_mr) > 10 else ""
                print(
                    f"  [WARN: PHASE 1 MUST-REVIEW ITEMS NOT YET IN REPORT/DOCX ({len(unaddressed_mr)} item(s)){more_mr}]:"
                )
                for umr in unaddressed_mr[:10]:
                    print(f"    - {umr}")
        except Exception:
            pass

    if errors == 0:
        skip_note = f" ({skipped} external/rebuttal quote(s) skipped)" if skipped else ""
        print(f"  Summary: PASS — {total_f} finding(s), all quote_para/verbatim_quote/image references verified{skip_note}.")
        return True
    print(f"  Summary: FAIL — {errors} error(s) in {spec_path}.")
    return False


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)

    docx_pairs = collect_flag_values("--docx")
    pdf_pairs = collect_flag_values("--pdf")
    reports = collect_flag_values("--report")
    ms_txts = collect_flag_values("--manuscript-txt")
    reb_txts = collect_flag_values("--rebuttal-txt")
    cov_txts = collect_flag_values("--cover-txt")
    extra_txts = collect_flag_values("--extra-txt")
    autofix = "--autofix-para" in sys.argv

    if not docx_pairs and not pdf_pairs and not reports:
        sys.stderr.write("ERROR: No --docx, --pdf, or --report arguments provided.\n\n")
        sys.exit(__doc__)

    ms_txt = ms_txts[0] if ms_txts else None
    reb_txt = reb_txts[0] if reb_txts else None
    cov_txt = cov_txts[0] if cov_txts else None

    all_ok = True
    for pair in docx_pairs:
        if ":" not in pair:
            sys.exit(f"ERROR: --docx argument must be INPUT.docx:EDITS.json, got '{pair}'")
        d_path, j_path = pair.split(":", 1)
        if not preflight_docx_pair(d_path, j_path, autofix=autofix):
            all_ok = False

    for pair in pdf_pairs:
        if ":" not in pair:
            sys.exit(f"ERROR: --pdf argument must be INPUT.pdf:ANNS.json, got '{pair}'")
        p_path, j_path = pair.split(":", 1)
        if not preflight_pdf_pair(p_path, j_path, ms_txt_path=ms_txt):
            all_ok = False

    for r_path in reports:
        if not preflight_report_spec(r_path, ms_txt, reb_txt, extra_txts, cover_txt_path=cov_txt):
            all_ok = False

    if not all_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
