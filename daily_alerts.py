"""
每天 17:00 收工自動回報用的兩項檢查（純 pandas，不依賴 Streamlit；網頁和電腦上的 auto_manifest.py 共用）：

1. 未出土日期：台北港沒有任何有效車次的日子（FDA 土方交換不算出土），
   而且還沒存成特例、也還沒按過「不存特例」的，列出來問要不要存特例。
   存特例＝寫進 stage_daily_notes（計入工期=True＋備註），跟「階段管控 → 管理台北港沒出土的日期」同一套。
   按「不存特例」的日期記在 stage_settings 全域設定列的「全域_未出土不存特例」，之後不再問。
2. 現場聯單快用完：依 manifest_delivery（交付給廠商的聯單：類型、起始序號、張數）算出每個類型最後交付到哪一號，
   再看 dispatch_logs 已經用到哪一號（含作廢，作廢的紙本聯單也已經用掉了），剩 40 張以內就提醒補發。
"""

import re
from datetime import date, datetime, timedelta

import pandas as pd

NOTE_OPTIONS = ["台北港暫停收土", "自行填寫"]
DISMISS_FIELD = "全域_未出土不存特例"
STOCK_ALERT_LEFT = 40
WEEKDAYS = "一二三四五六日"


# ───────────────────────── 共用小工具 ─────────────────────────
def _serial_num(v):
    """聯單序號 → 整數（取最後一段數字；00001974、1974.0、B2-3-1974 都會變成 1974）。沒有數字回傳 None。"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    m = re.findall(r"\d+", s)
    return int(m[-1]) if m else None


def _norm(s):
    return re.sub(r"\s+", "", str(s)).upper() if s is not None and not (isinstance(s, float) and pd.isna(s)) else ""


def _voided(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v) == 1.0
    s = str(v).strip().upper()
    s = s[:-2] if s.endswith(".0") else s
    return s in ("TRUE", "1", "YES", "Y", "V", "是", "作廢")


def fmt_day(d):
    return f"{d:%m/%d}（{WEEKDAYS[d.weekday()]}）"


def parse_dismissed(text):
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return set()
    out = set()
    for t in str(text).replace("，", ",").split(","):
        try:
            out.add(datetime.strptime(t.strip(), "%Y-%m-%d").date())
        except ValueError:
            pass
    return out


def dump_dismissed(days, keep=200):
    return ",".join(f"{d:%Y-%m-%d}" for d in sorted(days)[-keep:])


# ───────────────────────── 1. 未出土日期 ─────────────────────────
def port_trip_days(df_logs):
    """有台北港有效車次的日期 set（排除 FDA、排除作廢）。"""
    if df_logs is None or df_logs.empty or "日期" not in df_logs.columns:
        return set()
    d = df_logs
    if "作廢" in d.columns:
        d = d[~d["作廢"].apply(_voided)]
    dest = d["運送目的地"].fillna("台北港").astype(str) if "運送目的地" in d.columns else pd.Series("台北港", index=d.index)
    d = d[dest.str.strip() != "FDA"]
    return set(pd.to_datetime(d["日期"], errors="coerce").dt.date.dropna())


def marked_days(df_notes, stage):
    """這個階段已經存成特例（計入工期=True 或 備註有寫字）的日期。"""
    if df_notes is None or df_notes.empty or "日期" not in df_notes.columns:
        return set()
    n = df_notes
    if "階段名稱" in n.columns:
        n = n[n["階段名稱"].astype(str) == str(stage)]
    has_note = n["備註"].fillna("").astype(str).str.strip().replace({"nan": ""}) != "" if "備註" in n.columns else False
    counted = n["計入工期"].apply(lambda v: v is True or str(v).strip().upper() == "TRUE") if "計入工期" in n.columns else False
    n = n[has_note | counted]
    return set(pd.to_datetime(n["日期"], errors="coerce").dt.date.dropna())


def pending_zero_days(df_logs, df_notes, stage, start, end, dismissed=()):
    """start~end 之間台北港沒出土（FDA 不算）、還沒存特例、也沒按過不存特例的日期，由舊到新。"""
    if start is None or end is None or start > end:
        return []
    have = port_trip_days(df_logs)
    skip = marked_days(df_notes, stage) | set(dismissed)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [d for d in days if d not in have and d not in skip]


# ───────────────────────── 2. 現場聯單存量 ─────────────────────────
def manifest_stock(df_delivery, df_logs, left_alert=STOCK_ALERT_LEFT):
    """
    每個聯單類型（B1、B2-3…）一筆：
      交付到＝最後一次交付的結束號（起始序號＋張數−1，取最大）
      用到＝dispatch_logs 裡落在這個類型交付範圍內的最大序號（有「土質」欄就要對得上類型；含作廢）
      剩餘＝交付到−用到；剩餘 ≤ left_alert 就要提醒。
    """
    if df_delivery is None or df_delivery.empty or not {"聯單類型", "起始序號", "發放張數"} <= set(df_delivery.columns):
        return []
    dl = df_delivery.copy()
    dl["_start"] = dl["起始序號"].apply(_serial_num)
    dl["_n"] = pd.to_numeric(dl["發放張數"], errors="coerce")
    dl = dl.dropna(subset=["_start", "_n"])
    dl = dl[dl["_n"] > 0]
    used = pd.DataFrame(columns=["_s", "_soil"])
    if df_logs is not None and not df_logs.empty and "聯單序號" in df_logs.columns:
        used = pd.DataFrame({"_s": df_logs["聯單序號"].apply(_serial_num),
                             "_soil": df_logs["土質"].apply(_norm) if "土質" in df_logs.columns else ""}).dropna(subset=["_s"])
    out = []
    for t, g in dl.groupby(dl["聯單類型"].astype(str).str.strip()):
        if not t:
            continue
        ranges = [(int(s), int(s) + int(n) - 1) for s, n in zip(g["_start"], g["_n"])]
        last_end = max(e for _, e in ranges)
        tok = _norm(t)
        u = used[(used["_soil"] == "") | used["_soil"].str.contains(tok, regex=False)] if len(used) else used
        inside = [int(s) for s in u["_s"] if any(a <= s <= b for a, b in ranges)]
        max_used = max(inside) if inside else min(a for a, _ in ranges) - 1
        left = last_end - max_used
        out.append({"類型": t, "交付到": last_end, "用到": max_used if inside else None, "剩餘": left,
                    "提醒": left <= left_alert})
    return out


def stock_alert_lines(stock):
    lines = []
    for r in stock:
        if not r["提醒"]:
            continue
        used = f"目前用到 {r['用到']}" if r["用到"] is not None else "還沒用"
        lines.append(f"📮 {r['類型']} 聯單快用完：{used}，交付到 {r['交付到']}，剩 {max(r['剩餘'], 0)} 張"
                     f" → 請再交付 {r['類型']} 聯單給廠商")
    return lines


# ───────────────────────── 電腦上（gspread）讀寫未出土日期 ─────────────────────────
def zero_days_from_sheet(sh, logs, today=None, max_lookback=60):
    """
    給電腦上的 auto_manifest.py / zone_dialog.py 用：sh 是 gspread 試算表，logs 是 dispatch_logs DataFrame。
    回傳 (目前作業階段, 待處理的未出土日期 list, 已按過不存特例的日期 set)。
    """
    from gspread_dataframe import get_as_dataframe
    from config import GLOBAL_PREFS_KEY, STAGE_OPTIONS

    today = today or date.today()
    ss = get_as_dataframe(sh.worksheet("stage_settings"), evaluate_formulas=True).dropna(how="all")
    prefs = ss[ss["階段名稱"] == GLOBAL_PREFS_KEY]
    prefs = prefs.iloc[0] if len(prefs) else pd.Series(dtype=object)
    stage = prefs.get("全域_目前作業階段")
    stage = stage if stage in STAGE_OPTIONS else STAGE_OPTIONS[0]
    start = None
    row = ss[ss["階段名稱"] == stage]
    if len(row) and "預計開始時間" in row.columns:
        start = pd.to_datetime(row.iloc[0]["預計開始時間"], errors="coerce")
        start = None if pd.isna(start) else start.date()
    start = max(start, today - timedelta(days=max_lookback)) if start else today - timedelta(days=14)
    try:
        notes = get_as_dataframe(sh.worksheet("stage_daily_notes"), evaluate_formulas=True).dropna(how="all")
    except Exception:
        notes = pd.DataFrame()
    dismissed = parse_dismissed(prefs.get(DISMISS_FIELD))
    return stage, pending_zero_days(logs, notes, stage, start, today, dismissed), dismissed


def _col_letter(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _ensure_cols(ws, header, names):
    """表頭沒有的欄位補在最後面，回傳 {欄位名稱: 第幾欄(1起算)}"""
    header = list(header)
    for n in names:
        if n not in header:
            header.append(n)
            if len(header) > ws.col_count:
                ws.add_cols(len(header) - ws.col_count)
            ws.update_cell(1, len(header), n)
    return {n: header.index(n) + 1 for n in names}


def _same_day(v, d):
    t = pd.to_datetime(str(v).strip(), errors="coerce") if str(v).strip() else pd.NaT
    return not pd.isna(t) and t.date() == d


def save_zero_days_to_sheet(sh, stage, saved, skipped, dismissed=()):
    """
    電腦上存「未出土日期」的選擇，只改用到的格子，不整張覆寫：
      saved   {日期: 備註} → stage_daily_notes 該階段該日 計入工期=TRUE、備註=…（沒有那一列就新增一列）
      skipped 日期 set     → 加進 stage_settings 全域設定列的「全域_未出土不存特例」，之後不再問
    """
    from config import GLOBAL_PREFS_KEY

    if saved:
        ws = sh.worksheet("stage_daily_notes")
        rows = ws.get_all_values()
        header = rows[0] if rows else []
        if not header:
            header = ['階段名稱', '日期', '內控預計車次', '實際車次', '差異', '當日運棄量', '累計運棄量', '剩餘土方量', '備註', '計入工期']
            ws.update(values=[header], range_name="A1")
            rows = [header]
        col = _ensure_cols(ws, header, ["階段名稱", "日期", "備註", "計入工期"])
        width = max(col.values())
        updates, appends = [], []
        for d, note in sorted(saved.items()):
            hit = None
            for i, r in enumerate(rows[1:], start=2):
                r = r + [""] * (width - len(r))
                if r[col["階段名稱"] - 1] == str(stage) and _same_day(r[col["日期"] - 1], d):
                    hit = i
                    break
            if hit:
                updates.append({"range": f"{_col_letter(col['備註'])}{hit}", "values": [[note]]})
                updates.append({"range": f"{_col_letter(col['計入工期'])}{hit}", "values": [["TRUE"]]})
            else:
                new = [""] * width
                new[col["階段名稱"] - 1] = str(stage)
                new[col["日期"] - 1] = f"{d:%Y-%m-%d}"
                new[col["備註"] - 1] = note
                new[col["計入工期"] - 1] = "TRUE"
                appends.append(new)
        if updates:
            ws.batch_update(updates, value_input_option="USER_ENTERED")
        if appends:
            ws.append_rows(appends, value_input_option="USER_ENTERED")

    if skipped:
        ws = sh.worksheet("stage_settings")
        rows = ws.get_all_values()
        header = rows[0] if rows else ["階段名稱"]
        col = _ensure_cols(ws, header, ["階段名稱", DISMISS_FIELD])
        val = dump_dismissed(set(dismissed) | set(skipped))
        hit = next((i for i, r in enumerate(rows[1:], start=2)
                    if len(r) >= col["階段名稱"] and r[col["階段名稱"] - 1] == GLOBAL_PREFS_KEY), None)
        if hit:
            ws.update_cell(hit, col[DISMISS_FIELD], val)
        else:
            new = [""] * max(col.values())
            new[col["階段名稱"] - 1] = GLOBAL_PREFS_KEY
            new[col[DISMISS_FIELD] - 1] = val
            ws.append_rows([new], value_input_option="RAW")
    return True


# ───────────────────────── 電腦上 17:00 收工的 Discord 訊息 ─────────────────────────
def report_lines_from_sheet(sh, read_logs, today=None, max_lookback=60):
    """
    給 auto_manifest.py 用：sh 是 gspread 試算表，read_logs(sh) 讀 dispatch_logs。
    回傳要接在 Discord 訊息後面的文字行（沒事就回傳空 list）。任何一項失敗只寫一行錯誤，不影響其他流程。
    """
    from gspread_dataframe import get_as_dataframe

    today = today or date.today()
    lines = []

    def _ws(name):
        return get_as_dataframe(sh.worksheet(name), evaluate_formulas=True).dropna(how="all")

    try:
        logs = read_logs(sh)
    except Exception as e:
        return [f"⚠️ 讀取 dispatch_logs 失敗，未檢查未出土日與聯單存量：{e}"]

    try:
        stage, days, _ = zero_days_from_sheet(sh, logs, today, max_lookback)
        if days:
            lines.append(f"📅 台北港未出土（FDA不算）尚未處理 {len(days)} 天：" + "、".join(fmt_day(d) for d in days[-10:])
                         + ("…" if len(days) > 10 else ""))
            lines.append("　→ 要不要存特例（備註：台北港暫停收土／自行填寫）？請在電腦選分區視窗或今日分區連結的「③ 未出土日期」處理")
    except Exception as e:
        lines.append(f"⚠️ 未出土日期檢查失敗：{e}")

    try:
        lines += stock_alert_lines(manifest_stock(_ws("manifest_delivery"), logs))
    except Exception as e:
        lines.append(f"⚠️ 聯單存量檢查失敗：{e}")
    return lines
