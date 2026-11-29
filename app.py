import re
import sqlite3
from datetime import datetime, date
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None


# ============================================================
# SMARTBUNK | Trimester 2 attendance intelligence
# ============================================================

st.set_page_config(
    page_title="SmartBunk | Attendance Intelligence",
    page_icon="🎓",
    layout="wide",
    initial_sidebar_state="expanded",
)

DB_PATH = Path("smartbunk.db")

# These are the expected class-hours supplied for Trimester 2.
# One hour is treated as one class.
SUBJECT_LIMITS = {
    "Applied Statistics": 30,
    "Data Structures and Algorithms": 75,
    "Operating System": 45,
    "Python Programming": 75,
    "Research Methodology": 30,
    "Software Engineering": 30,
}
APL_SUBJECT = "Academic and Professional Leadership"
SUBJECT_ALIASES = {
    "APPLIED STATISTICS": "Applied Statistics",
    "STATISTICS": "Applied Statistics",
    "DATASTRUCTURES AND ALGORITHMS": "Data Structures and Algorithms",
    "DATA STRUCTURES AND ALGORITHMS": "Data Structures and Algorithms",
    "DSA": "Data Structures and Algorithms",
    "OPERATING SYSTEM": "Operating System",
    "OPERATING SYSTEMS": "Operating System",
    "OS": "Operating System",
    "PYTHON PROGRAMMING": "Python Programming",
    "RESEARCH METHODOLOGY": "Research Methodology",
    "SOFTWARE ENGINEERING": "Software Engineering",
    "ACADEMIC AND PROFESSIONAL LEADERSHIP": APL_SUBJECT,
    "ACADEMIC & PROFESSIONAL LEADERSHIP": APL_SUBJECT,
    "EXTRACURRICULAR": "Extracurricular",
    "EXTRA CURRICULAR": "Extracurricular",
}

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap');
html, body, [class*="css"] { font-family: 'DM Sans', sans-serif; }
.stApp { background: #0b1020; color: #edf2ff; }
[data-testid="stSidebar"] { background: #10182c; border-right: 1px solid #24304a; }
[data-testid="stSidebar"] * { color: #e7edff; }
h1, h2, h3 { font-family: 'Space Grotesk', sans-serif !important; letter-spacing: -0.04em; }
.hero {
  padding: 1.35rem 1.5rem; border-radius: 22px;
  background: linear-gradient(120deg, #182b55 0%, #34245c 55%, #172b46 100%);
  border: 1px solid rgba(150,170,255,.22); margin-bottom: 1rem;
}
.hero-kicker { color: #9db5ff; font-size: .78rem; font-weight: 700; letter-spacing: .14em; text-transform: uppercase; }
.hero-title { font-family: 'Space Grotesk'; font-size: 2.2rem; font-weight: 700; margin: .15rem 0; color: white; }
.hero-sub { color: #c3d0f3; margin: 0; }
.metric-card {
  background: linear-gradient(145deg, #151f37, #111a2e);
  border: 1px solid #283754; padding: 1rem 1.1rem; border-radius: 17px; min-height: 112px;
}
.metric-label { color: #9eaccb; font-size: .78rem; text-transform: uppercase; letter-spacing: .08em; }
.metric-value { font-family: 'Space Grotesk'; color: #f5f7ff; font-size: 1.8rem; font-weight: 700; margin-top: .25rem; }
.metric-note { color: #aebcda; font-size: .78rem; }
.panel {
  background: #121c32; border: 1px solid #283754; border-radius: 17px;
  padding: 1rem 1.1rem; margin-bottom: .7rem;
}
.small-muted { color: #9eaccb; font-size: .85rem; }
.pill {
  display:inline-block; padding:.25rem .6rem; border-radius:999px;
  font-size:.75rem; font-weight:700; background:#263654; color:#dce6ff;
}
div[data-testid="stMetric"] { background:#151f37; border:1px solid #283754; padding:12px 15px; border-radius:15px; }
div[data-testid="stMetric"] label { color:#aebcda; }
.stButton button, .stDownloadButton button { border-radius: 11px; font-weight: 700; }
hr { border-color: #283754; }
</style>
""", unsafe_allow_html=True)


def db_connect():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.execute("""
        CREATE TABLE IF NOT EXISTS uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reg_no TEXT, student_name TEXT, uploaded_at TEXT,
            source_name TEXT, overall REAL, payload TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reg_no TEXT, claim_type TEXT, claim_date TEXT,
            classes REAL, details TEXT, status TEXT, created_at TEXT,
            evidence_name TEXT, evidence_blob BLOB
        )
    """)
    con.commit()
    return con


def normalize_subject(name):
    cleaned = re.sub(r"\s+", " ", name.strip()).upper()
    return SUBJECT_ALIASES.get(cleaned, name.strip().title())


def safe_float(value, default=0.0):
    try:
        return float(str(value).replace(",", "").strip())
    except (ValueError, TypeError):
        return default


def empty_data():
    rows = []
    for subject, expected in SUBJECT_LIMITS.items():
        rows.append({
            "Subject": subject, "Conducted": 0, "Present": 0,
            "Absent": 0, "Expected": expected
        })
    rows.append({
        "Subject": APL_SUBJECT, "Conducted": 0, "Present": 0,
        "Absent": 0, "Expected": None
    })
    return pd.DataFrame(rows)


def extract_pdf(uploaded_file):
    """Extract the CHRIST attendance table from a text-based PDF."""
    if fitz is None:
        raise RuntimeError("PyMuPDF is not installed. Run: pip install pymupdf")

    document = fitz.open(stream=uploaded_file.getvalue(), filetype="pdf")
    text = "\n".join(page.get_text("text") for page in document)
    if not text.strip():
        raise ValueError("No selectable text was found. This PDF may be a scanned image.")

    reg_match = re.search(r"Register\s*No\s*:\s*([A-Za-z0-9/-]+)", text, re.I)
    name_match = re.search(r"Name\s*:\s*([^\n]+)", text, re.I)
    reg_no = reg_match.group(1).strip() if reg_match else ""
    student_name = name_match.group(1).strip() if name_match else ""

    # Parse rows containing a subject, attendance type and four numeric fields.
    # The regex tolerates spaces/newlines inside subject names in many CHRIST exports.
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    joined = " ".join(lines)
    found = {}

    patterns = [
        (r"ACADEMIC AND PROFESSIONAL LEADERSHIP", APL_SUBJECT),
        (r"APPLIED STATISTICS", "Applied Statistics"),
        (r"DATA\s*STRUCTURES AND ALGORITHMS", "Data Structures and Algorithms"),
        (r"OPERATING SYSTEM", "Operating System"),
        (r"PYTHON PROGRAMMING", "Python Programming"),
        (r"RESEARCH METHODOLOGY", "Research Methodology"),
        (r"SOFTWARE ENGINEERING", "Software Engineering"),
        (r"EXTRA\s*CURRICULAR", "Extracurricular"),
    ]

    for pattern, subject in patterns:
        match = re.search(
            pattern + r"\s+(?:Theory|Practical|Extra Curricular|Extracurricular)\s+"
            r"(\d+)\s+(\d+)\s+(\d+)\s+(\d+(?:\.\d+)?)",
            joined, re.I
        )
        if match:
            conducted, present, absent = map(int, match.group(1, 2, 3))
            found[subject] = {
                "Subject": subject,
                "Conducted": conducted,
                "Present": present,
                "Absent": absent,
                "Expected": SUBJECT_LIMITS.get(subject, None),
            }

    # Fallback parser for text extraction layouts where attendance type/line breaks vary.
    if not found:
        for subject_pattern, subject in patterns:
            match = re.search(
                subject_pattern + r".{0,100}?(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})\s+(\d{1,3}(?:\.\d+)?)",
                joined, re.I
            )
            if match:
                conducted, present, absent = map(int, match.group(1, 2, 3))
                found[subject] = {
                    "Subject": subject, "Conducted": conducted,
                    "Present": present, "Absent": absent,
                    "Expected": SUBJECT_LIMITS.get(subject, None),
                }

    if not found:
        raise ValueError(
            "Could not identify the attendance table. Try a text-based CHRIST PDF "
            "or enter the figures manually in the Data Review page."
        )

    # Include all configured subjects, even if they have not appeared in the report yet.
    rows = []
    for subject, expected in SUBJECT_LIMITS.items():
        rows.append(found.get(subject, {
            "Subject": subject, "Conducted": 0, "Present": 0,
            "Absent": 0, "Expected": expected
        }))
    rows.append(found.get(APL_SUBJECT, {
        "Subject": APL_SUBJECT, "Conducted": 0, "Present": 0,
        "Absent": 0, "Expected": None
    }))
    if "Extracurricular" in found:
        rows.append(found["Extracurricular"])

    return reg_no, student_name, pd.DataFrame(rows), text


def sanitize_data(df):
    clean = df.copy()
    for col in ["Conducted", "Present", "Absent"]:
        clean[col] = pd.to_numeric(clean[col], errors="coerce").fillna(0)
    clean["Conducted"] = clean["Conducted"].clip(lower=0)
    clean["Present"] = clean["Present"].clip(lower=0)
    clean["Absent"] = clean["Absent"].clip(lower=0)
    clean["Present"] = clean[["Present", "Conducted"]].min(axis=1)
    clean["Absent"] = (clean["Conducted"] - clean["Present"]).clip(lower=0)
    return clean


def pct(present, conducted):
    return (present / conducted * 100) if conducted > 0 else 0.0


def overall_attendance(df, include_extra=False):
    relevant = df[~df["Subject"].isin(["Extracurricular"])].copy()
    if include_extra:
        relevant = df.copy()
    conducted = relevant["Conducted"].sum()
    present = relevant["Present"].sum()
    return pct(present, conducted), int(present), int(conducted)


def subject_status(row):
    if row["Conducted"] <= 0:
        return "No data"
    value = pct(row["Present"], row["Conducted"])
    if row["Subject"] == APL_SUBJECT:
        return "On track" if value >= 75 else "Below 75%"
    if value < 75:
        return "Critical"
    if value < 80:
        return "Watch"
    return "Healthy"


def max_bunks(present, conducted, target=75, future_classes=0):
    """Maximum future absences while retaining target attendance."""
    if conducted <= 0:
        return 0
    # If x future classes are all absences, solve present/(conducted+x) >= target.
    limit = int((present * 100 / target) - conducted)
    return max(0, limit)


def classes_to_target(present, conducted, target=75):
    if conducted <= 0:
        return 0
    current = pct(present, conducted)
    if current >= target:
        return 0
    # Solve (present+x)/(conducted+x) >= target.
    x = (target * conducted - 100 * present) / (100 - target)
    return max(0, int(x) if x.is_integer() else int(x) + 1)


def projected_pct(present, conducted, attend_future, miss_future):
    total = conducted + attend_future + miss_future
    return pct(present + attend_future, total)


def status_overall(value):
    # User's stated bands: below 75 is unredeemable; 75–below 85 fine required;
    # 85 and above is considered fine/okay.
    if value < 75:
        return "UNREDEEMABLE", "red"
    if value < 85:
        return "FINE REQUIRED", "orange"
    return "FINE", "green"


def load_saved_payload(payload):
    try:
        return pd.read_json(payload, orient="records")
    except Exception:
        return None


def metric_card(label, value, note=""):
    st.markdown(
        f'<div class="metric-card"><div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div><div class="metric-note">{note}</div></div>',
        unsafe_allow_html=True
    )


# ============================================================
# Session state
# ============================================================
if "attendance" not in st.session_state:
    st.session_state.attendance = empty_data()
if "reg_no" not in st.session_state:
    st.session_state.reg_no = ""
if "student_name" not in st.session_state:
    st.session_state.student_name = ""
if "source_name" not in st.session_state:
    st.session_state.source_name = "Manual entry"
if "claims" not in st.session_state:
    st.session_state.claims = []
if "include_extra" not in st.session_state:
    st.session_state.include_extra = False

con = db_connect()

# ============================================================
# Sidebar / navigation
# ============================================================
with st.sidebar:
    st.markdown("## 🎓 SmartBunk")
    st.caption("TRIMESTER 2 • ATTENDANCE INTELLIGENCE")
    st.markdown("---")
    page = st.radio(
        "NAVIGATION",
        [
            "Overview", "Upload & Data Review", "Subject Analytics",
            "Bunk Intelligence", "Time Machine", "Claims Centre",
            "Recovery Roadmap", "History & Reports", "Settings"
        ],
        label_visibility="collapsed",
    )
    st.markdown("---")
    st.markdown("**Student profile**")
    st.write(st.session_state.student_name or "Student not identified")
    st.caption(st.session_state.reg_no or "Upload a report to begin")
    st.markdown("---")
    st.caption("SmartBunk is an academic planning aid. It does not change official university attendance records.")


df = sanitize_data(st.session_state.attendance)
overall, total_present, total_conducted = overall_attendance(df, st.session_state.include_extra)
overall_status, overall_color = status_overall(overall)
academic_df = df[~df["Subject"].isin(["Extracurricular"])].copy()
active_subjects = academic_df[academic_df["Conducted"] > 0]
remaining_total = 0
for _, row in active_subjects.iterrows():
    expected = row.get("Expected")
    if pd.notna(expected):
        remaining_total += max(0, int(expected - row["Conducted"]))


# ============================================================
# Shared header
# ============================================================
st.markdown("""
<div class="hero">
  <div class="hero-kicker">CHRIST UNIVERSITY • MCA • TRIMESTER 2</div>
  <div class="hero-title">Know your attendance. Own your choices.</div>
  <p class="hero-sub">A personal attendance command centre — forecast, plan, recover and stay in control.</p>
</div>
""", unsafe_allow_html=True)

if not st.session_state.reg_no:
    st.info("Start by uploading your attendance PDF or entering your figures manually in **Upload & Data Review**.")

# ============================================================
# PAGE: Overview
# ============================================================
if page == "Overview":
    st.subheader("Your attendance command centre")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        metric_card("Overall attendance", f"{overall:.2f}%", f"{total_present} present / {total_conducted} conducted")
    with c2:
        metric_card("Attendance status", overall_status, "Based on your configured 75% / 85% bands")
    with c3:
        metric_card("Classes remaining", str(remaining_total), "Across subjects with known trimester limits")
    with c4:
        critical_count = int((active_subjects.apply(subject_status, axis=1) == "Critical").sum()) if len(active_subjects) else 0
        metric_card("Critical subjects", str(critical_count), "Below the 75% subject threshold")

    st.markdown("### Subject pulse")
    if len(academic_df):
        chart_df = academic_df.copy()
        chart_df["Attendance"] = chart_df.apply(lambda r: pct(r["Present"], r["Conducted"]), axis=1)
        chart_df["Status"] = chart_df.apply(subject_status, axis=1)
        chart_df = chart_df[chart_df["Conducted"] > 0]
        if len(chart_df):
            fig = px.bar(
                chart_df, x="Subject", y="Attendance", color="Status",
                text=chart_df["Attendance"].map(lambda x: f"{x:.1f}%"),
                color_discrete_map={"Healthy": "#39d6a2", "Watch": "#ffbf69", "Critical": "#ff647c", "On track": "#8c9eff"},
                range_y=[0, 110],
            )
            fig.add_hline(y=75, line_dash="dash", line_color="#ff647c", annotation_text="75% threshold")
            fig.update_layout(
                template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)", height=360,
                margin=dict(l=10, r=10, t=20, b=10),
                xaxis_title="", yaxis_title="Attendance (%)",
                legend_title="Condition"
            )
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.warning("No attendance records yet. Upload a PDF or enter data.")
    st.markdown("### What needs your attention?")
    if len(active_subjects):
        alerts = []
        for _, row in active_subjects.iterrows():
            value = pct(row["Present"], row["Conducted"])
            if value < 75:
                alerts.append(("🔴", row["Subject"], f"{value:.2f}% — below 75%. Check the recovery roadmap."))
            elif value < 80:
                alerts.append(("🟠", row["Subject"], f"{value:.2f}% — limited buffer. Plan absences carefully."))
        if alerts:
            for icon, subject, message in alerts:
                st.markdown(f'<div class="panel">{icon} **{subject}**<br><span class="small-muted">{message}</span></div>', unsafe_allow_html=True)
        else:
            st.success("All subjects with attendance data are currently at or above 80%. Keep protecting your buffer.")
    else:
        st.caption("Your subject alerts will appear here after attendance data is loaded.")

    st.markdown("### Quick actions")
    q1, q2, q3 = st.columns(3)
    with q1:
        st.markdown('<div class="panel">🧮 **Bunk Intelligence**<br><span class="small-muted">Find your safe absence limit.</span></div>', unsafe_allow_html=True)
    with q2:
        st.markdown('<div class="panel">⏳ **Time Machine**<br><span class="small-muted">Test future attendance scenarios.</span></div>', unsafe_allow_html=True)
    with q3:
        st.markdown('<div class="panel">🛟 **Recovery Roadmap**<br><span class="small-muted">Build a path back to 75%.</span></div>', unsafe_allow_html=True)


# ============================================================
# PAGE: Upload & Data Review
# ============================================================
elif page == "Upload & Data Review":
    st.subheader("Bring your attendance into SmartBunk")
    st.write("Upload your CHRIST attendance PDF. Review the extracted figures before using them in calculations.")
    uploaded = st.file_uploader("Upload attendance report (PDF)", type=["pdf"])
    if uploaded is not None:
        if st.button("Extract attendance", type="primary"):
            try:
                reg, name, extracted, raw_text = extract_pdf(uploaded)
                st.session_state.reg_no = reg or st.session_state.reg_no
                st.session_state.student_name = name or st.session_state.student_name
                st.session_state.attendance = extracted
                st.session_state.source_name = uploaded.name
                st.success("PDF processed. Please review the table below and correct any extraction errors.")
            except Exception as exc:
                st.error(str(exc))

    with st.expander("Or enter / correct attendance manually", expanded=True):
        p1, p2 = st.columns(2)
        with p1:
            st.session_state.student_name = st.text_input("Student name", value=st.session_state.student_name)
        with p2:
            st.session_state.reg_no = st.text_input("Register number", value=st.session_state.reg_no)
        st.caption("Edit Conducted and Present. Absent is calculated automatically. Expected classes are fixed to your Trimester 2 plan.")
        edited = st.data_editor(
            st.session_state.attendance,
            use_container_width=True,
            hide_index=True,
            disabled=["Subject", "Absent", "Expected"],
            column_config={
                "Conducted": st.column_config.NumberColumn("Conducted", min_value=0, step=1),
                "Present": st.column_config.NumberColumn("Present", min_value=0, step=1),
                "Expected": st.column_config.NumberColumn("Trimester target", help="Expected total class-hours"),
            },
            key="attendance_editor",
        )
        if st.button("Save reviewed attendance", type="primary"):
            st.session_state.attendance = sanitize_data(edited)
            st.success("Attendance data saved in this session.")
    st.markdown("### Data validation")
    check_df = sanitize_data(st.session_state.attendance)
    problems = []
    for _, row in check_df.iterrows():
        if row["Present"] > row["Conducted"]:
            problems.append(f"{row['Subject']}: present cannot exceed conducted.")
    if problems:
        for problem in problems:
            st.error(problem)
    else:
        st.success("Data checks passed: present counts do not exceed conducted counts.")
    st.caption("Note: scanned-image PDFs may need OCR or manual entry. The app does not silently guess missing values.")


# ============================================================
# PAGE: Subject Analytics
# ============================================================
elif page == "Subject Analytics":
    st.subheader("Subject-by-subject intelligence")
    view = df[~df["Subject"].isin(["Extracurricular"])].copy()
    view["Attendance %"] = view.apply(lambda r: pct(r["Present"], r["Conducted"]), axis=1)
    view["Status"] = view.apply(subject_status, axis=1)
    view["Classes remaining"] = view.apply(
        lambda r: max(0, int(r["Expected"] - r["Conducted"])) if pd.notna(r["Expected"]) else None, axis=1
    )
    st.dataframe(
        view[["Subject", "Conducted", "Present", "Absent", "Expected", "Classes remaining", "Attendance %", "Status"]],
        use_container_width=True, hide_index=True,
        column_config={"Attendance %": st.column_config.NumberColumn(format="%.2f%%")}
    )
    st.markdown("### Subject detail")
    chosen = st.selectbox("Choose a subject", view["Subject"].tolist())
    row = view[view["Subject"] == chosen].iloc[0]
    value = pct(row["Present"], row["Conducted"])
    a, b, c = st.columns(3)
    with a: metric_card("Current attendance", f"{value:.2f}%", subject_status(row))
    with b: metric_card("Classes attended", int(row["Present"]), f"out of {int(row['Conducted'])}")
    with c:
        if pd.notna(row["Expected"]):
            metric_card("Classes remaining", max(0, int(row["Expected"] - row["Conducted"])), "Expected trimester total")
        else:
            metric_card("Minimum threshold", "75%", "Academic & Professional Leadership")
    if row["Conducted"] > 0:
        st.progress(min(1.0, value / 100))
        st.write(f"At the current rate, you have attended **{int(row['Present'])}** out of **{int(row['Conducted'])}** classes.")
        if value < 75:
            need = classes_to_target(row["Present"], row["Conducted"], 75)
            st.warning(f"You need to attend the next **{need} consecutive classes** (assuming no further absences) to reach 75%.")
        else:
            allowance = max_bunks(row["Present"], row["Conducted"], 75)
            st.info(f"Current mathematical absence buffer: up to **{allowance}** consecutive future absences while remaining at 75% or above. This does not account for future timetable changes.")


# ============================================================
# PAGE: Bunk Intelligence
# ============================================================
elif page == "Bunk Intelligence":
    st.subheader("Bunk Intelligence")
    st.write("A decision simulator, not a permission slip. It models the attendance result if future classes are attended or missed.")
    eligible = academic_df[academic_df["Conducted"] > 0]
    if len(eligible):
        subject = st.selectbox("Select subject", eligible["Subject"].tolist())
        row = eligible[eligible["Subject"] == subject].iloc[0]
        current = pct(row["Present"], row["Conducted"])
        target = 75
        if subject == APL_SUBJECT:
            target = 75
        st.markdown(f"**Current attendance: {current:.2f}%** · {int(row['Present'])}/{int(row['Conducted'])} attended")
        st.markdown(f"**Planning threshold: {target}%**")
        left, right = st.columns(2)
        with left:
            attend_next = st.number_input("Upcoming classes you expect to attend", min_value=0, max_value=200, value=0, step=1)
        with right:
            miss_next = st.number_input("Upcoming classes you are considering missing", min_value=0, max_value=200, value=1, step=1)
        future_pct = projected_pct(row["Present"], row["Conducted"], attend_next, miss_next)
        safe_bunks = max_bunks(row["Present"] + attend_next, row["Conducted"] + attend_next, target)
        m1, m2, m3 = st.columns(3)
        with m1: metric_card("Projected attendance", f"{future_pct:.2f}%", "After your scenario")
        with m2: metric_card("Safe future absences", safe_bunks, "From the current position, at 75%")
        with m3: metric_card("Scenario result", "SAFE" if future_pct >= target else "AT RISK", "Compared with 75% threshold")
        if future_pct < target:
            st.error("This scenario takes the subject below 75%. Avoid relying on it.")
        elif future_pct < 80:
            st.warning("This scenario leaves a narrow buffer. A small number of additional absences may put you at risk.")
        else:
            st.success("This scenario remains above the 75% threshold.")
        st.caption("The safe-absence figure assumes every additional class after the current record is missed. It is a mathematical estimate, not an official university decision.")
    else:
        st.warning("Load attendance data to use Bunk Intelligence.")


# ============================================================
# PAGE: Time Machine
# ============================================================
elif page == "Time Machine":
    st.subheader("Attendance Time Machine")
    st.write("Compare several possible futures before making a decision.")
    eligible = academic_df[academic_df["Conducted"] > 0]
    if len(eligible):
        subject = st.selectbox("Choose a subject to forecast", eligible["Subject"].tolist())
        row = eligible[eligible["Subject"] == subject].iloc[0]
        current = pct(row["Present"], row["Conducted"])
        if pd.notna(row["Expected"]):
            remaining = max(0, int(row["Expected"] - row["Conducted"]))
            st.caption(f"Current: {current:.2f}% · {int(row['Conducted'])} conducted · {remaining} expected classes remaining")
        else:
            remaining = st.number_input(
                "How many APL classes do you expect to remain?",
                min_value=0, max_value=200, value=10, step=1
            )
            st.caption(f"Current: {current:.2f}% · {int(row['Conducted'])} conducted · remaining classes entered by you")
        attendance_rate = st.slider("Estimated share of remaining classes you will attend", 0, 100, 90, 5)
        future_attend = round(remaining * attendance_rate / 100)
        future_miss = remaining - future_attend
        final_value = projected_pct(row["Present"], row["Conducted"], future_attend, future_miss)
        x1, x2, x3 = st.columns(3)
        with x1: metric_card("Attend all remaining", f"{projected_pct(row['Present'], row['Conducted'], remaining, 0):.2f}%", "Best-case outcome")
        with x2: metric_card("Your forecast", f"{final_value:.2f}%", f"{future_attend} attend / {future_miss} miss")
        with x3: metric_card("Miss all remaining", f"{projected_pct(row['Present'], row['Conducted'], 0, remaining):.2f}%", "Worst-case outcome")
        steps = list(range(0, remaining + 1))
        sim = pd.DataFrame({
            "Future classes missed": steps,
            "Attendance": [projected_pct(row["Present"], row["Conducted"], remaining - x, x) for x in steps]
        })
        fig = px.line(sim, x="Future classes missed", y="Attendance", markers=True)
        fig.add_hline(y=75, line_dash="dash", line_color="#ff647c", annotation_text="75% threshold")
        fig.add_hline(y=85, line_dash="dot", line_color="#39d6a2", annotation_text="85% fine-free band")
        fig.add_trace(go.Scatter(
            x=[future_miss], y=[final_value], mode="markers+text",
            text=["Your forecast"], textposition="top center",
            marker=dict(size=13, color="#f7c873"), name="Your forecast"
        ))
        fig.update_layout(template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", height=390)
        st.plotly_chart(fig, use_container_width=True)
        st.info("Forecast assumes the remaining class count stays as configured and the attendance report is up to date.")
    else:
        st.warning("Load attendance data to forecast.")

# ============================================================
# PAGE: Claims Centre
# ============================================================
elif page == "Claims Centre":
    st.subheader("Claims Centre")
    st.write("Record potential co-curricular or leave claims. Claims entered here are not automatically credited to official attendance.")
    st.metric("Current overall attendance", f"{overall:.2f}%")
    claim_allowed = overall > 75  # User specified strictly above 75%.
    if claim_allowed:
        st.success("Claim submission is unlocked because overall attendance is above 75%.")
    else:
        st.error("Claim submission is locked: overall attendance must be strictly above 75% before a claim can be submitted.")
    with st.form("claim_form"):
        claim_type = st.selectbox("Claim category", ["Co-curricular / University event", "Approved leave", "Medical leave", "Other"])
        claim_date = st.date_input("Date of activity / leave", value=date.today())
        claim_classes = st.number_input("Number of class-hours involved", min_value=1, max_value=30, value=1)
        details = st.text_area("Details / reference (optional)", placeholder="Event name, approval reference, or brief explanation")
        evidence = st.file_uploader("Supporting document (optional)", type=["pdf", "png", "jpg", "jpeg"], key="claim_evidence")
        submitted = st.form_submit_button("Submit claim", disabled=not claim_allowed, type="primary")
        if submitted:
            cur = con.cursor()
            cur.execute(
                "INSERT INTO claims (reg_no, claim_type, claim_date, classes, details, status, created_at, evidence_name, evidence_blob) VALUES (?,?,?,?,?,?,?,?,?)",
                (st.session_state.reg_no, claim_type, str(claim_date), claim_classes, details,
                 "Pending review", datetime.now().isoformat(timespec="seconds"),
                 evidence.name if evidence is not None else None,
                 evidence.getvalue() if evidence is not None else None)
            )
            con.commit()
            st.success("Claim recorded as Pending review. No attendance has been changed.")
    st.markdown("### Your claim log")
    if st.session_state.reg_no:
        claims_df = pd.read_sql_query(
            "SELECT claim_type AS Category, claim_date AS Date, classes AS Class_hours, details AS Details, status AS Status, evidence_name AS Evidence FROM claims WHERE reg_no=? ORDER BY id DESC",
            con, params=(st.session_state.reg_no,)
        )
    else:
        claims_df = pd.DataFrame()
    if len(claims_df):
        st.dataframe(claims_df, use_container_width=True, hide_index=True)
    else:
        st.caption("No claims recorded for this register number yet.")


# ============================================================
# PAGE: Recovery Roadmap
# ============================================================
elif page == "Recovery Roadmap":
    st.subheader("Recovery Roadmap")
    st.write("A practical recovery estimate for subjects currently below 75%.")
    recoveries = []
    for _, row in academic_df.iterrows():
        if row["Conducted"] > 0:
            value = pct(row["Present"], row["Conducted"])
            if value < 75:
                needed = classes_to_target(row["Present"], row["Conducted"], 75)
                expected = row.get("Expected")
                remaining = max(0, int(expected - row["Conducted"])) if pd.notna(expected) else None
                possible = remaining is None or needed <= remaining
                recoveries.append({
                    "Subject": row["Subject"], "Current %": round(value, 2),
                    "Attend consecutively": needed, "Remaining planned classes": remaining,
                    "Can reach 75%?": "Yes" if possible else "Not with current planned classes"
                })
    if recoveries:
        recovery_df = pd.DataFrame(recoveries)
        st.dataframe(recovery_df, use_container_width=True, hide_index=True)
        for item in recoveries:
            st.markdown(
                f'<div class="panel">🛟 **{item["Subject"]}** · {item["Current %"]:.2f}%<br>'
                f'<span class="small-muted">Attend the next <b>{item["Attend consecutively"]}</b> consecutive classes to reach at least 75%. '
                f'Feasibility: {item["Can reach 75%?"]}.</span></div>',
                unsafe_allow_html=True
            )
    else:
        st.success("No subject with attendance data is currently below 75%. Your job is to protect the buffer.")
    st.caption("This calculation assumes each future attended class adds one present and one conducted class, with no further absences.")


# ============================================================
# PAGE: History & Reports
# ============================================================
elif page == "History & Reports":
    st.subheader("History & Reports")
    st.write("Save a snapshot of your current attendance and download a shareable report.")
    if st.button("Save current snapshot", type="primary", disabled=not st.session_state.reg_no):
        payload = st.session_state.attendance.to_json(orient="records")
        con.execute(
            "INSERT INTO uploads (reg_no, student_name, uploaded_at, source_name, overall, payload) VALUES (?,?,?,?,?,?)",
            (st.session_state.reg_no, st.session_state.student_name, datetime.now().isoformat(timespec="seconds"),
             st.session_state.source_name, overall, payload)
        )
        con.commit()
        st.success("Snapshot saved to the local SmartBunk database.")
    if st.session_state.reg_no:
        history = pd.read_sql_query(
            "SELECT uploaded_at AS Saved_at, source_name AS Source, overall AS Overall_attendance FROM uploads WHERE reg_no=? ORDER BY id DESC",
            con, params=(st.session_state.reg_no,)
        )
        if len(history):
            st.dataframe(history, use_container_width=True, hide_index=True)
        else:
            st.caption("No saved snapshots yet.")
    report = df.copy()
    report["Attendance %"] = report.apply(lambda r: pct(r["Present"], r["Conducted"]), axis=1)
    report["Status"] = report.apply(subject_status, axis=1)
    report_text = [
        "SMARTBUNK | TRIMESTER 2 ATTENDANCE REPORT",
        f"Student: {st.session_state.student_name or 'Not provided'}",
        f"Register number: {st.session_state.reg_no or 'Not provided'}",
        f"Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')}",
        f"Overall attendance: {overall:.2f}%",
        f"Overall status: {overall_status}",
        "",
        report[["Subject", "Conducted", "Present", "Absent", "Attendance %", "Status"]].to_string(index=False),
        "",
        "Note: This is a planning report generated from user-provided data, not an official university certificate."
    ]
    st.download_button(
        "Download attendance report (.txt)",
        data="\n".join(report_text),
        file_name="SmartBunk_Attendance_Report.txt",
        mime="text/plain",
    )
    csv_data = report.to_csv(index=False).encode("utf-8")
    st.download_button("Download data (.csv)", data=csv_data, file_name="SmartBunk_Attendance.csv", mime="text/csv")


# ============================================================
# PAGE: Settings
# ============================================================
elif page == "Settings":
    st.subheader("SmartBunk settings")
    st.markdown("### Trimester 2 class plan")
    plan = pd.DataFrame([
        {"Subject": subject, "Expected classes": expected, "Rule": "75% planning threshold"}
        for subject, expected in SUBJECT_LIMITS.items()
    ] + [{"Subject": APL_SUBJECT, "Expected classes": "Not specified", "Rule": "Must maintain at least 75%"}])
    st.dataframe(plan, use_container_width=True, hide_index=True)
    st.markdown("### Overall attendance bands")
    st.markdown("""
    - **Below 75%:** Unredeemable (as specified).
    - **75% to below 85%:** Fine required.
    - **85% and above:** Fine / okay status.

    The bands are implemented as stated in the assignment brief and can be changed here in the source code if your department clarifies a different policy.
    """)
    st.markdown("### Overall calculation")
    st.checkbox(
        "Include Extracurricular row in overall attendance",
        value=st.session_state.include_extra,
        key="include_extra_toggle",
        help="The sample CHRIST PDF total includes the Extracurricular row. Turn this on to reproduce that printed total; leave it off for academic-subject-only overall attendance."
    )
    st.session_state.include_extra = st.session_state.include_extra_toggle
    st.markdown("### Data management")
    st.caption("The local SQLite database stores claim records and saved attendance snapshots on the machine running Streamlit.")
    if st.button("Clear current session attendance", type="secondary"):
        st.session_state.attendance = empty_data()
        st.session_state.reg_no = ""
        st.session_state.student_name = ""
        st.session_state.source_name = "Manual entry"
        st.success("Current session attendance cleared. Saved database history is unchanged.")
    st.warning("For a public deployment, add authentication and per-user access controls before storing identifiable student information.")
