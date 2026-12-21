"""
本機彈出視窗：用分區地圖「點選」今日出土分區（跟網頁 zone_picker 一樣：點一下選取、再點一下取消）。
由 auto_manifest.py 在每天收工時呼叫。顏色規則同網頁、手機：
  🟩 已完成　🟨 未完成（已開挖、還沒挖滿）　🟦 未開始　⬜ 本階段無開挖目標　🟧 已選取
右邊另外問：今天要作廢的聯單、台北港沒出土的日期要不要存特例（跟手機連結的 ①③ 一樣）。
"""

import pandas as pd

FILL_TODO = "#cfe1fb"    # 本階段未開始（淡藍）
FILL_DOING = "#ffe08a"   # 本階段未完成：出過土、還沒挖滿（黃）
FILL_DONE = "#9fdcb4"    # 本階段已完成（綠）
FILL_OPEN, FILL_FULL = FILL_TODO, FILL_DONE   # 舊名稱，留著相容
FILL_IDLE = "#e6e8ec"    # 本階段無開挖目標（淡灰）
FILL_PICK = "#ff8c00"    # 已選取（橘）
EDGE = "#8a93a3"
OUTSIDE_MAP = ["開挖前土方"]   # 不在地圖上的選項，用按鈕切換
_CTX = {}   # load_zone_status 讀到的試算表與 dispatch_logs，pick_zones 問未出土日期時用

DEFAULT_GL = {
    "全域_GL_行政棟": "-2.5, -4.45, -7.85, -9.9",
    "全域_GL_實驗棟": "-2.5, -4.45, -7.85, -11.4",
    "全域_GL_滯洪池BC": "-1.5, -4.5, -7.6",
    "全域_GL_滯洪池A": "-2.0, -5.0, -7.85",
    "全域_GL_油槽": "-4.25",
}


def load_zone_status(sh, read_logs):
    """從雲端讀目前作業階段、GL 設定、累計出土，算出每個分區的顏色與說明。回傳 (df_results, {代號: (顏色, 說明)}, 階段名稱)"""
    from config import GLOBAL_PREFS_KEY, LOOSE_SOIL_FACTOR, STAGE_OPTIONS
    from data_store import filter_active_dispatch_logs
    from stage_calc import get_stage_index
    from zones import build_zone_results, zone_stage_state
    from gspread_dataframe import get_as_dataframe

    prefs = {}
    try:
        ss = get_as_dataframe(sh.worksheet("stage_settings"), evaluate_formulas=True).dropna(how="all")
        row = ss[ss["階段名稱"] == GLOBAL_PREFS_KEY]
        if not row.empty:
            prefs = {k: v for k, v in row.iloc[0].items() if str(k).startswith("全域_") and pd.notna(v)}
    except Exception:
        pass
    g = lambda k: str(prefs.get(k, DEFAULT_GL[k]))
    try:
        gl = float(prefs.get("全域_現地GL高程增減", 0.0))
    except (TypeError, ValueError):
        gl = 0.0
    df_results = build_zone_results(-274766.4, -24009.49, 100, gl,
                                     g("全域_GL_行政棟"), g("全域_GL_實驗棟"), g("全域_GL_滯洪池BC"),
                                     g("全域_GL_滯洪池A"), g("全域_GL_油槽"))
    stage = prefs.get("全域_目前作業階段")
    stage = stage if stage in STAGE_OPTIONS else STAGE_OPTIONS[0]
    stage_idx = get_stage_index(stage)

    excavated = {}
    _CTX.clear()
    _CTX["sh"] = sh
    try:
        raw = read_logs(sh)
        _CTX["logs"] = raw
        logs = filter_active_dispatch_logs(raw)
        logs = logs[logs["出土分區"].astype(str) != "未指定"].copy()
        logs["載運方量(m³)"] = pd.to_numeric(logs["載運方量(m³)"], errors="coerce")
        excavated = (logs.groupby("出土分區")["載運方量(m³)"].sum() / LOOSE_SOIL_FACTOR).to_dict()
    except Exception:
        pass

    status = {}
    for code in df_results["分區代號"]:
        if stage_idx is None:
            status[code] = (FILL_TODO, "不限階段")
            continue
        state, got, target = zone_stage_state(code, df_results, stage_idx, excavated)
        if state is None:
            status[code] = (FILL_IDLE, "本階段無開挖目標")
        elif state == "done":
            status[code] = (FILL_DONE, "本階段已完成")
        elif state == "doing":
            status[code] = (FILL_DOING, f"本階段未完成：累計已挖 {got:,.0f}／{target:,.0f} m³（剩 {target - got:,.0f}）")
        else:
            status[code] = (FILL_TODO, f"本階段未開始：剩 {target - got:,.0f} m³")
    _CTX["stage"] = stage
    return df_results, status, stage


def _zero_days():
    """台北港沒出土、還沒處理的日期（讀不到就回傳 None，視窗照樣開）"""
    if "sh" not in _CTX or "logs" not in _CTX:
        return None
    try:
        from daily_alerts import zero_days_from_sheet
        stage, days, dismissed = zero_days_from_sheet(_CTX["sh"], _CTX["logs"])
        return {"stage": stage, "days": days, "dismissed": dismissed} if days else None
    except Exception as e:
        print(f"未出土日期讀取失敗：{e}")
        return None


def pick_zones(df_results, status, stage, title, preselect=(), minutes=30, poll=None, tickets=None):
    """跳出視窗：右邊勾選今日要作廢的聯單（填原因），左邊地圖點選分區。
    回傳 {"zones": [...], "voids": [{"s": 聯單序號, "r": 原因}]}；逾時或關閉視窗回傳 None。
    tickets：[(聯單序號, 顯示文字), ...]，今天已對帳、未作廢的聯單。
    poll：每 15 秒呼叫一次（檢查手機有沒有送出），回傳同樣格式的 dict＝採用、None＝還沒回覆。"""
    from tkinter import messagebox
    import tkinter as tk

    codes = df_results["分區代號"].tolist()
    chosen = [z for z in preselect if z in codes or z in OUTSIDE_MAP]
    result = {"v": None}

    root = tk.Tk()
    root.title("CDC土方 今日出土分區")
    root.attributes("-topmost", True)
    root.after(1500, lambda: root.attributes("-topmost", False))   # 先跳到最上層，之後不擋其他視窗

    tk.Label(root, text=title, font=("Microsoft JhengHei", 13, "bold")).pack(padx=14, pady=(12, 2), anchor="w")
    tk.Label(root, text=f"目前作業階段：{stage}　　點一下分區＝選取，再點一下＝取消",
             font=("Microsoft JhengHei", 10)).pack(padx=14, anchor="w")

    zero = _zero_days()
    W, H, PAD = (860 if (tickets or zero) else 1100), 560, 20
    body = tk.Frame(root)
    body.pack(padx=14, pady=8, fill="x")
    cv = tk.Canvas(body, width=W, height=H, bg="white", highlightthickness=1, highlightbackground="#ccc")
    cv.pack(side="left")

    def scroll_box(parent, height):
        """有捲軸的清單框，回傳放內容的 Frame（滑鼠在框上才捲這一框）"""
        wrap = tk.Frame(parent, height=height, width=330)
        wrap.pack(fill="x")
        wrap.pack_propagate(False)
        sc = tk.Canvas(wrap, highlightthickness=0, width=300)
        sb = tk.Scrollbar(wrap, orient="vertical", command=sc.yview)
        inner = tk.Frame(sc)
        inner.bind("<Configure>", lambda e: sc.configure(scrollregion=sc.bbox("all")))
        sc.create_window((0, 0), window=inner, anchor="nw")
        sc.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")          # 捲軸先放，才不會被清單擠出畫面
        sc.pack(side="left", fill="both", expand=True)
        wheel = lambda e: sc.yview_scroll(int(-e.delta / 120), "units")
        wrap.bind("<Enter>", lambda e: sc.bind_all("<MouseWheel>", wheel))
        wrap.bind("<Leave>", lambda e: sc.unbind_all("<MouseWheel>"))
        return inner

    side = None
    if tickets or zero:
        side = tk.Frame(body)
        side.pack(side="left", fill="y", padx=(10, 0))
    box_h = (H - 50) if not (tickets and zero) else (H - 120) // 2

    # ── 右側上：今日聯單，勾選要作廢的並填原因 ──
    void_rows = []   # (序號, 勾選變數, 原因輸入框)
    if tickets:
        tk.Label(side, text="🚫 今天有要作廢的聯單嗎？", font=("Microsoft JhengHei", 11, "bold"), fg="#b00020").pack(anchor="w")
        tk.Label(side, text="勾選並填原因（沒有就不用勾）", font=("Microsoft JhengHei", 9), fg="gray").pack(anchor="w")
        inner = scroll_box(side, box_h)
        for sn, label in tickets:
            var = tk.IntVar(master=root, value=0)
            row = tk.Frame(inner)
            row.pack(anchor="w", fill="x", pady=1)
            tk.Checkbutton(row, text=label, variable=var, font=("Consolas", 10)).pack(anchor="w")
            ent = tk.Entry(row, width=34, font=("Microsoft JhengHei", 9))
            var.trace_add("write", lambda *_, v=var, e=ent: (e.pack(anchor="w", padx=(24, 0)) if v.get() else e.pack_forget()))
            void_rows.append((sn, var, ent))

    # ── 右側下：台北港沒出土的日期要不要存特例（跟手機連結的 ③ 一樣）──
    zero_rows = []   # (日期, 勾選變數, 備註下拉, 自行填寫輸入框)
    zero_state = {"saved": False}
    zero_msg = tk.StringVar(master=root)
    if zero:
        from tkinter import ttk
        from daily_alerts import NOTE_OPTIONS, fmt_day
        tk.Label(side, text=f"📅 未出土日期要不要存特例？（{len(zero['days'])} 天）", font=("Microsoft JhengHei", 11, "bold"),
                 fg="#6a3d9a").pack(anchor="w", pady=(8 if tickets else 0, 0))
        tk.Label(side, text="台北港沒出土（只有FDA也算）。勾「存特例」選備註；\n沒勾的按儲存後記成不存特例、之後不再問。",
                 font=("Microsoft JhengHei", 9), fg="gray", justify="left").pack(anchor="w")
        inner = scroll_box(side, box_h - 30)
        for d in zero["days"]:
            var = tk.IntVar(master=root, value=0)
            row = tk.Frame(inner)
            row.pack(anchor="w", fill="x", pady=1)
            tk.Checkbutton(row, text=f"{fmt_day(d)} 存特例", variable=var, font=("Microsoft JhengHei", 9)).pack(side="left")
            cb = ttk.Combobox(row, values=NOTE_OPTIONS, state="readonly", width=12, font=("Microsoft JhengHei", 9))
            cb.set(NOTE_OPTIONS[0])
            cb.pack(side="left", padx=(4, 0))
            ent = tk.Entry(inner, width=30, font=("Microsoft JhengHei", 9))
            show = lambda *_, v=var, c=cb, e=ent, r=row: (e.pack(anchor="w", padx=(24, 0), after=r)
                                                         if v.get() and c.get() == "自行填寫" else e.pack_forget())
            var.trace_add("write", show)
            cb.bind("<<ComboboxSelected>>", show)
            zero_rows.append((d, var, cb, ent))

        def save_zero(only_checked=False):
            """存到雲端：勾的存特例；沒勾的記成不存特例（only_checked=True 時沒勾的不動）。成功回傳 True"""
            saved, skipped = {}, set()
            for d, var, cb, ent in zero_rows:
                if var.get():
                    note = ent.get().strip() if cb.get() == "自行填寫" else cb.get()
                    if not note:
                        messagebox.showwarning("缺少備註", f"{fmt_day(d)} 備註選「自行填寫」，請填內容。", parent=root)
                        return False
                    saved[d] = note
                elif not only_checked:
                    skipped.add(d)
            if not saved and not skipped:
                return True
            try:
                from daily_alerts import save_zero_days_to_sheet
                save_zero_days_to_sheet(_CTX["sh"], zero["stage"], saved, skipped, zero["dismissed"])
            except Exception as e:
                messagebox.showerror("儲存失敗", f"未出土日期存到雲端失敗：{e}", parent=root)
                return False
            zero_state["saved"] = True
            zero_msg.set(f"✅ 已儲存：存特例 {len(saved)} 天、不存特例 {len(skipped)} 天")
            save_btn.configure(state="disabled")
            for _, var, cb, ent in zero_rows:
                for w in (cb, ent):
                    w.configure(state="disabled")
            return True

        bar_z = tk.Frame(side)
        bar_z.pack(anchor="w", pady=(4, 0))
        save_btn = tk.Button(bar_z, text="💾 儲存未出土日期設定", command=save_zero)
        save_btn.pack(side="left")
        tk.Label(side, textvariable=zero_msg, fg="#2e7d32", font=("Microsoft JhengHei", 9)).pack(anchor="w")

    def finish_zero():
        """按確定／不指派時：有勾存特例但還沒按儲存，就先把有勾的存起來（沒勾的不動，下次再問）"""
        if zero and not zero_state["saved"] and any(v.get() for _, v, _, _ in zero_rows):
            return save_zero(only_checked=True)
        return True

    def collect_voids():
        """回傳 voids list；有勾選但沒填原因回傳 None"""
        out = []
        for sn, var, ent in void_rows:
            if var.get():
                why = ent.get().strip()
                if not why:
                    messagebox.showwarning("缺少作廢原因", f"聯單 {sn} 有勾選作廢，請填寫原因。", parent=root)
                    return None
                out.append({"s": sn, "r": why})
        return out
    x0, x1 = df_results["x_min"].min(), df_results["x_max"].max()
    y0, y1 = df_results["y_min"].min(), df_results["y_max"].max()
    s = min((W - 2 * PAD) / (x1 - x0), (H - 2 * PAD) / (y1 - y0))
    ox = (W - (x1 - x0) * s) / 2
    oy = (H - (y1 - y0) * s) / 2
    X = lambda x: ox + (x - x0) * s
    Y = lambda y: oy + (y1 - y) * s           # 北在上

    rect_of = {}
    for _, r in df_results.iterrows():
        c = r["分區代號"]
        rid = cv.create_rectangle(X(r["x_min"]), Y(r["y_max"]), X(r["x_max"]), Y(r["y_min"]),
                                  fill=status.get(c, (FILL_IDLE,))[0], outline=EDGE, tags=("zone", c))
        cv.create_text(X(r["x_center"]), Y(r["y_center"]), text=c, font=("Microsoft JhengHei", 9),
                       tags=("zone", c))
        rect_of[c] = rid

    sel_var = tk.StringVar()
    out_btns = {}

    def refresh():
        for c, rid in rect_of.items():
            cv.itemconfigure(rid, fill=FILL_PICK if c in chosen else status.get(c, (FILL_IDLE,))[0])
        for z, b in out_btns.items():
            b.configure(relief="sunken" if z in chosen else "raised", bg=FILL_PICK if z in chosen else b.default_bg)
        sel_var.set("已選：" + ("、".join(chosen) if chosen else "（尚未選擇）"))

    def toggle(code):
        if code in chosen:
            chosen.remove(code)
        else:
            chosen.append(code)
        refresh()

    def on_click(ev):
        hit = cv.find_withtag("current")
        if not hit:
            return
        tags = [t for t in cv.gettags(hit[0]) if t not in ("zone", "current")]
        if tags:
            toggle(tags[0])

    tip = tk.Label(root, text="", fg="#555", font=("Microsoft JhengHei", 9))

    def on_move(ev):
        hit = cv.find_withtag("current")
        tags = [t for t in cv.gettags(hit[0]) if t not in ("zone", "current")] if hit else []
        tip.configure(text=f"{tags[0]}：{status.get(tags[0], ('', ''))[1]}" if tags else "")

    cv.tag_bind("zone", "<Button-1>", on_click)
    cv.bind("<Motion>", on_move)

    bar1 = tk.Frame(root)
    bar1.pack(padx=14, fill="x")
    for z in OUTSIDE_MAP:
        out_btns[z] = tk.Button(bar1, text=z, width=12, command=lambda z=z: toggle(z))
        out_btns[z].default_bg = out_btns[z].cget("bg")
        out_btns[z].pack(side="left")
    tk.Label(bar1, text="　").pack(side="left")
    for color, text in [(FILL_DONE, "已完成"), (FILL_DOING, "未完成"), (FILL_TODO, "未開始"), (FILL_IDLE, "無開挖目標"),
                        (FILL_PICK, "已選取")]:
        tk.Label(bar1, text="　　", bg=color, relief="solid", bd=1).pack(side="left", padx=(8, 3))
        tk.Label(bar1, text=text, font=("Microsoft JhengHei", 9)).pack(side="left")
    tip.pack(padx=14, anchor="w")
    tk.Label(root, textvariable=sel_var, font=("Microsoft JhengHei", 11, "bold"), fg="#c25e00",
             wraplength=W, justify="left").pack(padx=14, pady=(4, 2), anchor="w")

    def ok(_=None):
        voids = collect_voids()
        if voids is None:
            return
        # 跟網頁一樣的順序：地圖外選項在前，地圖分區依分區表順序（套用時照這個順序輪流分配）
        zones = [z for z in OUTSIDE_MAP if z in chosen] + [c for c in codes if c in chosen]
        if not zones and not messagebox.askyesno("沒有選分區", "沒有選任何分區，今天不指派分區嗎？", parent=root):
            return
        if not finish_zero():
            return
        result["v"] = {"zones": zones, "voids": voids}
        root.destroy()

    def skip():
        voids = collect_voids()
        if voids is None:
            return
        if not finish_zero():
            return
        result["v"] = {"zones": [], "voids": voids}
        root.destroy()

    def clear():
        chosen.clear()
        refresh()

    bar2 = tk.Frame(root)
    bar2.pack(pady=(4, 6))
    tk.Button(bar2, text="確定", width=12, command=ok, font=("Microsoft JhengHei", 11)).pack(side="left", padx=6)
    tk.Button(bar2, text="清除", width=8, command=clear).pack(side="left", padx=6)
    tk.Button(bar2, text="不指派分區（作廢照樣送出）", width=24, command=skip).pack(side="left", padx=6)
    tk.Label(root, text=f"（{minutes} 分鐘沒回應會自動跳過，報表照樣產出）", fg="gray").pack(pady=(0, 10))
    root.bind("<Return>", ok)
    root.after(minutes * 60 * 1000, root.destroy)

    def check_remote():
        try:
            r = poll()
        except Exception:
            r = None
        if r:
            result["v"] = r
            root.destroy()
        else:
            root.after(15000, check_remote)

    if poll:
        tk.Label(root, text="📱 也可以用手機開 Discord 上的連結選，手機送出後這個視窗會自動關閉", fg="#2b7de9").pack(pady=(0, 8))
        root.after(15000, check_remote)
    refresh()
    root.mainloop()
    return result["v"]
