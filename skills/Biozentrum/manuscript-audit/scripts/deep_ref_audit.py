#!/usr/bin/env python3
"""Deep bibliography & citation verification (offline metadata checks + optional live Crossref resolution).

Zero external dependencies (uses Python 3 standard library only).

Usage:
  deep_ref_audit.py TEXT_OR_REFS.txt [--email you@example.org] [--offline] [--refs 1,5,10-20] [--timeout 8]

Accepts either:
  - Full indexed manuscript text (`docx2txt.py FILE.docx --indexed > indexed.txt`), OR
  - Extracted references list (`docx2txt.py FILE.docx --extract-refs refs.txt`)

What it checks:
  1. Local reference metadata completeness (author, 4-digit year, title, journal/source, volume/pages/DOI,
     preprint server status).
  2. Live Crossref bibliographic verification (automatically skipped if `--offline` or network is unreachable):
     - Queries Crossref by DOI (if present) or bibliographic query (`query.bibliographic` + `query.author`).
     - Verifies Title similarity, First-Author surname, Publication Year, Journal/Venue (comparing against both
       Crossref full `container-title`, `short-container-title`, and ISO-4 abbreviation stems so abbreviations
       like `PNAS` or `J. Biol. Chem.` do not trigger false mismatches), and Retraction/Correction status.
  3. Sentence-to-reference topical review queue (when run on a full manuscript text file):
     - Explicitly labeled as a manual `REVIEW QUEUE` (never auto-reported as errors, since methods/software
       papers naturally share fewer surface keywords with domain prose).
"""
import sys
import os
import re
import json
import time
import difflib
import urllib.request
import urllib.parse
import urllib.error

# Import reference parser and callout extractor from sibling ref_audit.py
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from ref_audit import (
    find_refs_block,
    strip_ptag,
    extract_numeric_callouts,
    extract_author_year_callouts,
    _parse_author_year_from_ref,
    _extract_all_ref_surnames,
    _fold_diacritics,
    build_recurring_alnum_tokens,
    _parse_num_expr,
)

try:
    from docx2txt import extract_embedded_csl_json
except ImportError:
    extract_embedded_csl_json = None

# Common ISO-4 / journal abbreviation stem expansions to prevent false-positive journal mismatches
JOURNAL_ABBREV_MAP = {
    "pnas": "proceedings national academy sciences",
    "jbc": "journal biological chemistry",
    "jacs": "journal american chemical society",
    "nar": "nucleic acids research",
    "jem": "journal experimental medicine",
    "jci": "journal clinical investigation",
    "nejm": "new england journal medicine",
    "jama": "journal american medical association",
    "bmj": "british medical journal",
    "embo": "embo journal",
    "proc": "proceedings",
    "natl": "national",
    "acad": "academy",
    "sci": "sciences",
    "scis": "sciences",
    "j": "journal",
    "journ": "journal",
    "int": "international",
    "eur": "european",
    "am": "american",
    "soc": "society",
    "roy": "royal",
    "chem": "chemistry",
    "chemical": "chemistry",
    "biochem": "biochemistry",
    "biochemical": "biochemistry",
    "biol": "biology",
    "biological": "biology",
    "microbiol": "microbiology",
    "microbiological": "microbiology",
    "bacteriol": "bacteriology",
    "virol": "virology",
    "immunol": "immunology",
    "infect": "infection",
    "immun": "immunity",
    "mol": "molecular",
    "cell": "cellular",
    "dev": "development",
    "developmental": "development",
    "genet": "genetics",
    "genom": "genomics",
    "med": "medicine",
    "medical": "medicine",
    "clin": "clinical",
    "invest": "investigation",
    "pathol": "pathology",
    "pathog": "pathogens",
    "pharmacol": "pharmacology",
    "phys": "physics",
    "physical": "physics",
    "appl": "applied",
    "mater": "materials",
    "eng": "engineering",
    "biotechnol": "biotechnology",
    "bioeng": "bioengineering",
    "env": "environmental",
    "environ": "environmental",
    "ecol": "ecology",
    "evol": "evolution",
    "evolutionary": "evolution",
    "rev": "reviews",
    "ann": "annals",
    "annu": "annual",
    "lett": "letters",
    "commun": "communications",
    "rep": "reports",
    "trans": "transactions",
    "res": "research",
    "curr": "current",
    "opin": "opinion",
    "adv": "advances",
    "meth": "methods",
    "prot": "protocols",
    "protoc": "protocols",
    "struct": "structural",
    "comput": "computational",
    "syst": "systems",
    "synth": "synthetic",
    "neuro": "neuroscience",
    "neurosci": "neuroscience",
    "oncol": "oncology",
    "cardiol": "cardiology",
}

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "within", "between",
    "through", "during", "under", "over", "after", "before", "upon", "using", "based",
    "via", "their", "these", "those", "such", "were", "was", "are", "have", "has",
    "had", "been", "being", "also", "both", "each", "other", "more", "most", "some",
    "many", "several", "various", "different", "specific", "distinct", "novel", "new",
    "high", "low", "large", "small", "role", "effect", "effects", "analysis", "study",
    "studies", "reveals", "reveal", "show", "shows", "shown", "demonstrate", "demonstrates",
    "demonstrated", "identified", "characterization", "identification", "mechanism", "mechanisms",
    "indicate", "indicates", "indicated", "indicating", "suggest", "suggests", "suggested",
    "observe", "observed", "report", "reports", "reported", "describe", "describes", "described",
    "provide", "provides", "provided", "require", "requires", "required", "involve", "involves",
    "involved", "mediate", "mediates", "mediated", "induce", "induces", "induced", "promote",
    "promotes", "promoted", "regulate", "regulates", "regulated", "contain", "contains", "contained",
    "include", "includes", "included", "present", "presents", "presented", "process", "processes",
    "function", "functions", "functional", "activity", "activities", "active", "system", "systems",
    "result", "results", "resulting", "important", "essential", "critical", "significant",
    "significantly", "previously", "known", "found", "similar", "related", "associated",
    "dependent", "independent", "response", "responses", "level", "levels", "number", "numbers",
}


def parse_refs_file_or_manuscript(lines):
    """Parse numbered references from either a full manuscript or an extracted refs.txt file."""
    # Check if the file is already a list of numbered references (e.g. from docx2txt.py --extract-refs)
    entry_pat = re.compile(r'^\s*(?:\[([sS]?\d{1,3})\]|\(([sS]?\d{1,3})\)|([sS]?\d{1,3})[.)]|([sS]?\d{1,3})\t)\s*(.+)')
    direct_refs = {}
    direct_ptags = {}
    direct_supp_hits = 0
    non_empty = [l for l in lines if l.strip() and not l.startswith("# MANUSCRIPT-AUDIT EXTRACT")]
    first_matches = sum(1 for l in non_empty[:10] if entry_pat.match(strip_ptag(l)[1].strip()))
    if non_empty and first_matches >= min(3, len(non_empty)):
        cur = None
        for idx, raw in enumerate(lines):
            if raw.startswith("# MANUSCRIPT-AUDIT EXTRACT"):
                continue
            ptag, clean = strip_ptag(raw)
            clean = clean.strip()
            if not clean:
                continue
            m = entry_pat.match(clean)
            if m:
                raw_num = m.group(1) or m.group(2) or m.group(3) or m.group(4)
                if raw_num.lower().startswith("s"):
                    direct_supp_hits += 1
                    num = int(raw_num[1:])
                else:
                    num = int(raw_num)
                cur = num
                direct_refs[num] = m.group(5).strip()
                direct_ptags[num] = ptag or f"line {idx+1}"
            elif cur is not None:
                direct_refs[cur] += " " + clean
        is_supp = direct_supp_hits >= max(2, len(direct_refs) // 2)
        return 0, len(lines), direct_refs, direct_ptags, False, False, is_supp, [(0, len(lines))]

    ref_start, ref_end, refs, ref_ptags, is_author_year, ref_ranges, is_supp_ref = find_refs_block(
        lines, return_style=True, return_meta=True
    )
    return ref_start, ref_end, refs, ref_ptags, True, is_author_year, is_supp_ref, ref_ranges


def _looks_like_author_list(seg):
    """Return True if `seg` is predominantly author surnames and initials (e.g. 'Smith, J.; Doe, A.')."""
    if ';' in seg and re.search(r'[A-Z][a-z]+,\s*[A-Z]\.', seg):
        return True
    if re.search(r'\bet\s+al\.?$', seg.strip(), re.I):
        return True
    # Count initial tokens like 'M.', 'D.', 'F. G.', 'J.-P.'
    initials = len(re.findall(r'\b[A-Z](?:-[A-Z])?\.', seg))
    words = re.findall(r'\b[a-z]{4,}\b', seg)
    if initials >= 2 and len(words) <= 2:
        return True
    return False


def parse_single_ref_fields(ref_text):
    """Heuristically extract (first_author, year, title_guess, venue_guess, doi,doi_source) from a reference string."""
    t = re.sub(r'^\s*(?:\[[sS]?\d+\]|\([sS]?\d+\)|[sS]?\d+[.)\t])\s*', '', ref_text.strip()).strip()
    doi_m = re.search(r'\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)', t)
    doi = doi_m.group(1).rstrip('.,;)') if doi_m else None

    # Strip URLs, DOIs, and page ranges BEFORE extracting years so DOI segments (.2007., .2018.) are never mistaken for years
    cleaned_no_doi = re.sub(r'https?://\S+|doi\s*:?\s*10\.\S+|\b10\.\d{4,9}/\S+', '', t, flags=re.I).strip()
    cleaned_no_doi_no_pages = re.sub(r'\b\d{1,5}\s*[\u2013\u2014-]\s*\d{1,5}\b', ' ', cleaned_no_doi)
    # Strip "[cited YYYY ...]" / "Accessed YYYY" / "Retrieved YYYY" dates and journal disambiguation tags like "Science (1979)"
    cleaned_for_year = re.sub(r'\[?\b(?:cited|accessed|retrieved|visited)(?:\s+on)?\s+[^\];.)]{3,35}\]?', ' ', cleaned_no_doi_no_pages, flags=re.I)
    cleaned_for_year = re.sub(r'\b(?:Science|Nature|Cell|Lancet)\s*\(\s*19\d{2}\s*\)', ' ', cleaned_for_year)

    years = [int(m.group(1)) for m in re.finditer(r'\b(19\d{2}|20\d{2})[a-z]?\b', cleaned_for_year)]
    year = years[-1] if years else None
    # Prefer parenthesized year if present
    m_pyr = re.search(r'\(\s*(19\d{2}|20\d{2})[a-z]?\s*\)', cleaned_for_year)
    if m_pyr:
        year = int(m_pyr.group(1))

    # Extract first author surname using _parse_author_year_from_ref first (handles inverted initials & compound surnames)
    parsed_sname = _parse_author_year_from_ref(t)[0]
    if parsed_sname and len(parsed_sname) >= 2:
        first_author = parsed_sname
    else:
        t_folded = _fold_diacritics(t)
        m_auth = re.match(
            r"^\s*((?:(?:van|von|de|del|della|di|du|la|le|st\.?|mc|mac|o')\s+)?[A-Z][A-Za-z'\u2019-]+)",
            t_folded,
            re.I,
        )
        first_author = m_auth.group(1).strip().lower().replace('\u2019', "'") if m_auth else ""

    # Collapse periods after single-letter author initials (e.g. "M. D." or "M.; ") and taxonomic abbreviations
    # (e.g. "C. trachomatis") so re.split on sentence periods does not shatter author blocks or species titles.
    protected = re.sub(r'\b([A-Z])\.\s+(?=[A-Z]\.|&|and\b|[A-Z][a-z]+,\s*[A-Z])', r'\1_INIT_ ', cleaned_no_doi)
    protected = re.sub(r'\b([A-Z])\.;\s*', r'\1_INIT_; ', protected)
    protected = re.sub(r'\b([A-Z])\.\s+(?=[a-z]{3,}\b)', r'\1_SP_ ', protected)
    parts = [
        p.replace('_INIT_', '.').replace('_SP_', '.').strip()
        for p in re.split(r'(?<![A-Z])\.\s+|\(\d{4}[a-z]?\)\.?\s*', protected)
        if len(p.strip()) > 3
    ]

    # If the first segment still has an initial period followed by the title (e.g. "Author, A. B. Title words here"),
    # split after the last initial (`[A-Z]\.\s+(?=[A-Z][a-z]{2,}\s+[a-z])`)
    expanded_parts = []
    for idx_p, p in enumerate(parts):
        if idx_p == 0:
            m_end_auth = re.search(
                r'^(.*?(?:\b[A-Z](?:-[A-Z])?\.|\bet\s+al\.))\s+([A-Z0-9\u0391-\u03c9][A-Za-z0-9\u0391-\u03c9\s,\-:;()/\'""\u2018-\u201d]{12,})$',
                p,
            )
            if m_end_auth and not re.match(r'^[A-Z][a-z]+,\s*[A-Z]\.', m_end_auth.group(2)):
                expanded_parts.append(m_end_auth.group(1).strip())
                expanded_parts.append(m_end_auth.group(2).strip())
                continue
        expanded_parts.append(p)
    parts = expanded_parts

    title_guess = ""
    venue_guess = ""
    if len(parts) >= 2:
        non_auth = [(idx, p) for idx, p in enumerate(parts) if not (idx == 0 and _looks_like_author_list(p)) and not _looks_like_author_list(p)]
        if non_auth:
            # Prefer the first non-author segment that contains >= 3 words (or >=2 words with a colon/subtitle) and is not just a journal+volume tail
            chosen_idx, title_guess = non_auth[0]
            for idx, p in non_auth:
                w_cnt = len(re.findall(r'\b[A-Za-z]{3,}\b', p))
                if (w_cnt >= 3 or (w_cnt >= 2 and ':' in p)) and not re.search(r'^\S+\s+\d+\s*[,:;]\s*\d+', p):
                    chosen_idx, title_guess = idx, p
                    break
            if chosen_idx + 1 < len(parts):
                venue_guess = " ".join(parts[chosen_idx + 1:])
        else:
            title_guess = parts[1]
            venue_guess = " ".join(parts[2:]) if len(parts) > 2 else ""
    else:
        title_guess = cleaned_no_doi

    # Fallback: if title_guess is still short (< 10 chars) but the reference itself is >= 45 chars,
    # use the longest non-DOI clause so valid references are never falsely flagged as "Missing title"
    if len(title_guess.strip()) < 10 and len(cleaned_no_doi) >= 45:
        clauses = [c.strip() for c in re.split(r'[.;]\s+', cleaned_no_doi) if len(c.strip()) >= 15]
        if clauses:
            title_guess = max(clauses, key=len)

    # Strip trailing volume/issue/page numbers from venue_guess
    venue_clean = re.sub(r'\b(?:19|20)\d{2}\b.*$', '', venue_guess)
    venue_clean = re.sub(r'\b\d+\s*(?:\([^)]+\))?\s*[,:;]\s*[eE]?\d+.*$', '', venue_clean)
    venue_clean = re.sub(r'\b\d+\s*$', '', venue_clean).strip(' .,;:')
    if _looks_like_author_list(venue_clean):
        venue_clean = ""

    return {
        "first_author": first_author,
        "year": year,
        "title_guess": title_guess.strip(' .,;:""\u201c\u201d'),
        "venue_guess": venue_clean,
        "doi": doi,
        "doi_source": "manuscript" if doi else None,
    }


def normalize_journal_tokens(name):
    """Normalize a journal name or ISO-4 abbreviation into canonical word tokens."""
    s = re.sub(r'[^a-zA-Z0-9\s]', ' ', name.lower())
    raw_toks = [w for w in s.split() if w not in ("of", "the", "and", "in", "on", "for", "to", "a", "usa", "u", "s")]
    expanded = []
    for tok in raw_toks:
        mapped = JOURNAL_ABBREV_MAP.get(tok, tok)
        expanded.extend(mapped.split())
    return set(expanded)


def journals_match(ms_venue, cr_titles, raw_ref=""):
    """Return True if manuscript venue string (or reference tail) matches any Crossref container-title or short-container-title."""
    if not cr_titles:
        return True
    # Check both the extracted venue_guess and the full reference string so split abbreviations (e.g. 'Nat. Rev. Microbiol.') match
    ms_toks = normalize_journal_tokens(ms_venue) if ms_venue else set()
    ref_toks = normalize_journal_tokens(raw_ref) if raw_ref else set()
    if not ms_toks and not ref_toks:
        return True
    for ct in cr_titles:
        cr_toks = normalize_journal_tokens(ct)
        if not cr_toks:
            continue
        # 1. Check if Crossref container tokens appear in the full reference
        if ref_toks:
            cr_in_ref = sum(
                1 for ct_w in cr_toks
                if ct_w in ref_toks or any(rw.startswith(ct_w[:5]) or ct_w.startswith(rw[:5]) for rw in ref_toks if len(rw) >= 4 and len(ct_w) >= 4)
            )
            if cr_in_ref / max(1, len(cr_toks)) >= 0.65:
                return True
        # 2. Check ms_venue token overlap
        if ms_toks:
            if ms_toks == cr_toks or ms_toks.issubset(cr_toks) or cr_toks.issubset(ms_toks):
                return True
            matched_stems = 0
            for mt in ms_toks:
                if any(ct_w.startswith(mt[:5]) or mt.startswith(ct_w[:5]) for ct_w in cr_toks if len(mt) >= 4 and len(ct_w) >= 4):
                    matched_stems += 1
                elif mt in cr_toks:
                    matched_stems += 1
            if matched_stems / max(1, len(ms_toks)) >= 0.65:
                return True
    return False


def _epmc_or_doiorg_fallback(parsed, raw_ref, timeout=6.0, doi_404=None):
    """Fallback bibliographic + abstract resolver via doi.org CSL negotiation and EuropePMC REST API when Crossref rate-limits (HTTP 429) or is unreachable."""
    headers_epmc = {"User-Agent": "ManuscriptAudit/1.0 (https://www.ebi.ac.uk/europepmc)", "Accept": "application/json"}
    doi = (parsed.get("doi") or "").strip()

    # 1. Try doi.org content negotiation if DOI is known and not already 404
    if doi and not doi_404:
        try:
            req = urllib.request.Request(
                "https://doi.org/" + urllib.parse.quote(doi, safe="/"),
                headers={"User-Agent": "ManuscriptAudit/1.0", "Accept": "application/vnd.citationstyles.csl+json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                csl = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(csl, dict) and (csl.get("title") or csl.get("container-title")):
                t_val = csl.get("title")
                cr_like = {
                    "DOI": csl.get("DOI") or doi,
                    "title": [t_val] if isinstance(t_val, str) else (t_val or []),
                    "container-title": [csl["container-title"]] if isinstance(csl.get("container-title"), str) else (csl.get("container-title") or []),
                    "short-container-title": [csl["container-title-short"]] if isinstance(csl.get("container-title-short"), str) else (csl.get("container-title-short") or []),
                    "author": csl.get("author") or [],
                    "issued": csl.get("issued") or {},
                    "published-print": csl.get("published-print") or {},
                    "published-online": csl.get("published-online") or {},
                    "type": csl.get("type") or "",
                    "abstract": csl.get("abstract") or "",
                    "_lookup_mode": "doi",
                }
                return cr_like, None
        except Exception:
            pass

    # 2. Try EuropePMC REST API by DOI or by Title + Year + Author
    try:
        if doi and not doi_404:
            q_str = f'DOI:"{doi}"'
            mode = "doi"
        else:
            t_guess = (parsed.get("title_guess") or "").strip()
            if len(t_guess) < 15:
                return ({"_doi_404": doi_404, "_lookup_mode": "fuzzy"}, None) if doi_404 else (None, "No queryable title")
            q_str = f'TITLE:"{t_guess[:120]}"'
            if parsed.get("year"):
                q_str += f" AND PUB_YEAR:{parsed['year']}"
            if parsed.get("first_author"):
                q_str += f" AND AUTH:{parsed['first_author']}"
            mode = "fuzzy"
        ep_url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode(
            {"query": q_str, "resultType": "core", "pageSize": "3", "format": "json"}
        )
        req_ep = urllib.request.Request(ep_url, headers=headers_epmc)
        with urllib.request.urlopen(req_ep, timeout=timeout) as resp_ep:
            ep_data = json.loads(resp_ep.read().decode("utf-8", errors="replace"))
        res_list = ep_data.get("resultList", {}).get("result", [])
        if not res_list:
            return ({"_doi_404": doi_404, "_lookup_mode": "fuzzy"}, None) if doi_404 else (None, None)
        r0 = res_list[0]
        pub_yr = int(r0["pubYear"]) if str(r0.get("pubYear", "")).isdigit() else None
        auth_str = (r0.get("authorString") or "").split(",")[0].split(" ")[0].strip()
        j_title = (r0.get("journalInfo", {}).get("journal", {}).get("title") or r0.get("journalTitle") or "").strip()
        j_iso = (r0.get("journalInfo", {}).get("journal", {}).get("isoAbbreviation") or "").strip()
        cr_like = {
            "DOI": r0.get("doi") or doi,
            "title": [r0.get("title", "").rstrip(".")] if r0.get("title") else [],
            "container-title": [j_title] if j_title else [],
            "short-container-title": [j_iso] if j_iso else [],
            "author": [{"family": auth_str}] if auth_str else [],
            "issued": {"date-parts": [[pub_yr]]} if pub_yr else {},
            "abstract": r0.get("abstractText") or "",
            "_lookup_mode": mode,
        }
        if doi_404:
            cr_like["_doi_404"] = doi_404
        return cr_like, None
    except Exception as e:
        return None, str(e)


def query_crossref(parsed, raw_ref, email=None, timeout=8.0):
    """Query Crossref API for a single reference with HTTP 429/5xx backoff and doi.org/EuropePMC fallback.
    Returns (item_dict_or_None, error_or_None).
    Note: HTTP 400/404 on a single DOI does NOT abort live Crossref verification — it falls back to
    query.bibliographic and records `_doi_404` on the returned item so the invalid/unregistered DOI is flagged.
    """
    headers = {
        "User-Agent": f"ManuscriptAudit/1.0 ({'mailto:' + email if email else 'https://api.crossref.org'})",
        "Accept": "application/json",
    }
    doi_404 = None
    try:
        if parsed["doi"]:
            url = "https://api.crossref.org/works/" + urllib.parse.quote(parsed["doi"], safe="")
            for attempt in range(3):
                req = urllib.request.Request(url, headers=headers)
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                        item = data.get("message")
                        if isinstance(item, dict):
                            item["_lookup_mode"] = "doi"
                        return item, None
                except urllib.error.HTTPError as he:
                    if he.code in (400, 404):
                        doi_404 = parsed["doi"]
                        break
                    elif he.code in (429, 500, 502, 503, 504):
                        if attempt < 2:
                            time.sleep(0.8 * (attempt + 1))
                            continue
                        fb_item, fb_err = _epmc_or_doiorg_fallback(parsed, raw_ref, timeout=timeout, doi_404=doi_404)
                        if fb_item is not None:
                            return fb_item, None
                        return None, str(he)
                    else:
                        return None, str(he)

        params = {"rows": "3"}
        bib_q = parsed["title_guess"] if len(parsed["title_guess"]) >= 25 else raw_ref[:240]
        if parsed["year"]:
            bib_q = f"{bib_q} {parsed['year']}"
        if parsed["venue_guess"]:
            bib_q = f"{bib_q} {parsed['venue_guess']}"
        params["query.bibliographic"] = bib_q
        if parsed["first_author"]:
            params["query.author"] = parsed["first_author"]
        url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
        for attempt in range(3):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    items = data.get("message", {}).get("items", [])
                    if not items:
                        if doi_404:
                            return {"_doi_404": doi_404, "_lookup_mode": "fuzzy"}, None
                        return None, None
                    best_item = items[0]
                    best_score = -1.0
                    ref_norm = re.sub(r'[^a-z0-9 ]', ' ', raw_ref.lower())
                    for it in items:
                        cr_t = " ".join(it.get("title") or [])
                        cr_norm = re.sub(r'[^a-z0-9 ]', ' ', cr_t.lower()).split()
                        if not cr_norm:
                            continue
                        overlap = sum(1 for w in cr_norm if len(w) > 3 and w in ref_norm) / max(1, len(cr_norm))
                        if overlap > best_score:
                            best_score = overlap
                            best_item = it
                    best_item = dict(best_item)
                    best_item["_lookup_mode"] = "fuzzy"
                    if doi_404:
                        best_item["_doi_404"] = doi_404
                    return best_item, None
            except urllib.error.HTTPError as he:
                if he.code in (400, 404):
                    return None, None
                elif he.code in (429, 500, 502, 503, 504):
                    if attempt < 2:
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    fb_item, fb_err = _epmc_or_doiorg_fallback(parsed, raw_ref, timeout=timeout, doi_404=doi_404)
                    if fb_item is not None:
                        return fb_item, None
                    return None, str(he)
                return None, str(he)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        fb_item, _ = _epmc_or_doiorg_fallback(parsed, raw_ref, timeout=timeout, doi_404=doi_404)
        if fb_item is not None:
            return fb_item, None
        return None, str(e)


def extract_cr_year(item):
    """Extract publication year from Crossref work item."""
    for field in ("published-print", "published-online", "issued", "created"):
        dp = item.get(field, {}).get("date-parts", [])
        if dp and dp[0] and isinstance(dp[0][0], int):
            return dp[0][0]
    return None


def _is_book_reference(raw_ref, item=None):
    """Return True if the reference or Crossref item is a book/monograph/edition rather than a journal article."""
    if item and item.get("type") in ("book", "monograph", "edited-book", "reference-book", "book-chapter"):
        return True
    if re.search(r'\b(?:\d+(?:st|nd|rd|th)\s+ed\.?|edition|press|publisher|wiley|springer|elsevier|academic\s+press|cold\s+spring\s+harbor|oxford\s+univ|cambridge\s+univ|saunders|harper|mcgraw|crc\s+press)\b', raw_ref, re.I):
        return True
    return False


def compare_ref_with_crossref(num, raw_ref, parsed, item):
    """Compare manuscript reference against Crossref metadata and return list of findings."""
    findings = []
    if item.get("_doi_404"):
        findings.append(
            f"DOI '{item['_doi_404']}' returned HTTP 404 (Not Found) on Crossref (may be a non-Crossref registrar such as DataCite/mEDRA, or a malformed DOI — verify manually)."
        )
        if not item.get("title"):
            return findings

    cr_titles = item.get("title") or []
    cr_title = re.sub(r'<[^>]+>', '', cr_titles[0]).strip() if cr_titles else ""
    cr_year = extract_cr_year(item)
    cr_doi = item.get("DOI", "")
    cr_containers = (item.get("container-title") or []) + (item.get("short-container-title") or [])
    cr_authors = item.get("author") or []
    cr_first_author = (cr_authors[0].get("family", "") if cr_authors else "").lower()

    doi_src = parsed.get("doi_source")
    has_ms_doi = (doi_src in ("manuscript", "csl", "csl_json") and bool(parsed.get("doi")))
    is_fuzzy = (item.get("_lookup_mode") == "fuzzy" or not has_ms_doi)
    if doi_src == "manuscript" and parsed.get("doi"):
        doi_label = f"DOI {cr_doi}"
    elif doi_src in ("csl", "csl_json") and parsed.get("doi"):
        doi_label = f"DOI {cr_doi} (from embedded CSL-JSON)"
    else:
        doi_label = f"via Crossref fuzzy title search -> candidate DOI {cr_doi}; manuscript entry itself has NO DOI"

    # Check if Crossref entry is even a plausible match for the queried reference
    ref_lower = re.sub(r'[^a-z0-9 ]', ' ', raw_ref.lower())
    cr_title_words = [w for w in re.sub(r'[^a-z0-9 ]', ' ', cr_title.lower()).split() if len(w) > 3 and w not in STOPWORDS]
    title_word_recall = (
        sum(1 for w in cr_title_words if w in ref_lower) / len(cr_title_words)
        if cr_title_words else 0.0
    )

    author_ok = (
        not parsed["first_author"]
        or not cr_first_author
        or parsed["first_author"] in cr_first_author
        or cr_first_author in parsed["first_author"]
        or difflib.SequenceMatcher(None, parsed["first_author"], cr_first_author).ratio() >= 0.75
    )

    if title_word_recall < 0.35 and not has_ms_doi:
        if _is_book_reference(raw_ref, item):
            return findings
        if not author_ok:
            findings.append(
                f"[INFO — NO HIGH-CONFIDENCE FUZZY MATCH] Top Crossref hit is '{cr_title[:80]}' [{cr_year}] ({doi_label}) — verify reference manually."
            )
            return findings
        else:
            findings.append(
                f"[INFO — LOW FUZZY TITLE OVERLAP ({title_word_recall:.0%})] Top Crossref hit by '{cr_first_author.title()}' "
                f"({cr_year}): '{cr_title[:90]}' ({doi_label}) — verify whether this is a different paper by the same author."
            )
            return findings

    # Guard against false year/journal mismatches when no DOI exists in manuscript/CSL and fuzzy match has <80% title recall or different venue
    venue_matches = journals_match(parsed["venue_guess"], cr_containers, raw_ref=raw_ref) if (parsed["venue_guess"] and cr_containers) else True
    if not has_ms_doi and (title_word_recall < 0.80 or not venue_matches):
        findings.append(
            f"[INFO — FUZZY CANDIDATE DIFFERS; NO DOI IN MANUSCRIPT] Top Crossref candidate is '{cr_title[:85]}' "
            f"({cr_year}, {cr_containers[0] if cr_containers else 'n/a'}, candidate DOI {cr_doi}, title recall {title_word_recall:.0%}) "
            f"— do NOT auto-report as a year/journal error unless you confirm it is the exact same work."
        )
        return findings

    # 1. Check for Retraction / Correction / Expression of Concern / Preprint Version-of-Record
    # Filter out self-referential update-to entries (e.g. PLOS 'new_version' pointing to its own DOI)
    raw_updates = item.get("update-to") or []
    updates = [
        u for u in raw_updates
        if (u.get("DOI") or "").strip().lower() != cr_doi.strip().lower()
        or str(u.get("type") or "").lower() in ("retraction", "withdrawal", "expression_of_concern", "expression-of-concern", "removal")
    ]
    if re.match(r'^(?:retracted|retraction|expression\s+of\s+concern)\b', cr_title, re.I) or updates:
        up_types = [u.get("type", "update") for u in updates]
        if up_types or "retract" in cr_title.lower():
            findings.append(f"CRITICAL: Crossref flags update/retraction notice ({up_types or cr_title[:60]}) for {doi_label}!")

    rel = item.get("relation") or {}
    for rel_key in ("is-preprint-of", "has-version"):
        if rel_key in rel and rel[rel_key]:
            vor_ids = [r.get("id", "") for r in rel[rel_key] if r.get("id") and r.get("id", "").strip().lower() != cr_doi.strip().lower()]
            if vor_ids:
                findings.append(
                    f"Preprint/version notice: Crossref lists '{rel_key}' -> {vor_ids} (cite the peer-reviewed Version of Record if applicable)."
                )

    # 2. First-author check (when title clearly matched)
    if not author_ok and title_word_recall >= 0.6:
        findings.append(
            f"First-author mismatch: manuscript has '{parsed['first_author'].title()}', "
            f"Crossref has '{cr_first_author.title()}' ({doi_label})."
        )

    # 3. Publication year check (accept any match across published-print, published-online, or issued)
    if parsed["year"] and cr_year and not (is_fuzzy and _is_book_reference(raw_ref, item)):
        all_cr_years = {
            dp[0][0]
            for f in ("published-print", "published-online", "issued")
            for dp in [item.get(f, {}).get("date-parts", [])]
            if dp and dp[0] and isinstance(dp[0][0], int)
        }
        if not all_cr_years and cr_year:
            all_cr_years = {cr_year}
        if parsed["year"] not in all_cr_years:
            min_diff = min(abs(parsed["year"] - y) for y in all_cr_years)
            if min_diff >= 2:
                findings.append(
                    f"Publication year discrepancy: manuscript has {parsed['year']}, Crossref dates are {sorted(all_cr_years)} ({doi_label})."
                )
            elif min_diff == 1:
                findings.append(
                    f"Minor year offset (±1 yr): manuscript has {parsed['year']}, Crossref dates are {sorted(all_cr_years)} ({doi_label})."
                )

    # 4. Journal / venue check (with ISO-4 abbreviation normalization & full-ref container check)
    if parsed["venue_guess"] and cr_containers:
        if not venue_matches:
            findings.append(
                f"Venue/journal check: manuscript has '{parsed['venue_guess']}', "
                f"Crossref container is '{cr_containers[0]}' ({doi_label})."
            )

    # 5. Word-level title typo check against Crossref title (catches 1-char spelling typos in reference titles)
    ref_orig_words = {w.lower(): w for w in re.findall(r'\b[A-Za-z]{6,}\b', _fold_diacritics(raw_ref))}
    for cw_raw in re.findall(r'\b[A-Za-z]{6,}\b', _fold_diacritics(cr_title)):
        cw = cw_raw.lower()
        if cw in ref_orig_words:
            continue
        for rw_low, rw_orig in ref_orig_words.items():
            if abs(len(cw) - len(rw_low)) <= 1 and cw[:4] == rw_low[:4]:
                ratio = difflib.SequenceMatcher(None, cw, rw_low).ratio()
                if ratio >= 0.82 and not (cw + "s" == rw_low or rw_low + "s" == cw):
                    findings.append(
                        f"Title word spelling discrepancy vs Crossref: manuscript has '{rw_orig}', "
                        f"Crossref title has '{cw_raw}' ({doi_label})."
                    )
                    break

    return findings


_BIO_STEM_NORM = {
    "lytic": "lysis", "cytolytic": "cytolysis", "hemolytic": "hemolysis", "proteolytic": "proteolysis",
    "bacteriolytic": "bacteriolysis", "autolytic": "autolysis", "hydrolytic": "hydrolysis",
    "apoptotic": "apoptosis", "pyroptotic": "pyroptosis", "necrotic": "necrosis", "necroptotic": "necroptosis",
    "phagocytic": "phagocytosis", "endocytic": "endocytosis", "exocytic": "exocytosis",
    "autophagic": "autophagy", "mitophagic": "mitophagy",
    "cytotoxic": "cytotoxicity", "toxic": "toxicity", "virulent": "virulence", "motile": "motility",
    "pathogenic": "pathogenesis", "sporulating": "sporulation", "germinating": "germination",
}


def extract_keywords(text):
    """Extract significant >=4-char content word stems from a text string, normalizing Greek/Latin noun-adjective pairs."""
    words = re.findall(r'\b[a-zA-Z][a-zA-Z0-9-]{3,}\b', text.lower())
    stems = set()
    for w in words:
        if w in STOPWORDS or w.isdigit():
            continue
        w_norm = _BIO_STEM_NORM.get(w, re.sub(r'olytic$', 'olysis', w))
        stems.add(w_norm[:6])
    return stems


def _discover_and_load_csl_records(path, lines, parsed_map, refs):
    """Discover embedded CSL-JSON records from --csl / --csl-json, --docx, or the extract header and map them to ref numbers."""
    csl_path = opt("--csl", None) or opt("--csl-json", None)
    docx_path = opt("--docx", None)
    records = []

    if csl_path and os.path.isfile(csl_path):
        try:
            loaded = json.load(open(csl_path, encoding="utf-8"))
            if isinstance(loaded, dict):
                records = loaded.get("items") or loaded.get("records") or list(loaded.values())
            elif isinstance(loaded, list):
                records = loaded
        except Exception:
            records = []
    else:
        if not docx_path and lines and lines[0].startswith("# MANUSCRIPT-AUDIT EXTRACT"):
            m_path = re.search(r'\bpath=([^|]+)', lines[0])
            if m_path and os.path.isfile(m_path.group(1).strip()):
                docx_path = m_path.group(1).strip()
            else:
                m_file = re.search(r'\bfile=([^|]+)', lines[0]) or re.search(r'EXTRACT\s*\|\s*([^|]+?)\s*\|', lines[0])
                if m_file:
                    fname = m_file.group(1).strip()
                    base_dir = os.path.dirname(os.path.abspath(path))
                    for cand in (
                        os.path.join(base_dir, fname),
                        os.path.join(base_dir, "Original", fname),
                        os.path.join(os.path.dirname(base_dir), "Original", fname),
                        os.path.join(os.path.dirname(base_dir), fname),
                    ):
                        if os.path.isfile(cand):
                            docx_path = cand
                            break
        if docx_path and os.path.isfile(docx_path) and extract_embedded_csl_json is not None:
            try:
                import zipfile
                with zipfile.ZipFile(docx_path) as z:
                    res = extract_embedded_csl_json(z)
                    records = res[0] if isinstance(res, tuple) else res
            except Exception:
                records = []

    if not records:
        return {}

    # Normalize raw CSL-JSON fields (DOI/doi, author list, issued date-parts)
    norm_records = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        r = dict(rec)
        r["doi"] = (r.get("doi") or r.get("DOI") or "").strip()
        auth_val = r.get("author")
        if isinstance(auth_val, list) and auth_val and isinstance(auth_val[0], dict):
            r["author_family"] = auth_val[0].get("family", "")
        elif isinstance(auth_val, str):
            r["author_family"] = auth_val.split(",")[0].strip()
        else:
            r["author_family"] = ""
        if not r.get("year"):
            dp = (r.get("issued") or {}).get("date-parts") or []
            if dp and dp[0] and isinstance(dp[0][0], (int, str)):
                r["year"] = str(dp[0][0])
        norm_records.append(r)
    records = norm_records

    # Match CSL records to numbered references in `refs`
    csl_by_doi = {}
    for rec in records:
        d = (rec.get("doi") or "").strip().lower().rstrip(".,;)")
        if d:
            csl_by_doi[d] = rec

    csl_map = {}
    for n, raw in refs.items():
        p = parsed_map.get(n) or parse_single_ref_fields(raw)
        if p.get("doi") and p["doi"].lower() in csl_by_doi:
            csl_map[n] = csl_by_doi[p["doi"].lower()]
            continue
        ref_lower = re.sub(r'[^a-z0-9 ]', ' ', _fold_diacritics(raw).lower())
        best_rec = None
        best_score = 0.0
        for rec in records:
            ctitle = rec.get("title") or ""
            cwords = [w for w in re.sub(r'[^a-z0-9 ]', ' ', _fold_diacritics(ctitle).lower()).split() if len(w) > 3 and w not in STOPWORDS]
            if len(cwords) < 3:
                continue
            recall = sum(1 for w in cwords if w in ref_lower) / len(cwords)
            if recall < 0.65:
                continue
            cauth = _fold_diacritics(rec.get("author_family") or "").lower().strip()
            cyr = str(rec.get("year") or "")
            bonus = 0.0
            if cauth and cauth in ref_lower:
                bonus += 0.15
            if cyr and str(p.get("year") or "") == cyr:
                bonus += 0.15
            if recall + bonus > best_score:
                best_score = recall + bonus
                best_rec = rec
        if best_rec is not None and best_score >= 0.75:
            csl_map[n] = best_rec
    return csl_map


def opt(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def query_ncbi_geo(gse_acc, timeout=8.0):
    """Query NCBI E-utilities for a GEO Series/Dataset accession (e.g. GSE...). Returns (summary_str_or_None, err_or_None)."""
    headers = {"User-Agent": "ManuscriptAudit/1.0 (https://eutils.ncbi.nlm.nih.gov)"}
    try:
        q_url = (
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
            + urllib.parse.urlencode({"db": "gds", "term": f"{gse_acc}[ACCN]", "retmode": "json"})
        )
        req = urllib.request.Request(q_url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        id_list = data.get("esearchresult", {}).get("idlist", [])
        if not id_list:
            return None, None
        s_url = (
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?"
            + urllib.parse.urlencode({"db": "gds", "id": id_list[0], "retmode": "json"})
        )
        req2 = urllib.request.Request(s_url, headers=headers)
        with urllib.request.urlopen(req2, timeout=timeout) as resp2:
            sdata = json.loads(resp2.read().decode("utf-8", errors="replace"))
        rec = sdata.get("result", {}).get(id_list[0], {})
        title = rec.get("title", "")
        taxon = rec.get("taxon", "")
        return f"{gse_acc}: \"{title[:110]}\" (Organism: {taxon})", None
    except Exception as e:
        return None, str(e)


def fetch_pubmed_or_epmc_abstract(parsed, raw_ref, cr_item=None, timeout=6.0):
    """Fetch abstract and publication type (e.g. Review) for a reference via Crossref JATS abstract,
    EuropePMC REST API, or NCBI PubMed E-utilities (esearch + efetch).
    Returns dict: {"abstract": str, "source": str, "is_review": bool, "pmid": str} or None on network error.
    """
    # 1. Check if Crossref item already includes a JATS abstract
    if isinstance(cr_item, dict) and cr_item.get("abstract"):
        raw_jats = cr_item.get("abstract") or ""
        clean_abs = re.sub(r"<[^>]+>", " ", raw_jats)
        clean_abs = re.sub(r"\s+", " ", clean_abs).strip()
        clean_abs = re.sub(r"^(?:Abstract|Summary)\s*[:.\-]?\s*", "", clean_abs, flags=re.I)
        if len(clean_abs) >= 40:
            is_rev = bool(re.search(r"\breview\b", " ".join(cr_item.get("type", "") if isinstance(cr_item.get("type"), list) else [str(cr_item.get("type", ""))]), re.I))
            return {"abstract": clean_abs, "source": "Crossref", "is_review": is_rev, "pmid": ""}

    doi = (parsed.get("doi") or (cr_item.get("DOI") if isinstance(cr_item, dict) else "") or "").strip()
    title_q = (parsed.get("title_guess") or "").strip()
    if not title_q and isinstance(cr_item, dict) and cr_item.get("title"):
        title_q = (cr_item["title"][0] if cr_item["title"] else "").strip()

    headers = {"User-Agent": "ManuscriptAudit/1.0 (https://eutils.ncbi.nlm.nih.gov)", "Accept": "application/json"}

    # 2. Try NCBI PubMed E-utilities (esearch -> efetch XML for full abstract & PublicationType)
    try:
        term = f"{doi}[LID]" if doi else ""
        if not term and len(title_q) >= 15:
            t_words = " ".join(re.findall(r"[A-Za-z0-9]{3,}", title_q)[:9])
            term = f"({t_words}[Title])"
            if parsed.get("first_author"):
                term += f" AND {parsed['first_author']}[Author]"
            if parsed.get("year"):
                term += f" AND {parsed['year']}[DP]"
        if term:
            es_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + urllib.parse.urlencode(
                {"db": "pubmed", "term": term, "retmax": "1", "retmode": "json"}
            )
            req = urllib.request.Request(es_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                es_data = json.loads(resp.read().decode("utf-8", errors="replace"))
            id_list = es_data.get("esearchresult", {}).get("idlist", [])
            if id_list:
                pmid = id_list[0]
                ef_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?" + urllib.parse.urlencode(
                    {"db": "pubmed", "id": pmid, "retmode": "xml"}
                )
                req_ef = urllib.request.Request(ef_url, headers=headers)
                with urllib.request.urlopen(req_ef, timeout=timeout) as resp_ef:
                    xml_txt = resp_ef.read().decode("utf-8", errors="replace")
                abs_parts = re.findall(r"<AbstractText[^>]*>(.*?)</AbstractText>", xml_txt, flags=re.S | re.I)
                clean_abs = re.sub(r"<[^>]+>", " ", " ".join(abs_parts))
                clean_abs = re.sub(r"\s+", " ", clean_abs).strip()
                is_rev = bool(re.search(r"<PublicationType[^>]*>\s*Review\s*</PublicationType>", xml_txt, re.I))
                if clean_abs:
                    return {"abstract": clean_abs, "source": f"PubMed (PMID:{pmid})", "is_review": is_rev, "pmid": pmid}
    except Exception:
        pass

    # 3. Fallback to EuropePMC REST API (returns abstractText & pubTypeList in a single JSON call)
    try:
        epmc_q = f'DOI:"{doi}"' if doi else ""
        if not epmc_q and len(title_q) >= 15:
            epmc_q = f'TITLE:"{title_q[:120]}"'
            if parsed.get("year"):
                epmc_q += f" AND PUB_YEAR:{parsed['year']}"
        if epmc_q:
            ep_url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urllib.parse.urlencode(
                {"query": epmc_q, "resultType": "core", "pageSize": "1", "format": "json"}
            )
            req_ep = urllib.request.Request(ep_url, headers=headers)
            with urllib.request.urlopen(req_ep, timeout=timeout) as resp_ep:
                ep_data = json.loads(resp_ep.read().decode("utf-8", errors="replace"))
            res_list = ep_data.get("resultList", {}).get("result", [])
            if res_list:
                r0 = res_list[0]
                clean_abs = re.sub(r"<[^>]+>", " ", r0.get("abstractText") or "")
                clean_abs = re.sub(r"\s+", " ", clean_abs).strip()
                pt_str = json.dumps(r0.get("pubTypeList") or "")
                is_rev = bool(re.search(r"\breview\b", pt_str, re.I))
                pmid = str(r0.get("pmid") or "")
                if clean_abs:
                    return {"abstract": clean_abs, "source": f"EuropePMC{f' (PMID:{pmid})' if pmid else ''}", "is_review": is_rev, "pmid": pmid}
    except Exception:
        pass

    return {"abstract": "", "source": "", "is_review": False, "pmid": ""}


def _extract_specific_entities(clause, cited_nums=None, recurring_tokens=None):
    """Extract technical symbols/identifiers (gene/protein/pathway/complex tokens such as BRCA1, TP53, CRISPR-Cas9, Hsp70)
    from a citing clause, excluding common citation/figure prefixes, Roman numerals, and flattened superscript citation numbers.
    """
    cited_set = set(cited_nums or [])
    rec_set = set(recurring_tokens or [])
    cleaned = re.sub(r'\[\[IMAGE:[^\]]+\]\]', ' ', clause)
    cleaned = re.sub(r'\b(?:Fig(?:ure)?s?|Tables?|Videos?|Movies?|Box(?:es)?|Refs?|Equations?|Eqs?|Panels?|Suppl(?:ementary)?)\s*[A-Za-z0-9\-–—]*', ' ', cleaned, flags=re.I)
    entities = set()
    # Mixed-case or alphanumeric technical symbols (e.g. BRCA1, TP53, Cas9, Hsp70, Rab5a, Complex-1)
    for m in re.finditer(r'\b([A-Za-z][A-Za-z0-9\-]{1,12}[0-9A-Z][A-Za-z0-9\-]*)\b', cleaned):
        tok = m.group(1).strip('-')
        if len(tok) < 3 or tok.isdigit():
            continue
        if re.match(r'^[IVXLCDM]+$', tok):
            continue
        if re.match(r'^(?:19|20)\d{2}[a-z]?$', tok):
            continue
        # Exclude lowercase prose words with a flattened superscript citation suffix (e.g. 'hydrogel1', 'microscopy14')
        m_sup_word = re.match(r'^([a-z]{4,})(\d{1,3})$', tok)
        if m_sup_word and tok not in rec_set:
            if int(m_sup_word.group(2)) in cited_set or len(m_sup_word.group(1)) >= 5:
                continue
        if tok.lower() in ('and', 'the', 'for', 'with', 'dna', 'rna', 'mrna', 'rrna', 'trna', 'atp', 'gtp', 'gdp', 'adp', 'nad', 'nadh', 'pbs', 'pcr', 'qpcr', 'sd', 'sem', 'anova', 'fdr', 'usa', 'uk', 'eu'):
            continue
        entities.add(tok.lower())
    return entities


_POS_DIR_RE = re.compile(
    r'\b(?:promot(?:es|ed|ing)|induc(?:es|ed|ing)|activat(?:es|ed|ing)|increas(?:es|ed|ing)|enhanc(?:es|ed|ing)|'
    r'essential\s+for|required\s+for|necessary\s+for|sufficient\s+for|driv(?:es|en|ing)|stimulat(?:es|ed|ing)|'
    r'upregulat(?:es|ed|ing)|up-regulat(?:es|ed|ing)|stabiliz(?:es|ed|ing)|accelerat(?:es|ed|ing)|'
    r'facilitat(?:es|ed|ing)|mediat(?:es|ed|ing)|triggers?|triggered|'
    r'(?:induction|activation|promotion|enhancement|stimulation|upregulation|acceleration)\s+of)\b',
    re.I,
)

_NEG_DIR_RE = re.compile(
    r'\b(?:inhibit(?:s|ed|ing)|repress(?:es|ed|ing)|suppress(?:es|ed|ing)|block(?:ed|ing)|'
    r'blocks\s+(?:the\b|a\b|an\b|[a-z]+(?:tion|sis|sm|ty|ce|gy)\b)|prevent(?:s|ed|ing)|'
    r'reduc(?:es|ed|ing)|decreas(?:es|ed|ing)|downregulat(?:es|ed|ing)|down-regulat(?:es|ed|ing)|'
    r'dispensable\s+for|not\s+(?:required|essential|necessary|involved|affected|changed|altered|induced|observed)|'
    r'independent(?:ly)?\s+of|failed\s+to|did\s+not\s+(?:affect|alter|reduce|increase|inhibit|prevent|require|induce)|'
    r'unable\s+to|no\s+(?:significant|detectable|apparent)\s+(?:effect|difference|change|defect|role)|'
    r'destabiliz(?:es|ed|ing)|abolish(?:es|ed|ing)|attenuat(?:es|ed|ing)|impair(?:s|ed|ing)|'
    r'(?:inhibition|suppression|repression|prevention|reduction|attenuation|impairment|abolition)\s+of)\b',
    re.I,
)

_NO_EFFECT_RE = re.compile(
    r'\b(?:dispensable\s+for|not\s+(?:required|essential|necessary|involved|affected|changed|altered)|'
    r'independent(?:ly)?\s+of|did\s+not\s+(?:affect|alter|reduce|increase|inhibit|prevent|require|induce)|'
    r'no\s+(?:significant|detectable|apparent)\s+(?:effect|difference|change|defect|role))\b',
    re.I,
)

_LOF_SUBJECT_RE = re.compile(
    r'\b(?:mutation\s+of|(?:isogenic\s+)?mutants?\b|knockouts?\b|KO\b|deletion\s+of|deletions?\b|inactivation\s+of|inactivated\b|'
    r'depletion\s+of|depleted\b|deficien(?:t|cy)\b|silencing\s+of|knockdown\s+of|siRNA\b|shRNA\b|'
    r'loss\s+of\b|lack(?:s|ing)\b|absence\s+of\b|inhibitors?\s+of\b|pharmacological\s+inhibition\b|'
    r'antagonists?\s+of\b|blockade\s+of\b|ablation\s+of\b|disruption\s+of\b|[\u0394\u2206][A-Za-z0-9]{2,})',
    re.I,
)

# Mutually exclusive experimental context / model / compartment / agent groups for claim-vs-abstract verification
_CONTEXT_BUCKETS = [
    (
        "host/immune cell type",
        [
            ("macrophage/monocyte", re.compile(r'\b(?:macrophages?|monocytes?|bmdms?|thp-?1|raw\s*264\.7|j774)\b', re.I)),
            ("neutrophil/granulocyte", re.compile(r'\b(?:neutrophils?|pmns?|granulocytes?|hl-?60)\b', re.I)),
            ("T/B lymphocyte", re.compile(r'\b(?:t\s+cells?|t-cells?|b\s+cells?|b-cells?|lymphocytes?|cd4\+|cd8\+|jurkat)\b', re.I)),
            ("dendritic cell", re.compile(r'\b(?:dendritic\s+cells?|bm-?dcs?)\b', re.I)),
        ],
    ),
    (
        "subcellular compartment",
        [
            ("intranuclear/nuclear", re.compile(r'\b(?:intranuclear|nuclear\s+replication|inside\s+the\s+nucleus|within\s+the\s+nucleus)\b', re.I)),
            ("cytoplasmic/cytosolic", re.compile(r'\b(?:cytoplasmic|cytosolic|in\s+the\s+cytoplasm|in\s+the\s+cytosol|vacuolar)\b', re.I)),
        ],
    ),
    (
        "antimicrobial / chemical class",
        [
            ("antibiotic", re.compile(r'\b(?:antibiotics?|antimicrobial\s+peptides?|beta-lactams?|aminoglycosides?|fluoroquinolones?)\b', re.I)),
            ("disinfectant/biocide/antiseptic", re.compile(r'\b(?:disinfectants?|biocides?|antiseptics?|chlorhexidine|benzalkonium|quaternary\s+ammonium|triclosan|bleach|hypochlorite)\b', re.I)),
        ],
    ),
    (
        "experimental organism / model system",
        [
            ("mouse / murine model", re.compile(r'\b(?:mice|mouse|murine|c57bl/?6|balb/?c)\b', re.I)),
            ("human clinical / patient / explant", re.compile(r'\b(?:patients?|human\s+(?:tonsil\w*|tissue\w*|biops\w*|clinical|volunteer\w*|cohort\w*|explants?)|tonsillar\s+explants?)\b', re.I)),
            ("invertebrate / amoeba / nematode / insect host", re.compile(r'\b(?:amoeba[e]?|acanthamoeba|dictyostelium|caenorhabditis|c\.\s*elegans|drosophila|galleria)\b', re.I)),
        ],
    ),
]


def _csl_to_cr_like(rec):
    """Convert an embedded CSL-JSON record into a Crossref-compatible dict when live lookup is unavailable or skipped."""
    yr = int(rec["year"]) if str(rec.get("year", "")).isdigit() else None
    t_val = rec.get("title") or ""
    ct_val = rec.get("container-title") or rec.get("journal") or ""
    sct_val = rec.get("container-title-short") or rec.get("journalAbbreviation") or ""
    return {
        "DOI": rec.get("doi") or "",
        "title": [t_val] if t_val else [],
        "container-title": [ct_val] if isinstance(ct_val, str) and ct_val else (ct_val if isinstance(ct_val, list) else []),
        "short-container-title": [sct_val] if isinstance(sct_val, str) and sct_val else (sct_val if isinstance(sct_val, list) else []),
        "author": [{"family": rec.get("author_family", "")}] if rec.get("author_family") else (rec.get("author") or []),
        "issued": {"date-parts": [[yr]]} if yr else {},
        "abstract": rec.get("abstract") or "",
        "type": rec.get("type") or "",
        "_lookup_mode": "csl",
    }


def _effective_functional_polarity(text):
    """Determine the effective wild-type functional polarity ('pos', 'neg', or None) of a sentence/clause.
    Normalizes loss-of-function (mutant/deletion/knockout/inactivation) phenotypes:
      - LOF subject + negative/defect outcome (and not 'no effect/dispensable') => wild-type factor is required/positive ('pos')
      - LOF subject + positive/increased outcome => wild-type factor is inhibitory/repressive ('neg')
    """
    m_pos = _POS_DIR_RE.search(text)
    m_neg = _NEG_DIR_RE.search(text)
    has_pos = bool(m_pos)
    has_neg = bool(m_neg)
    if has_pos == has_neg:
        return None
    has_no_eff = bool(_NO_EFFECT_RE.search(text))
    m_lof = _LOF_SUBJECT_RE.search(text)
    if m_lof and not has_no_eff:
        verb_idx = m_pos.start() if m_pos else m_neg.start()
        prefix_before_lof = text[max(0, m_lof.start() - 25):m_lof.start()]
        is_rescued_or_obj = bool(re.search(r'\b(?:prevent\w*|inhibit\w*|rescu\w*|complement\w*|restor\w*|suppress\w*)\s+$', prefix_before_lof, re.I))
        if not is_rescued_or_obj and (m_lof.start() < verb_idx or re.search(r'\b(?:in|by|upon|after|following)\s+$', prefix_before_lof, re.I)):
            return "pos" if has_neg else "neg"
    return "pos" if has_pos else "neg"


def _check_directional_polarity_conflict(clause_txt, abs_txt, cl_spec):
    """Return a list of abstract sentences that share >=1 specific stem with `clause_txt` AND invert effective functional polarity."""
    if not abs_txt or not cl_spec:
        return []
    cl_pol = _effective_functional_polarity(clause_txt)
    if not cl_pol:
        return []
    conflicts = []
    for a_sent in re.split(r'(?<=[.?!])\s+', abs_txt):
        a_sent = a_sent.strip()
        if len(a_sent) < 25:
            continue
        a_kw = extract_keywords(a_sent)
        shared_spec = cl_spec & a_kw
        if not shared_spec:
            continue
        a_pol = _effective_functional_polarity(a_sent)
        if not a_pol or a_pol == cl_pol:
            continue
        if cl_pol == "pos" and a_pol == "neg":
            conflicts.append((sorted(shared_spec), "citing clause is positive/activating/essential, whereas abstract sentence indicates negative/inhibitory/dispensable role", a_sent[:320]))
        elif cl_pol == "neg" and a_pol == "pos":
            conflicts.append((sorted(shared_spec), "citing clause is negative/inhibitory/dispensable, whereas abstract sentence indicates positive/activating/essential role", a_sent[:320]))
    return conflicts


def _check_context_bucket_mismatch(clause_txt, ref_title_and_abs):
    """Check whether the citing clause asserts a specific cell type, compartment, or agent class that is absent from
    the cited reference's title+abstract while a contrasting bucket in the same category IS present.
    """
    if not ref_title_and_abs or len(ref_title_and_abs.split()) < 35:
        return []
    mismatches = []
    for group_name, buckets in _CONTEXT_BUCKETS:
        clause_hits = [b_name for b_name, b_re in buckets if b_re.search(clause_txt)]
        if len(clause_hits) != 1:
            continue
        claimed_bucket = clause_hits[0]
        ref_hits = [b_name for b_name, b_re in buckets if b_re.search(ref_title_and_abs)]
        if ref_hits and claimed_bucket not in ref_hits:
            mismatches.append(
                f"{group_name}: citing clause specifies '{claimed_bucket}', whereas cited reference title/abstract only mentions '{', '.join(ref_hits)}'"
            )
    return mismatches


def _extract_numbered_paralogs(text):
    """Extract (base_stem_lower, number_or_suffix_lower, full_token) for numbered biological systems/isoforms/paralogs
    such as H2-T6SS, H3-T6SS, T6SS-1, Rab5a, MMP-9, IL-1b, TLR4, Caspase-3.
    """
    out = []
    # Pattern 1: PrefixLetter+Digit-System (e.g. H1-T6SS, H2-T6SS, H3-T6SS)
    for m in re.finditer(r'\b([A-Za-z]{1,4})(\d)-([A-Za-z]{2,8}\d*)\b', text):
        stem = f"{m.group(1).lower()}*-{m.group(3).lower()}"
        out.append((stem, m.group(2).lower(), m.group(0)))
    # Pattern 2: System-Digit or Gene+Digit (e.g. T6SS-1, T6SS-2, MMP-2, MMP-9, TLR2, TLR4, Caspase-3)
    for m in re.finditer(r'\b([A-Za-z]{3,10})-?(\d{1,2}[a-z]?)\b', text):
        base = m.group(1).lower()
        num = m.group(2).lower()
        if base in ('fig', 'figure', 'figs', 'table', 'tables', 'video', 'movie', 'page', 'step', 'line', 'part', 'type', 'group', 'class', 'phase', 'stage', 'grade', 'level', 'day', 'week', 'month', 'year', 'fold', 'log', 'top', 'sec', 'min'):
            continue
        out.append((base, num, m.group(0)))
    return out


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)

    path = sys.argv[1]
    email = opt("--email", None)
    offline = "--offline" in sys.argv
    timeout = float(opt("--timeout", "8"))
    refs_filter_str = opt("--refs", None)
    digest_out_arg = opt("--digest-out", None)
    default_cache = None
    for cand_c in ("scratch_audit/webcheck_cache.json", "webcheck_cache.json"):
        if os.path.isfile(cand_c):
            default_cache = cand_c
            break
    if not default_cache and os.path.isdir("scratch_audit"):
        default_cache = "scratch_audit/webcheck_cache.json"
    cache_path = opt("--cache", default_cache)
    cache_data = {}
    if cache_path and os.path.isfile(cache_path):
        try:
            cache_data = json.load(open(cache_path, encoding="utf-8"))
        except Exception:
            cache_data = {}

    lines = open(path, encoding="utf-8").read().splitlines()
    ref_start, ref_end, refs, ref_ptags, is_full_ms, is_author_year, is_supp_ref, ref_ranges = parse_refs_file_or_manuscript(lines)

    if not refs:
        sys.exit("No references found in input file.")

    def ref_label(n):
        return f"S{n}" if is_supp_ref else str(n)

    selected_nums = sorted(refs.keys())
    if refs_filter_str:
        wanted = _parse_num_expr(refs_filter_str, max(refs.keys()))
        selected_nums = [n for n in selected_nums if n in wanted]

    print("== 1. LOCAL REFERENCE METADATA COMPLETENESS ==")
    parsed_map = {}
    local_issues = 0
    refs_with_initials = sum(
        1 for n in selected_nums
        if re.search(r'^\s*(?:\[[sS]?\d+\]|\([sS]?\d+\)|[sS]?\d+[.)\t])?\s*[^.]{2,60}\b[A-Z]\.', refs[n])
    )
    expects_initials = (len(selected_nums) >= 5 and refs_with_initials >= len(selected_nums) * 0.8)

    for n in selected_nums:
        raw = refs[n]
        p = parse_single_ref_fields(raw)
        parsed_map[n] = p
        missing = []
        if not p["first_author"]:
            missing.append("first author")
        if not p["year"]:
            missing.append("4-digit year")
        if len(p["title_guess"]) < 10:
            missing.append("article/book title")
        if expects_initials:
            body_no_num = re.sub(r'^\s*(?:\[[sS]?\d+\]|\([sS]?\d+\)|[sS]?\d+[.)\t])\s*', '', raw)
            if re.match(r"^[A-Za-z'\u2019\-]+\s+et\s+al\.?", body_no_num) and not re.match(r"^[A-Za-z'\u2019\-]+,\s*[A-Z]", body_no_num):
                missing.append("first-author initials before 'et al.'")
        if missing:
            local_issues += 1
            print(f"  !! Ref [{ref_label(n)}] ({ref_ptags.get(n, '')}): Missing or unparseable {', '.join(missing)}")
            print(f"     {raw}")
    if local_issues == 0:
        print(f"  All {len(selected_nums)} inspected reference(s) contain author, year, and title segments.")

    csl_map = _discover_and_load_csl_records(path, lines, parsed_map, refs)
    if csl_map:
        abs_cnt = sum(1 for r in csl_map.values() if r.get("abstract"))
        doi_cnt = sum(1 for r in csl_map.values() if r.get("doi"))
        print(f"  [EMBEDDED CSL-JSON METADATA]: Matched {len(csl_map)}/{len(refs)} references from document field codes ({doi_cnt} with DOI, {abs_cnt} with full abstract).")
        for n, rec in csl_map.items():
            if n in parsed_map and not parsed_map[n].get("doi") and rec.get("doi"):
                parsed_map[n]["doi"] = rec["doi"].strip().rstrip(".,;)")
                parsed_map[n]["doi_source"] = "csl"

    excluded_ref_idxs = set()
    for rs, re_idx in ref_ranges:
        excluded_ref_idxs.update(range(rs, re_idx))
    non_ref_lines = [
        l for idx, l in enumerate(lines)
        if idx not in excluded_ref_idxs and not l.startswith("# MANUSCRIPT-AUDIT EXTRACT")
    ]

    # Section 1B: Scan non-reference body text for raw inline DOIs (e.g. "10.1038/s41592-019-0638-x" left in Methods/Results)
    if is_full_ms:
        ref_dois_map = {
            (parsed_map[n].get("doi") or "").lower(): n
            for n in selected_nums
            if parsed_map[n].get("doi")
        }
        inline_doi_hits = []
        for line in non_ref_lines:
            ptag, clean = strip_ptag(line)
            if not clean.strip():
                continue
            for m_id in re.finditer(r'\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)', clean):
                d_str = m_id.group(1).rstrip('.,;)')
                inline_doi_hits.append((ptag or "body", d_str, clean[:160]))
        if inline_doi_hits:
            print("\n== 1B. INLINE BODY-TEXT DOI RESOLUTION ==")
            for loc_tag, d_str, ctx_snip in inline_doi_hits:
                in_bib_num = ref_dois_map.get(d_str.lower())
                bib_status = f"matches Ref [{ref_label(in_bib_num)}] ({ref_ptags.get(in_bib_num, '')})" if in_bib_num else "NOT IN REFERENCES LIST"
                resolved_desc = "unresolved (offline/network unavailable — DO NOT guess author names!)"
                if in_bib_num:
                    resolved_desc = refs[in_bib_num]
                elif not offline:
                    tmp_p = {"doi": d_str, "doi_source": "manuscript", "title_guess": "", "year": None, "venue_guess": "", "first_author": ""}
                    it_d, _ = query_crossref(tmp_p, d_str, email=email, timeout=timeout)
                    if isinstance(it_d, dict) and (it_d.get("title") or it_d.get("author")):
                        a_list = it_d.get("author") or []
                        fa = a_list[0].get("family", "Unknown") if a_list else "Unknown"
                        yr_d = extract_cr_year(it_d) or "n/a"
                        t_d = (it_d.get("title") or [""])[0]
                        j_d = ((it_d.get("container-title") or it_d.get("short-container-title") or [""])[0])
                        resolved_desc = f"{fa} et al. ({yr_d}) \"{t_d}\", {j_d}"
                print(
                    f"  !! [INLINE BODY DOI DETECTED] {loc_tag} contains raw DOI '{d_str}' ({bib_status}) -> "
                    f"Resolved metadata: {resolved_desc}"
                )

    print("\n== 2. LIVE CROSSREF & PUBMED/EUROPEPMC BIBLIOGRAPHIC + ABSTRACT VERIFICATION ==")
    preprint_re = re.compile(r'\b(?:biorxiv|medrxiv|arxiv|chemrxiv|research\s+square|ssrn|preprint|10\.1101/(?:20\d{2}\.\d{2}\.\d{2}\.\d+|\d{5,})\b|10\.64898/|10\.21203/)', re.I)
    net_failed = False
    consec_net_failures = 0
    verified = 0
    flagged = 0
    pubmed_abs_fetched = 0
    cache_dirty = False
    cr_items_map = {}
    pubmed_abs_map = {}
    if offline and not cache_data and not csl_map:
        print("  [WEB VERIFICATION: SKIPPED (--offline flag supplied)]")
    else:
        for idx, n in enumerate(selected_nums):
            raw = refs[n]
            p = parsed_map[n]
            ck_primary = f"cr:{p['doi'] or raw[:160]}"
            ck_alt = f"cr:{raw[:160]}"
            csl_rec = csl_map.get(n)
            has_complete_csl = bool(
                csl_rec
                and csl_rec.get("abstract")
                and csl_rec.get("title")
                and csl_rec.get("doi")
                and not preprint_re.search(raw)
            )
            if ck_primary in cache_data:
                item, err = cache_data[ck_primary], None
            elif ck_alt in cache_data:
                item, err = cache_data[ck_alt], None
            elif has_complete_csl and (offline or net_failed):
                item, err = _csl_to_cr_like(csl_rec), None
            elif offline or net_failed:
                if csl_rec and (csl_rec.get("title") or csl_rec.get("doi")):
                    item, err = _csl_to_cr_like(csl_rec), None
                else:
                    continue
            else:
                item, err = query_crossref(p, raw, email=email, timeout=timeout)
                if not err and item is not None:
                    consec_net_failures = 0
                    cache_data[ck_primary] = item
                    if cache_path:
                        cache_dirty = True
                elif err and csl_rec and (csl_rec.get("title") or csl_rec.get("doi")):
                    item, err = _csl_to_cr_like(csl_rec), None
                time.sleep(0.08)
            if err:
                consec_net_failures += 1
                if consec_net_failures >= 3 and not net_failed:
                    print(f"  [WEB VERIFICATION: PAUSED after {consec_net_failures} consecutive network errors ({err})]")
                    print("  Continuing with cached/embedded CSL-JSON reference checks only.")
                    net_failed = True
                continue
            if item is None:
                flagged += 1
                print(f"  ? Ref [{ref_label(n)}] ({ref_ptags.get(n, '')}): No Crossref result returned — verify manually:")
                print(f"    {raw}")
                continue
            cr_items_map[n] = item
            verified += 1
            issues = compare_ref_with_crossref(n, raw, p, item)
            if issues:
                flagged += 1
                print(f"  !! Ref [{ref_label(n)}] ({ref_ptags.get(n, '')}): {raw}")
                for iss in issues:
                    print(f"     - {iss}")

            has_csl_abs = bool((csl_map.get(n) or {}).get("abstract"))
            if not has_csl_abs:
                ck_abs = f"abs:{p.get('doi') or (item.get('DOI') if isinstance(item, dict) else '') or raw[:160]}"
                if ck_abs in cache_data and isinstance(cache_data[ck_abs], dict):
                    abs_info = cache_data[ck_abs]
                elif isinstance(item, dict) and item.get("abstract") and len(str(item.get("abstract"))) >= 40:
                    clean_a = re.sub(r"<[^>]+>", " ", str(item.get("abstract")))
                    clean_a = re.sub(r"\s+", " ", clean_a).strip()
                    abs_info = {"abstract": clean_a, "source": "Crossref/EuropePMC", "is_review": False, "pmid": ""}
                elif not offline and not net_failed:
                    abs_info = fetch_pubmed_or_epmc_abstract(p, raw, cr_item=item, timeout=min(timeout, 5.0))
                    if abs_info is not None:
                        cache_data[ck_abs] = abs_info
                        cache_dirty = True
                    time.sleep(0.08)
                else:
                    abs_info = None
                if isinstance(abs_info, dict) and abs_info.get("abstract"):
                    pubmed_abs_map[n] = abs_info
                    pubmed_abs_fetched += 1

        if cache_dirty and cache_path:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
                json.dump(cache_data, open(cache_path, "w", encoding="utf-8"), indent=2)
            except Exception:
                pass
        if verified > 0 or not net_failed:
            print(
                f"  Crossref + PubMed check summary: {verified}/{len(selected_nums)} resolved, "
                f"{pubmed_abs_fetched} additional PubMed/EuropePMC abstract(s) retrieved, {flagged} with notes/discrepancies."
            )

    for n in selected_nums:
        if preprint_re.search(refs[n]):
            print(f"  [PREPRINT NOTICE] Ref [{ref_label(n)}] ({ref_ptags.get(n, '')}) cites a preprint ('{refs[n]}') — verify whether a peer-reviewed journal Version of Record has since been published.")

    if is_full_ms:
        print("\n== 2B. REPOSITORY ACCESSION & DATASET VERIFICATION ==")
        acc_pat = re.compile(r"\b(GSE\d{4,8}|GSM\d{4,8}|GDS\d{3,8}|PRJNA\d{4,8}|PRJEB\d{4,8}|PXD\d{5,8}|E-MTAB-\d{3,8}|EMD-\d{4,6})\b")
        bare_geo_pat = re.compile(
            r"\b(GEO|Gene\s+Expression\s+Omnibus)\b[^.]{0,55}?\b(?:accession(?:\s+number)?|number|id|under|:)\s+(\d{5,8})\b",
            re.I,
        )
        found_accs = []
        for line in non_ref_lines:
            ptag, clean = strip_ptag(line)
            loc = ptag or "body"
            for m_a in acc_pat.finditer(clean):
                found_accs.append((loc, m_a.group(1), False))
            for m_b in bare_geo_pat.finditer(clean):
                num = m_b.group(2)
                print(f"  !! {loc}: Bare numeric GEO accession '{num}' is missing its official prefix (likely 'GSE{num}')!")
                found_accs.append((loc, f"GSE{num}", True))
        if not found_accs:
            print("  No repository accession codes detected in manuscript text.")
        else:
            seen_acc = set()
            for loc, acc, was_bare in found_accs:
                if acc in seen_acc:
                    continue
                seen_acc.add(acc)
                if acc.startswith("GSE") and not offline and not net_failed:
                    ck = f"geo:{acc}"
                    if ck in cache_data:
                        g_sum, g_err = cache_data[ck], None
                    else:
                        g_sum, g_err = query_ncbi_geo(acc, timeout=timeout)
                        if not g_err and cache_path:
                            cache_data[ck] = g_sum
                            try:
                                json.dump(cache_data, open(cache_path, "w", encoding="utf-8"), indent=2)
                            except Exception:
                                pass
                    if g_sum:
                        print(f"  [VERIFIED GEO] {loc} -> {g_sum}")
                    elif not g_err:
                        print(f"  !! {loc}: GEO accession '{acc}' returned 0 records in NCBI GDS — verify accession number!")
                    else:
                        print(f"  - {loc}: Accession '{acc}' detected (live NCBI lookup skipped: {g_err})")
                else:
                    print(f"  - {loc}: Accession '{acc}' detected.")

    if is_full_ms:
        print("\n== 3. SENTENCE-TO-REFERENCE TOPICAL & SEMANTIC VERIFICATION QUEUE ==")
        print("  NOTE: High-confidence semantic alerts (`!! [DIRECTIONAL / POLARITY CONFLICT]`, `!! [EXPERIMENTAL CONTEXT MISMATCH]`,")
        print("        `!! [NUMBERED PARALOG MISMATCH]`) should be inspected first; low-lexical-overlap `?` items are an informational reading queue.")
        body_text = "\n".join(non_ref_lines)
        max_ref = max(refs.keys())
        recurring_tokens = build_recurring_alnum_tokens(body_text)
        if is_author_year:
            paren_cites = set()
            use_sup = False
        else:
            paren_cites = extract_numeric_callouts(body_text, max_ref, allow_superscript=False, allow_s_prefix=is_supp_ref)
            use_sup = (len(paren_cites) < len(refs) * 0.5) if not is_supp_ref else False

        ay_exact = {}
        ay_base = {}
        if is_author_year:
            for rnum, rtxt in refs.items():
                _, all_snames, yr, base_yr = _extract_all_ref_surnames(rtxt)
                if all_snames and yr:
                    for sk in all_snames:
                        if rnum not in ay_exact.setdefault((sk, yr), []):
                            ay_exact[(sk, yr)].append(rnum)
                        if rnum not in ay_base.setdefault((sk, base_yr), []):
                            ay_base[(sk, base_yr)].append(rnum)

        from collections import Counter as _Counter
        title_kw = {}
        abs_kw = {}
        ref_abs_text = {}
        ref_abs_source = {}
        ref_is_review = {}
        ref_full_text_low = {}
        ref_paralogs = {}
        stem_doc_freq = _Counter()
        review_venue_re = re.compile(
            r'\b(?:trends\s+in|nature\s+reviews?|annual\s+review|current\s+opinion|fems\s+microbiol\w*\s+rev|'
            r'microbiol\w*\s+mol\w*\s+biol\w*\s+rev|clin\w*\s+microbiol\w*\s+rev|physiol\w*\s+rev|chem\w*\s+rev|'
            r'pharmacol\w*\s+rev|immunol\w*\s+rev|biol\w*\s+rev|crit\w*\s+rev)\b',
            re.I,
        )
        for n in refs:
            csl_rec = csl_map.get(n) or {}
            pm_rec = pubmed_abs_map.get(n) or {}
            t_str = f"{refs[n]} {csl_rec.get('title', '')}"
            if csl_rec.get("abstract"):
                a_str = csl_rec.get("abstract") or ""
                a_src = "CSL-JSON"
            elif pm_rec.get("abstract"):
                a_str = pm_rec.get("abstract") or ""
                a_src = pm_rec.get("source") or "PubMed/EuropePMC"
            else:
                a_str = ""
                a_src = ""
            ref_abs_text[n] = a_str
            ref_abs_source[n] = a_src
            ref_is_review[n] = bool(
                pm_rec.get("is_review")
                or review_venue_re.search(t_str)
                or re.search(r'\b(?:a\s+review|review\s+of|overview\s+of)\b', t_str, re.I)
            )
            tk = extract_keywords(t_str)
            ak = extract_keywords(a_str)
            title_kw[n] = tk
            abs_kw[n] = ak
            full_comb = (t_str + " " + a_str)
            ref_full_text_low[n] = full_comb.lower()
            ref_paralogs[n] = _extract_numbered_paralogs(full_comb)
            for st in tk:
                stem_doc_freq[st] += 1

        bg_threshold = max(4, int(len(refs) * 0.20))
        corpus_bg_stems = {st for st, df in stem_doc_freq.items() if df >= bg_threshold}
        primary_claim_re = re.compile(
            r'\b(?:first\s+(?:discovered|described|reported|identified|demonstrated|isolated|shown|observed)|'
            r'originally\s+(?:isolated|described|constructed|identified|reported)|'
            r'was\s+constructed\s+(?:by|in)|plasmid\s+from|strain\s+from|in\s+18\d{2}|in\s+19[0-6]\d)\b',
            re.I,
        )

        queue_count = 0
        digest_lines = [
            "# CITATION-BY-CITATION VERIFICATION DIGEST (SENTENCE -> FULL REFERENCE + EMBEDDED/PUBMED ABSTRACT)",
            f"# Corpus-wide background stems auto-filtered (DF >= {bg_threshold}/{len(refs)} refs): {sorted(corpus_bg_stems)[:20]}",
            "",
        ]
        affil_re = re.compile(r'\b(?:department\s+of|university\s+of|institute\s+of|faculty\s+of|school\s+of|hospital|cedex|street|avenue|electronic\s+address|corresponding\s+author)\b|@', re.I)

        for idx_ln, line in enumerate(non_ref_lines):
            ptag, clean = strip_ptag(line)
            if not clean.strip():
                continue
            if idx_ln < 10 and affil_re.search(clean):
                continue
            sents = re.split(r'(?<=[.?!])\s+(?=[A-Z0-9(\["\'])', clean)
            prev_sent = ""
            for sent in sents:
                if is_author_year:
                    s_calls, _ = extract_author_year_callouts(sent)
                    scites_set = set()
                    for sname, yr, _ in s_calls:
                        for c in (ay_exact.get((sname, yr)) or ay_base.get((sname, yr[:4]), [])):
                            scites_set.add(c)
                    scites = sorted(scites_set)
                else:
                    scites = sorted(
                        extract_numeric_callouts(
                            sent, max_ref, allow_superscript=use_sup, recurring_tokens=recurring_tokens, allow_s_prefix=is_supp_ref
                        )
                    )
                if not scites:
                    prev_sent = sent
                    continue

                loc_str = f"{ptag} " if ptag else ""
                digest_lines.append(f"=== {loc_str}{sent.strip()} ===")
                skw = extract_keywords(sent)
                spec_skw = skw - corpus_bg_stems

                # Include previous sentence in 2-sentence window when current sentence uses anaphora ("This system", "These proteins", "It", "However,")
                anaphora_window = (prev_sent + " " + sent) if prev_sent and re.search(r'\b(?:this|these|that|those|such|it|they|its|their)\b', sent, re.I) else sent
                window_paralogs = _extract_numbered_paralogs(anaphora_window)

                subclauses = re.split(r';\s+|,\s+(?:whereas|while|but|and|or|possibly|likely|thereby|suggesting|leading\s+to|resulting\s+in)\s+', sent)
                cite_to_clause = {}
                if len(subclauses) > 1:
                    for cl in subclauses:
                        if is_author_year:
                            cl_calls, _ = extract_author_year_callouts(cl)
                            for sname, yr, _ in cl_calls:
                                for cc in (ay_exact.get((sname, yr)) or ay_base.get((sname, yr[:4]), [])):
                                    cite_to_clause[cc] = cl
                        else:
                            cl_cites = extract_numeric_callouts(cl, max_ref, allow_superscript=use_sup, recurring_tokens=recurring_tokens, allow_s_prefix=is_supp_ref)
                            for cc in cl_cites:
                                cite_to_clause[cc] = cl

                flagged_in_sent = []
                for c in scites:
                    if c not in refs:
                        continue
                    clause_for_c = cite_to_clause.get(c, sent)
                    cl_kw = extract_keywords(clause_for_c)
                    cl_spec = (cl_kw - corpus_bg_stems) or spec_skw

                    tk_spec = title_kw[c] - corpus_bg_stems
                    ak_spec = abs_kw[c] - corpus_bg_stems
                    title_shared = cl_spec & tk_spec
                    abs_shared = cl_spec & ak_spec
                    any_shared = skw & (title_kw[c] | abs_kw[c])

                    cl_entities = _extract_specific_entities(clause_for_c, cited_nums=scites, recurring_tokens=recurring_tokens)
                    missing_entities = [
                        ent for ent in sorted(cl_entities)
                        if ent not in ref_full_text_low[c] and ent[:4] not in ref_full_text_low[c]
                    ]

                    abs_txt = ref_abs_text.get(c) or ""
                    abs_src = ref_abs_source.get(c) or ""

                    # 3A. Sentence-scoped directional / polarity inversion check
                    polarity_conflicts = _check_directional_polarity_conflict(clause_for_c, abs_txt, cl_spec)

                    # 3B. Experimental context / cell-type / compartment / agent / organism bucket mismatch check
                    ctx_mismatches = _check_context_bucket_mismatch(clause_for_c, ref_full_text_low[c]) if (len(scites) <= 2 or (len(scites) <= 6 and not title_shared)) else []

                    # 3C. 2-sentence window & sentence-level numbered-paralog / isoform mismatch check
                    paralog_mismatches = []
                    if window_paralogs and ref_paralogs.get(c) and len(scites) <= 2:
                        r_p_map = {}
                        for r_stem, r_num, r_tok in ref_paralogs[c]:
                            r_p_map.setdefault(r_stem, set()).add((r_num, r_tok))
                        other_c_paralogs = set()
                        for c_other in scites:
                            if c_other != c and c_other in ref_paralogs:
                                for o_stem, o_num, _ in ref_paralogs[c_other]:
                                    other_c_paralogs.add((o_stem, o_num))
                        for w_stem, w_num, w_tok in window_paralogs:
                            if w_stem in r_p_map:
                                r_nums = {rn for rn, _ in r_p_map[w_stem]}
                                if w_num not in r_nums:
                                    if (w_stem, w_num) in other_c_paralogs and any(ws == w_stem and wn in r_nums for ws, wn, _ in window_paralogs):
                                        continue
                                    r_toks = sorted({rt for _, rt in r_p_map[w_stem]})
                                    paralog_mismatches.append(f"text window specifies '{w_tok}', whereas Ref [{ref_label(c)}] title/abstract only mentions {r_toks}")
                    clause_paralogs = _extract_numbered_paralogs(clause_for_c)
                    if not paralog_mismatches and clause_paralogs and abs_txt and len(scites) <= 2:
                        for a_sent in re.split(r'(?<=[.?!])\s+', abs_txt):
                            a_sent_low = a_sent.lower()
                            shared_ents = [e for e in cl_entities if e in a_sent_low and not any(e == pt[2].lower() for pt in clause_paralogs)]
                            if not shared_ents:
                                continue
                            a_sent_paralogs = _extract_numbered_paralogs(a_sent)
                            if not a_sent_paralogs:
                                continue
                            a_p_map = {}
                            for as_stem, as_num, as_tok in a_sent_paralogs:
                                a_p_map.setdefault(as_stem, set()).add((as_num, as_tok))
                            for cp_stem, cp_num, cp_tok in clause_paralogs:
                                if cp_stem in a_p_map:
                                    as_nums = {an for an, _ in a_p_map[cp_stem]}
                                    if cp_num not in as_nums:
                                        as_toks = sorted({at for _, at in a_p_map[cp_stem]})
                                        paralog_mismatches.append(
                                            f"citing clause pairs {shared_ents} with '{cp_tok}', whereas matching abstract sentence in Ref [{ref_label(c)}] specifies {as_toks}: \"{a_sent.strip()[:220]}\""
                                        )

                    is_primary_to_review = bool(
                        len(scites) == 1
                        and ref_is_review.get(c)
                        and primary_claim_re.search(clause_for_c)
                        and (parsed_map.get(c, {}).get("year") or 2020) >= 2000
                    )

                    # Record FULL untruncated reference and FULL untruncated abstract in digest
                    digest_lines.append(f"  -> [{ref_label(c)}] ({ref_ptags.get(c, '')}) {refs[c]}")
                    if abs_txt:
                        digest_lines.append(f"     Abstract [{abs_src}]: {abs_txt}")
                    for shared_st, pol_desc, pol_sent in polarity_conflicts[:1]:
                        digest_lines.append(f"     !! [DIRECTIONAL / POLARITY CONFLICT on {shared_st}]: {pol_desc} | Abstract sentence: \"{pol_sent}\"")
                    for cm in ctx_mismatches:
                        digest_lines.append(f"     !! [EXPERIMENTAL CONTEXT MISMATCH]: {cm}")
                    for pm in paralog_mismatches:
                        digest_lines.append(f"     !! [NUMBERED PARALOG MISMATCH]: {pm}")
                    if missing_entities:
                        digest_lines.append(f"     [CLAUSE IDENTIFIER CHECK]: Citing clause mentions {missing_entities}, not found in Ref [{ref_label(c)}] title/abstract.")
                    if is_primary_to_review:
                        digest_lines.append(f"     [PRIMARY CLAIM -> REVIEW ARTICLE CHECK]: Clause attributes a primary/historical discovery or construct to Ref [{ref_label(c)}], which appears to be a secondary Review article.")

                    reasons = []
                    is_high_conf_semantic = False
                    if polarity_conflicts:
                        is_high_conf_semantic = True
                        sh_st, p_desc, p_sent = polarity_conflicts[0]
                        reasons.append(f"!! DIRECTIONAL / POLARITY CONFLICT on {sh_st}: {p_desc} -> \"{p_sent}\"")
                    if ctx_mismatches:
                        is_high_conf_semantic = True
                        reasons.append(f"!! EXPERIMENTAL CONTEXT MISMATCH: {'; '.join(ctx_mismatches)}")
                    if paralog_mismatches:
                        is_high_conf_semantic = True
                        reasons.append(f"!! NUMBERED PARALOG MISMATCH: {'; '.join(paralog_mismatches)}")
                    if is_primary_to_review:
                        reasons.append("primary/historical discovery or construct attributed to a secondary Review article")
                    if not is_high_conf_semantic:
                        if len(skw) >= 3 and not any_shared:
                            reasons.append("0 shared keyword stems with title/abstract")
                        elif len(cl_spec) >= 2 and not title_shared and len(abs_shared) <= 1:
                            reasons.append(f"0 non-background title stems & low specific abstract overlap ({sorted(abs_shared)})")
                        if missing_entities and len(scites) <= 3 and not title_shared:
                            reasons.append(f"clause identifier(s) {missing_entities} absent from ref title/abstract")

                    if reasons:
                        flagged_in_sent.append((c, is_high_conf_semantic, "; ".join(reasons), abs_txt))

                prev_sent = sent
                digest_lines.append("")
                if flagged_in_sent:
                    queue_count += 1
                    has_bang = any(hc for _, hc, _, _ in flagged_in_sent)
                    hdr_tag = "!! [HIGH-PRIORITY CLAIM-VS-ABSTRACT ALERT]" if has_bang else "[REVIEW QUEUE]"
                    print(f"\n  {hdr_tag} {loc_str}{sent.strip()}")
                    for c, hc, r_str, abs_txt in flagged_in_sent:
                        bullet = "!!" if hc else "?"
                        print(f"    {bullet} [{ref_label(c)}] ({ref_ptags.get(c, '')}) ({r_str}): {refs[c]}")
                        if abs_txt:
                            print(f"      Abstract snippet: {abs_txt[:320]}{'...' if len(abs_txt) > 320 else ''}")

        # Determine output digest path (--digest-out overrides; otherwise per-input-file in scratch_audit)
        if digest_out_arg:
            final_digest_path = digest_out_arg
        elif os.path.isdir("scratch_audit"):
            in_bn = os.path.basename(path).lower()
            if in_bn == "manuscript_indexed.txt":
                final_digest_path = "scratch_audit/citation_verification_digest.txt"
            else:
                stem_d = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(os.path.basename(path))[0])
                final_digest_path = f"scratch_audit/{stem_d}_citation_digest.txt"
        else:
            final_digest_path = None

        if final_digest_path:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(final_digest_path)), exist_ok=True)
                with open(final_digest_path, "w", encoding="utf-8") as df:
                    df.write("\n".join(digest_lines) + "\n")
                print(f"\n  [DIGEST SAVED]: Full sentence-to-reference + abstract verification digest written to {final_digest_path} ({len(digest_lines)} lines).")
            except Exception:
                pass
        if queue_count == 0:
            print("  [REVIEW QUEUE (0 items)] All citing sentences share specific keyword stems with their cited references.")


if __name__ == "__main__":
    main()
