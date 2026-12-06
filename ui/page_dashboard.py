"""Dashboard page: KPIs and charts built from the investigation history."""

import altair as alt
import pandas as pd
import streamlit as st
from shared import STATUS_NAMES, call, column_labels, jira_map

SEV_ORDER = ["Critical", "High", "Medium", "Low", "Pending"]
SEV_COLOURS = ["#C0392B", "#E67E22", "#D6A400", "#27965A", "#9AA3B2"]
BLUE = "#3B6FD4"


def short(text: str, n: int = 48) -> str:
    return text if len(text) <= n else text[: n - 1] + "..."


def bar_h(data: pd.DataFrame, y: str, x: str, x_title: str, colour=BLUE, order=None):
    """Horizontal bars with the value written at the end of each bar."""
    base = alt.Chart(data).encode(
        y=alt.Y(f"{y}:N", sort=order or "-x", title=None,
                axis=alt.Axis(labelLimit=280, labelOverlap=False)),
        x=alt.X(f"{x}:Q", title=x_title, axis=alt.Axis(tickMinStep=1)),
        tooltip=[alt.Tooltip(f"{y}:N", title="Name"), alt.Tooltip(f"{x}:Q", title=x_title)])
    bars = base.mark_bar(color=colour, cornerRadiusEnd=3, size=18)
    labels = base.mark_text(align="left", dx=4, fontSize=12).encode(text=f"{x}:Q")
    return (bars + labels).properties(height=alt.Step(34))


def show_dashboard(rows: list[dict]):
    df = pd.DataFrame(rows)
    for column in ("severity", "top_cause", "seconds", "tokens", "jira_key", "decided"):
        if column not in df:  # an API that is not restarted yet will not send these
            df[column] = None
    df["when"] = pd.to_datetime(df["created"], utc=True)
    first_day, last_day = df["when"].min().date(), df["when"].max().date()
    span = st.date_input("Date range", (first_day, last_day), key="dash_dates")
    picked = list(span) if isinstance(span, (list, tuple)) else [span]
    day = df["when"].dt.date
    df = df[(day >= picked[0]) & (day <= picked[-1])].sort_values("when").copy()
    df = df[~df["status"].isin(["inbox", "dismissed"])]  # tickets nobody investigated yet
    if df.empty:
        st.info("No investigations in this date range.")
        return

    df["day"] = df["when"].dt.strftime("%Y-%m-%d")
    df["severity"] = df["severity"].fillna("Pending")
    df["state"] = df["status"].map(STATUS_NAMES).fillna(df["status"])
    df["label"] = df["id"].str[:6]
    decided = df[df["decided"].notna()].copy()
    decided["minutes"] = (pd.to_datetime(decided["decided"], utc=True)
                          - decided["when"]).dt.total_seconds() / 60
    reported = df[df["seconds"].notna()]
    approved, rejected = (df["status"] == "ticketed").sum(), (df["status"] == "rejected").sum()

    k = st.columns(4)
    k[0].metric("Investigations", len(df))
    k[1].metric("Awaiting approval", int((df["status"] == "awaiting_approval").sum()))
    k[2].metric("Approved (Jira)", int(approved))
    k[3].metric("Rejected", int(rejected))
    k = st.columns(4)
    k[0].metric("Approval rate", f"{approved / (approved + rejected):.0%}"
                if approved + rejected else "-")
    k[1].metric("Critical or High", int(df["severity"].isin(["Critical", "High"]).sum()))
    k[2].metric("Avg time to report", f"{reported['seconds'].mean():.1f} s"
                if len(reported) else "-")
    k[3].metric("Median time to decision", f"{decided['minutes'].median():.1f} min"
                if len(decided) else "-")
    st.divider()

    sev_scale = alt.Scale(domain=SEV_ORDER, range=SEV_COLOURS)
    left, right = st.columns(2)
    with left:
        st.markdown("##### Investigations per day, by severity")
        st.altair_chart(alt.Chart(df).mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3)
                        .encode(x=alt.X("day:O", title=None, axis=alt.Axis(labelAngle=0)),
                                y=alt.Y("count():Q", title="Investigations",
                                        axis=alt.Axis(tickMinStep=1)),
                                color=alt.Color("severity:N", scale=sev_scale,
                                                legend=alt.Legend(title=None, orient="top")),
                                order=alt.Order("severity:N", sort="descending"),
                                tooltip=["day:O", "severity:N", "count():Q"])
                        .properties(height=300))
    with right:
        st.markdown("##### Severity mix")
        mix = df["severity"].value_counts().rename_axis("severity").reset_index(name="count")
        st.altair_chart(_colour_by_severity(mix, sev_scale))

    left, right = st.columns(2)
    with left:
        st.markdown("##### Status")
        status = df["state"].value_counts().rename_axis("state").reset_index(name="count")
        st.altair_chart(bar_h(status, "state", "count", "Investigations"))
    with right:
        st.markdown("##### Most likely root causes")
        causes = df["top_cause"].dropna().map(short).value_counts().head(8)
        if causes.empty:
            st.info("No reports yet.")
        else:
            st.altair_chart(bar_h(causes.rename_axis("cause").reset_index(name="count"),
                                  "cause", "count", "Investigations"))

    jira = jira_map()
    tickets = df[df["jira_key"].notna()].copy()
    tickets["jira_status"] = tickets["jira_key"].map(lambda k: jira.get(k, {}).get("status"))
    tickets["assignee"] = tickets["jira_key"].map(
        lambda k: (jira[k]["assignee"] or "Unassigned") if k in jira else None)
    left, right = st.columns(2)
    with left:
        st.markdown("##### Jira ticket progress")
        counts = tickets["jira_status"].dropna().value_counts()
        if counts.empty:
            st.info("No Jira status yet. Approve an investigation to create a ticket.")
        else:
            st.altair_chart(bar_h(counts.rename_axis("status").reset_index(name="count"),
                                  "status", "count", "Tickets"))
    with right:
        st.markdown("##### Jira tickets by assignee")
        counts = tickets["assignee"].dropna().value_counts()
        if counts.empty:
            st.info("No Jira status yet. Approve an investigation to create a ticket.")
        else:
            st.altair_chart(bar_h(counts.rename_axis("assignee").reset_index(name="count"),
                                  "assignee", "count", "Tickets"))

    left, right = st.columns(2)
    with left:
        st.markdown("##### Time to report (seconds, dashed line = average)")
        if reported.empty:
            st.info("No reports yet.")
        else:
            bars = alt.Chart(reported).mark_bar(color=BLUE, cornerRadiusTopLeft=3,
                                                cornerRadiusTopRight=3, size=22).encode(
                x=alt.X("label:N", sort=None, title="Investigation", axis=alt.Axis(labelAngle=0)),
                y=alt.Y("seconds:Q", title="Seconds"),
                tooltip=["id:N", "day:O", "seconds:Q", "severity:N"])
            mean = alt.Chart(pd.DataFrame({"m": [reported["seconds"].mean()]})).mark_rule(
                strokeDash=[5, 4], color="#6B7385").encode(y="m:Q")
            st.altair_chart((bars + mean).properties(height=280))
    with right:
        st.markdown("##### Tokens per investigation")
        if reported.empty:
            st.info("No reports yet.")
        else:
            st.altair_chart(alt.Chart(reported).mark_line(
                color=BLUE, point=alt.OverlayMarkDef(color=BLUE, size=70)).encode(
                x=alt.X("label:N", sort=None, title="Investigation", axis=alt.Axis(labelAngle=0)),
                y=alt.Y("tokens:Q", title="Tokens", scale=alt.Scale(zero=False)),
                tooltip=["id:N", "day:O", "tokens:Q", "severity:N"]).properties(height=280))

    st.markdown("##### Time from report to decision (minutes)")
    if decided.empty:
        st.info("No decisions yet.")
    else:
        st.altair_chart(alt.Chart(decided).mark_bar(
            color=BLUE, cornerRadiusTopLeft=3, cornerRadiusTopRight=3, size=22).encode(
            x=alt.X("label:N", sort=None, title="Investigation", axis=alt.Axis(labelAngle=0)),
            y=alt.Y("minutes:Q", title="Minutes"),
            color=alt.Color("state:N", legend=alt.Legend(title=None, orient="top"),
                            scale=alt.Scale(domain=["Approved", "Rejected"],
                                            range=[BLUE, "#9AA3B2"])),
            tooltip=["id:N", "state:N", alt.Tooltip("minutes:Q", format=".1f")])
            .properties(height=260))

    st.markdown("##### Latest investigations")
    latest = df.sort_values("when", ascending=False).head(8)
    latest = latest.assign(created=latest["when"].dt.strftime("%Y-%m-%d %H:%M"),
                           jira=latest["jira_key"].fillna(""))
    shown = ["id", "created", "description", "severity", "state", "jira"]
    st.dataframe(latest[shown], use_container_width=True, hide_index=True,
                 column_config=column_labels(shown))


def _colour_by_severity(mix: pd.DataFrame, scale: alt.Scale):
    base = alt.Chart(mix).encode(
        y=alt.Y("severity:N", sort=[s for s in SEV_ORDER if s in set(mix["severity"])],
                title=None, axis=alt.Axis(labelOverlap=False)),
        x=alt.X("count:Q", title="Investigations", axis=alt.Axis(tickMinStep=1)),
        tooltip=["severity:N", "count:Q"])
    bars = base.mark_bar(cornerRadiusEnd=3, size=18).encode(
        color=alt.Color("severity:N", scale=scale, legend=None))
    labels = base.mark_text(align="left", dx=4, fontSize=12).encode(text="count:Q")
    return (bars + labels).properties(height=alt.Step(34))


def render():
    st.header("Dashboard")
    history_rows = call("GET", "/investigations")
    if history_rows:
        show_dashboard(history_rows)
    else:
        st.info("No investigations yet. Run one on the Investigate page.")
