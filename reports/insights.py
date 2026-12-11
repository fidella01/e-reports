"""
insights.py - the number-crunching behind the app: combine files, key numbers,
plain-English summary. No web page code in here, so it is easy to test.
"""
import re
from pathlib import Path

import numpy as np
import pandas as pd

from auto_report import load_data, prepare

ORDER = "(use the order of the files)"

MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}


# ---------- cleaning ----------
def to_number(s):
    """'1,234.50' -> 1234.5, '(200)' -> -200, 'RWF 5 000' -> 5000. Bad values become NaN."""
    if pd.api.types.is_numeric_dtype(s):
        return s
    t = s.astype(str).str.strip()
    neg = t.str.startswith("(") & t.str.endswith(")")
    t = t.str.replace(r"[^0-9.\-]", "", regex=True)
    out = pd.to_numeric(t, errors="coerce")
    return out.where(~neg, -out.abs())


def date_info(name, default_year=None):
    """'2ND - 3RD DECEMBER 2026 ...' -> (2026-12-02, 2 days). (NaT, 1) if no date found."""
    up = Path(name).stem.upper()
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:ST|ND|RD|TH)?\s*(?:[-\u2013]|TO|AND|&)?\s*"
                  r"(?:(\d{1,2})\s*(?:ST|ND|RD|TH)?)?\s*([A-Z]{3})[A-Z]*(?:\s*,?\s*(20\d\d))?", up)
    if m and m.group(3) in MONTHS:
        try:
            year = int(m.group(4)) if m.group(4) else (default_year or pd.Timestamp.today().year)
            start = pd.Timestamp(year, MONTHS[m.group(3)], int(m.group(1)))
            days = max(1, int(m.group(2)) - int(m.group(1)) + 1) if m.group(2) else 1
            return start, days
        except ValueError:
            pass
    return pd.NaT, 1


def _date_header(c, year=None):
    t = str(c).strip()
    if not re.search(r"\d", t) or not (re.search(r"[A-Za-z]{3}", t) or re.search(r"[/.-]", t)):
        return pd.NaT
    ts = pd.to_datetime(t, dayfirst=True, errors="coerce")
    if pd.notna(ts) and not re.search(r"(19|20)\d\d", t):  # header has no year: use the files' year
        ts = ts.replace(year=year or pd.Timestamp.today().year)
    return ts


def wide_to_long(df, year=None):
    """If columns are days (e.g. '4 DEC', '5 DEC', '6 DEC'), turn them into rows with a Date column."""
    dated = {c: _date_header(c, year) for c in df.columns}
    dcols = [c for c, v in dated.items() if pd.notna(v)]
    if len(dcols) < 2:
        return df
    idv = [c for c in df.columns if c not in dcols]
    long = df.melt(id_vars=idv, value_vars=dcols, var_name="Date", value_name="Daily amount")
    long["Date"] = long["Date"].map(dated)
    return long


# ---------- loading many files ----------
def combine_files(files):
    """files: list of (filename, bytes). Returns one DataFrame with 'Source file' and 'File date'."""
    import tempfile
    frames, problems = [], []
    years = [int(y) for n, _ in files for y in re.findall(r"20\d\d", Path(n).stem)]
    default_year = max(set(years), key=years.count) if years else pd.Timestamp.today().year
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in files:
            try:
                p = Path(tmp) / Path(name).name
                p.write_bytes(data)
                for tname, df in load_data(p).items():
                    df = wide_to_long(prepare(df), default_year).copy()
                    df.insert(0, "Source file", Path(name).stem)
                    start, days = date_info(name, default_year)
                    df.insert(1, "File date", start)
                    df.insert(2, "File days", days)
                    frames.append(df)
            except Exception as e:
                problems.append((name, str(e)))
    combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return combined, problems


def _digit_heavy(s):
    """True if most values contain digits (amounts, IDs...) so the column is not a list of names."""
    t = s.dropna().astype(str)
    return len(t) > 0 and t.str.contains(r"\d").mean() > 0.5


CURRENCY = r"(?i)(rwf|frw|usd|ugx|kes|tzs|eur|[$€£])"


def numeric_like(s):
    """True if the column is made of amounts: '1,200', '123,901RWF', '(200)', '15%'."""
    if pd.api.types.is_numeric_dtype(s):
        return True
    t = s.dropna().astype(str).str.replace(CURRENCY, "", regex=True).str.strip()
    t = t[t != ""]
    return len(t) > 0 and t.str.fullmatch(r"\(?-?[\d,.\s]+\)?%?").mean() > 0.7


def name_score(s):
    """How much a column looks like a list of names (stations): mostly letters, repeating values."""
    t = s.dropna().astype(str).str.strip()
    t = t[t != ""]
    if len(t) == 0:
        return 0.0
    letters = t.str.count(r"[A-Za-z]").sum() / max(t.str.len().sum(), 1)
    score = letters * t.str.contains(r"[A-Za-z]{3,}").mean()
    nun = t.nunique()
    if nun < 2 or nun > 80:
        score *= 0.3
    if len(t) / nun < 1.5:
        score *= 0.6
    return float(score)


def group_looks_wrong(d):
    """True if the chosen 'Group by' column does not look like a short list of names."""
    names = pd.Series(d["Group"].unique())
    return len(names) > 40 or numeric_like(names) or _digit_heavy(names) and name_score(names) < 0.5


def guess_columns(df):
    """Best guess of (group column, value column, date column), judged by what is INSIDE the columns."""
    skip = {"Source file", "File date", "File days"}
    cols = [c for c in df.columns if c not in skip]
    dates = [c for c in cols if pd.api.types.is_datetime64_any_dtype(df[c])]
    num = [c for c in cols if c not in dates and numeric_like(df[c])]
    text = [c for c in cols if c not in num and c not in dates]

    scores = {c: name_score(df[c]) for c in text}
    good = {c: v for c, v in scores.items() if v >= 0.3}
    group = None
    if good:
        words = ["station", "branch", "site", "outlet", "name", "product"]
        hinted = [c for c in good if any(w in str(c).lower() for w in words)]
        group = max(hinted or good, key=lambda c: good[c])

    value = None
    if num:
        value = next((c for w in ["amount", "sales", "revenue", "total", "value"]
                      for c in num if w in str(c).lower()), num[0])
    return group, value, (dates[0] if dates else None)


def _k(name):
    """Key used to match names: ignores case, spaces and . , ; :"""
    return re.sub(r"[\s.,;:]+", "", str(name)).upper()


def parse_renames(text):
    """'old name = new name' lines -> {key: new name}."""
    out = {}
    for line in str(text).splitlines():
        if "=" in line:
            old, new = line.split("=", 1)
            if old.strip() and new.strip():
                out[_k(old)] = new.strip()
    return out


def clean_names(series, renames=None):
    """One spelling per station: 'GISENYI STATION.' and 'Gisenyi  Station' become the same name."""
    tidy = series.astype(str).str.replace(r"\s+", " ", regex=True).str.strip().str.strip(" .,:;-")
    key = tidy.str.upper()
    canon = tidy.groupby(key).agg(lambda x: x.mode().iat[0])
    names = key.map(canon)
    if renames:
        names = names.map(lambda n: renames.get(_k(n), n))
    return names


def prepare_view(df, group, value, date_col=None, drop_totals=True, renames=None):
    """Return a tidy table with columns: Group, Value, Period (a date)."""
    d = pd.DataFrame({
        "Group": clean_names(df[group], renames),
        "Value": to_number(df[value]),
        "Source file": df["Source file"],
        "Days": df["File days"],
    })
    if date_col == ORDER:
        d["Period"] = pd.Series(pd.NaT, index=d.index, dtype="datetime64[ns]")
    else:
        if date_col:
            d["Period"] = pd.to_datetime(df[date_col], errors="coerce", dayfirst=True)
        else:
            d["Period"] = df["File date"]
        if date_col:  # real dates inside the file: each date is exactly one day
            d["Days"] = np.where(d["Period"].notna(), 1, d["Days"])
        d["Period"] = d["Period"].fillna(df["File date"])
    d = d.dropna(subset=["Value"])
    if drop_totals:
        d = d[~d["Group"].str.contains(r"\btotal\b|\bgrand\b|\bsub-?total\b", case=False, regex=True)]
    d = d[d["Group"].ne("") & d["Group"].ne("nan")]
    return d.reset_index(drop=True)


# ---------- key numbers ----------
def by_group(d):
    return d.groupby("Group")["Value"].sum().sort_values(ascending=False)


def _key(d):
    """Label each row with its day (or its file name when no date is known)."""
    if d["Period"].notna().any():
        return d["Period"].dt.strftime("%Y-%m-%d").fillna(d["Source file"]), True
    return d["Source file"], False  # keep upload order


def by_period(d):
    """Sales PER DAY for each day/file (a 2-day file is split evenly over its 2 days)."""
    key, srt = _key(d)
    tot = d.groupby(key, sort=srt)["Value"].sum()
    days = d.groupby(key, sort=srt)["Days"].max()
    return tot / days


def by_group_period(d):
    """Per-day sales for every group on every day (for the trend lines)."""
    key, srt = _key(d)
    x = d.assign(Day=key).groupby(["Day", "Group"], sort=srt)[["Value", "Days"]].agg(
        {"Value": "sum", "Days": "max"}).reset_index()
    x["Value"] = x["Value"] / x["Days"]
    return x[["Day", "Group", "Value"]]


def total_days(d):
    key, srt = _key(d)
    return int(d.groupby(key, sort=srt)["Days"].max().sum())


def pick_date_source(raw, date_col):
    """Choose the date source that separates the data into the most days.
    Returns None (date in file name), a column name, or ORDER (order of files)."""
    n_files = raw["Source file"].nunique()
    n_name = raw["File date"].nunique()
    if date_col and date_col in raw.columns:
        n_col = pd.to_datetime(raw[date_col], errors="coerce", dayfirst=True).dt.date.nunique()
        if n_col > n_name:
            return date_col
    if n_files > 1 and n_name < 2:
        return ORDER
    return None


def kpis(d):
    g, p = by_group(d), by_period(d)
    nd = total_days(d)
    out = {
        "total": d["Value"].sum(),
        "groups": len(g),
        "periods": len(p),
        "days": nd,
        "best_group": g.index[0] if len(g) else None,
        "best_group_value": g.iloc[0] if len(g) else 0,
        "worst_group": g.index[-1] if len(g) else None,
        "worst_group_value": g.iloc[-1] if len(g) else 0,
        "avg_per_day": d["Value"].sum() / nd if nd else 0,
        "latest_label": p.index[-1] if len(p) else None,
        "latest_value": p.iloc[-1] if len(p) else 0,
        "prev_label": p.index[-2] if len(p) > 1 else None,
        "change_pct": None,
        "best_period": p.idxmax() if len(p) else None,
        "worst_period": p.idxmin() if len(p) else None,
    }
    if len(p) > 1 and p.iloc[-2] != 0:
        out["change_pct"] = (p.iloc[-1] - p.iloc[-2]) / abs(p.iloc[-2]) * 100
    return out


def fmt(x):
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.2f}"


def plain_summary(d, value_name="sales", group_name="group"):
    """A few plain sentences describing the data. Rule-based, so it never invents things."""
    if d.empty:
        return ["There is no data to summarise with the current choices."]
    k, g, p = kpis(d), by_group(d), by_period(d)
    lines = []
    if k["days"] > 1:
        lines.append(f"Across {k['days']} days (from {p.index[0]} to {p.index[-1]}), total {value_name} "
                     f"came to {fmt(k['total'])}, an average of {fmt(k['avg_per_day'])} per day.")
    else:
        lines.append(f"Total {value_name} came to {fmt(k['total'])}.")
    if k["groups"] > 1:
        share = k["best_group_value"] / k["total"] * 100 if k["total"] else 0
        lines.append(f"{k['best_group']} was the top {group_name} with {fmt(k['best_group_value'])} "
                     f"({share:.0f}% of the total). {k['worst_group']} was the lowest with "
                     f"{fmt(k['worst_group_value'])}.")
        if k["groups"] >= 4:
            top3 = g.head(3).sum() / k["total"] * 100 if k["total"] else 0
            lines.append(f"The top 3 {group_name}s together make up {top3:.0f}% of all {value_name}.")
    if k["change_pct"] is not None:
        word = "up" if k["change_pct"] >= 0 else "down"
        lines.append(f"Daily {value_name} in the latest report ({k['latest_label']}) were {word} "
                     f"{abs(k['change_pct']):.1f}% compared with the one before ({k['prev_label']}).")
    if k["periods"] > 2:
        lines.append(f"The strongest day was {k['best_period']} and the weakest was {k['worst_period']} (daily averages).")
    return lines


# ---------- targets and alerts ----------
def station_alerts(d, target=0, drop_pct=20):
    """Alerts for the LATEST day: below target, far below its own average, big drop, or missing."""
    cols = ["Name", "Day", "Per day", "Why", "Level"]
    gp = by_group_period(d)
    if gp.empty:
        return pd.DataFrame(columns=cols)
    days = list(dict.fromkeys(gp["Day"]))
    last, prev = days[-1], (days[-2] if len(days) > 1 else None)
    avg = gp.groupby("Group")["Value"].mean()
    today = gp[gp["Day"] == last].set_index("Group")["Value"]
    rows = []
    for g in sorted(set(gp["Group"]) - set(today.index)):
        rows.append((g, last, 0.0, "No figures in the latest report", "High"))
    for g, v in today.items():
        if target and v < target:
            rows.append((g, last, v, f"Below the daily target of {fmt(target)} ({(v / target - 1) * 100:+.0f}%)", "High"))
        if len(days) > 2 and avg[g] and v < avg[g] * (1 - drop_pct / 100):
            rows.append((g, last, v, f"{(1 - v / avg[g]) * 100:.0f}% below its own average of {fmt(avg[g])}", "Medium"))
        if prev is not None:
            pv = gp[(gp["Day"] == prev) & (gp["Group"] == g)]["Value"]
            if len(pv) and pv.iloc[0] and v < pv.iloc[0] * (1 - drop_pct / 100):
                rows.append((g, last, v, f"Down {(1 - v / pv.iloc[0]) * 100:.0f}% from the previous day ({prev})", "Medium"))
    out = pd.DataFrame(rows, columns=cols)
    return out.sort_values("Level", key=lambda s: s.map({"High": 0, "Medium": 1}), kind="stable").reset_index(drop=True)


def target_table(d, target):
    """For each station: average per day, and on how many days it reached the target."""
    gp = by_group_period(d)
    t = gp.groupby("Group")["Value"].agg(["mean", "count"]).rename(columns={"mean": "Average per day", "count": "Days"})
    t["Days target met"] = gp.assign(ok=gp["Value"] >= target).groupby("Group")["ok"].sum().astype(int)
    t["Hit rate %"] = (t["Days target met"] / t["Days"] * 100).round(0)
    return t.reset_index().rename(columns={"Group": "Name"}).sort_values("Hit rate %", ascending=False)


def overlapping_files(raw):
    """Warnings for files whose dates overlap (the same day could be counted twice)."""
    f = (raw.groupby("Source file").agg(start=("File date", "first"), days=("File days", "first"))
         .dropna(subset=["start"]).reset_index())
    f["end"] = f["start"] + pd.to_timedelta(f["days"] - 1, unit="D")
    rows, msgs = f.to_dict("records"), []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a["start"] <= b["end"] and b["start"] <= a["end"]:
                lo, hi = max(a["start"], b["start"]).date(), min(a["end"], b["end"]).date()
                when = str(lo) if lo == hi else f"{lo} to {hi}"
                msgs.append(f"**{a['Source file']}** and **{b['Source file']}** both cover {when}, so those days "
                            "may be counted twice. If one is a duplicate, remove it in the Files tab.")
    return msgs[:5]


def station_moves(d):
    """First day vs last day for each station, as a % change (needs at least 2 days)."""
    gp = by_group_period(d)
    rows = []
    for name, part in gp.groupby("Group", sort=False):
        part = part[part["Value"].notna()]
        if len(part) >= 2 and part["Value"].iloc[0]:
            first, last = part["Value"].iloc[0], part["Value"].iloc[-1]
            rows.append((name, part["Day"].iloc[0], first, part["Day"].iloc[-1], last,
                         round((last - first) / abs(first) * 100, 1)))
    return pd.DataFrame(rows, columns=["Name", "From", "First", "To", "Last", "Change %"])
