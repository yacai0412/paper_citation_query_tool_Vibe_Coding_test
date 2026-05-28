# Paper Citation Research Tool

Interactive web app to research paper citations, journals, and journal metrics from a list of DOIs.

Uses [OpenAlex](https://openalex.org/) and [CrossRef](https://crossref.org/) — **free, no API key required**.

## Features

- Look up paper metadata (title, authors, journal, year) by DOI
- Citation counts for each paper
- List of citing papers with their journals
- Journal-level metrics: h-index, 2-year mean citedness, total works
- One-click **Download All CSVs (ZIP)** with full results
- Upload your own CSV or paste DOIs directly

## Quick Start

```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Or CLI mode:
```bash
python paper_research.py --cli hp_citations.csv
```

## Input Format

Tab-separated CSV (index + DOI):
```
1	10.63335/j.hp.2025.0009
2	10.63335/j.hp.2025.0010
```
Or just one DOI per line.

## Deploy to Streamlit Community Cloud (free)

1. Push this repo to GitHub
2. Go to [share.streamlit.io](https://share.streamlit.io/)
3. Click "New app" → select this repo → deploy
4. Get a public URL like `https://your-app.streamlit.app`
