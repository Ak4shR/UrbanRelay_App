"""Streamlit dashboard for evaluation results and live operations.

    streamlit run dashboard/app.py

Reads the latest ``reports/eval_report.json`` (written by ``urbanrelay-eval``) and, if
``URBANRELAY_API`` points at a running API, the live work-order queue.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

REPORT = Path(os.getenv("EVAL_REPORT", "reports/eval_report.json"))
API = os.getenv("URBANRELAY_API", "http://localhost:8000").rstrip("/")
SYSTEM, BASELINE = "#5b8def", "#c98a55"  # validated two-series palette

st.set_page_config(page_title="Repair Dispatch evaluation", layout="wide")
st.title("Repair Dispatch evaluation")
st.caption(
    "Multi-agent dispatch versus a single-pass baseline, scored against the city's own repair records."
)


@st.cache_data(ttl=60)
def load_report(path: str) -> dict | None:
    p = Path(path)
    return json.loads(p.read_text()) if p.exists() else None


report = load_report(str(REPORT))
if report is None:
    st.info("No evaluation report yet. Run `urbanrelay-eval` to create reports/eval_report.json.")
else:
    sysm, basem = report["system"]["metrics"], report["baseline"]["metrics"]
    data = report["data"]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Real requests evaluated", data["reports_evaluated"])
    c2.metric(
        "Crew dispatches",
        sysm.get("crew_dispatches"),
        delta=(sysm.get("crew_dispatches") or 0) - (basem.get("crew_dispatches") or 0),
        delta_color="inverse",
    )
    c3.metric("Duplicate F1", f"{(sysm['duplicate_detection']['f1'] or 0):.2f}")
    c4.metric("Critic revisions", report["system"]["critic_revisions"])

    rows = [
        ("Duplicate detection F1", sysm["duplicate_detection"]["f1"], basem["duplicate_detection"]["f1"]),
        ("Dispatch precision", sysm.get("dispatch_precision"), basem.get("dispatch_precision")),
        (
            "Wasted dispatch rate (lower is better)",
            sysm.get("wasted_dispatch_rate"),
            basem.get("wasted_dispatch_rate"),
        ),
        ("Actionability AUC", sysm.get("actionability_auc"), basem.get("actionability_auc")),
        ("Routing accuracy", sysm.get("routing_accuracy"), basem.get("routing_accuracy")),
    ]
    df = pd.DataFrame(rows, columns=["Metric", "Multi-agent system", report["baseline"]["name"]])
    fig = go.Figure()
    for col, color in ((df.columns[1], SYSTEM), (df.columns[2], BASELINE)):
        fig.add_bar(
            y=df["Metric"],
            x=df[col].fillna(0),
            name=col,
            orientation="h",
            marker_color=color,
            hovertemplate="%{y}: %{x:.3f}<extra>" + col + "</extra>",
        )
    fig.update_layout(
        barmode="group",
        height=360,
        margin=dict(l=10, r=10, t=10, b=10),
        xaxis_range=[0, 1],
        legend=dict(orientation="h", y=-0.15),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.dataframe(df, hide_index=True, use_container_width=True)

    st.subheader("LLM-as-judge")
    sj, bj = report["system"]["judge"], report["baseline"]["judge"]
    if sj.get("status") == "ok":
        st.dataframe(
            pd.DataFrame(
                {
                    "Criterion": ["evidence", "priority_fit", "actionability", "overall"],
                    "System": [sj.get(k) for k in ("evidence", "priority_fit", "actionability", "overall")],
                    "Baseline": [bj.get(k) for k in ("evidence", "priority_fit", "actionability", "overall")],
                }
            ),
            hide_index=True,
        )
    else:
        st.write(f"Judge {sj.get('status')}: {sj.get('reason', '')}")
    with st.expander("Raw report"):
        st.json(report)

st.divider()
st.subheader("Live work orders")
try:
    orders = requests.get(f"{API}/api/work-orders", timeout=3).json()
    if orders:
        live = pd.DataFrame(orders)[
            ["id", "level", "category", "address", "crew_name", "eta_minutes", "status"]
        ]
        st.dataframe(live.sort_values("level"), hide_index=True, use_container_width=True)
    else:
        st.write("The API is running but has no work orders yet.")
except (requests.RequestException, ValueError, KeyError):
    st.write(f"No API reachable at {API}. Start it with `urbanrelay-api` to see live work orders.")
