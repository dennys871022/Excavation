"""聯單進階分析 → 一鍵匯出 Excel：把「日報表與車輛分析／週度趨勢／月度結算／宜蘭車隊」四項的數據，
依同一個日期區間整理成多個工作表（數值都是可計算的數字，不是文字）。

由 tab_analytics.render() 呼叫 build_excel(...)，回傳 xlsx 的 bytes。
"""

import io

import pandas as pd

SHIFT_NAMES = ["早班 (05-08)", "午班 (08-12)", "晚班 (12-18)", "其他時段"]


def _driver_of(g):
    ds = g.loc[g["driver"] != "", "driver"] if "driver" in g.columns else pd.Series(dtype=str)
    return ds.mode().iloc[0] if len(ds) else ""


def _r(x, n=1):
    return None if x is None or pd.isna(x) else round(float(x), n)


def _abn_reasons(alltp):
    reasons = {}
    for _, r in alltp.iterrows():
        if r["is_void"]:
            k = "作廢：" + (str(r["void_reason"]).strip() or "（未填原因）")
        elif r["is_backfill"]:
            k = r["backfill_label"]
        else:
            continue
        reasons[k] = reasons.get(k, 0) + 1
    return reasons


def _norm_plate(x):
    import re
    if x is None or (not isinstance(x, str) and pd.isna(x)):
        return ""
    return re.sub(r"[^0-9A-Z]", "", str(x).upper())


def build_excel(port_all, alltp_all, fda_all, fleet, start, end):
    """port_all：有效台北港紀錄；alltp_all：台北港含作廢；fda_all：FDA有效紀錄；fleet：宜蘭車隊名單（可空）。
    start/end：'YYYY-MM-DD' 字串（含頭尾）。"""
    inr = lambda df: df[(df["日期"] >= start) & (df["日期"] <= end)] if len(df) else df
    port, alltp, fda = inr(port_all), inr(alltp_all), inr(fda_all)
    sheets = {}

    # ── 0. 摘要 ──
    abn = int((alltp["is_void"] | alltp["is_backfill"]).sum()) if len(alltp) else 0
    ok_t = port["transit"].dropna() if len(port) else pd.Series(dtype=float)
    sheets["摘要"] = pd.DataFrame([
        ("匯出區間", f"{start} ～ {end}"),
        ("出土天數（台北港）", int(port["日期"].nunique()) if len(port) else 0),
        ("總車次（台北港）", int(port["trips"].sum()) if len(port) else 0),
        ("實際出土量（台北港，m³）", _r(port["vol"].sum()) if len(port) else 0),
        ("FDA土方交換車次", int(fda["trips"].sum()) if len(fda) else 0),
        ("FDA土方交換方量（m³）", _r(fda["vol"].sum()) if len(fda) else 0),
        ("平均完成時間 出場→出場（分）", _r(port["cycle"].mean()) if len(port) else None),
        ("平均單趟運送時間 出場→進場（分）", _r(ok_t.mean()) if len(ok_t) else None),
        ("單趟運送時間 中位數（分）", _r(ok_t.median()) if len(ok_t) else None),
        ("單趟運送時間 最短（分）", _r(ok_t.min()) if len(ok_t) else None),
        ("單趟運送時間 最長（分）", _r(ok_t.max()) if len(ok_t) else None),
        ("運送時間有效趟次", int(len(ok_t))),
        ("台北港全部紀錄（含作廢）", int(len(alltp))),
        ("作廢＋官方補登筆數", abn),
        ("異常與補登率（%）", _r(abn / len(alltp) * 100) if len(alltp) else 0),
        ("說明", "車次只算台北港；已作廢的不計入車次與出土量，只列入異常分析；FDA不併入車次，另列方量。"),
    ], columns=["項目", "數值"])

    # ── 1. 日報表：每日班別車次 ──
    if len(port):
        by = port.groupby(["日期", "shift"])["trips"].sum().unstack(fill_value=0).reindex(columns=SHIFT_NAMES, fill_value=0)
        by["單日總計"] = by.sum(axis=1)
        daily = port.groupby("日期").agg(出土量m3=("vol", "sum"), 出車台數=("truck", lambda x: x[x != ""].nunique()),
                                         平均完成時間_分=("cycle", "mean"), 平均運送時間_分=("transit", "mean"))
        by = by.join(daily).reset_index().rename(columns={"出土量m3": "出土量(m³)", "平均完成時間_分": "平均完成時間(分)",
                                                          "平均運送時間_分": "平均運送時間(分)"})
        for c in ["出土量(m³)", "平均完成時間(分)", "平均運送時間(分)"]:
            by[c] = by[c].round(1)
        sheets["日報_每日班別車次"] = by.sort_values("日期")

    # ── 2. 車輛趟次與運載時間 ──
    rows = []
    for truck, g in port[port["truck"] != ""].groupby("truck") if len(port) else []:
        okg = g["transit"].dropna()
        r = {"車號": truck, "司機": _driver_of(g), "總趟次": int(g["trips"].sum()), "出土量(m³)": _r(g["vol"].sum()),
             "出車天數": int(g["日期"].nunique()),
             "平均完成時間 出場→出場(分)": _r(g["cycle"].mean()),
             "平均運送時間 出場→進場(分)": _r(okg.mean()) if len(okg) else None,
             "運送時間 最短(分)": _r(okg.min()) if len(okg) else None,
             "運送時間 最長(分)": _r(okg.max()) if len(okg) else None,
             "運送時間有效趟次": int(len(okg))}
        for n in SHIFT_NAMES[:3]:
            r[n.split(" ")[0] + " 平均完成時間(分)"] = _r(g.loc[g["shift"] == n, "cycle"].mean())
        rows.append(r)
    if rows:
        t = pd.DataFrame(rows).sort_values("總趟次", ascending=False).reset_index(drop=True)
        t.insert(0, "排名", range(1, len(t) + 1))
        sheets["車輛趟次與運載時間"] = t

    # ── 3. 單趟運送時間（逐日、各時段）──
    ok = port[port["transit"].notna()] if len(port) else port
    if len(ok):
        dm = ok.groupby("日期")["transit"].agg(["mean", "median", "min", "max", "count"]).round(1).reset_index()
        dm.columns = ["日期", "平均(分)", "中位數(分)", "最短(分)", "最長(分)", "有效趟次"]
        sheets["運送時間_逐日"] = dm
        hm = ok.dropna(subset=["hour"]).groupby("hour")["transit"].agg(["mean", "count"]).round(1).reset_index()
        hm.columns = ["出場時段(時)", "平均運送時間(分)", "有效趟次"]
        hm["出場時段(時)"] = hm["出場時段(時)"].astype(int)
        sheets["運送時間_各時段"] = hm

    # ── 4. 週度趨勢 ──
    if len(port):
        w = port.groupby("week").agg(總趟次=("trips", "sum"), 出土量=("vol", "sum"), 出土天數=("日期", "nunique"),
                                     平均完成時間=("cycle", "mean"), 平均運送時間=("transit", "mean"))
        wa = alltp.groupby("week").apply(lambda g: pd.Series({"全部紀錄含作廢": len(g),
                                                             "作廢補登筆數": int((g["is_void"] | g["is_backfill"]).sum())}),
                                         include_groups=False)
        w = w.join(wa)
        w["異常與補登率(%)"] = (w["作廢補登筆數"] / w["全部紀錄含作廢"] * 100).round(1)
        if len(fda):   # outer：只有 FDA、沒有台北港的週（例如台北港開始前）也要列出
            w = w.join(fda.groupby("week")["vol"].sum().rename("FDA方量"), how="outer").sort_index()
            w = w.fillna({"FDA方量": 0, "總趟次": 0, "出土量": 0, "出土天數": 0, "全部紀錄含作廢": 0, "作廢補登筆數": 0})
        w = w.reset_index().rename(columns={"week": "週次", "出土量": "出土量(m³)", "平均完成時間": "平均完成時間(分)",
                                            "平均運送時間": "平均運送時間(分)", "FDA方量": "FDA方量(m³)"})
        for c in ["出土量(m³)", "平均完成時間(分)", "平均運送時間(分)", "FDA方量(m³)"]:
            if c in w.columns:
                w[c] = w[c].round(1)
        sheets["週度趨勢"] = w

    # ── 5. 補登／作廢原因 ──
    reasons = _abn_reasons(alltp) if len(alltp) else {}
    if reasons:
        tot = sum(reasons.values())
        sheets["補登作廢原因"] = pd.DataFrame([{"原因": k, "發生次數": v, "佔比(%)": round(v / tot * 100, 1)}
                                          for k, v in sorted(reasons.items(), key=lambda x: -x[1])])

    # ── 6. 月度結算 ──
    if len(port):
        m = port.groupby("month").agg(總車次=("trips", "sum"), 出土量=("vol", "sum"), 出土天數=("日期", "nunique"),
                                      平均完成時間=("cycle", "mean"), 平均運送時間=("transit", "mean"))
        ma = alltp.groupby("month").apply(lambda g: pd.Series({"全部紀錄含作廢": len(g),
                                                              "作廢補登筆數": int((g["is_void"] | g["is_backfill"]).sum())}),
                                          include_groups=False)
        m = m.join(ma)
        m["異常率(%)"] = (m["作廢補登筆數"] / m["全部紀錄含作廢"] * 100).round(1)
        if len(fda):   # outer：只有 FDA 的月份（例如 5、6 月）也要列出
            m = m.join(fda.groupby("month").agg(FDA車次=("trips", "sum"), FDA方量=("vol", "sum")), how="outer").sort_index()
            m = m.fillna({"FDA車次": 0, "FDA方量": 0, "總車次": 0, "出土量": 0, "出土天數": 0, "全部紀錄含作廢": 0, "作廢補登筆數": 0})
        m = m.reset_index().rename(columns={"month": "月份", "出土量": "出土量(m³)", "平均完成時間": "平均完成時間(分)",
                                            "平均運送時間": "平均運送時間(分)", "FDA方量": "FDA方量(m³)"})
        for c in ["出土量(m³)", "平均完成時間(分)", "平均運送時間(分)", "FDA方量(m³)"]:
            if c in m.columns:
                m[c] = m[c].round(1)
        sheets["月度結算"] = m

        tt = port.pivot_table(index="month", columns="ticket_type", values="vol", aggfunc="sum", fill_value=0).round(1)
        tt["合計"] = tt.sum(axis=1)
        sheets["月度_聯單類型出土量"] = tt.reset_index().rename(columns={"month": "月份"})

        z = port.groupby("zone").agg(車次=("trips", "sum"), 出土量=("vol", "sum")).sort_values("出土量", ascending=False)
        z["出土量"] = z["出土量"].round(1)
        sheets["分區出土量"] = z.reset_index().rename(columns={"zone": "出土分區", "出土量": "出土量(m³)"})

        mp = port[port["truck"] != ""].pivot_table(index="truck", columns="month", values="trips", aggfunc="sum", fill_value=0)
        mp["合計趟次"] = mp.sum(axis=1)
        mp = mp.sort_values("合計趟次", ascending=False)
        drv = {t: _driver_of(g) for t, g in port.groupby("truck")}
        mp.insert(0, "司機", [drv.get(t, "") for t in mp.index])
        sheets["月度_車輛每月趟次"] = mp.reset_index().rename(columns={"truck": "車號"})

    # ── 7. 宜蘭車隊 ──
    if fleet is not None and len(fleet) and len(port):
        keys = set(fleet["車頭車號"].map(_norm_plate))
        p = port.assign(_k=port["truck"].map(_norm_plate))
        yl = p[p["_k"].isin(keys)]
        rows = []
        for _, r in fleet.iterrows():
            g = yl[yl["_k"] == _norm_plate(r["車頭車號"])]
            rows.append({"車頭車號": r["車頭車號"], "車斗車號": r.get("車斗車號", ""), "駕駛": r.get("駕駛姓名", ""),
                         "噸數": r.get("噸數"), "區間趟次": int(g["trips"].sum()), "出土量(m³)": _r(g["vol"].sum()),
                         "出車天數": int(g["日期"].nunique())})
        yt = pd.DataFrame(rows).sort_values("區間趟次", ascending=False).reset_index(drop=True)
        yt.insert(0, "排名", range(1, len(yt) + 1))
        sheets["宜蘭車隊_各車"] = yt
        if len(yl):
            dd = p.groupby("日期").apply(lambda g: pd.Series({
                "宜蘭出車台數": int(g.loc[g["_k"].isin(keys), "_k"].nunique()),
                "宜蘭車次": int(g.loc[g["_k"].isin(keys), "trips"].sum()),
                "宜蘭方量(m³)": round(float(g.loc[g["_k"].isin(keys), "vol"].sum()), 1),
                "全場車次": int(g["trips"].sum())}), include_groups=False)
            dd = dd[dd["宜蘭車次"] > 0].copy()
            dd["平均每台趟次"] = (dd["宜蘭車次"] / dd["宜蘭出車台數"].where(dd["宜蘭出車台數"] > 0)).round(1)
            dd["佔當日全場(%)"] = (dd["宜蘭車次"] / dd["全場車次"] * 100).round(1)
            plates = yl.groupby("日期")["_k"].apply(lambda x: "、".join(sorted(set(x))))
            dd["出車車號"] = plates.reindex(dd.index).fillna("")
            sheets["宜蘭車隊_每日"] = dd.reset_index()

    # ── 8. 原始明細（區間內台北港全部紀錄，含作廢）──
    if len(alltp):
        det = alltp.copy()
        out = pd.DataFrame({
            "日期": det["日期"], "出場時間": det["時間"], "車頭車號": det["truck"], "司機": det["driver"],
            "聯單序號": det["聯單序號"], "聯單類型/土質": det["ticket_type"], "出土分區": det["zone"],
            "載運方量(m³)": det["vol"], "車次數": det["trips"], "班別": det["shift"],
            "進場時間": det["arr"].dt.strftime("%Y-%m-%d %H:%M:%S").fillna(""),
            "單趟運送時間(分)": det["transit_raw"].round(1), "運送時間狀態": det["transit_state"],
            "完成時間 出場→出場(分)": det["cycle"].round(1),
            "作廢": det["is_void"].map({True: "是", False: ""}), "作廢原因": det["void_reason"].where(det["is_void"], ""),
            "官方補登": det["backfill_label"], "備註": det["note"],
        })
        sheets["台北港明細"] = out.sort_values(["日期", "出場時間"])
    if len(fda):
        sheets["FDA明細"] = pd.DataFrame({"日期": fda["日期"], "說明": fda["truck"], "出土分區": fda["zone"],
                                         "車次數": fda["trips"], "方量(m³)": fda["vol"], "備註": fda["note"]}).sort_values("日期")

    # ── 寫成 xlsx（表頭樣式、欄寬、凍結窗格）──
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name[:31], index=False)
            ws = xw.sheets[name[:31]]
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1F3A5F")
                c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.freeze_panes = "A2"
            for i, col in enumerate(df.columns, start=1):
                vals = [str(col)] + [str(v) for v in df[col].head(300).tolist()]
                width = max(len(v.encode("big5", "ignore")) for v in vals) + 2
                ws.column_dimensions[get_column_letter(i)].width = min(max(width, 8), 60)
    return buf.getvalue(), list(sheets)
