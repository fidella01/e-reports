"""
auto_report.py - Drop in a data file, get an HTML report with charts.

Command line:
    python auto_report.py mydata.csv
    python auto_report.py sales.xlsx -o sales_report.html --sheet Sheet1

In Jupyter:
    from auto_report import build_report
    build_report("mydata.csv")            # writes mydata_report.html
    build_report(df, title="My report")   # or pass a DataFrame

Requires: pip install pandas matplotlib openpyxl pdfplumber
Supports: .csv .tsv .xlsx .xls .json .parquet .pdf (tables)
"""
import argparse
import warnings
import base64
import html
import io
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", message="Could not infer format")


# ---------- loading ----------
def _clean_header(header):
    out, seen = [], {}
    for i, h in enumerate(header):
        h = (h or "").replace("\n", " ").strip() or f"col{i + 1}"
        seen[h] = seen.get(h, 0) + 1
        out.append(h if seen[h] == 1 else f"{h}_{seen[h]}")
    return out


def load_pdf(path):
    """Extract every table found in a PDF. Tables repeating the same header
    (e.g. one table split over several pages) are merged into one.
    The text printed just ABOVE each table (often the station name) is kept
    in a column called 'Table title'."""
    import pdfplumber
    groups = {}
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            prev_bottom = 0
            for tb in sorted(page.find_tables(), key=lambda x: x.bbox[1]):
                t = tb.extract()
                top, bottom = tb.bbox[1], tb.bbox[3]
                title = ""
                if top - prev_bottom > 4:
                    try:
                        txt = page.crop((0, max(prev_bottom, 0), page.width, top)).extract_text() or ""
                        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                        title = lines[-1] if lines else ""
                    except Exception:
                        title = ""
                prev_bottom = bottom
                if not t or len(t[0]) < 2:
                    continue
                for _ in range(3):  # skip title rows: a row with (almost) only one filled cell
                    filled = sum(1 for c in t[0] if c and str(c).strip())
                    if len(t) > 2 and filled <= max(1, len(t[0]) // 3):
                        t = t[1:]
                    else:
                        break
                if len(t) > 1:
                    header = tuple(_clean_header(t[0]))
                    groups.setdefault(header, []).extend([list(r) + [title] for r in t[1:]])
    frames = {}
    for i, (header, rows) in enumerate(groups.items(), 1):
        df = pd.DataFrame(rows, columns=list(header) + ["Table title"])
        df = df.replace({"": pd.NA, None: pd.NA}).dropna(how="all", subset=list(header))
        # drop repeated header rows that sneak in as data
        df = df[~df.apply(lambda r: tuple(r.astype(str))[:len(header)] == header, axis=1)]
        if df["Table title"].isna().all():
            df = df.drop(columns=["Table title"])
        if len(df) >= 2:
            frames[f"PDF table {i}"] = df.reset_index(drop=True)
    if not frames:
        raise ValueError(
            "No tables found in this PDF. If it is a scanned document, it needs OCR "
            "first (e.g. ocrmypdf); if it is only text, there is no data to chart."
        )
    return frames


def load_data(path, sheet=None):
    """Return a dict {name: DataFrame}. Excel/PDF files may produce several."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in (".csv", ".txt", ".tsv"):
        return {path.stem: pd.read_csv(path, sep=None, engine="python")}
    if ext in (".xlsx", ".xls", ".xlsm"):
        sheets = pd.read_excel(path, sheet_name=sheet if sheet else None)  # None = all sheets
        if isinstance(sheets, pd.DataFrame):
            sheets = {str(sheet): sheets}
        return {k: v for k, v in sheets.items() if not v.dropna(how="all").empty}
    if ext == ".json":
        return {path.stem: pd.read_json(path)}
    if ext == ".parquet":
        return {path.stem: pd.read_parquet(path)}
    if ext == ".pdf":
        return load_pdf(path)
    raise ValueError(f"Unsupported file type: {ext}")


def prepare(df):
    """Try to turn text columns into numbers or dates where it makes sense."""
    df = df.copy()
    for col in df.columns:
        if df[col].dtype == object or pd.api.types.is_string_dtype(df[col]):
            cleaned = df[col].astype(str).str.replace(",", "", regex=False).str.strip()
            converted = pd.to_numeric(cleaned, errors="coerce")
            if converted.notna().mean() > 0.9:
                df[col] = converted
                continue
            try:
                dt = pd.to_datetime(df[col], errors="coerce", dayfirst=True)
                if dt.notna().mean() > 0.9:
                    df[col] = dt
            except Exception:
                pass
    return df


# ---------- chart helpers ----------
def fig_to_html(fig, caption=""):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    b64 = base64.b64encode(buf.getvalue()).decode()
    cap = f"<p class='cap'>{html.escape(caption)}</p>" if caption else ""
    return f"<figure><img src='data:image/png;base64,{b64}'>{cap}</figure>"


def chart_missing(df):
    miss = df.isna().mean().mul(100)
    miss = miss[miss > 0].sort_values()
    if miss.empty:
        return "<p>No missing values found.</p>"
    fig, ax = plt.subplots(figsize=(7, max(2, 0.35 * len(miss))))
    miss.plot.barh(ax=ax, color="#d9534f")
    ax.set_xlabel("% missing")
    ax.set_title("Missing values by column")
    return fig_to_html(fig)


def chart_histograms(df, cols):
    out = []
    for c in cols:
        s = df[c].dropna()
        if s.empty:
            continue
        fig, ax = plt.subplots(figsize=(6, 3.2))
        ax.hist(s, bins=min(30, max(5, int(np.sqrt(len(s))))), color="#17a34a")
        ax.set_title(f"Distribution of {c}")
        ax.set_ylabel("Count")
        out.append(fig_to_html(fig))
    return "".join(out)


def chart_categories(df, cols, top=10):
    out = []
    for c in cols:
        counts = df[c].value_counts().head(top).sort_values()
        if counts.empty:
            continue
        fig, ax = plt.subplots(figsize=(6, max(2.2, 0.35 * len(counts))))
        counts.plot.barh(ax=ax, color="#54a24b")
        ax.set_title(f"Top values in {c}")
        ax.set_xlabel("Count")
        out.append(fig_to_html(fig))
    return "".join(out)


def chart_correlation(df, cols):
    if len(cols) < 2:
        return ""
    corr = df[cols].corr()
    fig, ax = plt.subplots(figsize=(0.8 * len(cols) + 3, 0.8 * len(cols) + 2.5))
    im = ax.imshow(corr, cmap="coolwarm", vmin=-1, vmax=1)
    ax.set_xticks(range(len(cols)), cols, rotation=45, ha="right")
    ax.set_yticks(range(len(cols)), cols)
    for i in range(len(cols)):
        for j in range(len(cols)):
            ax.text(j, i, f"{corr.iloc[i, j]:.2f}", ha="center", va="center", fontsize=8)
    fig.colorbar(im, ax=ax, shrink=0.8)
    ax.set_title("Correlation between numeric columns")
    return fig_to_html(fig)


def chart_time_series(df, date_col, num_cols):
    out = []
    d = df.dropna(subset=[date_col]).sort_values(date_col)
    span_days = (d[date_col].max() - d[date_col].min()).days
    rule = "D" if span_days <= 90 else "W" if span_days <= 730 else "ME"
    for c in num_cols:
        s = d.set_index(date_col)[c].resample(rule).sum(min_count=1)
        if s.dropna().empty:
            continue
        fig, ax = plt.subplots(figsize=(7, 3.2))
        ax.plot(s.index, s.values, color="#f58518")
        ax.set_title(f"{c} over time (summed per {'day' if rule == 'D' else 'week' if rule == 'W' else 'month'})")
        fig.autofmt_xdate()
        out.append(fig_to_html(fig))
    return "".join(out)


def chart_group_means(df, cat_col, num_col):
    g = df.groupby(cat_col)[num_col].mean().sort_values().tail(10)
    fig, ax = plt.subplots(figsize=(6, max(2.2, 0.35 * len(g))))
    g.plot.barh(ax=ax, color="#b279a2")
    ax.set_title(f"Average {num_col} by {cat_col}")
    return fig_to_html(fig)


# ---------- report ----------
CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#222}
h1{border-bottom:3px solid #17a34a;padding-bottom:.3rem}
h2{margin-top:2.6rem;color:#111111;border-bottom:1px solid #ccd}h3{margin-top:1.6rem;color:#17a34a}
table{border-collapse:collapse;font-size:.85rem;margin:1rem 0}
th,td{border:1px solid #ddd;padding:4px 10px;text-align:right}
th{background:#f1f5f2}
td:first-child,th:first-child{text-align:left}
figure{margin:1rem 0;display:inline-block}
.cap{font-size:.8rem;color:#666;margin:0}
.kpi{display:inline-block;background:#f1f5f2;border-radius:8px;padding:.8rem 1.4rem;margin:0 .6rem .6rem 0}
.kpi b{display:block;font-size:1.5rem}
"""


def report_sections(df, max_numeric=8, max_categorical=6):
    """HTML for one table: stats, charts, everything."""
    df = prepare(df)
    num = df.select_dtypes("number").columns.tolist()
    dates = df.select_dtypes("datetime").columns.tolist()
    cats = [c for c in df.columns
            if c not in num and c not in dates and 1 < df[c].nunique() <= 50]

    parts = [
        f"<div class='kpi'><b>{len(df):,}</b>rows</div>"
        f"<div class='kpi'><b>{df.shape[1]}</b>columns</div>"
        f"<div class='kpi'><b>{len(num)}</b>numeric</div>"
        f"<div class='kpi'><b>{df.isna().mean().mean() * 100:.1f}%</b>missing</div>"
    ]

    parts.append("<h3>Columns</h3>")
    info = pd.DataFrame({
        "type": df.dtypes.astype(str),
        "non-null": df.notna().sum(),
        "unique": df.nunique(),
    })
    parts.append(info.to_html(border=0))

    if num:
        parts.append("<h3>Summary statistics</h3>")
        parts.append(df[num].describe().T.round(2).to_html(border=0))

    parts.append("<h3>Data quality</h3>")
    parts.append(chart_missing(df))

    if dates and num:
        parts.append("<h3>Trends over time</h3>")
        parts.append(chart_time_series(df, dates[0], num[:max_numeric]))
    if num:
        parts.append("<h3>Distributions</h3>")
        parts.append(chart_histograms(df, num[:max_numeric]))
    if cats:
        parts.append("<h3>Categories</h3>")
        parts.append(chart_categories(df, cats[:max_categorical]))
        if num:
            parts.append("<h3>Averages by category</h3>")
            for c in cats[:3]:
                parts.append(chart_group_means(df, c, num[0]))
    if len(num) >= 2:
        parts.append("<h3>Relationships</h3>")
        parts.append(chart_correlation(df, num[:12]))
    if not (num or cats):
        parts.append("<p>No numeric or categorical columns suitable for charts.</p>")
    return "".join(parts)


def build_report(source, output=None, title=None, sheet=None, max_numeric=8, max_categorical=6):
    """Build an HTML report from a file path or a DataFrame. Returns the output path.

    Excel files: every sheet gets its own section (or pass sheet="Name" for one).
    PDF files: every table found in the PDF gets its own section.
    """
    if isinstance(source, pd.DataFrame):
        tables, name = {"data": source}, "dataframe"
        output = output or "report.html"
    else:
        tables, name = load_data(source, sheet), Path(source).stem
        output = output or f"{name}_report.html"
    title = title or f"Report: {name}"

    parts = [f"<h1>{html.escape(title)}</h1>"]
    if len(tables) > 1:
        parts.append(f"<p>{len(tables)} tables found: "
                     + ", ".join(html.escape(str(k)) for k in tables) + "</p>")
    for tname, df in tables.items():
        parts.append(f"<h2>{html.escape(str(tname))}</h2>")
        try:
            parts.append(report_sections(df, max_numeric, max_categorical))
        except Exception as e:  # one bad table should not kill the whole report
            parts.append(f"<p>Could not build charts for this table: {html.escape(str(e))}</p>")

    doc = (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
           f"<style>{CSS}</style></head><body>{''.join(parts)}</body></html>")
    Path(output).write_text(doc, encoding="utf-8")
    print(f"Report written to {output}")
    return output


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Generate an HTML chart report from a data file.")
    ap.add_argument("file", help="CSV, Excel, JSON, Parquet or PDF file")
    ap.add_argument("-o", "--output", help="output .html path")
    ap.add_argument("--title", help="report title")
    ap.add_argument("--sheet", help="Excel sheet name (default: all sheets)")
    a = ap.parse_args()
    try:
        build_report(a.file, a.output, a.title, a.sheet)
    except (ValueError, FileNotFoundError) as e:
        raise SystemExit(f"Error: {e}")
