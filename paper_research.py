"""
Paper Citation Research Tool
=============================
Interactive web app. Input a CSV of DOIs; get paper metadata, citation counts,
citing papers, and journal metrics.

Primary API:  OpenAlex  (free, no key, no proxy needed from your network)
Fallback:     CrossRef  (free, no key)

Usage:
    streamlit run paper_research.py
    python paper_research.py --cli [csv_file]
"""

import time
import csv
import io
import os
import zipfile
from collections import Counter
from typing import Optional
from urllib.parse import quote

import requests
import pandas as pd

# ---------------------------------------------------------------------------
# API base URLs
# ---------------------------------------------------------------------------
OPENALEX = "https://api.openalex.org"
CROSSREF = "https://api.crossref.org/works"

DELAY = 0.3  # seconds between API calls (OpenAlex is generous: 100k/day)

# ---------------------------------------------------------------------------
# Session (picks up HTTP_PROXY / HTTPS_PROXY env vars automatically)
# ---------------------------------------------------------------------------
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "PaperResearchTool/1.0 (mailto:research@example.com)"})


# ===========================================================================
#  CSV parsing
# ===========================================================================

def parse_doi_csv(content: str) -> list[str]:
    """Parse CSV content into a list of DOIs.

    Accepts tab-separated (index<TAB>doi), comma-separated, or one DOI per line.
    """
    dois = []
    first_line = content.strip().split("\n")[0]
    delimiter = "\t" if "\t" in first_line else ","

    reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    for row in reader:
        if not row:
            continue
        val = row[1].strip() if len(row) >= 2 else row[0].strip()
        val = val.strip('"').strip("'")
        if val and "10." in val and not val.lower().startswith("doi"):
            dois.append(val)
    return dois


# ===========================================================================
#  OpenAlex API  (primary)
# ===========================================================================

def _oa_get(url: str, params: dict = None, timeout: int = 30) -> Optional[dict]:
    """GET with retry on 429."""
    if params is None:
        params = {}
    try:
        resp = SESSION.get(url, params=params, timeout=timeout)
        if resp.status_code == 429:
            time.sleep(3)
            resp = SESSION.get(url, params=params, timeout=timeout)
        if resp.status_code != 200:
            return None
        return resp.json()
    except requests.RequestException:
        return None


def _encode_doi(doi: str) -> str:
    """URL-encode the DOI, handling the '/' separator."""
    return quote(doi, safe="")


def lookup_doi_openalex(doi: str) -> Optional[dict]:
    """Look up a paper by DOI on OpenAlex. Returns the 'work' object or None."""
    encoded = _encode_doi(doi)
    return _oa_get(f"{OPENALEX}/works/doi:{encoded}")


def fetch_citing_papers_openalex(work_id: str, max_cite: int = 200) -> list[dict]:
    """Fetch papers that cite the given OpenAlex work."""
    all_citing: list[dict] = []
    page = 1
    per_page = 200

    while len(all_citing) < max_cite:
        params = {
            "filter": f"cites:{work_id}",
            "per_page": str(min(per_page, max_cite - len(all_citing))),
            "page": str(page),
        }
        data = _oa_get(f"{OPENALEX}/works", params, timeout=30)
        if not data:
            break

        results = data.get("results", [])
        if not results:
            break

        all_citing.extend(results)

        if len(results) < per_page:
            break
        page += 1
        time.sleep(0.2)

    return all_citing


def fetch_journal_metrics_openalex(source_id: str) -> Optional[dict]:
    """Fetch journal-level metrics from an OpenAlex source ID."""
    if not source_id:
        return None
    data = _oa_get(source_id)
    if not data:
        return None
    stats = data.get("summary_stats") or {}
    counts = data.get("counts_by_year", [])
    return {
        "display_name": data.get("display_name", ""),
        "issn_l": data.get("issn_l", ""),
        "cited_by_count": data.get("cited_by_count", 0) or 0,
        "works_count": data.get("works_count", 0) or 0,
        "h_index": stats.get("h_index") or 0,
        "2yr_mean_citedness": stats.get("2yr_mean_citedness") or 0,
        "updated_date": data.get("updated_date", ""),
    }


def search_journal_openalex(journal_name: str) -> Optional[dict]:
    """Search for a journal by name and return its metrics."""
    params = {"search": journal_name, "per_page": 3}
    data = _oa_get(f"{OPENALEX}/sources", params)
    if not data:
        return None
    results = data.get("results", [])
    if not results:
        return None
    return fetch_journal_metrics_openalex(results[0]["id"])


# ===========================================================================
#  CrossRef API  (fallback for metadata when OpenAlex doesn't have it)
# ===========================================================================

def lookup_doi_crossref(doi: str) -> Optional[dict]:
    """Look up a paper by DOI on CrossRef."""
    encoded = _encode_doi(doi)
    try:
        resp = SESSION.get(f"{CROSSREF}/{encoded}", timeout=15)
        if resp.status_code != 200:
            return None
        data = resp.json()
        msg = data.get("message", {})
        authors_list = msg.get("author", [])
        authors = [
            {"name": f"{a.get('given','')} {a.get('family','')}".strip()}
            for a in authors_list
        ]
        return {
            "title": (msg.get("title") or ["Unknown"])[0],
            "authors": authors,
            "year": msg.get("published-print", {}).get("date-parts", [[None]])[0][0],
            "journal": (msg.get("container-title") or [""])[0],
            "publisher": msg.get("publisher", ""),
            "is_referenced_by_count": msg.get("is-referenced-by-count", 0),
            "source": "crossref",
        }
    except requests.RequestException:
        return None


# ===========================================================================
#  Data normalisation
# ===========================================================================

def _format_authors(authors: list, max_show: int = 5) -> str:
    if not authors:
        return ""
    # authors can be OpenAlex-style (dict with 'author'->'display_name')
    # or CrossRef-style (dict with 'name')
    names = []
    for a in authors[:max_show]:
        if isinstance(a, dict):
            name = a.get("display_name") or a.get("name") or ""
            if not name and "author" in a:
                name = a["author"].get("display_name", "")
            names.append(name)
        elif isinstance(a, str):
            names.append(a)
    result = ", ".join(n for n in names if n)
    if len(authors) > max_show:
        result += " et al."
    return result


def _get_journal_from_oa(work: dict) -> str:
    """Extract journal name from an OpenAlex work."""
    src = (work.get("primary_location") or {}).get("source") or {}
    return src.get("display_name", "")


def _get_source_id_from_oa(work: dict) -> str:
    """Extract source ID from an OpenAlex work."""
    src = (work.get("primary_location") or {}).get("source") or {}
    return src.get("id", "")


# ===========================================================================
#  Main research logic
# ===========================================================================

def research_one(doi: str) -> dict:
    """Look up a single DOI.  Returns a flat result dict."""
    base = {
        "doi": doi,
        "title": "",
        "authors": "",
        "year": "",
        "journal": "",
        "citation_count": 0,
        "source": "none",
        "source_id": "",
        "found": False,
    }

    # --- try OpenAlex first ---
    oa = lookup_doi_openalex(doi)
    if oa:
        # OpenAlex may return a "denormalized" author list
        authors_raw = []
        for entry in oa.get("authorships", []):
            author_obj = entry.get("author", {})
            if author_obj:
                authors_raw.append(author_obj)

        base["found"] = True
        base["source"] = "openalex"
        base["title"] = oa.get("title") or ""
        base["year"] = str(oa.get("publication_year") or "")
        base["citation_count"] = oa.get("cited_by_count") or 0
        base["authors"] = _format_authors(authors_raw)
        base["journal"] = _get_journal_from_oa(oa)
        base["source_id"] = _get_source_id_from_oa(oa)
        base["_oa_work_id"] = oa.get("id", "")
        return base

    # --- fallback: CrossRef ---
    cr = lookup_doi_crossref(doi)
    if cr:
        base["found"] = True
        base["source"] = "crossref"
        base["title"] = cr["title"]
        base["year"] = str(cr.get("year") or "")
        base["authors"] = _format_authors(cr.get("authors", []))
        base["journal"] = cr.get("journal", "")
        base["citation_count"] = cr.get("is_referenced_by_count", 0)
        base["source_id"] = ""
        base["_oa_work_id"] = ""
        return base

    return base


def research_all(dois: list[str], progress_fn=None) -> list[dict]:
    """Run lookup for all DOIs with optional progress callback."""
    results = []
    for i, doi in enumerate(dois):
        if progress_fn:
            progress_fn(i, len(dois))
        results.append(research_one(doi))
        time.sleep(DELAY)
    return results


# ===========================================================================
#  Streamlit UI
# ===========================================================================

def build_all_csvs_zip(results: list[dict], citing_map: dict, journal_metrics: dict) -> bytes:
    """Build an in-memory zip containing the summary CSV + per-paper citing CSVs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # --- summary ---
        summary_rows = []
        for r in results:
            jm = journal_metrics.get(r.get("journal", ""), {})
            summary_rows.append({
                "DOI": r["doi"],
                "Title": r["title"],
                "Authors": r["authors"],
                "Year": r["year"],
                "Journal": r["journal"],
                "Citation_Count": r["citation_count"],
                "Journal_h_index": jm.get("h_index", ""),
                "Journal_2yr_Citedness": jm.get("2yr_mean_citedness", ""),
                "Journal_Total_Works": jm.get("works_count", ""),
                "Data_Source": r["source"],
            })
        zf.writestr("paper_summary.csv", pd.DataFrame(summary_rows).to_csv(index=False))

        # --- per-paper citing papers ---
        for i, r in enumerate(results):
            citing = citing_map.get(r["doi"], [])
            if not citing:
                continue
            citing_rows = []
            for cp in citing:
                citing_rows.append({
                    "Citing_Title": cp.get("title", ""),
                    "Citing_Authors": cp.get("authors", ""),
                    "Citing_Year": cp.get("year", ""),
                    "Citing_Journal": cp.get("journal", ""),
                    "Citing_Citation_Count": cp.get("citation_count", 0),
                })
            # Safe filename from title
            safe_title = "".join(c for c in r["title"][:40] if c.isalnum() or c in " _-").strip()
            if not safe_title:
                safe_title = r["doi"].replace("/", "_")
            fname = f"citing_{i+1:03d}_{safe_title}.csv"
            zf.writestr(fname, pd.DataFrame(citing_rows).to_csv(index=False))

        # --- journal metrics ---
        jm_rows = []
        for jname, m in sorted(journal_metrics.items()):
            jm_rows.append({
                "Journal": jname,
                "ISSN": m.get("issn_l", ""),
                "h_index": m.get("h_index", ""),
                "Total_Citations": m.get("cited_by_count", ""),
                "Total_Works": m.get("works_count", ""),
                "2yr_Mean_Citedness": m.get("2yr_mean_citedness", ""),
            })
        if jm_rows:
            zf.writestr("journal_metrics.csv", pd.DataFrame(jm_rows).to_csv(index=False))

    buf.seek(0)
    return buf.read()


def run_streamlit():
    import streamlit as st

    st.set_page_config(
        page_title="Paper Citation Research",
        page_icon="📚",
        layout="wide",
    )

    st.title("📚 Paper Citation Research Tool")
    st.markdown(
        "Look up papers by **DOI** — get journal, citation count, "
        "citing papers, and journal metrics.\n\n"
        "Uses [OpenAlex](https://openalex.org/) (primary) + "
        "[CrossRef](https://crossref.org/) (fallback). No API key or proxy needed."
    )

    # ---- sidebar ---------------------------------------------------------
    with st.sidebar:
        st.header("📂 Input")

        input_mode = st.radio(
            "How to provide DOIs?",
            ["Load hp_citations.csv", "Upload CSV", "Paste DOIs"],
        )

        dois: list[str] = []

        if input_mode == "Load hp_citations.csv":
            csv_path = "hp_citations.csv"
            if os.path.exists(csv_path):
                with open(csv_path, "r") as fh:
                    dois = parse_doi_csv(fh.read())
                st.success(f"Loaded {len(dois)} DOIs from {csv_path}")
            else:
                st.error(f"File not found: {csv_path}")

        elif input_mode == "Upload CSV":
            uploaded = st.file_uploader("Choose a CSV file", type=["csv", "txt"])
            if uploaded:
                raw = uploaded.read().decode("utf-8")
                dois = parse_doi_csv(raw)
                st.success(f"{len(dois)} DOIs detected")

        else:
            raw = st.text_area(
                "Paste DOIs (one per line, or tab/comma-separated):",
                height=180,
                placeholder="10.63335/j.hp.2025.0009\n10.63335/j.hp.2025.0010",
            )
            if raw:
                dois = parse_doi_csv(raw)
                st.info(f"{len(dois)} DOIs detected")

        st.divider()

        st.header("⚙️ Settings")
        max_citing = st.slider("Max citing papers per paper", 10, 500, 100, step=10)

        st.divider()
        st.caption(
            "OpenAlex allows ~100k requests/day. No API key needed. "
            "Large lists will take time due to rate-limiting delays."
        )

    # ---- main area -------------------------------------------------------
    if not dois:
        st.info("👆 Load `hp_citations.csv`, upload a CSV, or paste DOIs from the sidebar.")
        with st.expander("Expected CSV format"):
            st.markdown(
                """
                Tab-separated (like `hp_citations.csv`):
                ```
                1	10.63335/j.hp.2025.0009
                2	10.63335/j.hp.2025.0010
                ```
                Or just one DOI per line.
                """
            )
        return

    st.markdown(
        f"**{len(dois)} DOIs** loaded.  \n"
        f"Preview: `{dois[0]}`, `{dois[1] if len(dois) > 1 else ''}` …"
    )

    # ---- run -------------------------------------------------------------
    if st.button("🔍 Research All Papers", type="primary", use_container_width=True):
        st.session_state["dois"] = dois
        st.session_state["results"] = None
        st.session_state["citing_map"] = {}
        st.session_state["journal_metrics"] = {}

        # --- Step 1: lookup by DOI ---
        with st.status("Looking up papers by DOI …", expanded=True) as status:
            results = research_all(dois)
            st.session_state["results"] = results
            n_found = sum(1 for r in results if r["found"])
            status.update(
                label=f"Found {n_found} / {len(results)} papers",
                state="complete",
            )

        # --- Step 2: citing papers ---
        citing_map: dict[str, list[dict]] = {}
        all_source_ids: set[str] = set()

        progress = st.progress(0, text="Fetching citing papers …")

        for i, r in enumerate(results):
            progress.progress(
                (i + 1) / len(results),
                text=f"[{i+1}/{len(results)}] {r['title'][:80]}...",
            )

            if r["source_id"]:
                all_source_ids.add(r["source_id"])

            oa_id = r.get("_oa_work_id", "")
            if oa_id:
                citing = fetch_citing_papers_openalex(oa_id, max_citing)
                # Normalise citing papers
                normalised = []
                for cp in citing:
                    src = (cp.get("primary_location") or {}).get("source") or {}
                    sid = src.get("id", "")
                    if sid:
                        all_source_ids.add(sid)
                    authors_raw = []
                    for entry in cp.get("authorships", []):
                        aobj = entry.get("author", {})
                        if aobj:
                            authors_raw.append(aobj)
                    normalised.append({
                        "title": cp.get("title", ""),
                        "authors": _format_authors(authors_raw, 3),
                        "year": cp.get("publication_year", ""),
                        "journal": src.get("display_name", ""),
                        "source_id": sid,
                        "citation_count": cp.get("cited_by_count", 0),
                    })
                citing_map[r["doi"]] = normalised
                time.sleep(DELAY)

        progress.empty()
        st.session_state["citing_map"] = citing_map

        # --- Step 3: journal metrics ---
        source_list = sorted(all_source_ids)
        jm_progress = st.progress(0, text="Fetching journal metrics …")
        journal_metrics: dict[str, dict] = {}
        # Also collect journal names from papers whose source we couldn't ID
        extra_journals: set[str] = set()

        for i, sid in enumerate(source_list):
            jm_progress.progress(
                (i + 1) / max(len(source_list), 1),
                text=f"Journal {i+1}/{len(source_list)}...",
            )
            if sid:
                m = fetch_journal_metrics_openalex(sid)
                if m:
                    journal_metrics[m["display_name"]] = m
                time.sleep(DELAY)

        # For any journals we missed by name
        for r in results:
            jn = r.get("journal", "")
            if jn and jn not in journal_metrics:
                extra_journals.add(jn)
        for jn in sorted(extra_journals):
            m = search_journal_openalex(jn)
            if m:
                journal_metrics[jn] = m
            time.sleep(DELAY)

        jm_progress.empty()
        st.session_state["journal_metrics"] = journal_metrics

        st.success("All done! Scroll down to explore results.")
        st.rerun()

    # ---- display results -------------------------------------------------
    results = st.session_state.get("results")
    if not results:
        return

    citing_map = st.session_state.get("citing_map", {})
    journal_metrics = st.session_state.get("journal_metrics", {})

    st.header("📊 Summary")

    rows = []
    for r in results:
        rows.append({
            "DOI": r["doi"],
            "Title": (r["title"][:120] + "…") if len(r["title"]) > 120 else r["title"],
            "Year": r["year"],
            "Journal": r["journal"] or "—",
            "Citations": r["citation_count"],
            "Source": r["source"].upper(),
        })
    df = pd.DataFrame(rows)
    st.dataframe(df, use_container_width=True, hide_index=True)

    # --- single download-all zip button ---
    zip_bytes = build_all_csvs_zip(results, citing_map, journal_metrics)
    st.download_button(
        "📦 Download All CSVs (ZIP)",
        data=zip_bytes,
        file_name="paper_research_all.zip",
        mime="application/zip",
    )

    # ---- per-paper detail ------------------------------------------------
    st.header("📄 Per-Paper Details")

    journal_metrics = st.session_state.get("journal_metrics", {})
    citing_map = st.session_state.get("citing_map", {})

    for i, r in enumerate(results):
        icon = "✅" if r["found"] else "❌"
        label = r["title"][:120] if r["title"] else r["doi"]
        with st.expander(f"{icon}  {label}", expanded=(i == 0)):
            c1, c2 = st.columns([3, 2])

            with c1:
                st.markdown(f"**DOI:** `{r['doi']}`")
                st.markdown(f"**Authors:** {r['authors'] or '—'}")
                st.markdown(f"**Year:** {r['year'] or '—'}")
                st.markdown(f"**Journal:** {r['journal'] or '—'}")
                st.markdown(f"**Citation count:** {r['citation_count']}")
                st.markdown(f"**Data source:** {r['source'].upper()}")
                if r.get("_oa_work_id"):
                    st.markdown(
                        f"[View on OpenAlex]({r['_oa_work_id']})"
                    )

            with c2:
                jm = journal_metrics.get(r["journal"], {})
                if jm:
                    st.markdown("**Journal metrics (OpenAlex):**")
                    st.metric("h-index", jm.get("h_index", "—"))
                    st.metric("Total citations", f"{jm.get('cited_by_count', 0):,}")
                    st.metric("Total works", f"{jm.get('works_count', 0):,}")
                    mc = jm.get("2yr_mean_citedness")
                    if mc:
                        st.metric("2yr Mean Citedness", f"{mc:.2f}")
                    st.caption(
                        "Impact Factor (JIF) is proprietary to Clarivate. "
                        "The metrics above are public proxies from OpenAlex."
                    )

            # ----- citing papers -----
            citing = citing_map.get(r["doi"], [])
            if citing:
                st.markdown(f"**Citing papers** ({len(citing)} retrieved)")

                citing_journals = Counter()
                for cp in citing:
                    jn = cp.get("journal") or "Unknown"
                    citing_journals[jn] += 1

                st.markdown("##### Journals that cite this paper")
                top_j = citing_journals.most_common(15)
                st.dataframe(
                    pd.DataFrame(top_j, columns=["Journal", "Citations"]),
                    use_container_width=True, hide_index=True,
                )

                # Journal metrics for citing journals
                jm_rows = []
                for jn, count in top_j:
                    m = journal_metrics.get(jn, {})
                    jm_rows.append({
                        "Journal": jn,
                        "Citing #": count,
                        "h-index": m.get("h_index", "—"),
                        "2yr Citedness": (
                            f"{m['2yr_mean_citedness']:.2f}"
                            if m.get("2yr_mean_citedness") else "—"
                        ),
                    })
                if jm_rows:
                    st.markdown("##### Journal metrics for citing journals")
                    st.dataframe(
                        pd.DataFrame(jm_rows),
                        use_container_width=True, hide_index=True,
                    )

                st.markdown("##### Citing papers list")
                citing_rows = [
                    {
                        "Title": cp.get("title", "")[:120],
                        "Authors": cp.get("authors", ""),
                        "Year": cp.get("year", ""),
                        "Journal": cp.get("journal", ""),
                        "Citations": cp.get("citation_count", 0),
                    }
                    for cp in citing
                ]
                st.dataframe(
                    pd.DataFrame(citing_rows),
                    use_container_width=True, hide_index=True,
                )

                st.download_button(
                    "📥 Export citing papers CSV",
                    pd.DataFrame(citing_rows).to_csv(index=False),
                    f"citing_{i+1}.csv", "text/csv",
                    key=f"citexp_{i}",
                )
            else:
                st.info("No citing papers retrieved (paper may be too recent).")


# ===========================================================================
#  CLI mode
# ===========================================================================

def run_cli(csv_path: str = "hp_citations.csv"):
    if not os.path.exists(csv_path):
        print(f"File not found: {csv_path}")
        return

    with open(csv_path, "r") as fh:
        dois = parse_doi_csv(fh.read())

    print(f"Loaded {len(dois)} DOIs from {csv_path}\n")

    results = research_all(dois)
    for r in results:
        status = "✅ FOUND" if r["found"] else "❌ MISSING"
        print(f"[{status}] {r['doi']}")
        print(f"  Title:      {r['title'][:100]}")
        print(f"  Authors:    {r['authors'][:100]}")
        print(f"  Journal:    {r['journal'] or '—'}")
        print(f"  Year:       {r['year'] or '—'}")
        print(f"  Citations:  {r['citation_count']}")
        print(f"  Source:     {r['source']}")
        print()


# ===========================================================================
#  Entry point
# ===========================================================================

if __name__ == "__main__":
    import sys

    if "--cli" in sys.argv:
        path = sys.argv[2] if len(sys.argv) > 2 else "hp_citations.csv"
        run_cli(path)
    else:
        run_streamlit()
