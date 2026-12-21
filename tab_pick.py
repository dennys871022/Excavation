"""📍 今日出土分區（手機選分區小頁面）。

網址：你的App網址/?tab=pick&k=通關碼&d=2026-11-25
由電腦上的自動腳本每天 17:00 收工時用 Discord 傳給你；手機點開用地圖點選分區、按送出，
結果存到雲端（stage_settings 全域設定列的「全域_今日分區」），電腦上的腳本讀到後繼續指派分區、產 PDF。
連結裡的 k 是用 Secrets 的 pick_token＋日期算出來的「當天通關碼」：每天都不同、只在當天有效，
外流的舊連結隔天就失效，也推算不出別天的通關碼。
"""

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from config import LOOSE_SOIL_FACTOR
from daily_alerts import DISMISS_FIELD, NOTE_OPTIONS, dump_dismissed, fmt_day, manifest_stock, parse_dismissed, \
    pending_zero_days, stock_alert_lines
from data_store import (_clean_serial, _is_voided, _save_daily_notes_sorted, _upsert_daily_notes_field,
                        filter_active_dispatch_logs, load_global_prefs, load_sheet_data, save_global_pref)
from stage_calc import get_stage_index
from zones import zone_stage_state

# 手機點選分區的地圖元件（zone_tap/index.html）：點選在手機上直接處理，只有按送出才回傳
_TAP_DIR = Path(__file__).parent / "zone_tap"
try:
    _zone_tap = components.declare_component("zone_tap", path=str(_TAP_DIR)) if (_TAP_DIR / "index.html").exists() else None
except Exception:
    _zone_tap = None   # 找不到 zone_tap/index.html 時，改用清單選分區，頁面不會整個出錯

PREF_FIELD = "全域_今日分區"


def day_key(secret, day_s):
    """主通關碼＋日期 → 當天通關碼（跟電腦上 auto_manifest.py 的算法一樣）"""
    return hmac.new(secret.encode(), day_s.encode(), hashlib.sha256).hexdigest()[:20]   # 存成「2026-11-25|C'7 C'8」；「|跳過」代表今天不指派


def render(df_results, global_stage_choice):
    secret = str(st.secrets.get("pick_token", "")).strip()
    tw_today = (datetime.utcnow() + timedelta(hours=8)).date()
    day = tw_today
    day_s = f"{day:%Y-%m-%d}"
    # 只接受「今天」的連結，而且通關碼要對得上今天
    if (not secret or st.query_params.get("d", "") != day_s
            or not hmac.compare_digest(st.query_params.get("k", ""), day_key(secret, day_s))):
        st.error("⛔ 這個連結無效或已過期（連結只在當天有效），請用 Discord 傳來的今天的連結開啟。")
        return
    st.session_state["demo_mode"] = False   # 有正確通關碼才能寫入
    # 每次自動執行都有自己的編號（r）：電腦只接受「這一次」連結送出的答案，同一天重跑不會誤用舊的回覆
    run = "".join(ch for ch in str(st.query_params.get("r", "")) if ch.isalnum())[:12]
    tag = f"{day_s}#{run}" if run else day_s

    st.markdown(f"### 📍 {day:%m/%d} 今日出土分區")
    st.caption(f"目前作業階段：{global_stage_choice}　｜　點一下分區＝選取，再點一下＝取消，選好按最下面「送出」。"
               "　地圖分成東區、西區，用上方按鈕切換，兩區選的會一起送出。"
               "　顏色：🟩 已完成　🟨 未完成（出過土、還沒挖滿，數字是累計到這一挖的完成%）　🟦 未開始　⬜ 本階段無目標。")

    raw = load_sheet_data("dispatch_logs")
    logs = filter_active_dispatch_logs(raw)
    excavated, n_today, n_unassigned = {}, 0, 0
    if logs is not None and not logs.empty and "出土分區" in logs.columns:
        dd = pd.to_datetime(logs["日期"], errors="coerce").dt.date
        dest = logs.get("運送目的地", pd.Series("台北港", index=logs.index)).fillna("台北港").astype(str)
        n_today = int(((dd == day) & (dest != "FDA")).sum())
        n_unassigned = int(((dd == day) & (dest != "FDA") & (logs["出土分區"].astype(str).str.strip() == "未指定")).sum())
        a = logs[logs["出土分區"].astype(str) != "未指定"].copy()
        a["載運方量(m³)"] = pd.to_numeric(a["載運方量(m³)"], errors="coerce")
        excavated = (a.groupby("出土分區")["載運方量(m³)"].sum() / LOOSE_SOIL_FACTOR).to_dict()
    st.info(f"🚚 {day:%m/%d} 目前系統裡台北港車次：{n_today} 車，其中**還沒分配分區 {n_unassigned} 車**")

    # ── ① 今日有無作廢聯單 ──
    st.markdown("#### 🚫 ① 今天有沒有要作廢的聯單？")
    st.caption("例如爆胎超時遭台北港拒收、原車返回工地。沒有就跳過這一段。作廢的聯單不會被分配分區，也不計入車次與出土量。")
    tickets = {}
    if raw is not None and not raw.empty and "聯單序號" in raw.columns:
        r = raw.copy()
        r["_d"] = pd.to_datetime(r["日期"], errors="coerce").dt.date
        r["_s"] = r["聯單序號"].apply(_clean_serial)
        r["_dest"] = r.get("運送目的地", pd.Series("台北港", index=r.index)).fillna("台北港").astype(str)
        r["_v"] = r.get("作廢", pd.Series(False, index=r.index)).apply(_is_voided)
        today = r[(r["_d"] == day) & (r["_dest"] != "FDA") & (r["_s"] != "")].sort_values("時間")
        already = today[today["_v"]]
        for _, t in today[~today["_v"]].iterrows():
            show = t["_s"].zfill(8) if t["_s"].isdigit() else t["_s"]   # 跟官網一樣顯示 8 位數
            soil = t.get("土質", "")
            soil = (str(soil).strip() if pd.notna(soil) else "") or "－"
            tickets[t["_s"]] = f"{show}｜{soil}｜{str(t['時間'])[:5]}｜{t['車頭車號']}"
        if len(already):
            st.caption("已作廢：" + "、".join(f"{x}（{y}）" for x, y in zip(already["_s"], already.get("作廢原因", ""))))
    void_sel = st.multiselect("要作廢的聯單（序號｜土質｜出場時間｜車號）", list(tickets), format_func=lambda k: tickets[k],
                              key="pick_voids", placeholder="沒有作廢就不用選")
    voids, missing_reason = [], False
    for sn in void_sel:
        why = st.text_input(f"{tickets[sn]} 作廢原因", key=f"void_reason_{sn}", placeholder="例如：爆胎超時遭台北港拒收，原車返回工地")
        missing_reason |= not why.strip()
        voids.append({"s": sn, "r": why.strip()})

    st.markdown("#### 📍 ② 今日出土分區")

    stage_idx = get_stage_index(global_stage_choice)
    zone_data, order = [], ["開挖前土方"]
    if not df_results.empty:
        x_split = df_results.loc[df_results["分區代號"] == "A7", "x_min"]
        x_split = float(x_split.iloc[0]) if len(x_split) else float(df_results["x_center"].median())
        for _, z in df_results.iterrows():
            c = z["分區代號"]
            pct = None
            if stage_idx is None:
                stat = "todo"
            else:
                state, got, target = zone_stage_state(c, df_results, stage_idx, excavated)
                stat = state or "idle"
                if state == "doing" and target > 0:
                    pct = int(got / target * 100)
            zone_data.append({"code": c, "x0": float(z["x_min"]), "x1": float(z["x_max"]),
                              "y0": float(z["y_min"]), "y1": float(z["y_max"]), "st": stat, "pct": pct,
                              "part": "W" if z["x_center"] < x_split else "E"})
            order.append(c)
    done = st.session_state.get("pick_done_nonce")
    if _zone_tap is not None:
        ans = _zone_tap(zones=zone_data, order=order, disabled=bool(done), key="zone_tap", default=None)
    else:
        st.warning("找不到地圖元件（zone_tap/index.html），先用清單選分區。")
        picked = st.multiselect("選擇今日出土分區", order, key="pick_zones_fallback")
        ans = None
        b1, b2 = st.columns(2)
        if b1.button("✅ 送出", type="primary", use_container_width=True, disabled=(not picked) or bool(done)):
            ans = {"action": "submit", "zones": [c for c in order if c in picked], "nonce": f"fb{datetime.now().timestamp()}"}
        if b2.button("今天不指派分區", use_container_width=True, disabled=bool(done)):
            ans = {"action": "skip", "zones": [], "nonce": f"fb{datetime.now().timestamp()}"}

    if missing_reason:
        st.warning("要作廢的聯單請填寫原因才能送出。")

    def _send(z):
        payload = json.dumps({"zones": z, "voids": voids}, ensure_ascii=False)
        if save_global_pref(PREF_FIELD, f"{tag}|{payload}"):
            msg = []
            if voids:
                msg.append(f"作廢 {len(voids)} 張聯單")
            msg.append(f"分區：{'、'.join(z)}" if z else "今天不指派分區")
            st.session_state["pick_done_msg"] = "已送出：" + "；".join(msg) + "。電腦會接著自動處理並產出報表，可以關掉這個頁面了。"
            return True
        return False

    # 地圖元件按下「送出」或「今天不指派分區」時才會進來（每次按都有新的 nonce）
    if ans and ans.get("nonce") and ans.get("nonce") != st.session_state.get("pick_seen_nonce"):
        st.session_state["pick_seen_nonce"] = ans["nonce"]
        if missing_reason:
            st.error("有勾選要作廢的聯單，但還沒填原因，請填好後再按一次送出。")
        elif _send(list(ans.get("zones") or []) if ans.get("action") == "submit" else []):
            st.session_state["pick_done_nonce"] = ans["nonce"]
            st.rerun()
    if st.session_state.get("pick_done_msg"):
        st.success(st.session_state["pick_done_msg"])

    _render_zero_days(raw, global_stage_choice, day)
    _render_stock(raw)


def _render_zero_days(raw, stage, today):
    """③ 台北港沒出土的日期（FDA 不算）：問要不要存特例，備註用下拉選單（台北港暫停收土／自行填寫）。"""
    st.markdown("#### 📅 ③ 未出土日期要不要存特例？")
    if st.session_state.get("pick_zero_msg"):
        st.success(st.session_state.pop("pick_zero_msg"))
    ss = load_sheet_data("stage_settings")
    start = None
    if ss is not None and not ss.empty and "階段名稱" in ss.columns and "預計開始時間" in ss.columns:
        row = ss[ss["階段名稱"] == stage]
        if len(row):
            start = pd.to_datetime(row.iloc[0]["預計開始時間"], errors="coerce")
            start = None if pd.isna(start) else start.date()
    start = max(start, today - timedelta(days=60)) if start else today - timedelta(days=14)
    prefs = load_global_prefs()
    dismissed = parse_dismissed(prefs.get(DISMISS_FIELD))
    notes = load_sheet_data("stage_daily_notes")
    days = pending_zero_days(raw, notes, stage, start, today, dismissed)
    if not days:
        st.caption(f"{stage}：沒有待處理的未出土日期。")
        return
    st.caption(f"{stage}：下面這些日子台北港沒有出土（只有 FDA 的也算沒出土）。勾「存特例」並選備註後按儲存；"
               "沒勾的日期會記成「不存特例」，之後不再問。備註含「台北港」的日期會顯示在明細表，但不算進工期與平均功率。")
    ed = st.data_editor(
        pd.DataFrame({"日期": [fmt_day(d) for d in days], "存特例": [False] * len(days),
                      "備註": [NOTE_OPTIONS[0]] * len(days), "自行填寫內容": [""] * len(days)}),
        column_config={
            "日期": st.column_config.TextColumn(disabled=True),
            "存特例": st.column_config.CheckboxColumn(default=False),
            "備註": st.column_config.SelectboxColumn(options=NOTE_OPTIONS, required=True),
            "自行填寫內容": st.column_config.TextColumn(help="備註選「自行填寫」時填這裡"),
        },
        hide_index=True, use_container_width=True, key="pick_zero_days")
    if st.button("💾 儲存未出土日期設定", key="pick_zero_save"):
        missing = [r["日期"] for _, r in ed.iterrows()
                   if r["存特例"] and r["備註"] == "自行填寫" and not str(r["自行填寫內容"] or "").strip()]
        if missing:
            st.error("備註選「自行填寫」的日期要填內容：" + "、".join(missing))
            return
        upd = notes.copy() if notes is not None and not notes.empty else pd.DataFrame(
            columns=['階段名稱', '日期', '內控預計車次', '實際車次', '差異', '當日運棄量', '累計運棄量', '剩餘土方量', '備註', '計入工期'])
        for c in ("階段名稱", "日期", "備註", "計入工期"):
            if c not in upd.columns:
                upd[c] = None
        upd["備註"] = upd["備註"].astype(object)
        upd["計入工期"] = upd["計入工期"].astype(object)
        saved, skipped = [], set()
        for d, (_, r) in zip(days, ed.iterrows()):
            if r["存特例"]:
                note = str(r["自行填寫內容"]).strip() if r["備註"] == "自行填寫" else r["備註"]
                upd = _upsert_daily_notes_field(upd, stage, f"{d:%Y-%m-%d}", "計入工期", True)
                upd = _upsert_daily_notes_field(upd, stage, f"{d:%Y-%m-%d}", "備註", note)
                saved.append(d)
            else:
                skipped.add(d)
        ok = True
        if saved:
            ok = _save_daily_notes_sorted(upd)
        if ok and skipped:
            ok = save_global_pref(DISMISS_FIELD, dump_dismissed(dismissed | skipped))
        if ok:
            st.session_state["pick_zero_msg"] = f"已儲存：存特例 {len(saved)} 天、不存特例 {len(skipped)} 天。"
            st.rerun()


def _render_stock(raw):
    """④ 現場聯單存量：剩 40 張以內提醒再交付聯單給廠商。"""
    try:
        stock = manifest_stock(load_sheet_data("manifest_delivery"), raw)
    except Exception as e:
        st.caption(f"聯單存量檢查失敗：{e}")
        return
    if not stock:
        return
    st.markdown("#### 📮 ④ 現場聯單存量")
    for line in stock_alert_lines(stock):
        st.warning(line)
    st.caption("　".join(f"{r['類型']}：用到 {r['用到'] if r['用到'] is not None else '－'}／交付到 {r['交付到']}，剩 {max(r['剩餘'], 0)} 張"
                         for r in stock))
