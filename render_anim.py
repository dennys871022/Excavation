"""3D 工地場景用的共用資料：Revit 模型支撐／中間柱／吊車（site_model.json），以及歷建、大門、地磅、構台、土堆等場區設施的預設位置。

給「🏗️ 3D 工地管理中心」(twin_3d.py) 使用。原本出土儀表板的「3D 開挖動畫」已移除。
"""
import json
import math
from pathlib import Path

import numpy as np

# 安全支撐／中間柱／吊車：從 Autodesk Viewer 的「MA-雲端上傳-假設工程 吊裝模擬」(Revit) 幾何讀出來的資料。
# 座標已換成圖資座標（公尺，＝CAD公分÷100），深度＝設計GL(EL 9.63)以下幾公尺。
SITE_MODEL_PATH = Path(__file__).with_name("site_model.json")
STRUT_SEG_LEN = 8.0     # 長支撐切成幾公尺一段，每段依所在分區的開挖深度各自出現
STRUT_DIG_MARGIN = 0.5  # 分區挖到支撐底下再多 0.5m 才算「架好」該段支撐


def load_site_model():
    try:
        return json.loads(SITE_MODEL_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_model_layer(model, zinfo, gl_off=0.0):
    """把模型支撐切段並指派到分區，回傳給動畫用的資料。gl_off＝現地GL高程增減（現地地面高於設計GL幾公尺）。
    segs: [cx, cy, 角度, 段長, 寬, 頂深, 底深, 分區序號, 層別(0~2), 出現門檻深度]"""
    if not model or not zinfo:
        return None
    bx = np.array([[z["x0"], z["x1"], z["y0"], z["y1"]] for z in zinfo], dtype=float)

    def zone_of(x, y):
        dx = np.maximum(np.maximum(bx[:, 0] - x, 0), x - bx[:, 1])
        dy = np.maximum(np.maximum(bx[:, 2] - y, 0), y - bx[:, 3])
        return int(np.argmin(dx * dx + dy * dy))

    segs = []
    for cx, cy, ang, ln, w, dt, db in model.get("struts", []):
        lv = 0 if dt < 2.2 else (1 if dt < 5.0 else 2)   # 依設計GL下深度分第1/2/3層
        dt, db = dt + gl_off, db + gl_off
        n = max(1, math.ceil(ln / STRUT_SEG_LEN))
        sl, c, s = ln / n, math.cos(ang), math.sin(ang)
        for i in range(n):
            u = -ln / 2 + sl * (i + 0.5)
            x, y = cx + u * c, cy + u * s
            segs.append([round(x, 2), round(y, 2), ang, round(sl, 2), w, round(dt, 2), round(db, 2),
                         zone_of(x, y), lv, round(db + STRUT_DIG_MARGIN, 2)])
    kps = [[x, y, round(t + gl_off, 2), round(b + gl_off, 2)] for x, y, t, b in model.get("kingposts", [])]
    return {"segs": segs, "kps": kps, "cranes": model.get("cranes", [])}


def _diagram_mapper(df_zones):
    """把「出土動線規劃示意圖」(像素座標) 換算成圖資座標(公尺)。
    示意圖是示意性的（比例不完全一致），所以用地標做分段對位，而不是單一比例：
    x：滯洪池B(BC) 左緣→155、右緣→215；實驗棟(第7軸以後)左緣→420、右緣→858；
    y：圖資格線頂(A軸)→10、實驗棟底→258。回傳 (X(px), Y(py))。"""
    import re
    codes = df_zones["分區代號"].astype(str)
    nums = [(re.match(r"^[A-F]'?(\d+)$", c) or [None, None])[1] if re.match(r"^[A-F]'?(\d+)$", c) else None for c in codes]
    nums = [int(n) if n is not None else None for n in nums]
    lab = df_zones[[n is not None and n >= 7 for n in nums]]
    adm = df_zones[[n is not None and n < 7 for n in nums]]
    bc = df_zones[codes.str.startswith("滯BC")]
    X0 = float(df_zones["x_min"].min())
    xb0 = float(bc["x_min"].min()) if len(bc) else X0
    xb1 = float(bc["x_max"].max()) if len(bc) else xb0 + 15.1
    xl0 = float(lab["x_min"].min()) if len(lab) else xb1 + 55.5
    xl1 = float(lab["x_max"].max()) if len(lab) else xl0 + 86.1
    tops = [float(d["y_max"].max()) for d in (lab, adm) if len(d)]
    ytop = max(tops) if tops else float(df_zones["y_max"].max())
    ybot = float(lab["y_min"].min()) if len(lab) else ytop - 55.65
    knots = [(155.0, xb0), (215.0, xb1), (420.0, xl0), (858.0, xl1)]

    def X(px):
        # 分段線性對位；超出最左／最右的地標時，沿用最近一段的比例外推
        seg = knots[0:2] if px <= knots[1][0] else (knots[-2:] if px >= knots[-2][0] else None)
        if seg is None:
            seg = next(knots[i:i + 2] for i in range(len(knots) - 1) if knots[i][0] <= px <= knots[i + 1][0])
        (p0, v0), (p1, v1) = seg
        return v0 + (px - p0) / (p1 - p0) * (v1 - v0)

    def Y(py):
        return ytop - (py - 10.0) / 248.0 * (ytop - ybot)
    return X, Y


def default_site(df_zones):
    """歷建、地磅站、洗車台、警衛室、大門、便道、第一階段土堆的預設位置（圖資座標，公尺）。
    依現場說明推算：大門在西側（唯一出入口），門外是南北向馬路，土車左轉進場、出場右轉（往北）；
    第一階段土方先堆在 D'9‥D'14／E'9‥E'14 圍起來的範圍（約1.5層樓高），土車直接在土堆裝土，
    再上地磅站 → 洗車台 → 出大門；二挖以後在復工版上繞行再過磅。
    位置不準的話改這裡的數字即可（或把正確座標給我）。"""
    z = {str(r["分區代號"]): r for _, r in df_zones.iterrows()}
    X0, X1 = float(df_zones["x_min"].min()), float(df_zones["x_max"].max())
    Y0, Y1 = float(df_zones["y_min"].min()), float(df_zones["y_max"].max())
    size = max(X1 - X0, Y1 - Y0)

    def g(code, col, default):
        return float(z[code][col]) if code in z else default
    nx0 = g("C3", "x_max", X0 + 0.35 * (X1 - X0))          # 歷建所在缺口：左緣
    nx1 = g("E'7", "x_min", nx0 + 27.6)                     # 右緣
    ny1 = g("B4", "y_min", Y1 - 0.4 * (Y1 - Y0))            # 上緣
    ny0 = g("E3", "y_min", Y0 + 0.2 * (Y1 - Y0))            # 下緣
    hx, hy = (nx0 + nx1) / 2, (ny0 + ny1) / 2
    hw, hd, fence = min(9.0, (nx1 - nx0) - 12), min(14.0, (ny1 - ny0) - 12), 2.5
    west = df_zones[df_zones["x_min"] <= X0 + 1.0]
    gy = float((west["y_min"].min() + west["y_max"].max()) / 2) if len(west) else (Y0 + Y1) / 2
    x_w = X0 - 5.0
    gx = x_w - 11.0                                          # 大門（南北向門線，在洗車台西側）
    # 第一階段土堆範圍：D'9、D'14、E'9、E'14 四區圍起來
    mx0 = g("D'9", "x_min", X0 + 0.5 * (X1 - X0)); mx1 = g("D'14", "x_max", mx0 + 55.0)
    my0 = g("E'9", "y_min", Y0 + 0.1 * (Y1 - Y0)); my1 = g("D'9", "y_max", my0 + 18.6)
    y_w = my0 - 4.0                                          # 土堆南側車道（西行，過磅在這條）
    y_e = Y0 - 3.0                                           # 最南側車道（東行）
    try:
        DX, DY = _diagram_mapper(df_zones)
    except Exception:  # 分區代號不如預期時，退而求其次：把示意圖等比例鋪滿整個場區
        DX = lambda px: X0 + (px - 155.0) / 703.0 * (X1 - X0)
        DY = lambda py: Y1 - (py - 10.0) / 248.0 * (Y1 - Y0)
    # ---- 依「出土動線規劃示意圖」的相對位置擺放（像素座標 → 圖資座標）----
    road_x = DX(95); gx = DX(150); gy = DY(200)
    lane_in, lane_out = DY(185), DY(222)
    gate_z = [DY(232), DY(168)]
    guard = [DX(131), DY(162)]
    wx0 = DX(158)
    wash = [wx0, wx0 + 11.0, DY(232), DY(210)]
    wc_x, wc_y = DX(326), DY(221.5)
    weigh = [wc_x - 8.0, wc_x + 8.0, wc_y - 3.0, wc_y + 3.0]
    x_w = DX(244)
    gantry = {
        "deck_top": 1.2, "ramp_len": 12.0,
        "n_y": DY(78), "s_y": DY(235), "ex_y": DY(90),
        "deck_x0": DX(420), "ns_x": DX(697), "jog_x": DX(353), "load_x": DX(625),
        "decks": [  # [x0, x1, y0(南), y1(北), 名稱]
            [DX(420), DX(780), DY(108), DY(65), "北側構台"],
            [DX(422), DX(778), DY(252), DY(218), "南側構台"],
            [DX(500), DX(537), DY(218), DY(108), "南北向構台①"],
            [DX(672), DX(722), DY(218), DY(108), "南北向構台②"],
        ],
        "keep": [DX(420), DX(535), DY(108), DY(65)],   # 保留通行構台（土車通行段）
    }
    return {
        "hist": [hx - hw / 2, hx + hw / 2, hy - hd / 2, hy + hd / 2], "fence": fence,
        "ring": [nx0 - 8.0, nx1 + 8.0, y_w, ny1 + 5.0],      # 繞歷建＝走開挖區（鋪鐵板）：x0,x1,下緣,上緣
        "gate": [gx, gy], "road_x": road_x, "lane_in": lane_in, "lane_out": lane_out,
        "gate_z": gate_z, "guard": guard,
        "wash": wash,
        "x_w": x_w, "y_w": y_w, "y_e": y_e,
        "weigh": weigh, "gantry": gantry,
        "mound": [mx0, mx1, my0, my1], "mound_h": 5.0,
        "x_u": mx1 + 4.0, "x_f": g("F'16", "x_max", X1) - 3.0, "x_load": mx1 - 8.0,
        "X0": X0, "X1": X1, "Y0": Y0, "Y1": Y1,
    }
