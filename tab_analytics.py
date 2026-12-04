"""🔬 聯單進階分析 分頁：由雲端 dispatch_logs 直接分析班別、車輛趟次與運載時間、週度趨勢、月度結算。

原本是獨立的 HTML 儀表板（要手動上傳官方CSV），現在改成直接讀雲端 dispatch_logs，不需要上傳任何檔案。
對照原本欄位：dispatch_logs 沒有「司機姓名／實際進土量／土質／土資場名稱／補登旗標」，因此做了以下對應——
  進土量 → 移除；土資場 → 運送目的地(台北港/FDA)與出土分區。
  司機、土質、出場/進場補登：來自官方CSV，由「官方聯單對帳」分頁（或其中的「補充官方欄位」）依聯單序號寫進 dispatch_logs；
  沒有官方土質時，聯單類型改由聯單序號判斷。
  補登異常 → 只看官方的「出場補登／進場補登」旗標，加上已作廢的紀錄。備註裡的「官方聯單補登」只是系統自動補資料的註記，不算補登。
車次/趟次一律只算台北港（FDA不併入車次，跟全站規則一致）；已作廢的紀錄不計入車次與出土量，只列入異常分析。
"""
import html as _html
import re

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from data_store import _is_voided, is_demo_mode, load_sheet_data, save_sheet_data

SHIFTS = [("早班 (05-08)", 5, 8), ("午班 (08-12)", 8, 12), ("晚班 (12-18)", 12, 18)]
SHIFT_COLORS = ["#3498db", "#f1c40f", "#2c3e50", "#95a5a6"]


TRANSIT_MAX_MIN = 720   # 單趟運送時間超過 12 小時視為時間異常（例如隔天才進場）


def _shift_of(h):
    if pd.isna(h):
        return "其他時段"
    for name, a, b in SHIFTS:
        if a <= h < b:
            return name
    return "其他時段"


def _serial_type(serial, types):
    s = "" if pd.isna(serial) else str(serial).strip().upper()
    if s in ("", "NAN", "NONE"):
        return "無聯單序號"
    for t in types:
        if str(t).upper() in s:
            return str(t)
    return "其他"


def prepare_tickets(df_logs, manifest_types):
    """把 dispatch_logs 整理成分析用表格（含已作廢列，作廢以 is_void 標記）。"""
    if df_logs is None or df_logs.empty or "日期" not in df_logs.columns:
        return pd.DataFrame()
    d = df_logs.copy()
    for c, default in [("時間", ""), ("車頭車號", ""), ("出土分區", ""), ("載運方量(m³)", 0), ("備註", ""),
                       ("聯單序號", ""), ("作廢", False), ("作廢原因", ""), ("運送目的地", "台北港"), ("車次數", 1)]:
        if c not in d.columns:
            d[c] = default
    d["日期"] = d["日期"].astype(str).str.strip().str[:10]
    d = d[d["日期"].str.match(r"^\d{4}-\d{2}-\d{2}$", na=False)].copy()
    if d.empty:
        return pd.DataFrame()
    d["dest"] = d["運送目的地"].fillna("台北港").astype(str).replace({"": "台北港", "nan": "台北港"})
    d["is_void"] = d["作廢"].apply(_is_voided)
    d["void_reason"] = d["作廢原因"].fillna("").astype(str)
    d["note"] = d["備註"].fillna("").astype(str)
    # 補登一律以官方CSV的旗標為準（出場補登／進場補登），不再用備註文字判斷
    _out = pd.to_numeric(d["出場補登"], errors="coerce").fillna(0) if "出場補登" in d.columns else pd.Series(0, index=d.index)
    _in = pd.to_numeric(d["進場補登"], errors="coerce").fillna(0) if "進場補登" in d.columns else pd.Series(0, index=d.index)
    d["is_backfill"] = (_out == 1) | (_in == 1)
    _ro = d["出場補登原因"].fillna("").astype(str).str.strip() if "出場補登原因" in d.columns else pd.Series("", index=d.index)
    _ri = d["進場補登原因"].fillna("").astype(str).str.strip() if "進場補登原因" in d.columns else pd.Series("", index=d.index)
    d["backfill_label"] = ""
    d.loc[_in == 1, "backfill_label"] = "進場補登：" + _ri[_in == 1].replace("", "（未填原因）")
    d.loc[_out == 1, "backfill_label"] = "出場補登：" + _ro[_out == 1].replace("", "（未填原因）")
    d["driver"] = d["司機姓名"].fillna("").astype(str).str.strip().replace({"nan": ""}) if "司機姓名" in d.columns else ""
    _soil = d["土質"].fillna("").astype(str).str.strip().replace({"nan": ""}) if "土質" in d.columns else pd.Series("", index=d.index)
    d["vol"] = pd.to_numeric(d["載運方量(m³)"], errors="coerce").fillna(0.0)
    d["trips"] = pd.to_numeric(d["車次數"], errors="coerce").fillna(1).clip(lower=1)
    d["truck"] = d["車頭車號"].fillna("").astype(str).str.strip()
    d["zone"] = d["出土分區"].fillna("").astype(str).replace({"": "未指定", "nan": "未指定"})
    d["ticket_type"] = d["聯單序號"].apply(lambda v: _serial_type(v, manifest_types))
    d.loc[_soil != "", "ticket_type"] = _soil[_soil != ""]
    t = d["時間"].fillna("").astype(str).str.strip()
    d["dt"] = pd.to_datetime(d["日期"] + " " + t, errors="coerce")
    # 進場時間（官方CSV的進場日期，土車抵達台北港）→ 單趟運送時間＝進場時間 − 出場時間（分鐘）
    if "進場時間" in d.columns:
        _arr = d["進場時間"].fillna("").astype(str).str.strip()
        d["arr"] = pd.to_datetime(_arr.where(_arr != ""), errors="coerce")
    else:
        d["arr"] = pd.NaT
    _mins = (d["arr"] - d["dt"]).dt.total_seconds() / 60
    d["transit_raw"] = _mins
    d["transit_state"] = "ok"
    d.loc[d["arr"].isna(), "transit_state"] = "缺進場時間"
    d.loc[d["arr"].notna() & ((_mins <= 0) | (_mins > TRANSIT_MAX_MIN)), "transit_state"] = "時間異常"
    d.loc[(d["transit_state"] == "ok") & d["is_backfill"], "transit_state"] = "官方補登"
    d["transit"] = _mins.where(d["transit_state"] == "ok")
    d["hour"] = d["dt"].dt.hour
    d["shift"] = d["hour"].apply(_shift_of)
    dd = pd.to_datetime(d["日期"])
    iso = dd.dt.isocalendar()
    d["week"] = iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2)
    d["month"] = d["日期"].str[:7]
    d = d.sort_values(["dt", "日期"], na_position="last").reset_index(drop=True)
    # 單趟完成時間：同一台車同一天，相鄰兩趟的出場時間差（分鐘）；跟原本HTML的算法一樣
    d["cycle"] = float("nan")
    ok = (d["dest"] == "台北港") & (~d["is_void"]) & d["dt"].notna() & (d["truck"] != "")
    sub = d[ok]
    diff = sub.groupby(["truck", "日期"])["dt"].diff().dt.total_seconds() / 60
    d.loc[sub.index, "cycle"] = diff
    return d


def _show_table(df, height=380):
    """用深色表頭、白色粗體字的HTML表格顯示（st.dataframe 的表頭樣式無法自訂，這裡改用HTML讓表頭一眼看得到）。"""
    if df is None or df.empty:
        st.caption("（沒有資料）")
        return
    head = "".join(f"<th>{_html.escape(str(c))}</th>" for c in df.columns)
    body = []
    for _, r in df.iterrows():
        cells = []
        for v in r.values:
            if isinstance(v, float):
                txt = "-" if pd.isna(v) else (f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}")
            else:
                txt = "-" if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v)
            cells.append(f"<td>{_html.escape(txt)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    st.markdown(
        """<style>
.ana-wrap{overflow:auto;border:1px solid #d5dbe1;border-radius:6px;}
.ana-wrap table{border-collapse:collapse;width:100%;font-size:0.92rem;}
.ana-wrap th{position:sticky;top:0;background:#1f3a5f;color:#fff;font-weight:700;font-size:0.95rem;padding:10px 8px;text-align:center;border:1px solid #16293f;white-space:nowrap;}
.ana-wrap td{padding:7px 8px;text-align:center;border:1px solid #e3e7eb;color:inherit;}
.ana-wrap tbody tr:nth-child(even){background:rgba(31,58,95,0.06);}
.ana-wrap tbody tr:hover{background:rgba(243,156,18,0.18);}
</style>"""
        f'<div class="ana-wrap" style="max-height:{height}px"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>',
        unsafe_allow_html=True,
    )


def _driver_of(g):
    ds = g.loc[g["driver"] != "", "driver"] if "driver" in g.columns else []
    return ds.mode().iloc[0] if len(ds) else ""


def _on():
    """進階分析的「顯示資料標籤」開關。"""
    return bool(st.session_state.get("ana_labels", False))


def _bar_text(values, fmt="{:,.0f}", hide_zero=True):
    out = []
    for v in values:
        try:
            if v is None or pd.isna(v) or (hide_zero and float(v) == 0):
                out.append("")
            else:
                out.append(fmt.format(float(v)))
        except Exception:
            out.append("")
    return out


def _fmt_min(x):
    return "-" if pd.isna(x) else f"{x:.1f} 分"


def _fmt_dur(x):
    """單趟運送時間一律用分鐘顯示。"""
    return "-" if pd.isna(x) else f"{x:.1f} 分"


def _transit_section(rng, key):
    """單趟運送時間（出場時間 → 進場時間）：平均、中位數、最短、最長、逐日趨勢、時段與車輛比較。"""
    st.markdown("##### 單趟運送時間（出場時間 → 進場時間）")
    n_all = len(rng)
    ok = rng[rng["transit"].notna()]
    if "進場時間" not in rng.columns or rng["arr"].isna().all():
        st.info("📎 雲端 dispatch_logs 還沒有「進場時間」。請到「🧾 官方聯單對帳」分頁最上面的「補充官方欄位」上傳官方CSV一次，"
                "系統會依聯單序號把官方的進場日期寫進雲端新欄位「進場時間」；之後每次對帳也會自動帶入。")
        return
    c = st.columns(5)
    c[0].metric("平均單趟運送時間", _fmt_dur(ok["transit"].mean()), help="進場時間（抵達台北港）− 出場時間（離開工地），單位分鐘。")
    c[1].metric("中位數", _fmt_dur(ok["transit"].median()))
    c[2].metric("最短", _fmt_dur(ok["transit"].min()))
    c[3].metric("最長", _fmt_dur(ok["transit"].max()))
    c[4].metric("有效趟次", f"{len(ok):,} / {n_all:,}")
    st_cnt = rng["transit_state"].value_counts()
    skip = [f"{k} {int(st_cnt[k])} 筆" for k in ["缺進場時間", "官方補登", "時間異常"] if k in st_cnt.index]
    st.caption("單趟運送時間＝進場時間 − 出場時間。不納入平均的紀錄：" + ("、".join(skip) if skip else "無")
               + f"（官方補登是人工補打的時間、時間異常是進場早於出場或超過 {TRANSIT_MAX_MIN // 60} 小時，都會讓平均失真）。")
    if ok.empty:
        return
    a, b = st.columns(2)
    with a:
        dm = ok.groupby("日期")["transit"].mean().reset_index()
        fig = go.Figure(go.Scatter(x=dm["日期"], y=dm["transit"], mode="lines+markers+text" if _on() else "lines+markers", line=dict(color="#8e44ad"),
                                   text=_bar_text(dm["transit"], "{:.1f}", False) if _on() else None, textposition="top center", textfont=dict(size=10), cliponaxis=False))
        fig.update_layout(title="每日平均單趟運送時間（分）", height=290, margin=dict(l=10, r=10, t=40, b=10), xaxis=dict(type="category"))
        st.plotly_chart(fig, use_container_width=True, key=f"{key}_daily")
    with b:
        hm = ok.dropna(subset=["hour"]).groupby("hour")["transit"].mean().reset_index()
        fig = go.Figure(go.Bar(x=hm["hour"].astype(int).astype(str) + " 時", y=hm["transit"], marker_color="#16a085",
                               text=_bar_text(hm["transit"], "{:.1f}", False) if _on() else None, textposition="outside", cliponaxis=False))
        fig.update_layout(title="各出場時段平均運送時間（分）", height=290, margin=dict(l=10, r=10, t=40, b=10), xaxis=dict(type="category"))
        st.plotly_chart(fig, use_container_width=True, key=f"{key}_hour")
    rows = []
    for truck, g in ok[ok["truck"] != ""].groupby("truck"):
        rows.append({"車號": truck, "司機": _driver_of(g), "有效趟次": len(g), "平均": g["transit"].mean(),
                     "最短": g["transit"].min(), "最長": g["transit"].max()})
    if rows:
        tdf = pd.DataFrame(rows).sort_values("平均").reset_index(drop=True)
        for col in ["平均", "最短", "最長"]:
            tdf[col] = tdf[col].apply(_fmt_dur)
        if (tdf["司機"] == "").all():
            tdf = tdf.drop(columns=["司機"])
        tdf = tdf.rename(columns={"平均": "平均單趟運送", "最短": "最短", "最長": "最長"})
        _show_table(tdf, 360)


def _range_picker(label, dates, key):
    lo, hi = min(dates), max(dates)
    v = st.date_input(label, value=(lo, hi), min_value=lo, max_value=hi, key=key)
    if isinstance(v, (tuple, list)):
        if len(v) == 2:
            return v[0], v[1]
        return (v[0], v[0]) if len(v) == 1 else (lo, hi)
    return v, v


def _view_daily(port):
    all_dates = sorted(pd.to_datetime(port["日期"]).dt.date.unique())
    # 班別圖表與車輛分析共用同一個區間
    s, e = _range_picker("選取分析區間（班別圖表與車輛分析共用）", all_dates, "ana_daily_range")
    s_str, e_str = s.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d")
    port_rng = port[(port["日期"] >= s_str) & (port["日期"] <= e_str)]
    total_trips = int(port_rng["trips"].sum())
    days = port_rng.groupby("日期")["trips"].sum().sort_index()
    c1, c2 = st.columns([1, 2])
    with c1:
        st.metric("區間出土總車次", f"{total_trips:,}", help=f"{s_str} ～ {e_str} 的台北港車次合計。")
        if len(days) >= 1:
            last_d, last_n = days.index[-1], int(days.iloc[-1])
            if len(days) >= 2:
                prev_d, prev_n = days.index[-2], int(days.iloc[-2])
                st.metric(f"區間最新進度比對（{last_d}）", f"{last_n} 車次", delta=f"{last_n - prev_n:+d}（對比 {prev_d} 的 {prev_n} 車次）")
            else:
                st.metric(f"區間最新進度（{last_d}）", f"{last_n} 車次")
    with c2:
        st.markdown("##### 出車班別區間分析")
        rng = port[(port["日期"] >= s_str) & (port["日期"] <= e_str)]
        shift_names = [n for n, _, _ in SHIFTS] + ["其他時段"]
        by = rng.groupby(["日期", "shift"])["trips"].sum().unstack(fill_value=0).reindex(columns=shift_names, fill_value=0).sort_index()
        p1, p2 = st.columns(2)
        with p1:
            tot = by.sum()
            fig = go.Figure(go.Pie(labels=shift_names, values=[tot[n] for n in shift_names], hole=0.5,
                                   marker=dict(colors=SHIFT_COLORS), sort=False,
                                   textinfo="value+percent" if _on() else "percent"))
            fig.update_layout(title="區間班別比例", height=300, margin=dict(l=10, r=10, t=40, b=10))
            st.plotly_chart(fig, use_container_width=True, key="ana_pie")
        with p2:
            fig = go.Figure()
            for n, col in zip(shift_names, SHIFT_COLORS):
                fig.add_bar(x=by.index, y=by[n], name=n, marker_color=col,
                            text=_bar_text(by[n]) if _on() else None, textposition="inside", insidetextanchor="middle",
                            textfont=dict(size=9, color="#fff"))
            day_tot = by.sum(axis=1)
            fig.add_trace(go.Scatter(x=list(by.index), y=list(day_tot), mode="text", text=[f"{int(v)}" for v in day_tot],
                                     textposition="top center", textfont=dict(size=11, color="#1f3a5f"),
                                     showlegend=False, hoverinfo="skip", cliponaxis=False))
            fig.update_layout(barmode="stack", title="每日出車趨勢（柱頂為當日總車數）", height=300, margin=dict(l=10, r=10, t=40, b=10),
                              xaxis=dict(type="category"), yaxis=dict(range=[0, float(day_tot.max()) * 1.15 if len(day_tot) else 1]))
            st.plotly_chart(fig, use_container_width=True, key="ana_bar")

    st.divider()
    st.markdown("##### 區間車輛趟次比較與運載時間分析")
    st.caption(f"分析區間：{s_str} ～ {e_str}（跟上方班別圖表同一個區間）")
    tr = port[(port["日期"] >= s_str) & (port["日期"] <= e_str) & (port["truck"] != "")]
    if tr.empty:
        st.info("此區間無資料")
    else:
        rows = []
        for truck, g in tr.groupby("truck"):
            r = {"車號": truck, "司機": _driver_of(g), "區間總趟次": int(g["trips"].sum()), "平均完成時間(出場→出場)": g["cycle"].mean(),
                 "平均運送時間(出場→進場)": g["transit"].mean()}
            for n, _, _ in SHIFTS:
                r[n.split(" ")[0] + "平均"] = g.loc[g["shift"] == n, "cycle"].mean()
            rows.append(r)
        tdf = pd.DataFrame(rows).sort_values("區間總趟次", ascending=False).reset_index(drop=True)
        top = tdf.head(15)
        fig = go.Figure(go.Bar(x=top["車號"], y=top["區間總趟次"], marker_color="#e67e22",
                               text=_bar_text(top["區間總趟次"]) if _on() else None, textposition="outside", cliponaxis=False))
        fig.update_layout(title="區間車輛趟次排行 (前15名)", height=280, margin=dict(l=10, r=10, t=40, b=10), xaxis=dict(type="category"))
        st.plotly_chart(fig, use_container_width=True, key="ana_truck_rank")
        show = tdf.copy()
        show.insert(0, "排名", range(1, len(show) + 1))
        for c in ["平均完成時間(出場→出場)", "早班平均", "午班平均", "晚班平均"]:
            show[c] = show[c].apply(_fmt_min)
        show["平均運送時間(出場→進場)"] = show["平均運送時間(出場→進場)"].apply(_fmt_dur)
        if "進場時間" not in tr.columns or tr["arr"].isna().all():
            show = show.drop(columns=["平均運送時間(出場→進場)"])
        if (show["司機"] == "").all():
            show = show.drop(columns=["司機"])
        _show_table(show, 420)
        st.caption("平均完成時間（出場→出場）＝同一台車同一天相鄰兩趟的出場時間差（含回工地裝土的整個循環）；每台車每天第一趟沒有前一趟可比，不納入平均。"
                   "平均運送時間（出場→進場）＝進場時間 − 出場時間（單程，工地到台北港，單位：分鐘）。")

    st.divider()
    _transit_section(port[(port["日期"] >= s_str) & (port["日期"] <= e_str)], "ana_transit")

    st.divider()
    st.markdown("##### 每日歷史總表")
    hist = port.groupby(["日期", "shift"])["trips"].sum().unstack(fill_value=0).reindex(columns=shift_names, fill_value=0)
    hist["單日總計"] = hist.sum(axis=1)
    hist = hist.sort_index(ascending=False).reset_index()
    _show_table(hist, 420)


def _abnormal_table(alltp):
    reasons = {}
    for _, r in alltp.iterrows():
        if r["is_void"]:
            k = "作廢：" + (r["void_reason"].strip() or "（未填原因）")
            reasons[k] = reasons.get(k, 0) + 1
        elif r["is_backfill"]:
            reasons[r["backfill_label"]] = reasons.get(r["backfill_label"], 0) + 1
    return reasons


def _view_weekly(port, alltp):
    weeks = sorted(port["week"].unique())
    c1, c2 = st.columns(2)
    ws = c1.selectbox("起始週次", weeks, index=0, key="ana_w_start")
    we = c2.selectbox("結束週次", weeks, index=len(weeks) - 1, key="ana_w_end")
    if ws > we:
        st.warning("起始週次不能晚於結束週次。")
        return
    w = port[(port["week"] >= ws) & (port["week"] <= we)]
    wa = alltp[(alltp["week"] >= ws) & (alltp["week"] <= we)]
    trend = w.groupby("week").agg(vol=("vol", "sum"), trips=("trips", "sum")).reset_index()
    fig = go.Figure()
    fig.add_bar(x=trend["week"], y=trend["vol"], name="實際出土量(m³)", marker_color="#3498db", yaxis="y",
                text=_bar_text(trend["vol"], "{:,.0f}") if _on() else None, textposition="inside", insidetextanchor="end")
    fig.add_trace(go.Scatter(x=trend["week"], y=trend["trips"], name="總趟次", mode="lines+markers+text" if _on() else "lines+markers",
                             line=dict(color="#e74c3c"), yaxis="y2", text=_bar_text(trend["trips"]) if _on() else None,
                             textposition="top center", textfont=dict(color="#e74c3c"), cliponaxis=False))
    fig.update_layout(title="週度出土量與趟次趨勢比較", height=340, margin=dict(l=10, r=10, t=40, b=10),
                      yaxis=dict(title="出土量 (m³)"), yaxis2=dict(title="趟次", overlaying="y", side="right", showgrid=False),
                      xaxis=dict(type="category"))
    st.plotly_chart(fig, use_container_width=True, key="ana_weekly_trend")

    abn = int((wa["is_void"] | wa["is_backfill"]).sum())
    m1, m2, m2b, m3 = st.columns(4)
    m1.metric("區間實際出土量 (台北港)", f"{w['vol'].sum():,.1f} m³")
    m2.metric("區間平均完成時間（出場→出場）", _fmt_min(w["cycle"].mean()), help="同一台車同一天相鄰兩趟的出場時間差。")
    m2b.metric("區間平均運送時間（出場→進場）", _fmt_dur(w["transit"].mean()), help="進場時間 − 出場時間（單程）。需要先在「補充官方欄位」補進場時間。")
    m3.metric("區間異常與補登率", f"{(abn / len(wa) * 100 if len(wa) else 0):.1f}%", help="（已作廢 + 官方出場/進場補登的紀錄）÷ 區間全部台北港紀錄。補登只看官方CSV的旗標。")

    st.divider()
    _transit_section(w, "ana_transit_w")
    st.divider()
    l, r = st.columns(2)
    with l:
        st.markdown("##### 車隊運能排行（區間累計）")
        wt = w[w["truck"] != ""]
        rk = pd.DataFrame([{"車號": t, "司機": _driver_of(g), "趟次": int(g["trips"].sum())} for t, g in wt.groupby("truck")])
        if not rk.empty:
            rk = rk.sort_values("趟次", ascending=False).reset_index(drop=True)
            rk.insert(0, "排名", range(1, len(rk) + 1))
            if (rk["司機"] == "").all():
                rk = rk.drop(columns=["司機"])
        _show_table(rk, 320)
    with r:
        st.markdown("##### 補登／作廢原因分析（區間累計）")
        reasons = _abnormal_table(wa)
        if reasons:
            rdf = pd.DataFrame([{"原因": k, "發生次數": v, "佔比": f"{v / sum(reasons.values()) * 100:.1f}%"} for k, v in sorted(reasons.items(), key=lambda x: -x[1])])
            _show_table(rdf, 320)
        else:
            st.caption("此區間無補登或作廢紀錄。")


def _view_monthly(port, alltp, fda):
    # 月份清單含 FDA 的月份（FDA 土方交換比台北港早開始，例如 5、6 月），FDA 方量才不會漏算
    months = sorted(set(port["month"].unique()) | (set(fda["month"].unique()) if len(fda) else set()))
    c1, c2 = st.columns(2)
    ms = c1.selectbox("起始月份", months, index=0, key="ana_m_start")
    me = c2.selectbox("結束月份", months, index=len(months) - 1, key="ana_m_end")
    if ms > me:
        st.warning("起始月份不能晚於結束月份。")
        return
    m = port[(port["month"] >= ms) & (port["month"] <= me)]
    ma = alltp[(alltp["month"] >= ms) & (alltp["month"] <= me)]
    mf = fda[(fda["month"] >= ms) & (fda["month"] <= me)] if not fda.empty else fda
    tm = ma.groupby("month").apply(lambda g: pd.Series({"abn": (g["is_void"] | g["is_backfill"]).sum(), "n": len(g)}), include_groups=False) if len(ma) else pd.DataFrame()
    vol_m = m.groupby("month")["vol"].sum()
    months_x = sorted(set(vol_m.index) | set(tm.index if len(tm) else []))
    fig = go.Figure()
    _vols = [vol_m.get(x, 0) for x in months_x]
    _abn_rate = [(tm.loc[x, "abn"] / tm.loc[x, "n"] * 100) if x in tm.index else 0 for x in months_x]
    fig.add_bar(x=months_x, y=_vols, name="實際出土量(m³)", marker_color="#2980b9", yaxis="y",
                text=_bar_text(_vols, "{:,.0f}") if _on() else None, textposition="inside", insidetextanchor="end")
    fig.add_trace(go.Scatter(x=months_x, y=_abn_rate, name="異常補登率(%)", mode="lines+markers+text" if _on() else "lines+markers",
                             line=dict(color="#e74c3c"), yaxis="y2", text=_bar_text(_abn_rate, "{:.1f}%", False) if _on() else None,
                             textposition="top center", textfont=dict(color="#e74c3c"), cliponaxis=False))
    fig.update_layout(title="月度出土量與異常率趨勢比較", height=340, margin=dict(l=10, r=10, t=40, b=10),
                      yaxis=dict(title="出土量 (m³)"), yaxis2=dict(title="異常率 (%)", overlaying="y", side="right", showgrid=False),
                      xaxis=dict(type="category"))
    st.plotly_chart(fig, use_container_width=True, key="ana_monthly_trend")

    abn = int((ma["is_void"] | ma["is_backfill"]).sum())
    a, b, c, c2, d, e = st.columns(6)
    a.metric("區間總車次 (台北港)", f"{int(m['trips'].sum()):,}")
    b.metric("區間出土量 (台北港)", f"{m['vol'].sum():,.1f} m³")
    c.metric("區間平均完成時間（出場→出場）", _fmt_min(m["cycle"].mean()))
    c2.metric("區間平均運送時間（出場→進場）", _fmt_dur(m["transit"].mean()), help="進場時間 − 出場時間（單程）。")
    d.metric("區間總異常率", f"{(abn / len(ma) * 100 if len(ma) else 0):.1f}%")
    e.metric("FDA土方交換方量", f"{(mf['vol'].sum() if len(mf) else 0):,.1f} m³", help="FDA不計入車次，另列方量供參考")

    st.divider()
    _transit_section(m, "ana_transit_m")
    st.divider()
    l, r = st.columns(2)
    with l:
        by_t = m.groupby("ticket_type")["vol"].sum()
        fig = go.Figure(go.Pie(labels=list(by_t.index), values=list(by_t.values), hole=0.4,
                                   textinfo="label+value+percent" if _on() else "percent"))
        fig.update_layout(title="聯單類型出土量分佈（原土質分佈）", height=300, margin=dict(l=10, r=10, t=40, b=10))
        st.plotly_chart(fig, use_container_width=True, key="ana_pie_type")
    with r:
        by_d = {"台北港": float(m["vol"].sum())}
        if len(mf):
            by_d["FDA"] = float(mf["vol"].sum())
        fig = go.Figure(go.Pie(labels=list(by_d), values=list(by_d.values()), hole=0.4,
                                   textinfo="label+value+percent" if _on() else "percent"))
        fig.update_layout(title="運送目的地方量比例（原土資場比例）", height=300, margin=dict(l=10, r=10, t=40, b=10))
        st.plotly_chart(fig, use_container_width=True, key="ana_pie_dest")

    by_z = m.groupby("zone")["vol"].sum().sort_values(ascending=False)
    fig = go.Figure(go.Bar(x=list(by_z.index), y=list(by_z.values), marker_color="#16a085",
                           text=_bar_text(by_z.values, "{:,.0f}") if _on() else None, textposition="outside", cliponaxis=False))
    fig.update_layout(title="各出土分區出土量（區間累計，台北港）", height=280, margin=dict(l=10, r=10, t=40, b=10), xaxis=dict(type="category"))
    st.plotly_chart(fig, use_container_width=True, key="ana_bar_zone")

    st.markdown("##### 月度車輛績效結算明細（區間累計）")
    perf = m[m["truck"] != ""].groupby("truck").agg(總趟次=("trips", "sum"), 實際出土量=("vol", "sum")).sort_values("總趟次", ascending=False).reset_index()
    perf = perf.rename(columns={"truck": "車號"})
    perf["實際出土量"] = perf["實際出土量"].round(1)
    _drv = {t: _driver_of(g) for t, g in m.groupby("truck")}
    perf.insert(1, "司機", perf["車號"].map(_drv).fillna(""))
    if (perf["司機"] == "").all():
        perf = perf.drop(columns=["司機"])
    _show_table(perf, 420)


# ───────────────────────── 宜蘭車隊（名單存雲端 fleet_yilan 分頁） ─────────────────────────
FLEET_SHEET = "fleet_yilan"
FLEET_COLS = ["車頭車號", "車斗車號", "駕駛姓名", "噸數"]      # 不存身分證字號


def _norm_plate(x):
    """車號比對用：轉大寫並去掉符號與空白（KLM-1608、klm 1608 視為同一台）。"""
    if x is None or (not isinstance(x, str) and pd.isna(x)):
        return ""
    return re.sub(r"[^0-9A-Z]", "", str(x).upper())


def _clean_fleet(df):
    if df is None or df.empty or "車頭車號" not in df.columns:
        return pd.DataFrame(columns=FLEET_COLS)
    out = pd.DataFrame({c: (df[c] if c in df.columns else "") for c in FLEET_COLS})
    for c in ["車頭車號", "車斗車號", "駕駛姓名"]:
        out[c] = out[c].fillna("").astype(str).str.strip().replace({"nan": "", "None": ""})
    out["噸數"] = pd.to_numeric(out["噸數"], errors="coerce")
    out = out[out["車頭車號"] != ""].copy()
    out["_k"] = out["車頭車號"].map(_norm_plate)
    out = out[out["_k"] != ""].drop_duplicates("_k", keep="last").drop(columns="_k")
    return out.reset_index(drop=True)


def _read_roster_file(f):
    name = (getattr(f, "name", "") or "").lower()
    if name.endswith(".csv"):
        raw = pd.read_csv(f, dtype=str, encoding="utf-8-sig")
    else:
        raw = pd.read_excel(f, sheet_name=0, dtype=str)
    raw.columns = [str(c).strip() for c in raw.columns]
    if "車頭車號" not in raw.columns:
        return None
    return _clean_fleet(raw)


def _fleet_manager(fleet):
    """名單管理：上傳 Excel/CSV（取代或合併）、表格直接增刪修改，存回雲端。"""
    ver = st.session_state.get("yl_ver", 0)
    with st.expander(f"🚛 宜蘭車隊名單管理（目前 {len(fleet)} 台）", expanded=fleet.empty):
        st.caption(f"名單存在雲端試算表的「{FLEET_SHEET}」分頁（欄位：{'、'.join(FLEET_COLS)}）。為保護個資，上傳的身分證字號不會存進雲端。"
                   "車號比對不分大小寫、不看「-」與空白。")
        up = st.file_uploader("上傳名單檔（Excel 或 CSV，需有「車頭車號」欄）", type=["xlsx", "csv"], key=f"yl_up_{ver}")
        if up is not None:
            try:
                new = _read_roster_file(up)
            except Exception as e:
                new = None
                st.error(f"讀取失敗：{e}")
            if new is None:
                st.error("找不到「車頭車號」欄，請確認檔案第一列是欄位名稱。")
            else:
                st.write(f"檔案內共 {len(new)} 台。")
                mode = st.radio("套用方式", ["取代整份名單（以上傳檔為準）", "合併（只新增／更新上傳檔內的車號，其他保留）"], key=f"yl_mode_{ver}")
                if st.button("✅ 套用上傳名單並存到雲端", key=f"yl_apply_{ver}", type="primary"):
                    merged = new if mode.startswith("取代") else _clean_fleet(pd.concat([fleet, new], ignore_index=True))
                    if save_sheet_data(FLEET_SHEET, merged[FLEET_COLS]):
                        st.session_state["yl_ver"] = ver + 1
                        st.success(f"已儲存，名單共 {len(merged)} 台。")
                        st.rerun()
        st.markdown("**直接編輯名單**（可新增列、修改、刪除列；改完要按下方儲存）")
        edited = st.data_editor(
            fleet[FLEET_COLS], num_rows="dynamic", use_container_width=True, hide_index=True, key=f"yl_edit_{ver}",
            column_config={"噸數": st.column_config.NumberColumn("噸數", format="%g")},
        )
        if st.button("💾 儲存名單到雲端", key=f"yl_save_{ver}"):
            clean = _clean_fleet(edited)
            if save_sheet_data(FLEET_SHEET, clean[FLEET_COLS] if not clean.empty else pd.DataFrame(columns=FLEET_COLS)):
                st.session_state["yl_ver"] = ver + 1
                st.success(f"已儲存，名單共 {len(clean)} 台。")
                st.rerun()
        if is_demo_mode():
            st.caption("👀 目前為訪客模式：儲存只會模擬，不會寫入雲端。")


def _view_yilan(port):
    fleet = _clean_fleet(load_sheet_data(FLEET_SHEET))
    _fleet_manager(fleet)
    if fleet.empty:
        st.info(f"還沒有宜蘭車隊名單。請在上方上傳名單檔，或先在雲端試算表新增一個名為「{FLEET_SHEET}」的分頁（第一列填 {'、'.join(FLEET_COLS)}）。")
        return
    keys = set(fleet["車頭車號"].map(_norm_plate))
    all_dates = sorted(pd.to_datetime(port["日期"]).dt.date.unique())
    s, e = _range_picker("選取分析區間", all_dates, "ana_yl_range")
    s_str, e_str = s.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d")
    rng = port[(port["日期"] >= s_str) & (port["日期"] <= e_str)].copy()
    rng["is_yl"] = rng["truck"].map(_norm_plate).isin(keys)
    yl = rng[rng["is_yl"]]
    tot_trips = int(rng["trips"].sum())
    yl_trips = int(yl["trips"].sum())
    c = st.columns(5)
    c[0].metric("宜蘭車隊車次", f"{yl_trips:,}", help="只算台北港、未作廢的紀錄，車號在名單內即計入。")
    c[1].metric("宜蘭車隊出土量", f"{yl['vol'].sum():,.1f} m³")
    c[2].metric("佔區間總車次", f"{(yl_trips / tot_trips * 100 if tot_trips else 0):.1f}%", help=f"區間全場車次 {tot_trips:,}")
    c[3].metric("出車台數", f"{yl['truck'].map(_norm_plate).nunique()} / {len(fleet)}", help="區間內至少出過一趟的車有幾台；每天各有幾台請看下方圖表與每日明細")
    c[4].metric("出車天數", f"{yl['日期'].nunique()}")
    if yl.empty:
        st.info("此區間沒有宜蘭車隊的出車紀錄。")
        return

    dd = rng.groupby("日期").apply(lambda g: pd.Series({
        "宜蘭出車台數": int(g.loc[g["is_yl"], "truck"].map(_norm_plate).nunique()),
        "宜蘭車次": int(g.loc[g["is_yl"], "trips"].sum()), "宜蘭方量": float(g.loc[g["is_yl"], "vol"].sum()),
        "全場車次": int(g["trips"].sum())}), include_groups=False).sort_index()
    dd = dd[dd["宜蘭車次"] > 0]
    fig = go.Figure([
        go.Bar(x=list(dd.index), y=list(dd["宜蘭出車台數"]), name="出車台數", marker_color="#f39c12",
               text=_bar_text(dd["宜蘭出車台數"]) if _on() else None, textposition="outside", cliponaxis=False),
        go.Bar(x=list(dd.index), y=list(dd["宜蘭車次"]), name="車次（趟）", marker_color="#27ae60",
               text=_bar_text(dd["宜蘭車次"]) if _on() else None, textposition="outside", cliponaxis=False),
    ])
    fig.update_layout(title="宜蘭車隊每日出車台數與車次（僅列有出車的日子）", barmode="group", height=320,
                      margin=dict(l=10, r=10, t=40, b=10), xaxis=dict(type="category"),
                      legend=dict(orientation="h", y=1.12, x=1, xanchor="right"))
    st.plotly_chart(fig, use_container_width=True, key="ana_yl_daily")

    rows = []
    yl_k = yl.assign(_k=yl["truck"].map(_norm_plate))
    for _, r in fleet.iterrows():
        g = yl_k[yl_k["_k"] == _norm_plate(r["車頭車號"])]
        rows.append({"車頭車號": r["車頭車號"], "駕駛": r["駕駛姓名"], "區間趟次": int(g["trips"].sum()),
                     "出土量(m³)": round(float(g["vol"].sum()), 1), "出車天數": int(g["日期"].nunique())})
    tdf = pd.DataFrame(rows).sort_values("區間趟次", ascending=False).reset_index(drop=True)
    tdf.insert(0, "排名", range(1, len(tdf) + 1))
    if (tdf["駕駛"] == "").all():
        tdf = tdf.drop(columns=["駕駛"])
    st.markdown("##### 宜蘭車隊各車趟次（含區間內沒出車的車）")
    _show_table(tdf, 420)

    st.markdown("##### 宜蘭車隊每日明細")
    dd2 = dd.copy()
    dd2["平均每台趟次"] = (dd2["宜蘭車次"] / dd2["宜蘭出車台數"].where(dd2["宜蘭出車台數"] > 0)).round(1)
    _plates = yl_k.groupby("日期")["_k"].apply(lambda x: "、".join(sorted(set(x))))
    dd2["出車車號"] = _plates.reindex(dd2.index).fillna("")
    dd2["佔當日全場"] = (dd2["宜蘭車次"] / dd2["全場車次"] * 100).round(1).astype(str) + "%"
    dd2["宜蘭方量"] = dd2["宜蘭方量"].round(1)
    _show_table(dd2.sort_index(ascending=False).reset_index(), 420)


def render(df_results=None, global_stage_choice=None):
    st.write("### 🔬 聯單進階分析")
    st.caption("直接讀取雲端 dispatch_logs，不需要上傳CSV。車次只算台北港（FDA不併入車次）；已作廢的紀錄不計入車次與出土量，只列入異常分析。")
    df_logs = load_sheet_data("dispatch_logs")
    mdf = load_sheet_data("manifest_settings")
    types = mdf["聯單類型"].dropna().astype(str).tolist() if (mdf is not None and not mdf.empty and "聯單類型" in mdf.columns) else ["B1", "B2-3", "B4", "B5"]
    d = prepare_tickets(df_logs, types)
    if d.empty:
        st.info("雲端 dispatch_logs 目前沒有可分析的資料。")
        return
    if "出場補登" not in df_logs.columns:
        st.info("📎 雲端 dispatch_logs 還沒有官方補登資料，所以目前「補登」只會統計到已作廢的紀錄。"
                "請到「🧾 官方聯單對帳」分頁最上面的「補充官方欄位」上傳官方CSV一次（可一次選多份），之後就會用官方真實的補登數字；日常對帳也會自動帶入。")
    alltp = d[d["dest"] == "台北港"]                       # 含作廢（異常分析用）
    port = alltp[~alltp["is_void"]]                        # 正式台北港紀錄（車次/出土量）
    fda = d[(d["dest"] == "FDA") & (~d["is_void"])]
    if port.empty:
        st.info("目前沒有有效的台北港紀錄可分析。")
        return

    with st.expander("📥 匯出 Excel（日報表、週度、月度、宜蘭車隊四項的全部數據）", expanded=False):
        all_dates = sorted(set(pd.to_datetime(port["日期"]).dt.date.unique())
                           | (set(pd.to_datetime(fda["日期"]).dt.date.unique()) if len(fda) else set()))   # 含台北港開始前的 FDA
        xs, xe = _range_picker("匯出區間（預設全部日期，含台北港開始前的 FDA）", all_dates, "ana_xlsx_range")
        if st.button("產生 Excel", key="ana_xlsx_build", use_container_width=True):
            from analytics_export import build_excel
            fleet = _clean_fleet(load_sheet_data(FLEET_SHEET))
            with st.spinner("整理資料中…"):
                data, names = build_excel(port, alltp, fda, fleet, xs.strftime("%Y-%m-%d"), xe.strftime("%Y-%m-%d"))
            st.session_state["ana_xlsx"] = (data, f"聯單進階分析_{xs:%Y%m%d}-{xe:%Y%m%d}.xlsx", names)
        if st.session_state.get("ana_xlsx"):
            data, fname, names = st.session_state["ana_xlsx"]
            st.download_button(f"⬇️ 下載 {fname}", data, file_name=fname, use_container_width=True, type="primary",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="ana_xlsx_dl")
            st.caption("工作表：" + "、".join(names))

    st.toggle("顯示資料標籤", value=False, key="ana_labels", help="開啟後所有圖表都會標出數值；每日出車趨勢柱頂的當日總車數則一律顯示。")
    view = st.radio("分析項目", ["日報表與車輛分析", "週度趨勢與分析", "月度結算與比較", "宜蘭車隊"], horizontal=True, key="analytics_view")
    if view == "日報表與車輛分析":
        _view_daily(port)
    elif view == "週度趨勢與分析":
        _view_weekly(port, alltp)
    elif view == "月度結算與比較":
        _view_monthly(port, alltp, fda)
    else:
        _view_yilan(port)
