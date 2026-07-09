import streamlit as st
import plotly.graph_objects as go
import plotly.express as px
import pandas as pd
from sqlalchemy import create_engine, text

# ─────────────────────────────────────────────
# PAGE CONFIG
# ─────────────────────────────────────────────
st.set_page_config(layout="wide", page_title="OEE Universal Analyzer", page_icon="🏭")

# ─────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────
OEE_WORLD_CLASS = 85.0
OEE_GOOD        = 70.0
OEE_AVERAGE     = 50.0
AVAIL_TARGET    = 90.0
PERF_TARGET     = 95.0
QUALITY_TARGET  = 99.0

# ─────────────────────────────────────────────
# DATABASE CONNECTION
# This app NEVER accepts file uploads. All data lives in PostgreSQL.
# To load or update data, run load_csv_to_db.py separately (outside the app).
#
# The connection string is NEVER hardcoded in this file. It must be supplied
# via Streamlit secrets (.streamlit/secrets.toml locally, or the "Secrets"
# panel when deployed on Streamlit Community Cloud / Streamlit-in-Snowflake).
#
# secrets.toml should contain a single line:
#   DB_URL = "postgresql+psycopg2://<user>:<password>@<host>:<port>/<dbname>"
#
# See secrets.toml.example in this repo for the format. Never commit the
# real secrets.toml file — it is already listed in .gitignore.
# ─────────────────────────────────────────────
@st.cache_resource
def get_engine():
    if "DB_URL" not in st.secrets:
        st.error(
            "❌ No database configured.\n\n"
            "Add a `DB_URL` entry to `.streamlit/secrets.toml` (local) or to "
            "this app's **Secrets** settings (deployed). See "
            "`secrets.toml.example` in the repo for the exact format."
        )
        st.stop()
    db_url = st.secrets["DB_URL"]
    return create_engine(db_url, pool_pre_ping=True)


def ensure_schema(engine):
    """Creates tables if they don't exist yet (safe to call every run)."""
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS machines (
                machine_id              VARCHAR(20) PRIMARY KEY,
                company                  VARCHAR(100) NOT NULL,
                sector                   VARCHAR(50)  NOT NULL,
                country                  VARCHAR(50)  NOT NULL,
                floor                    VARCHAR(50)  NOT NULL,
                machine_type             VARCHAR(100) NOT NULL,
                ideal_cycle_time_sec     NUMERIC      NOT NULL CHECK (ideal_cycle_time_sec > 0),
                oee_target               NUMERIC      NOT NULL
            );
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS production_shifts (
                id                       SERIAL PRIMARY KEY,
                machine_id               VARCHAR(20) NOT NULL REFERENCES machines(machine_id) ON DELETE CASCADE,
                date                     DATE         NOT NULL,
                shift_name               VARCHAR(20)  NOT NULL,
                operator                 VARCHAR(100),
                shift_hrs                NUMERIC      NOT NULL CHECK (shift_hrs > 0),
                break_downtime_hrs       NUMERIC      NOT NULL DEFAULT 0 CHECK (break_downtime_hrs >= 0),
                changeover_downtime_hrs  NUMERIC      NOT NULL DEFAULT 0 CHECK (changeover_downtime_hrs >= 0),
                unplanned_downtime_hrs   NUMERIC      NOT NULL DEFAULT 0 CHECK (unplanned_downtime_hrs >= 0),
                total_parts_produced     INTEGER      NOT NULL CHECK (total_parts_produced >= 0),
                scrap_parts              INTEGER      NOT NULL DEFAULT 0 CHECK (scrap_parts >= 0),
                rework_parts             INTEGER      NOT NULL DEFAULT 0 CHECK (rework_parts >= 0),
                customer_demand          INTEGER      NOT NULL DEFAULT 0 CHECK (customer_demand >= 0),
                UNIQUE (machine_id, date, shift_name)
            );
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_shifts_machine_id ON production_shifts(machine_id);"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS idx_shifts_date ON production_shifts(date);"))


@st.cache_data(ttl=60)
def load_joined_data(_engine):
    """The app's ONLY data source: machines JOIN production_shifts, straight from Postgres."""
    query = """
        SELECT s.id, s.machine_id, s.date, s.shift_name, s.operator,
               s.shift_hrs, s.break_downtime_hrs, s.changeover_downtime_hrs,
               s.unplanned_downtime_hrs, s.total_parts_produced, s.scrap_parts,
               s.rework_parts, s.customer_demand,
               m.company, m.sector, m.country, m.floor, m.machine_type,
               m.ideal_cycle_time_sec, m.oee_target
        FROM production_shifts s
        JOIN machines m ON s.machine_id = m.machine_id
        ORDER BY s.date, s.machine_id
    """
    return pd.read_sql(query, _engine)


@st.cache_data(ttl=60)
def get_db_counts(_engine):
    n_machines = pd.read_sql("SELECT COUNT(*) AS n FROM machines", _engine)["n"][0]
    n_shifts   = pd.read_sql("SELECT COUNT(*) AS n FROM production_shifts", _engine)["n"][0]
    last_date  = pd.read_sql("SELECT MAX(date) AS d FROM production_shifts", _engine)["d"][0]
    return n_machines, n_shifts, last_date

# ─────────────────────────────────────────────
# OEE ENGINE (domain logic — unchanged, stays in Python)
# ─────────────────────────────────────────────
def calculate_oee(row):
    try:
        ideal_cycle   = float(row["ideal_cycle_time_sec"])
        oee_target    = float(row["oee_target"])
        shift_hrs     = float(row["shift_hrs"])
        break_dt      = float(row["break_downtime_hrs"])
        changeover_dt = float(row["changeover_downtime_hrs"])
        unplanned_dt  = float(row["unplanned_downtime_hrs"])
        total_parts   = int(row["total_parts_produced"])
        scrap         = int(row["scrap_parts"])
        rework        = int(row["rework_parts"])
        demand        = int(row["customer_demand"])

        errors = []
        if shift_hrs <= 0:                                          errors.append("shift_hrs must be > 0")
        if break_dt < 0:                                             errors.append("break_downtime_hrs cannot be negative")
        if changeover_dt < 0:                                        errors.append("changeover_downtime_hrs cannot be negative")
        if unplanned_dt < 0:                                         errors.append("unplanned_downtime_hrs cannot be negative")
        if break_dt >= shift_hrs:                                    errors.append("break_downtime_hrs must be < shift_hrs")
        if (changeover_dt + unplanned_dt) > (shift_hrs - break_dt):  errors.append("changeover_downtime_hrs + unplanned_downtime_hrs exceeds available time")
        if (scrap + rework) > total_parts:                           errors.append("scrap + rework cannot exceed total_parts_produced")
        if ideal_cycle <= 0:                                         errors.append("ideal_cycle_time_sec must be > 0")
        if errors:
            return {"error": " | ".join(errors)}

        warnings = []

        planned_sec   = (shift_hrs - break_dt) * 3600
        downtime_sec  = (changeover_dt + unplanned_dt) * 3600
        operating_sec = max(0.0, planned_sec - downtime_sec)
        availability  = (operating_sec / planned_sec) * 100 if planned_sec > 0 else 0.0

        if operating_sec > 0 and total_parts > 0:
            perf_raw = (total_parts * ideal_cycle / operating_sec) * 100
            if perf_raw > 100:
                warnings.append(f"Performance {perf_raw:.1f}% — check ideal cycle time or part counter")
            performance = min(100.0, perf_raw)
        else:
            performance = 0.0
            if operating_sec > 0:
                warnings.append("Sensor alert: machine running but 0 parts counted")

        good_parts = max(0, total_parts - scrap - rework)
        quality    = (good_parts / total_parts * 100) if total_parts > 0 else 0.0
        oee        = (availability / 100) * (performance / 100) * (quality / 100) * 100

        takt_sec         = planned_sec / demand if demand > 0 else 0
        actual_cycle_sec = operating_sec / total_parts if total_parts > 0 else 0
        is_bottleneck    = takt_sec > 0 and ideal_cycle > takt_sec
        if is_bottleneck:
            warnings.append(f"Bottleneck: ideal cycle {ideal_cycle}s > takt {takt_sec:.1f}s")

        gaps = {
            "Availability": AVAIL_TARGET - availability,
            "Performance":  PERF_TARGET  - performance,
            "Quality":      QUALITY_TARGET - quality
        }
        weakest = max(gaps, key=gaps.get)
        actions = {
            "Availability": "Investigate top breakdown causes. Start Preventive Maintenance program.",
            "Performance":  "Check tooling wear and minor stoppages. Machine running below ideal speed.",
            "Quality":      "Identify top defect type. Review tooling and work instructions.",
        }

        def mins(s): return round(s / 60, 1)
        breakdown   = unplanned_dt * 3600
        setup       = changeover_dt * 3600
        speed_loss  = max(0, operating_sec - (total_parts * ideal_cycle))
        scrap_loss  = scrap  * ideal_cycle
        rework_loss = rework * ideal_cycle

        oee_status = (
            "WORLD CLASS" if oee >= OEE_WORLD_CLASS else
            "GOOD"        if oee >= OEE_GOOD        else
            "AVERAGE"     if oee >= OEE_AVERAGE      else
            "POOR"
        )

        return {
            "oee":            round(oee, 2),
            "availability":   round(availability, 2),
            "performance":    round(performance, 2),
            "quality":        round(quality, 2),
            "good_parts":     good_parts,
            "gap_to_target":  round(oee - oee_target, 2),
            "gap_to_demand":  demand - good_parts,
            "oee_status":     oee_status,
            "takt_sec":       round(takt_sec, 2),
            "actual_cycle":   round(actual_cycle_sec, 2),
            "is_bottleneck":  is_bottleneck,
            "weakest_kpi":    weakest,
            "weakest_gap":    round(gaps[weakest], 2),
            "action":         actions[weakest],
            "loss_breakdowns":   mins(breakdown),
            "loss_setup":        mins(setup),
            "loss_speed":        mins(speed_loss),
            "loss_scrap":        mins(scrap_loss),
            "loss_rework":       mins(rework_loss),
            "warnings":          warnings,
            "error":             ""
        }
    except Exception as e:
        return {"error": str(e)}

# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────
def oee_color(v):
    if v is None or str(v) == "nan": return "#94a3b8"
    v = float(v)
    if v >= OEE_WORLD_CLASS: return "#22c55e"
    if v >= OEE_GOOD:        return "#84cc16"
    if v >= OEE_AVERAGE:     return "#f59e0b"
    return "#ef4444"

# ─────────────────────────────────────────────
# CSS
# ─────────────────────────────────────────────
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans:wght@400;600;700&display=swap');
html, body, [class*="css"] { font-family: 'IBM Plex Sans', sans-serif; }
h1,h2,h3 { font-family: 'IBM Plex Mono', monospace; }
.header {
    background: linear-gradient(135deg,#0f172a,#1e3a5f);
    border-left: 5px solid #38bdf8;
    border-radius: 12px;
    padding: 24px 32px;
    margin-bottom: 24px;
}
.header h1 { color:#f0f9ff; margin:0; font-size:1.6rem; }
.header p  { color:#94a3b8; margin:4px 0 0 0; font-size:0.88rem; }
.kpi { background:#0f172a; border-radius:10px; padding:18px; text-align:center; }
.kpi .lbl { color:#64748b; font-size:0.72rem; text-transform:uppercase; letter-spacing:1px; }
.kpi .val { color:#f0f9ff; font-size:1.85rem; font-family:'IBM Plex Mono',monospace; font-weight:600; }
.kpi .sub { color:#94a3b8; font-size:0.76rem; margin-top:2px; }
.db-badge { display:inline-block; background:#0f172a; color:#38bdf8; padding:3px 10px;
            border-radius:6px; font-family:'IBM Plex Mono',monospace; font-size:0.75rem; margin-left:8px; }
.status-bar { background:#f8fafc; border:1px solid #e2e8f0; border-radius:10px; padding:10px 18px;
              font-family:'IBM Plex Mono',monospace; font-size:0.8rem; color:#475569; margin-bottom:18px; }
</style>
""", unsafe_allow_html=True)

# ─────────────────────────────────────────────
# HEADER
# ─────────────────────────────────────────────
st.markdown("""
<div class="header">
    <h1>🏭 OEE Universal Analyzer <span class="db-badge">⚡ PostgreSQL</span></h1>
    <p>Live OEE dashboard — every number on this page is read directly from PostgreSQL. There is no file upload in this app.</p>
</div>
""", unsafe_allow_html=True)

# ─────────────────────────────────────────────
# DB CONNECTION + SCHEMA BOOTSTRAP
# ─────────────────────────────────────────────
try:
    engine = get_engine()
    ensure_schema(engine)
except Exception as e:
    st.error(f"❌ Could not connect to the database: {e}")
    st.info("Check your DB_URL in `.streamlit/secrets.toml` (local) or the app's Secrets settings (deployed).")
    st.stop()

n_machines, n_shifts, last_date = get_db_counts(engine)
st.markdown(
    f'<div class="status-bar">🗄️ Connected to PostgreSQL &nbsp;·&nbsp; '
    f'{n_machines} machines &nbsp;·&nbsp; {n_shifts} shift records &nbsp;·&nbsp; '
    f'latest data: {last_date}</div>',
    unsafe_allow_html=True
)

raw = load_joined_data(engine)

if raw.empty:
    st.warning(
        "⚠️ The database is empty. This app only reads — it does not load data. "
        "Run `load_csv_to_db.py` (outside this app) to populate the database, then refresh this page."
    )
    st.stop()

results = [calculate_oee(row) for _, row in raw.iterrows()]
result_cols = pd.DataFrame(results)
final_df = pd.concat([raw.reset_index(drop=True), result_cols], axis=1)

all_warnings = []
for idx, res in enumerate(results):
    mid = raw.iloc[idx]["machine_id"]
    if res.get("error"):
        all_warnings.append(f"{mid} ({raw.iloc[idx]['date']}): {res['error']}")
    else:
        for w in res.get("warnings", []):
            all_warnings.append(f"{mid} ({raw.iloc[idx]['date']}): {w}")

# ─────────────────────────────────────────────
# TABS — both read-only, both sourced from the same DB query above
# ─────────────────────────────────────────────
tab_dashboard, tab_table = st.tabs(["📊 Dashboard", "📋 Full Results"])

# ══════════════════════════════════════════════
# TAB 1 — DASHBOARD
# ══════════════════════════════════════════════
with tab_dashboard:
    valid = final_df[final_df["oee"].notna()].copy()

    f1, f2, f3 = st.columns(3)
    with f1:
        companies = ["All"] + sorted(valid["company"].unique().tolist())
        sel_co = st.selectbox("Company", companies)
    with f2:
        floors = ["All"] + sorted(valid["floor"].unique().tolist())
        sel_fl = st.selectbox("Floor", floors)
    with f3:
        machines_list = ["All"] + sorted(valid["machine_id"].unique().tolist())
        sel_ma = st.selectbox("Machine", machines_list)

    if sel_co != "All": valid = valid[valid["company"] == sel_co]
    if sel_fl != "All": valid = valid[valid["floor"]   == sel_fl]
    if sel_ma != "All": valid = valid[valid["machine_id"] == sel_ma]

    if valid.empty:
        st.warning("No data for selected filters.")
    else:
        if all_warnings:
            with st.expander(f"⚠️ {len(all_warnings)} Warnings"):
                for w in all_warnings:
                    st.markdown(f"- {w}")

        avg_oee   = valid["oee"].mean()
        avg_avail = valid["availability"].mean()
        avg_perf  = valid["performance"].mean()
        avg_qual  = valid["quality"].mean()
        bottlenecks = valid["is_bottleneck"].sum()

        k1,k2,k3,k4,k5 = st.columns(5)
        k1.markdown(f'<div class="kpi"><div class="lbl">Avg OEE</div><div class="val" style="color:{oee_color(avg_oee)}">{avg_oee:.1f}%</div><div class="sub">{len(valid)} shifts</div></div>', unsafe_allow_html=True)
        k2.markdown(f'<div class="kpi"><div class="lbl">Availability</div><div class="val">{avg_avail:.1f}%</div><div class="sub">Target {AVAIL_TARGET}%</div></div>', unsafe_allow_html=True)
        k3.markdown(f'<div class="kpi"><div class="lbl">Performance</div><div class="val">{avg_perf:.1f}%</div><div class="sub">Target {PERF_TARGET}%</div></div>', unsafe_allow_html=True)
        k4.markdown(f'<div class="kpi"><div class="lbl">Quality</div><div class="val">{avg_qual:.1f}%</div><div class="sub">Target {QUALITY_TARGET}%</div></div>', unsafe_allow_html=True)
        k5.markdown(f'<div class="kpi"><div class="lbl">Bottlenecks</div><div class="val" style="color:{"#ef4444" if bottlenecks>0 else "#22c55e"}">{int(bottlenecks)}</div><div class="sub">Machines flagged</div></div>', unsafe_allow_html=True)

        st.markdown("<br>", unsafe_allow_html=True)

        ch1, ch2 = st.columns(2)
        with ch1:
            st.subheader("OEE by Machine")
            mach = valid.groupby("machine_id")["oee"].mean().reset_index().sort_values("oee")
            fig = go.Figure(go.Bar(
                x=mach["oee"], y=mach["machine_id"], orientation="h",
                marker_color=[oee_color(v) for v in mach["oee"]],
                text=mach["oee"].round(1).astype(str)+"%", textposition="auto"
            ))
            fig.add_vline(x=85, line_dash="dash", line_color="#0f172a", annotation_text="85%")
            fig.update_layout(height=320, margin=dict(l=0,r=0,t=10,b=0),
                              plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig, use_container_width=True)

        with ch2:
            st.subheader("OEE by Floor")
            floor_avg = valid.groupby("floor")["oee"].mean().reset_index().sort_values("oee")
            fig2 = go.Figure(go.Bar(
                x=floor_avg["oee"], y=floor_avg["floor"], orientation="h",
                marker_color=[oee_color(v) for v in floor_avg["oee"]],
                text=floor_avg["oee"].round(1).astype(str)+"%", textposition="auto"
            ))
            fig2.add_vline(x=85, line_dash="dash", line_color="#0f172a")
            fig2.update_layout(height=320, margin=dict(l=0,r=0,t=10,b=0),
                               plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig2, use_container_width=True)

        st.subheader("OEE Trend Over Time")
        if valid["date"].nunique() > 1:
            trend = valid.sort_values("date")
            fig3 = px.line(trend, x="date", y="oee", color="machine_id",
                           markers=True, labels={"oee":"OEE %","date":"Date","machine_id":"Machine"})
            fig3.add_hline(y=85, line_dash="dot", line_color="green", annotation_text="85% target")
            fig3.update_layout(height=340, plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig3, use_container_width=True)
        else:
            st.info("Add more dates to your production data to see the trend chart.")

        st.subheader("Availability · Performance · Quality by Machine")
        apq = valid.groupby("machine_id")[["availability","performance","quality"]].mean().reset_index()
        fig4 = go.Figure()
        fig4.add_trace(go.Bar(name="Availability", x=apq["machine_id"], y=apq["availability"], marker_color="#38bdf8"))
        fig4.add_trace(go.Bar(name="Performance",  x=apq["machine_id"], y=apq["performance"],  marker_color="#818cf8"))
        fig4.add_trace(go.Bar(name="Quality",      x=apq["machine_id"], y=apq["quality"],       marker_color="#34d399"))
        fig4.update_layout(barmode="group", height=320,
                           plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig4, use_container_width=True)

        st.subheader("Six Big Losses — Total Minutes Lost")
        loss_vals   = [valid["loss_breakdowns"].sum(), valid["loss_setup"].sum(),
                       valid["loss_speed"].sum(),      valid["loss_scrap"].sum(),
                       valid["loss_rework"].sum()]
        loss_labels = ["Breakdowns","Setup/Adjust","Speed Loss","Scrap Loss","Rework Loss"]
        fig5 = go.Figure(go.Bar(
            x=loss_vals, y=loss_labels, orientation="h",
            marker_color="#f87171",
            text=[f"{v:.1f} min" for v in loss_vals], textposition="auto"
        ))
        fig5.update_layout(height=280, margin=dict(l=0,r=0,t=10,b=0),
                           plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
        st.plotly_chart(fig5, use_container_width=True)

        st.subheader("🚨 Machines Needing Attention")
        worst = valid.groupby("machine_id").agg(
            avg_oee      =("oee","mean"),
            shifts       =("oee","count"),
            weakest_kpi  =("weakest_kpi",  lambda x: x.mode()[0] if len(x)>0 else "—"),
            action       =("action",        lambda x: x.mode()[0] if len(x)>0 else "—")
        ).reset_index().sort_values("avg_oee")
        worst["avg_oee"] = worst["avg_oee"].round(2)
        below = worst[worst["avg_oee"] < OEE_WORLD_CLASS]
        if below.empty:
            st.success("🏆 All machines are at World Class OEE (≥85%)!")
        else:
            st.dataframe(below.rename(columns={
                "machine_id":"Machine","avg_oee":"Avg OEE %",
                "shifts":"Shifts","weakest_kpi":"Weakest KPI","action":"Recommended Action"
            }), use_container_width=True, hide_index=True)

        st.divider()
        st.download_button("⬇️ Export Current View as CSV",
            data=valid.to_csv(index=False).encode("utf-8"),
            file_name="oee_results.csv", mime="text/csv",
            use_container_width=True)

# ══════════════════════════════════════════════
# TAB 2 — FULL RESULTS TABLE
# ══════════════════════════════════════════════
with tab_table:
    show_cols = [
        "company","sector","floor","machine_id","date","shift_name","operator",
        "oee","availability","performance","quality","oee_status",
        "gap_to_target","good_parts","gap_to_demand",
        "is_bottleneck","weakest_kpi","action","error"
    ]
    existing = [c for c in show_cols if c in final_df.columns]

    f1, f2 = st.columns(2)
    with f1:
        co_f = st.multiselect("Company", final_df["company"].unique().tolist(), default=final_df["company"].unique().tolist())
    with f2:
        st_f = st.multiselect("Status",  final_df["oee_status"].unique().tolist(), default=final_df["oee_status"].unique().tolist())

    filtered = final_df[final_df["company"].isin(co_f) & final_df["oee_status"].isin(st_f)]
    st.dataframe(filtered[existing], use_container_width=True, height=600)
    st.caption(f"{len(filtered)} of {len(final_df)} rows shown — live from PostgreSQL")
