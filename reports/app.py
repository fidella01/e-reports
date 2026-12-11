"""
app.py - Report Maker v2
Upload many files (Excel, CSV, PDF) -> key numbers, plain-English summary,
interactive charts with filters, and a combined multi-day view.

Start:  python -m streamlit run app.py     (or double-click run_app.bat)
Needs:  pip install streamlit plotly   (plus the libraries from before)
Keep this file next to auto_report.py and insights.py.
"""
import tempfile
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

import history
from auto_report import build_report
from exports import make_excel, make_pdf
from insights import (ORDER, by_group, by_group_period, by_period, combine_files, fmt,
                      guess_columns, kpis, pick_date_source, plain_summary, prepare_view,
                      group_looks_wrong, overlapping_files, parse_renames, station_alerts,
                      station_moves, target_table)

PASSWORD = ""  # e.g. PASSWORD = "mysecret"  (leave "" for no password)
ALLOWED = ["csv", "tsv", "xlsx", "xls", "pdf", "json", "parquet"]
NAMES_FILE = Path(__file__).resolve().parent / "station_names.txt"
DEFAULT_NAMES = "A(12,13) = UTC A (12,13)\nB (14) = UTC B (14)\n"


def as_days(s):
    """Real dates when the labels are dates, so the chart axis shows days (not clock times)."""
    parsed = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    return parsed if parsed.notna().all() else s


def style_days(fig, days):
    if pd.api.types.is_datetime64_any_dtype(days):
        span = (days.max() - days.min()).days
        fig.update_xaxes(tickformat="%d %b", **({"dtick": "D1"} if span <= 20 else {}))
    else:
        fig.update_xaxes(type="category")
    fig.update_xaxes(title_text="")
    return fig

st.set_page_config(page_title="Report Maker", page_icon="📊", layout="wide")

# ---- Brand colours: change these two lines (and the same colours in run_app.bat) to restyle ----
BRAND_GREEN = "#17A34A"
BRAND_BLACK = "#111111"
# Station colours: all different from each other and from the brand green, so a line is never
# mistaken for the interface. Each station keeps the same colour on every chart.
PALETTE = ["#2563EB", "#F97316", "#7C3AED", "#DB2777", "#0891B2", "#CA8A04",
           "#4B5563", "#DC2626", "#9333EA", "#0EA5E9", "#B45309", "#BE185D"]



def station_colors(names):
    # Remove missing values
    valid_names = [
        n for n in names
        if pd.notna(n)
    ]

    # Sort safely
    sorted_names = sorted(
        valid_names,
        key=lambda x: str(x).casefold()
    )

    return {
        n: PALETTE[i % len(PALETTE)]
        for i, n in enumerate(sorted_names)
    }



st.markdown(f"""<style>
.brand-bar {{background:{BRAND_BLACK};color:#fff;padding:14px 22px;border-radius:10px;
  border-bottom:4px solid {BRAND_GREEN};margin-bottom:14px;font-size:1.6rem;font-weight:700;}}
.brand-bar span {{color:{BRAND_GREEN};}}
[data-testid="stMetric"] {{background:#F1F5F2;border-left:5px solid {BRAND_GREEN};
  padding:12px 16px;border-radius:8px;}}
[data-testid="stSidebar"] {{border-right:3px solid {BRAND_GREEN};}}
</style>""", unsafe_allow_html=True)


@st.cache_data(show_spinner="Reading your files...")
def load(keys):
    return combine_files(history.read_many([k[0] for k in keys]))


@st.cache_data(show_spinner="Building Excel file...")
def excel_bytes(d, label, group, alerts, target):
    return make_excel(d, label, group, alerts, target)


@st.cache_data(show_spinner="Building PDF...")
def pdf_bytes(d, label, group, alerts, target):
    return make_pdf(d, label, group, alerts, target)


@st.cache_data(show_spinner="Building full report...")
def full_report(name, data):
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / Path(name).name
        src.write_bytes(data)
        out = Path(tmp) / "r.html"
        build_report(src, output=str(out), title=f"Report: {src.stem}")
        return out.read_text(encoding="utf-8")


# ---------- password ----------
if PASSWORD and st.text_input("Password", type="password") != PASSWORD:
    st.info("Enter the password to continue.")
    st.stop()

# ---------- sidebar: upload ----------
st.sidebar.header("1. Add new files")
uploaded = st.sidebar.file_uploader("Add today's file(s): Excel, CSV or PDF", type=ALLOWED,
                                    accept_multiple_files=True)
seen = st.session_state.setdefault("seen", {})
for f in uploaded or []:
    data = f.getvalue()
    h = history.sha(data)
    if seen.get(f.name) == h:
        continue
    seen[f.name] = h
    status = history.add_file(f.name, data)
    if status == "added":
        st.sidebar.success(f"Saved: {f.name}")
    elif status == "updated":
        st.sidebar.info(f"Updated (the file was different): {f.name}")
    elif status == "unchanged":
        st.sidebar.info(f"Already saved, skipped: {f.name}")
    else:
        st.sidebar.warning(f"{f.name} has the same content as {status.split(':', 1)[1]}. Skipped.")

saved = history.list_files()
st.sidebar.caption(f"📁 {len(saved)} file(s) saved. They stay here, so add each day only once.")

st.markdown('<div class="brand-bar">📊 Report <span>Maker</span></div>', unsafe_allow_html=True)
if not saved:
    st.write("Turn your daily files into clear numbers, trends and a short summary.")
    c1, c2, c3 = st.columns(3)
    c1.markdown("### 1️⃣ Add a file\nUse the panel on the left. Add one day, or many at once.")
    c2.markdown("### 2️⃣ It is saved\nCome back tomorrow and add only the new day. Your history stays.")
    c3.markdown("### 3️⃣ Read the trends\nNumbers, a plain summary and charts you can click.")
    st.stop()

raw, problems = load(tuple((s["name"], s["hash"]) for s in saved))
for name, msg in problems:
    st.warning(f"Skipped **{name}**: {msg}")
if raw.empty:
    st.error("No data could be read from the saved files.")
    st.stop()
for msg in overlapping_files(raw):
    st.warning(msg)

if "Table title" in raw.columns:
    raw = raw.rename(columns={"Table title": "Station (heading above each table)"})

# ---------- sidebar: columns + filters ----------
helpers = ["Source file", "File date", "File days"]
cols = [c for c in raw.columns if c not in helpers]
g0, v0, d0 = guess_columns(raw)

st.sidebar.header("2. What do you want to see?")
value = st.sidebar.selectbox("Which numbers?", cols, index=cols.index(v0) if v0 in cols else 0,
                             help="The column with the figures to add up, e.g. MOMO RECORD or an amount.")
FROM_NAME = "(use the date in the file name)"
date_opts = [FROM_NAME, ORDER] + cols
best = pick_date_source(raw, d0)
default_date = FROM_NAME if best is None else best
with st.sidebar.expander("Advanced: change the columns"):
    group_col = st.selectbox("Column with the station names", cols,
                             index=cols.index(g0) if g0 in cols else 0)
    date_choice = st.selectbox("Where do the dates come from?", date_opts,
                               index=date_opts.index(default_date))
    drop_totals = st.checkbox("Ignore TOTAL rows", value=True, help="Stops totals being counted twice.")
    label = st.text_input("Name for the numbers", value=str(value))
    rn_text = st.text_area("Rename stations (one per line: old name = new name)", height=110,
                           value=NAMES_FILE.read_text(encoding="utf-8") if NAMES_FILE.exists() else DEFAULT_NAMES)
    if st.button("Save these names"):
        NAMES_FILE.write_text(rn_text, encoding="utf-8")
        st.success("Saved")

if group_col == value:
    st.sidebar.warning("The station names and the numbers are the same column. "
                       "Open 'Advanced' and pick the column with the station names.")
d = prepare_view(raw, group_col, value, None if date_choice == FROM_NAME else date_choice, drop_totals,
                 parse_renames(rn_text))
if d.empty:
    st.error("Nothing to show with these choices. Open 'Advanced: change the columns' in the left panel.")
    st.stop()
# plain wording for the screen: "station" unless the column clearly means something else
group = "station" if group_col.lower().startswith("station") else str(group_col).lower()

st.sidebar.caption(f"Days found: {len(by_period(d))} (from {raw['Source file'].nunique()} files)")
COLORS = station_colors(d["Group"].unique())
st.sidebar.header("3. Filter")
chosen = st.sidebar.multiselect(f"Which {group}s?", sorted(d["Group"].unique()),
                                placeholder=f"All {group}s. Click here to pick specific ones.")
if chosen:
    d = d[d["Group"].isin(chosen)]
st.sidebar.caption(f"Showing {d['Group'].nunique()} {group}(s)")
if d["Period"].notna().any():
    lo, hi = d["Period"].min().date(), d["Period"].max().date()
    if lo != hi:
        rng = st.sidebar.date_input("Dates", value=(lo, hi), min_value=lo, max_value=hi)
        if isinstance(rng, tuple) and len(rng) == 2:
            d = d[(d["Period"].dt.date >= rng[0]) & (d["Period"].dt.date <= rng[1])]
if d.empty:
    st.warning("Your filters removed everything. Widen them in the left panel.")
    st.stop()

st.sidebar.header("4. Targets & alerts")
target = st.sidebar.number_input(f"Daily target per {group} (0 = no target)", min_value=0.0, value=0.0,
                                 step=100000.0, format="%.0f")
drop = st.sidebar.slider("Alert when sales drop by more than (%)", 5, 60, 20)

k, g, p = kpis(d), by_group(d), by_period(d)
bad_group = group_looks_wrong(d)
alerts = station_alerts(d, target, drop).iloc[0:0] if bad_group else station_alerts(d, target, drop)

if bad_group:
    st.warning(f"⚠️ I could not find the station names in your files ({d['Group'].nunique()} different "
               "values found, many with digits). Open **Advanced: change the columns** in the left panel "
               "and pick the column that holds the station names. Alerts are off until then.")
else:
    names = sorted(d["Group"].unique())
    st.success(f"✅ Found {len(names)} {group}s: {', '.join(map(str, names[:6]))}{' ...' if len(names) > 6 else ''}"
               f"  |  Adding up: **{label}**")
with st.expander("🔍 What the app read from your files (check the columns here)"):
    st.caption("If the headings or columns look wrong or shifted, tell me what you see here.")
    st.dataframe(raw.drop(columns=helpers).head(25), hide_index=True, use_container_width=True)

# ---------- tabs ----------
t1, t2, t3, t4, t5, t6 = st.tabs(["📌 Overview", "📈 Trends", f"🏷️ By {group}",
                                  f"🚨 Alerts ({len(alerts)})", "⬇️ Downloads", "📁 Files"])

with t1:
    st.subheader("In plain words")
    for line in plain_summary(d, label, group):
        st.markdown(f"- {line}")
    st.subheader("Key numbers")
    a, b, c, e = st.columns(4)
    a.metric(f"Total {label}", fmt(k["total"]))
    b.metric("Average per day", fmt(k["avg_per_day"]))
    c.metric(f"Top {group}", str(k["best_group"]), fmt(k["best_group_value"]), delta_color="off")
    e.metric("Latest vs previous", fmt(k["latest_value"]) + " /day",
             None if k["change_pct"] is None else f"{k['change_pct']:+.1f}%")
    if k["groups"] > 1:
        st.caption(f"Lowest {group}: {k['worst_group']} ({fmt(k['worst_group_value'])})")
    if len(alerts):
        st.warning(f"🚨 {len(alerts)} alert(s) for the latest report. See the Alerts tab.")
    else:
        st.success("✅ No alerts for the latest report.")

with t2:
    if len(p) < 2:
        st.info(f"Only {len(p)} day found, so there is no trend yet. "
                f"Dates found: {', '.join(map(str, p.index))}. "
                "A trend needs the days to be separate: either one file per day, or a file that shows "
                "each day on its own (a date column, or a column for each day). "
                "You can also try 'Where do the dates come from?' under Advanced in the left panel.")
    else:
        tr = p.reset_index()
        tr.columns = ["Day", "Value"]
        tr["Change vs previous day %"] = (tr["Value"].pct_change() * 100).round(1)
        plot = tr.assign(Day=as_days(tr["Day"]))
        fig = px.line(plot, x="Day", y="Value", markers=True, title=f"Total {label} per day",
                      labels={"Value": label})
        fig.update_traces(line_color=BRAND_BLACK, marker_color=BRAND_GREEN)
        st.plotly_chart(style_days(fig, plot["Day"]), use_container_width=True)

        gp, moves = by_group_period(d), station_moves(d)
        names = sorted(gp["Group"].unique())
        mode = st.radio(f"Which {group}s to show", ["All", "Top 5", "Biggest risers", "Biggest fallers",
                                                    "I will choose"], horizontal=True)
        if mode == "Top 5":
            show = list(g.head(5).index)
        elif mode == "Biggest risers":
            show = list(moves.sort_values("Change %", ascending=False).head(3)["Name"])
        elif mode == "Biggest fallers":
            show = list(moves.sort_values("Change %").head(3)["Name"])
        elif mode == "I will choose":
            show = st.multiselect(f"Pick {group}s", names, default=names[:3])
        else:
            show = names
        sel = gp[gp["Group"].isin(show)]
        if sel.empty:
            st.info(f"No {group}s to show with this choice.")
        else:
            sel = sel.assign(Day=as_days(sel["Day"]))
            fig = px.line(sel, x="Day", y="Value", color="Group", markers=True,
                          color_discrete_map=COLORS, title=f"{label} per day, by {group}",
                          labels={"Group": group.capitalize(), "Value": label})
            fig.update_layout(legend=dict(orientation="h", y=-0.25, title_text=""))
            st.plotly_chart(style_days(fig, sel["Day"]), use_container_width=True)

        if len(moves):
            st.markdown(f"**How each {group} changed, first day to last day**")
            c1, c2 = st.columns(2)
            cols_ = ["Name", "First", "Last", "Change %"]
            c1.caption("Rising fastest")
            c1.dataframe(moves.sort_values("Change %", ascending=False).head(3)[cols_].round(0),
                         hide_index=True, use_container_width=True)
            c2.caption("Falling fastest")
            c2.dataframe(moves.sort_values("Change %").head(3)[cols_].round(0),
                         hide_index=True, use_container_width=True)
        st.markdown("**Day-by-day change**")
        st.dataframe(tr.rename(columns={"Value": label}), hide_index=True, use_container_width=True)

with t3:
    gt = g.rename("Total").reset_index().rename(columns={"Group": "Name"})
    gt["Share %"] = (gt["Total"] / gt["Total"].sum() * 100).round(1)
    left, right = st.columns([3, 2])
    fig3 = px.bar(gt.sort_values("Total"), x="Total", y="Name", orientation="h", color="Name",
                  color_discrete_map=COLORS, title=f"{label} by {group}",
                  labels={"Total": label, "Name": group})
    fig3.update_layout(showlegend=False)
    left.plotly_chart(fig3, use_container_width=True)
    show = gt.rename(columns={"Name": f"{group} ", "Total": f"{label} (total)"})
    right.dataframe(show, hide_index=True, use_container_width=True)

with t4:
    st.caption(f"Checks the latest report ({k['latest_label']}) against your target and against each "
               f"{group}'s own history. Set the target and sensitivity in the left panel.")
    if len(alerts):
        for r in alerts.itertuples():
            (st.error if r.Level == "High" else st.warning)(f"**{r.Name}**: {r.Why}")
        st.dataframe(alerts, hide_index=True, use_container_width=True)
    else:
        st.success("Nothing to flag: every " + group + " is within its normal range.")
    if target:
        st.subheader(f"How often each {group} reached the target of {fmt(target)} per day")
        tt = target_table(d, target)
        st.dataframe(tt, hide_index=True, use_container_width=True)
        st.plotly_chart(px.bar(tt, x="Name", y="Hit rate %", range_y=[0, 100],
                               title="Days target met (%)",
                               color_discrete_sequence=[BRAND_GREEN]), use_container_width=True)

with t5:
    st.subheader("Reports to send")
    c1, c2 = st.columns(2)
    c1.download_button("📗 Download Excel report", excel_bytes(d, label, group, alerts, target),
                       "sales_report.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    c2.download_button("📕 Download PDF report", pdf_bytes(d, label, group, alerts, target),
                       "sales_report.pdf", "application/pdf")
    st.caption("Both include the summary, key numbers, alerts and trends for the dates and "
               f"{group}s currently selected in the left panel.")
    st.subheader("Detailed automatic report for each file")
    pick = st.selectbox("Choose a saved file", [s["name"] for s in saved], key="pick_report")
    try:
        html_doc = full_report(pick, history.read_file(pick))
        st.download_button(f"⬇️ Detailed report for {pick}", html_doc, f"{Path(pick).stem}_report.html",
                           "text/html", key="dl_pick")
    except Exception as ex:
        st.warning(f"{pick}: {ex}")

with t6:
    st.caption("Everything you added is kept here, so you only add each day once. The files live in the "
               "'history' folder next to app.py. Back that folder up.")
    info = raw.groupby("Source file").agg(start=("File date", "first"), days=("File days", "first"),
                                          rows=("File days", "size"))
    table = []
    for s in saved:
        row = info.loc[Path(s["name"]).stem] if Path(s["name"]).stem in info.index else None
        table.append({"File": s["name"],
                      "Starts": "" if row is None or pd.isna(row["start"]) else str(row["start"].date()),
                      "Days covered": "" if row is None else int(row["days"]),
                      "Rows read": 0 if row is None else int(row["rows"]),
                      "Added on": s["added"].replace("T", " ")})
    st.dataframe(pd.DataFrame(table), hide_index=True, use_container_width=True)
    st.subheader("Remove files")
    to_remove = st.multiselect("Pick the files to remove (for example one added by mistake)",
                               [s["name"] for s in saved])
    if to_remove and st.button(f"Remove {len(to_remove)} file(s)"):
        history.remove(to_remove)
        for n in to_remove:
            st.session_state["seen"].pop(n, None)
        st.rerun()
    with st.expander("Remove everything"):
        sure = st.checkbox("Yes, delete ALL saved files. This cannot be undone.")
        if sure and st.button("Delete all saved files"):
            history.remove([s["name"] for s in saved])
            st.session_state["seen"].clear()
            st.rerun()

    with st.expander("🔎 Check the numbers (the data behind every chart)"):
        st.caption("One row per station per file, after cleaning names and removing TOTAL rows. "
                   "If a chart looks wrong, compare these rows with your original file.")
        vlabel = label if label.lower() != group.lower() else f"{label} (value)"
        view = d.rename(columns={"Group": group.capitalize(), "Value": vlabel, "Period": "Date",
                                 "Days": "Days covered", "Source file": "File"})
        view["Date"] = view["Date"].dt.date
        view = view[["Date", group.capitalize(), vlabel, "Days covered", "File"]]
        st.dataframe(view, hide_index=True, use_container_width=True)
        st.download_button("⬇️ Download these rows as CSV", view.to_csv(index=False).encode("utf-8"),
                           "checked_numbers.csv", "text/csv")
