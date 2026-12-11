"""exports.py - Excel and PDF versions of the report."""
import io
from xml.sax.saxutils import escape

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from insights import by_group, by_group_period, by_period, fmt, kpis, plain_summary


def _tables(d, group):
    g = by_group(d)
    by_g = g.rename("Total").reset_index().rename(columns={"Group": group})
    by_g["Share %"] = (by_g["Total"] / by_g["Total"].sum() * 100).round(1)
    p = by_period(d).rename("Per day").reset_index().rename(columns={by_period(d).index.name or "index": "Day"})
    p.columns = ["Day", "Per day"]
    p["Change vs previous day %"] = (p["Per day"].pct_change() * 100).round(1)
    gp = by_group_period(d)
    grid = gp.pivot(index="Day", columns="Group", values="Value").reset_index()
    return by_g, p, grid


def make_excel(d, label, group, alerts, target):
    k = kpis(d)
    by_g, p, grid = _tables(d, group)
    summary = pd.DataFrame({"What the data says": plain_summary(d, label, group)})
    key = pd.DataFrame([["Total " + label, k["total"]], ["Average per day", k["avg_per_day"]],
                        ["Days covered", k["days"]], [f"Number of {group}s", k["groups"]],
                        [f"Top {group}", k["best_group"]], [f"Lowest {group}", k["worst_group"]]],
                       columns=["Key number", "Value"])
    data = d.copy()
    data["Period"] = data["Period"].dt.strftime("%Y-%m-%d")
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Summary", index=False)
        key.to_excel(xw, sheet_name="Summary", index=False, startrow=len(summary) + 3)
        safe_group = str(group)

# Remove characters that Excel does not allow in sheet names
for char in ['\\', '/', '?', '*', ':', '[', ']']:
    safe_group = safe_group.replace(char, '_')

# Limit worksheet name to 31 characters
sheet_name = f"By {safe_group}"[:31]

by_g.to_excel(
    xw,
    sheet_name=sheet_name,
    index=False
)
        p.to_excel(xw, sheet_name="By day", index=False)
        grid.to_excel(xw, sheet_name=f"{group} per day"[:31], index=False)
        (alerts if len(alerts) else pd.DataFrame({"Alerts": ["No alerts"]})).to_excel(xw, sheet_name="Alerts", index=False)
        data.to_excel(xw, sheet_name="Data", index=False)
        for ws in xw.book.worksheets:
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="17A34A")
            ws.freeze_panes = "A2"
            for i, col in enumerate(ws.columns, 1):
                width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
                ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 10), 70 if i == 1 and ws.title == "Summary" else 40)
                for c in col:
                    if isinstance(c.value, float):
                        c.number_format = "#,##0.0" if abs(c.value) < 1000 else "#,##0"
    return buf.getvalue()


def _png(fig):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def make_pdf(d, label, group, alerts, target):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    k = kpis(d)
    by_g, p, _ = _tables(d, group)
    gp = by_group_period(d)
    ss = getSampleStyleSheet()
    story = [Paragraph(escape(f"{label.title()} report"), ss["Title"]),
             Paragraph(escape(f"{p['Day'].iloc[0]} to {p['Day'].iloc[-1]}  |  {k['days']} day(s)  |  "
                              f"{k['groups']} {group}(s)"), ss["Normal"]), Spacer(1, 12),
             Paragraph("What the data says", ss["Heading2"])]
    for line in plain_summary(d, label, group):
        story.append(Paragraph("&bull; " + escape(line), ss["Normal"]))
    story += [Spacer(1, 10), Paragraph("Key numbers", ss["Heading2"])]

    def table(rows, head="#17A34A", widths=None):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(head)),
                               ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                               ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
                               ("FONTSIZE", (0, 0), (-1, -1), 9),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F2")])]))
        return t

    story.append(table([["Item", "Value"], [f"Total {label}", fmt(k["total"])],
                        ["Average per day", fmt(k["avg_per_day"])], [f"Top {group}", f"{k['best_group']} ({fmt(k['best_group_value'])})"],
                        [f"Lowest {group}", f"{k['worst_group']} ({fmt(k['worst_group_value'])})"]],
                       widths=[6 * cm, 9 * cm]))
    story.append(Spacer(1, 10))

    story.append(Paragraph("Alerts", ss["Heading2"]))
    if len(alerts):
        rows = [["Name", "Level", "Why"]] + [[str(r.Name), r.Level, Paragraph(escape(r.Why), ss["Normal"])] for r in alerts.itertuples()]
        story.append(table(rows, head="#D9534F", widths=[4 * cm, 2 * cm, 11 * cm]))
    else:
        story.append(Paragraph("No alerts.", ss["Normal"]))
    if target:
        story.append(Paragraph(escape(f"Daily target per {group}: {fmt(target)}"), ss["Normal"]))

    fig, ax = plt.subplots(figsize=(7, max(2.2, 0.4 * len(by_g))))
    by_g.sort_values("Total").plot.barh(x=group, y="Total", ax=ax, legend=False, color="#17A34A")
    ax.set_title(f"{label} by {group}"); ax.set_ylabel("")
    story += [Spacer(1, 10), Image(_png(fig), width=15 * cm, height=15 * cm * fig.get_size_inches()[1] / 7)]

    if len(p) > 1:
        fig, ax = plt.subplots(figsize=(7, 3))
        ax.plot(p["Day"], p["Per day"], marker="o", color="#111111", markerfacecolor="#17A34A")
        ax.set_title(f"Total {label} per day"); ax.tick_params(axis="x", rotation=45)
        story.append(Image(_png(fig), width=15 * cm, height=15 * cm * 3 / 7))
        if gp["Group"].nunique() <= 10:
            fig, ax = plt.subplots(figsize=(7, 3.4))
            for name, part in gp.groupby("Group", sort=False):
                ax.plot(part["Day"], part["Value"], marker="o", label=str(name))
            ax.set_title(f"{label} per day, by {group}"); ax.tick_params(axis="x", rotation=45)
            ax.legend(fontsize=7, ncol=2)
            story.append(Image(_png(fig), width=15 * cm, height=15 * cm * 3.4 / 7))

    story += [Spacer(1, 8), Paragraph(f"By {group}", ss["Heading2"]),
              table([[group, "Total", "Share %"]] + [[str(r[0]), fmt(r[1]), f"{r[2]:.1f}"] for r in by_g.itertuples(index=False)],
                    widths=[7 * cm, 5 * cm, 3 * cm])]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2 * cm, bottomMargin=2 * cm).build(story)
    return buf.getvalue()
