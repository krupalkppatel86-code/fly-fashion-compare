"""Half Marathon Coach dashboard.  Run:  streamlit run app.py"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from coach import analytics as an
from coach import config, garmin_sync, service
from coach.storage import Store

st.set_page_config(page_title="Half Marathon Coach", page_icon="🏃", layout="wide")

# Reference categorical palette (validated, fixed order): blue, orange, aqua.
C1, C2, C3 = "#257de0", "#f47230", "#00b894"
MUTED, GRID = "#666666", "#e6e6e6"
KIND_ICON = {"rest": "😴", "strength": "🏋️", "easy": "🟢", "quality": "🔥", "long": "🛣️", "race": "🏁", "cross": "🚴"}


def style(fig: go.Figure, height: int = 300, y_title: str = "") -> go.Figure:
    fig.update_layout(
        template="plotly_white", height=height, margin=dict(l=10, r=10, t=30, b=10),
        hovermode="x unified", legend=dict(orientation="h", y=1.12, x=0),
        font=dict(color="#191919"), yaxis_title=y_title,
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID)
    fig.update_yaxes(gridcolor=GRID, zeroline=False)
    return fig


@st.cache_resource
def get_store() -> Store:
    return Store()


store = get_store()

# ---------------------------------------------------------------- sidebar: Garmin
with st.sidebar:
    st.header("⌚ Garmin Connect")
    prof = store.get_profile()
    st.caption(f"Last sync: {prof.get('last_sync', 'never')}")
    if st.button("🔄 Sync now", use_container_width=True, type="primary"):
        try:
            g = garmin_sync.connect()
            bar = st.empty()
            counts = garmin_sync.sync(g, store, progress=lambda m: bar.caption(m))
            bar.empty()
            st.success(f"{counts['activities']} activities · {counts['days']} days · {counts['weigh_ins']} weigh-ins")
            st.rerun()
        except garmin_sync.GarminUnavailable as e:
            st.warning(str(e))
        except Exception as e:  # network, 429, etc.
            st.error(f"Sync failed: {e}")

    with st.expander("Log in to Garmin (one time)"):
        st.caption("Your password is sent only to Garmin and never saved. "
                   f"Login tokens are stored in `{config.TOKEN_DIR}`.")
        # clear_on_submit wipes the password from the page state right after submit.
        with st.form("garmin_login", clear_on_submit=True):
            email = st.text_input("Email", autocomplete="username")
            pw = st.text_input("Password", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("Log in")
        if submitted:
            try:
                g, state = garmin_sync.start_login(email, pw)
                if state:
                    st.session_state["mfa"] = (g, state)
                    st.info("Enter the code Garmin just sent you.")
                else:
                    st.success("Logged in. Press Sync now.")
            except Exception as e:
                st.error(f"Login failed: {type(e).__name__}. Check email/password and try again.")
            finally:
                del pw
        if "mfa" in st.session_state:
            code = st.text_input("MFA code")
            if st.button("Verify code"):
                g, state = st.session_state.pop("mfa")
                try:
                    garmin_sync.finish_login(g, state, code.strip())
                    st.success("Logged in. Press Sync now.")
                except Exception as e:
                    st.error(f"MFA failed: {type(e).__name__}. Log in again to get a new code.")

    st.divider()
    if st.button("Load demo data", help="Fake data so you can explore before connecting Garmin"):
        from coach import demo
        demo.seed(store)
        st.rerun()

# ---------------------------------------------------------------- onboarding
def profile_form(p: dict, key: str) -> None:
    with st.form(key):
        c1, c2, c3 = st.columns(3)
        name = c1.text_input("First name", p.get("name", ""))
        age = c2.number_input("Age", 16, 90, int(p.get("age", 35)))
        sex = c3.selectbox("Sex (for calorie math)", ["male", "female"], 0 if p.get("sex", "male") == "male" else 1)
        height = c1.number_input("Height (in)", 48.0, 90.0, float(p.get("height_in", 68.0)), 0.5)
        weight = c2.number_input("Current weight (lb)", 80.0, 400.0, float(p.get("weight_lb", 150.0)), 0.5)
        goal = c3.number_input("Goal weight (lb)", 80.0, 400.0, float(p.get("goal_weight_lb", 142.0)), 0.5)
        wm = c1.number_input("Recent miles / week", 0.0, 120.0, float(p.get("weekly_miles", 12.0)), 1.0)
        lr = c2.number_input("Longest run last month (mi)", 0.0, 30.0, float(p.get("long_run_miles", 5.0)), 0.5)
        rpw = c3.select_slider("Runs per week", [3, 4, 5, 6], int(p.get("runs_per_week", 4)))
        first = c1.checkbox("This is my first half marathon", bool(p.get("first_marathon", True)))
        maxw = c2.number_input("Max weekly miles you'd accept (0 = auto)", 0.0, 100.0,
                               float(p.get("max_weekly_miles") or 0.0), 1.0)
        maxhr = c3.number_input("Max HR (0 = estimate from age)", 0, 230, int(p.get("max_hr") or 0))
        if st.form_submit_button("Save", type="primary"):
            store.set_profile(name=name, age=age, sex=sex, height_in=height, weight_lb=weight, goal_weight_lb=goal,
                              weekly_miles=wm, long_run_miles=lr, runs_per_week=rpw, first_marathon=first,
                              max_weekly_miles=maxw or None, max_hr=maxhr or None)
            if not p:
                store.save_checkin(date.today().isoformat(), weight_lb=weight)
            st.rerun()


if not store.has_profile():
    st.title(f"🏃 {config.RACE_NAME} coach")
    st.write(f"Race day: **{config.RACE_DATE:%A, %B %d, %Y}**, 7:00 AM at Newport. "
             "Answer a few questions to build your first plan — it will adapt every time you sync or check in.")
    profile_form({}, "onboard")
    st.stop()

S = service.load(store)
P, N = S.plan, S.nutrition
today = date.today()
days_left = (config.RACE_DATE - today).days

st.title(f"🏃 {config.RACE_NAME} — {days_left} days to go")
k1, k2, k3, k4, k5 = st.columns(5)
k1.metric("Readiness", f"{P.readiness.score}/100", P.readiness.label, delta_color="off", delta_arrow="off")
k2.metric("Predicted half marathon", config.fmt_time(P.predicted_race_s),
          f"VDOT {P.vdot}" if P.vdot else None, delta_color="off", delta_arrow="off")
wk_now = an.weekly_miles(S.activities, 1, today)[0]
k3.metric("This week", f"{wk_now['miles']:.1f} / {P.current_week().miles:g} mi", P.current_week().phase, delta_color="off", delta_arrow="off")
k4.metric("Trend weight", f"{N.trend_weight:.1f} lb" if N.trend_weight else "–",
          f"{-N.actual_rate:+.2f} lb/wk" if N.actual_rate is not None else None, delta_color="inverse")
k5.metric("Race-day weight (proj.)", f"{N.projected_race_weight:g} lb" if N.projected_race_weight else "–",
          f"goal {N.goal_weight:g}" if N.goal_weight else None, delta_color="off", delta_arrow="off")

tabs = st.tabs(["📅 Today & this week", "🗓️ Full plan", "🏃 Running", "❤️ Recovery", "⚖️ Weight & fuel",
                "📝 Check-in", "⚙️ Profile & report"])

# ---------------------------------------------------------------- today
with tabs[0]:
    wk = P.current_week()
    left, right = st.columns([3, 2])
    with left:
        todays = next((s for s in wk.sessions if s.day == today.isoformat()), None)
        if todays:
            st.subheader(f"Today: {KIND_ICON.get(todays.kind, '')} {todays.title}"
                         + (f" — {todays.miles:g} mi" if todays.miles else ""))
            st.write(todays.detail)
            if todays.strength:
                st.info("🏋️ " + todays.strength)
        st.markdown(f"#### Week {wk.index + 1} of {len(P.weeks)} · {wk.phase} · {wk.miles:g} mi")
        st.caption(wk.focus)
        done = {a["day"]: config.mi(a["distance_m"]) for a in an.runs(S.activities)}
        rows = []
        for s in wk.sessions:
            actual = done.get(s.day)
            rows.append({"": KIND_ICON.get(s.kind, ""), "Day": f"{s.weekday} {s.day[5:]}", "Session": s.title,
                         "Plan mi": f"{s.miles:g}" if s.miles else "", "Done mi": f"{actual:.1f}" if actual else "",
                         "Details": s.detail + (f"  ➕ {s.strength.split(':')[0]}" if s.strength else "")})
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    with right:
        st.markdown("#### Why the plan looks like this")
        for a in P.adjustments:
            st.markdown(f"- {a}")
        st.markdown("#### Readiness signals")
        for r in P.readiness.reasons:
            st.markdown(f"- {r}")
        if P.paces:
            st.markdown("#### Your training paces")
            st.table(pd.DataFrame([{"Zone": k, "Pace": f"{config.fmt_pace(a)} – {config.fmt_pace(b)}"}
                                   for k, (a, b) in P.paces.items()]).set_index("Zone"))

# ---------------------------------------------------------------- full plan
with tabs[1]:
    df = pd.DataFrame([{"week": w.start, "phase": w.phase, "miles": w.miles, "long": w.long_run} for w in P.weeks])
    fig = go.Figure()
    fig.add_bar(x=df.week, y=df.miles, name="Planned weekly miles", marker_color=C1,
                customdata=df[["phase", "long"]], hovertemplate="%{y:.1f} mi · %{customdata[0]} · long %{customdata[1]} mi<extra></extra>")
    fig.add_scatter(x=df.week, y=df.long, name="Long run", mode="lines+markers", line=dict(color=C2, width=2),
                    marker=dict(size=8), hovertemplate="long %{y:.1f} mi<extra></extra>")
    st.plotly_chart(style(fig, 340, "miles"), use_container_width=True)
    st.caption("The plan re-baselines on every sync. Future weeks shift if you miss runs, get sick, or recover faster.")
    for w in P.weeks:
        with st.expander(f"Week {w.index + 1} · {w.start} · {w.phase} · {w.miles:g} mi (long {w.long_run:g})",
                         expanded=w.index == 0):
            st.caption(w.focus)
            for s in w.sessions:
                st.markdown(f"**{s.weekday} {s.day[5:]}** {KIND_ICON.get(s.kind, '')} {s.title}"
                            + (f" — {s.miles:g} mi" if s.miles else "") + f"  \n{s.detail}"
                            + (f"  \n🏋️ _{s.strength}_" if s.strength else ""))

# ---------------------------------------------------------------- running analytics
with tabs[2]:
    runs = an.runs(S.activities)
    if not runs:
        st.info("No runs yet. Sync Garmin or load demo data.")
    else:
        r = pd.DataFrame(runs)
        r["date"] = pd.to_datetime(r.day)
        r["miles"] = r.distance_m / config.M_PER_MI
        r["pace_s"] = r.duration_s / r.miles
        r["pace"] = r.pace_s.apply(config.fmt_pace)
        # aerobic efficiency: metres per heartbeat. Rising = fitter at the same effort.
        r["eff"] = r.distance_m / (r.duration_s / 60 * r.avg_hr)

        c1, c2 = st.columns(2)
        wkly = pd.DataFrame(an.weekly_miles(S.activities, 16, today))
        comp = {c["week"]: c["planned"] for c in S.compliance}
        wkly["planned"] = wkly.week.astype(str).map(comp)
        fig = go.Figure()
        fig.add_bar(x=wkly.week, y=wkly.miles, name="Actual", marker_color=C1, hovertemplate="%{y:.1f} mi<extra>actual</extra>")
        if wkly.planned.notna().any():
            fig.add_scatter(x=wkly.week, y=wkly.planned, name="Planned", mode="markers", hovertemplate="%{y:.1f} mi<extra>planned</extra>",
                            marker=dict(color=C2, size=10, symbol="line-ew-open", line=dict(width=3)))
        c1.markdown("**Weekly mileage**")
        c1.plotly_chart(style(fig, 280, "miles"), use_container_width=True)

        fig = go.Figure()
        fig.add_scatter(x=r.date, y=r.pace_s / 60, mode="markers", name="Run pace", customdata=r[["pace", "miles", "name"]],
                        marker=dict(color=C1, size=8, line=dict(color="white", width=2)),
                        hovertemplate="%{customdata[0]} · %{customdata[1]:.1f} mi<br>%{customdata[2]}<extra></extra>")
        if P.paces:
            mp = sum(P.paces["Race pace"]) / 2 / 60
            fig.add_hline(y=mp, line=dict(color=MUTED, dash="dot", width=1),
                          annotation_text=f"current half-marathon pace {config.fmt_pace(mp * 60)}", annotation_font_color=MUTED)
        fig.update_yaxes(autorange="reversed")
        c2.markdown("**Pace per run** (higher = faster)")
        c2.plotly_chart(style(fig, 280, "min / mile"), use_container_width=True)

        c3, c4 = st.columns(2)
        e = r.dropna(subset=["eff"])
        if not e.empty:
            e = e.assign(roll=e.eff.rolling(6, min_periods=2).mean())
            fig = go.Figure()
            fig.add_scatter(x=e.date, y=e.eff, mode="markers", name="Per run", marker=dict(color=C1, size=8, opacity=0.5),
                            hovertemplate="%{y:.2f} m/beat<extra></extra>")
            fig.add_scatter(x=e.date, y=e.roll, mode="lines", name="6-run average", line=dict(color=C1, width=2),
                            hovertemplate="avg %{y:.2f}<extra></extra>")
            c3.markdown("**Aerobic efficiency** — metres per heartbeat (up = fitter)")
            c3.plotly_chart(style(fig, 280, "m / beat"), use_container_width=True)
        rest_hr = next((d["resting_hr"] for d in reversed(S.daily) if d.get("resting_hr")), 60)
        max_hr = float(S.profile.get("max_hr") or (208 - 0.7 * int(S.profile.get("age") or 35)))
        hist = []
        first_day = date.fromisoformat(min(a["day"] for a in S.activities))
        span = min(56, (today - first_day).days - 28)  # ratio is meaningless before 28 days of data
        for i in range(max(span, 0), -1, -1):
            d = today - timedelta(days=i)
            hist.append({"day": d, **an.acwr(S.activities, max_hr, rest_hr, d)})
        h = pd.DataFrame(hist)
        fig = go.Figure()
        fig.add_hrect(y0=0.8, y1=1.3, fillcolor=C3, opacity=0.08, line_width=0,
                      annotation_text="sweet spot", annotation_position="top left", annotation_font_color=MUTED)
        fig.add_scatter(x=h.day, y=h.ratio, mode="lines", name="Acute:chronic", line=dict(color=C1, width=2),
                        hovertemplate="%{y:.2f}<extra></extra>")
        fig.add_hline(y=1.5, line=dict(color=MUTED, dash="dot", width=1), annotation_text="injury-risk zone 1.5",
                      annotation_font_color=MUTED)
        c4.markdown("**Training load balance** (7-day vs 28-day)")
        c4.plotly_chart(style(fig, 280, "ratio"), use_container_width=True)

        st.markdown("**Recent runs**")
        show = r.sort_values("date", ascending=False).head(25)
        st.dataframe(show.assign(miles=show.miles.round(2), time=show.duration_s.apply(config.fmt_time))[
            ["day", "name", "miles", "time", "pace", "avg_hr", "aerobic_te", "elevation_gain_m"]],
            hide_index=True, use_container_width=True)

# ---------------------------------------------------------------- recovery
with tabs[3]:
    d = pd.DataFrame(S.daily)
    if d.empty:
        st.info("No health data yet. Sync Garmin or load demo data.")
    else:
        d["date"] = pd.to_datetime(d.day)
        d = d[d.date >= pd.Timestamp(today - timedelta(days=90))]

        def small(col: str, title: str, unit: str, kind: str = "line", note: str = ""):
            s = d.dropna(subset=[col])
            if s.empty:
                st.caption(f"{title}: no data from your device.")
                return
            fig = go.Figure()
            if kind == "bar":
                fig.add_bar(x=s.date, y=s[col], marker_color=C1, name=title, hovertemplate=f"%{{y:.1f}} {unit}<extra></extra>")
            else:
                fig.add_scatter(x=s.date, y=s[col], mode="lines", line=dict(color=C1, width=2), name=title,
                                hovertemplate=f"%{{y:.0f}} {unit}<extra></extra>")
                if len(s) > 7:
                    fig.add_scatter(x=s.date, y=s[col].rolling(7, min_periods=3).mean(), mode="lines", name="7-day avg",
                                    line=dict(color=MUTED, width=1, dash="dot"), hovertemplate="avg %{y:.1f}<extra></extra>")
            st.markdown(f"**{title}** {note}")
            st.plotly_chart(style(fig, 230, unit), use_container_width=True)

        a, b = st.columns(2)
        with a:
            small("resting_hr", "Resting heart rate", "bpm", note="(falling = getting fitter; a sudden +5 = fatigue/illness)")
            small("sleep_hours", "Sleep", "hours", "bar")
            small("training_readiness", "Garmin Training Readiness", "score")
        with b:
            small("hrv_last_night", "HRV (overnight)", "ms", note="(compare to your own baseline only)")
            small("sleep_score", "Sleep score", "score")
            small("vo2max", "Garmin VO₂max", "ml/kg/min")

# ---------------------------------------------------------------- weight & fuel
with tabs[4]:
    trend = an.weight_trend(an.weight_series(S.checkins, S.daily))
    c1, c2 = st.columns([3, 2])
    with c1:
        if trend:
            w = pd.DataFrame(trend, columns=["day", "raw", "trend"])
            w["date"] = pd.to_datetime(w.day)
            fig = go.Figure()
            fig.add_scatter(x=w.date, y=w.raw, mode="markers", name="Scale weight",
                            marker=dict(color=C1, size=8, opacity=0.45), hovertemplate="%{y:.1f} lb<extra>scale</extra>")
            fig.add_scatter(x=w.date, y=w.trend, mode="lines", name="Trend", line=dict(color=C1, width=2),
                            hovertemplate="%{y:.1f} lb<extra>trend</extra>")
            if N.projected_race_weight and N.trend_weight:
                taper = config.RACE_DATE - timedelta(weeks=3)
                fig.add_scatter(x=[w.date.iloc[-1], pd.Timestamp(taper), pd.Timestamp(config.RACE_DATE)],
                                y=[N.trend_weight, N.projected_race_weight, N.projected_race_weight],
                                mode="lines", name="Safe-rate projection", line=dict(color=C2, width=2, dash="dash"),
                                hovertemplate="%{y:.1f} lb<extra>projection</extra>")
            if N.goal_weight:
                fig.add_hline(y=N.goal_weight, line=dict(color=MUTED, dash="dot", width=1),
                              annotation_text=f"goal {N.goal_weight:g} lb", annotation_font_color=MUTED)
            st.markdown("**Weight** — the trend line ignores day-to-day water swings; judge progress by it")
            st.plotly_chart(style(fig, 340, "lb"), use_container_width=True)
        else:
            st.info("Log your weight in the Check-in tab (or weigh in on a Garmin Index scale).")
        waist = [(c["day"], c["waist_in"]) for c in S.checkins if c.get("waist_in")]
        if len(waist) > 1:
            wd = pd.DataFrame(waist, columns=["day", "waist"])
            fig = go.Figure(go.Scatter(x=pd.to_datetime(wd.day), y=wd.waist, mode="lines+markers",
                                       line=dict(color=C1, width=2), marker=dict(size=8), name="Waist",
                                       hovertemplate="%{y:.1f} in<extra></extra>"))
            st.markdown("**Waist** (often moves when the scale doesn't)")
            st.plotly_chart(style(fig, 220, "in"), use_container_width=True)
    with c2:
        st.markdown("#### Daily fuel targets")
        st.caption(f"Target loss {N.target_rate:g} lb/week this phase · maintenance ≈ {N.maintenance_kcal} kcal on a rest day")
        st.table(pd.DataFrame([{"Day type": k, "kcal": v["kcal"], "Protein g": v["protein_g"],
                                "Carbs g": v["carbs_g"], "Fat g": v["fat_g"]} for k, v in N.targets.items()]).set_index("Day type"))
        for m in N.messages:
            st.markdown(f"- {m}")

# ---------------------------------------------------------------- check-in
with tabs[5]:
    st.markdown("Check in at least weekly (same day, morning, after the bathroom, before eating). "
                "Every check-in re-plans your week.")
    last = S.checkins[-1] if S.checkins else {}
    with st.form("checkin"):
        c1, c2, c3 = st.columns(3)
        day = c1.date_input("Date", today)
        wt = c2.number_input("Weight (lb)", 0.0, 400.0, float(last.get("weight_lb") or 0.0), 0.1)
        waist = c3.number_input("Waist at navel (in, optional)", 0.0, 70.0, float(last.get("waist_in") or 0.0), 0.25)
        sq = c1.slider("Sleep quality", 1, 5, 3)
        en = c2.slider("Energy", 1, 5, 3)
        so = c3.slider("Muscle soreness (5 = very sore)", 1, 5, 2)
        pain = c1.checkbox("Pain that changes how I run")
        pain_note = c2.text_input("Where / what kind?")
        cal = c3.number_input("Avg daily calories eaten (optional)", 0, 6000, 0, 50,
                              help="If you track food, this lets the coach compute your real calorie burn.")
        notes = st.text_area("Notes (illness, travel, shoes, how runs felt…)")
        push = st.checkbox("Also send weight to Garmin Connect")
        if st.form_submit_button("Save check-in", type="primary"):
            fields = dict(sleep_quality=sq, energy=en, soreness=so, pain=int(pain), pain_note=pain_note or None,
                          notes=notes or None, weight_lb=wt or None, waist_in=waist or None, avg_calories=cal or None)
            store.save_checkin(day.isoformat(), **{k: v for k, v in fields.items() if v is not None})
            if push and wt:
                try:
                    garmin_sync.push_weight(garmin_sync.connect(), wt, day.isoformat())
                except Exception as e:
                    st.warning(f"Saved locally, but Garmin upload failed: {e}")
            st.success("Saved — plan updated.")
            st.rerun()
    if S.checkins:
        st.dataframe(pd.DataFrame(S.checkins).sort_values("day", ascending=False), hide_index=True, use_container_width=True)

# ---------------------------------------------------------------- profile & report
with tabs[6]:
    st.markdown("#### Your profile")
    profile_form(S.profile, "profile")
    st.markdown("#### Coach report")
    st.caption("A markdown summary of everything above. Paste it to Claude for a second opinion or adjustments.")
    md = service.coach_report(S, today)
    st.download_button("Download report.md", md, file_name=f"coach-report-{today}.md")
    with st.expander("Preview"):
        st.markdown(md)
