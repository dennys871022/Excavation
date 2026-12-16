"""🏗️ 3D 工地管理中心（數位孿生）：three.js 等角積木風 3D 場景＋管理卡片。

畫面：
- 中間：整個工地的 3D 場景（各分區依累計實挖方量往下挖成坑；安全支撐、中間柱、吊車、歷建、大門、洗車台、地磅站、構台）
- 上方：KPI（累計出土、整體進度、當日車次…）
- 左側：圖層開關、上色模式（階段進度／完成度熱圖／目前挖到第幾挖）、作業階段、深度放大、視角
- 右側：點選分區的詳細資料（各挖進度條、近 30 天出土）；沒選分區時顯示當日出土分區排行
- 下方：時間軸（拖曳或播放，一天一天回放工地狀態），以及每日車次小圖

所有互動（切圖層、換顏色、拖時間軸、點分區）都在瀏覽器端完成，不會讓 Streamlit 重新執行，
所以操作很順。three.js 由瀏覽器從 CDN 載入，伺服器端不用裝任何東西。
「✎ 編輯動線／怪手」可直接拖動土車動線節點與怪手，按存檔才回傳一次，存在 stage_settings 全域設定列的「全域_3D動線怪手」。
"""
import json
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit.components.v1 as components

from config import LOOSE_SOIL_FACTOR, STAGE_VOLUME_COLS
from render_anim import build_model_layer, default_site, load_site_model
from zones import local_stage_index, zone_active_in_stage

STAGE_NAMES = ["第1挖", "第2挖", "第3挖", "第4挖", "第5挖(油槽)"]

# 安全支撐實際施作進度（照 Revit 模型的支撐全數顯示，由西往東架設）。
# 每一層一個清單，每一筆＝(日期, 做到哪一個分區的西緣)；日期之間線性推進，最後一筆之後維持不動。
# 還沒開始的層留空清單＝不顯示。有新進度時往對應的層加一行，例如第1層 ("2026-11-20", "A10")、
# 第2層開始時 ("2027-01-10", None) 再加 ("2027-01-25", "A7")。
STRUT_PROGRESS = {
    1: [
        ("2026-10-06", None),     # 開始施作（從最西側開始）
        ("2026-10-14", "A7"),     # 做到 A6 與 A7 中間（剛過歷建）
    ],
    2: [],
    3: [],
}
# ---- 以下座標取自 Revit「假設工程 吊裝模擬」模型俯視圖（用模型裡 7 台吊車對位換算成圖資座標）----
# 全區構台（第1挖完成後）：[x0, x1, y0, y1, 名稱]
MODEL_DECKS = [
    [-2694.0, -2608.3, -262.7, -248.7, "北側構台"],
    [-2678.7, -2667.2, -287.6, -262.7, "南北向構台①"],
    [-2636.4, -2624.2, -287.6, -262.8, "南北向構台②"],
    [-2695.4, -2613.4, -297.6, -287.6, "南側構台"],
]
# 前段構台（L 形，FRONT_GANTRY_DONE 完成）：滯洪池B 東側南北向＋北側東西向（接到北側構台）
MODEL_FRONT_DECKS = [
    [-2749.2, -2733.3, -285.3, -248.6, "前段構台（西側南北向）"],
    [-2749.2, -2694.0, -262.7, -248.7, "前段構台（北側）"],
]
# 工地圍籬（多邊形，依序連線）
MODEL_FENCE = [(-2764.8, -249.2), (-2748.1, -237.7), (-2608.7, -237.8), (-2582.5, -291.3), (-2584.8, -299.8),
               (-2593.8, -301.7), (-2613.6, -304.0), (-2727.0, -303.9), (-2778.4, -279.8)]
# 地磅（歷建正南方、東西向）：[x0, x1, y0, y1]；出場車道就沿這條東西線往西 → 洗車台 → 大門
MODEL_WEIGH = [-2729.0, -2710.9, -293.0, -289.7]
# 第1挖進場：大門 → 西側車道往南 → 沿西南角斜圍籬內側 → 最南側車道（圍籬內約 2.7m）往東
MODEL_P1_SOUTH_Y = -301.2
MODEL_P1_BEND = [(-2741.6, -294.0), (-2726.2, -301.2)]
# 大門（門架跨在西側斜圍籬上）＋洗車台（門架正下方的格柵）：進出同一個門、都經過洗車台
MODEL_GATE = (-2777.7, -278.0)          # 門架中心（圍籬線上）
MODEL_WASH = [-2773.4, -2768.0, -281.2, -274.8]
MODEL_GUARD = (-2770.5, -269.0)         # 警衛室（大門北側、圍籬內）
MODEL_ROAD_DIR = (-13.6, -30.6)         # 外面馬路走向＝西側圍籬方向（北北東 → 南南西）
# 工務所（綠色屋頂、三層樓，在南側圍籬外）：[x0, x1, y0, y1]
MODEL_OFFICE = [[-2672.2, -2656.8, -312.0, -304.4], [-2656.9, -2635.4, -310.6, -304.6]]
# 繞歷建鐵板收掉、改走 F16 迴轉的時機：這幾個分區的第1挖全部出完那一天
RING_END_ZONES = ["D2", "E2"]
FRONT_GANTRY_DONE = "2026-10-14"   # 前段構台（滯洪池B東側南北向＋北側東西向，L 形）完成日


def _num(v, default=0.0):
    try:
        f = float(v)
        return default if pd.isna(f) else f
    except (TypeError, ValueError):
        return default


def build_twin_payload(logs, df_results, stage_idx, gl_off=0.0, title="CDC 工地 3D 管理中心"):
    """把分區圖資與派車紀錄整理成前端要用的資料（全部轉成簡單的 list／dict）。"""
    zones = []
    for _, r in df_results.iterrows():
        th = [float(x) for x in (r.get("各階累計方量", []) or [])]
        li = []
        for s in range(len(STAGE_VOLUME_COLS)):
            if zone_active_in_stage(r, s):
                k = local_stage_index(r, s)
                li.append(k if 0 <= k < len(th) else -1)
            else:
                li.append(-1)
        zones.append({
            "c": str(r["分區代號"]),
            "x0": round(float(r["x_min"]), 3), "x1": round(float(r["x_max"]), 3),
            "y0": round(float(r["y_min"]), 3), "y1": round(float(r["y_max"]), 3),
            "a": _num(r.get("區域面積(㎡)", 0)), "th": th, "li": li,
            "g": [round(float(v), 2) for v in (r.get("各階設計高程", []) or [])],
        })
    codes = {z["c"]: k for k, z in enumerate(zones)}

    days = []
    if logs is not None and not logs.empty and "日期" in logs.columns:
        d = logs.copy()
        d["_date"] = pd.to_datetime(d["日期"], errors="coerce")
        d = d[d["_date"].notna()]
        d["_date"] = d["_date"].dt.strftime("%Y-%m-%d")
        d["_vol"] = pd.to_numeric(d["載運方量(m³)"], errors="coerce").fillna(0.0) if "載運方量(m³)" in d.columns else 0.0
        d["_trips"] = pd.to_numeric(d["車次數"], errors="coerce").fillna(1) if "車次數" in d.columns else 1
        dest = d["運送目的地"].fillna("台北港").astype(str) if "運送目的地" in d.columns else pd.Series("台北港", index=d.index)
        d["_fda"] = dest.eq("FDA")
        d["_zone"] = d["出土分區"].fillna("").astype(str).str.strip() if "出土分區" in d.columns else ""
        for dt_, g in d.groupby("_date", sort=True):
            zl = []
            gz = g[g["_zone"].isin(codes)]
            if not gz.empty:
                agg = gz.groupby("_zone").agg(v=("_vol", "sum"), t=("_trips", "sum"))
                for zc, row in agg.iterrows():
                    # 載運方量是鬆方，換成實方才跟分區門檻／面積比
                    zl.append([codes[zc], round(float(row["v"]) / LOOSE_SOIL_FACTOR, 2), int(row["t"])])
            days.append({
                "d": dt_,
                "t": int(g.loc[~g["_fda"], "_trips"].sum()),
                "f": int(g.loc[g["_fda"], "_trips"].sum()),
                "v": round(float(g["_vol"].sum()), 1),
                "z": zl,
            })
    if not days:
        days = [{"d": date.today().isoformat(), "t": 0, "f": 0, "v": 0.0, "z": []}]

    zinfo = [{"c": z["c"], "x0": z["x0"], "x1": z["x1"], "y0": z["y0"], "y1": z["y1"]} for z in zones]
    try:
        model = build_model_layer(load_site_model(), zinfo, gl_off)
    except Exception:
        model = None
    try:
        site = default_site(df_results)
    except Exception:
        site = None

    # 第一挖（各分區第1階門檻）全部挖完的那一天：構台從這天起出現
    th0 = [z["th"][0] if z["th"] else 0.0 for z in zones]
    th0_sum, cum, slab_day = sum(th0), [0.0] * len(zones), None
    for i, day in enumerate(days):
        for k, v, _t in day["z"]:
            cum[k] += v
        if slab_day is None and th0_sum > 0 and sum(min(cum[k], th0[k]) for k in range(len(zones))) >= 0.995 * th0_sum:
            slab_day = i

    # 歷建西側（分區中心在歷建西緣以西）第1挖全部出完的那一天：繞歷建的鐵板收掉，改走到 F16 迴轉
    west_day = None
    if site and site.get("hist"):
        west = {k: z["th"][z["li"][0]] for k, z in enumerate(zones)
                if z["c"] in RING_END_ZONES and z["li"][0] >= 0 and z["th"]}
        if west:
            cum2 = [0.0] * len(zones)
            for i, day in enumerate(days):
                for k, v, _t in day["z"]:
                    cum2[k] += v
                if all(cum2[k] >= 0.98 * t for k, t in west.items()):
                    west_day = i
                    break

    # 構台位置改用 Revit 模型：覆蓋預設的構台設定，土車路線（北側／南北向②／南側）也跟著走模型位置
    front = [list(d) for d in MODEL_FRONT_DECKS]
    if site and site.get("gantry"):
        g = dict(site["gantry"])
        n, ns2, so = MODEL_DECKS[0], MODEL_DECKS[2], MODEL_DECKS[3]
        g.update({"decks": [list(d) for d in MODEL_DECKS], "n_y": (n[2] + n[3]) / 2, "s_y": (so[2] + so[3]) / 2,
                  "ns_x": (ns2[0] + ns2[1]) / 2, "deck_x0": so[0]})
        # 覆工板與地面齊平（土車直接開上去，沒有坡道）
        wx0, wx1, wy0, wy1 = MODEL_WEIGH
        g.update({"deck_top": 0.15, "ramp_len": 0.0, "jog_x": max(g.get("jog_x", wx1 + 5), wx1 + 5)})
        import math as _m
        gx, gy = MODEL_GATE
        ux, uy = MODEL_ROAD_DIR; L = _m.hypot(ux, uy); ux, uy = ux / L, uy / L          # 往南
        px, py = uy, -ux                                                                 # 垂直、往西
        if px > 0: px, py = -px, -py
        rc = (gx + px * 9.0, gy + py * 9.0)                                              # 馬路中心線
        lane = lambda off, t: [rc[0] + px * off + ux * t, rc[1] + py * off + uy * t]
        site = dict(site, gate=[gx, gy], wash=list(MODEL_WASH), guard=list(MODEL_GUARD), lane_in=gy,
                    road={"c": list(rc), "u": [ux, uy], "p": [px, py], "w": 10.0,
                          # 南下車道（西側）／北上車道（東側）：-t＝北邊、+t＝南邊
                          "sb_n": lane(2.5, -70), "sb_g": lane(2.5, 0), "sb_s": lane(2.5, 70),
                          "nb_s": lane(-2.5, 70), "nb_g": lane(-2.5, 0), "nb_n": lane(-2.5, -70)},
                    gate_z=[gy - 3.2, gy + 3.2])
        site = dict(site, gantry=g, weigh=list(MODEL_WEIGH), lane_out=(wy0 + wy1) / 2,
                    y_e=MODEL_P1_SOUTH_Y, p1_bend=[list(p) for p in MODEL_P1_BEND])
    xmin = {z["c"]: z["x0"] for z in zones}
    west_x = min(z["x0"] for z in zones) - 1.0
    strut_plan = [[[d, (xmin.get(c, west_x) if c else west_x)] for d, c in STRUT_PROGRESS.get(lv, [])] for lv in (1, 2, 3)]

    return {
        "strutPlan": strut_plan, "frontGantry": FRONT_GANTRY_DONE, "frontDecks": front, "fence": [list(p) for p in MODEL_FENCE], "office": MODEL_OFFICE,
        "title": title, "zones": zones, "days": days, "stage": stage_idx, "stageNames": STAGE_NAMES,
        "loose": LOOSE_SOIL_FACTOR, "glOff": round(float(gl_off or 0), 2), "model": model, "site": site, "slabDay": slab_day, "westDay": west_day,
    }


_VIEW_DIR = Path(__file__).parent / "twin_view"
_twin_view = components.declare_component("twin_view", path=str(_VIEW_DIR))


def render_twin(payload, height=860, layout="", saved=0, saved_err="", key="twin_view"):
    """畫 3D 場景（twin_view/index.html）。layout＝使用者拖過的動線／怪手位置（JSON 字串）。
    回傳值：使用者按「💾 存檔」時是 {"layout": JSON 字串, "nonce": 時間戳}，否則 None。
    saved／saved_err：上一次存檔的 nonce 與錯誤訊息，前端靠它顯示「已存檔」或失敗原因。"""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return _twin_view(data=data, layout=layout or "", height=height, saved=saved, saved_err=saved_err,
                      key=key, default=None)
