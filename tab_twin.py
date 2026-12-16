"""🏗️ 3D 工地管理中心 分頁：以 3D 場景為主畫面的工地數位孿生。"""

import pandas as pd
import streamlit as st

from data_store import filter_active_dispatch_logs, load_global_prefs, load_sheet_data, save_global_pref
from stage_calc import get_stage_index
from twin_3d import build_twin_payload, render_twin

LAYOUT_FIELD = "全域_3D動線怪手"   # 拖過的土車動線／怪手位置（JSON），存在 stage_settings 的全域設定列


def _prepare_logs():
    df = load_sheet_data("dispatch_logs")
    if df is None or df.empty or "日期" not in df.columns:
        return pd.DataFrame()
    df = df.copy()
    if "運送目的地" not in df.columns:
        df["運送目的地"] = "台北港"
    else:
        df["運送目的地"] = df["運送目的地"].fillna("台北港").replace("", "台北港")
    if "車次數" not in df.columns:
        df["車次數"] = 1
    return filter_active_dispatch_logs(df)


def render(df_results, global_stage_choice):
    if df_results is None or df_results.empty:
        st.warning("圖資尚未算出分區，請先確認側邊欄的座標與 GL 設定。")
        return

    c1, c2 = st.columns([3, 1])
    with c1:
        st.write("### 🏗️ 3D 工地管理中心")
    with c2:
        height = st.select_slider("畫面高度", options=[700, 780, 860, 960, 1080], value=860, key="twin_height")

    try:
        gl_off = float(st.session_state.get("current_gl_offset", 0.0) or 0.0)
    except (TypeError, ValueError):
        gl_off = 0.0

    payload = build_twin_payload(_prepare_logs(), df_results, get_stage_index(global_stage_choice), gl_off)

    # 3D 畫面按「💾 存檔」會回傳 {layout, nonce}；先在畫之前存起來，這次畫面就能直接告訴前端「已存檔」
    ans = st.session_state.get("twin_view")
    if isinstance(ans, dict) and ans.get("nonce") and ans.get("nonce") != st.session_state.get("twin_saved_nonce"):
        err = ""
        try:
            if not save_global_pref(LAYOUT_FIELD, str(ans.get("layout") or "")):
                err = "寫入雲端失敗"
        except Exception as e:
            err = str(e)
        st.session_state["twin_saved_nonce"] = ans["nonce"]
        st.session_state["twin_saved_err"] = err
        if not err:
            st.session_state["twin_layout"] = str(ans.get("layout") or "")

    layout = st.session_state.get("twin_layout")
    if layout is None:
        layout = load_global_prefs().get(LAYOUT_FIELD, "") or ""
        layout = "" if str(layout).lower() == "nan" else str(layout)
    render_twin(payload, height=height, layout=layout,
                saved=st.session_state.get("twin_saved_nonce", 0), saved_err=st.session_state.get("twin_saved_err", ""))
    st.caption(
        "所有操作都在 3D 畫面裡完成：左側切換上色模式與圖層、點分區看詳細資料、下方時間軸拖曳或按 ▶ 一天一天回放（空白鍵播放、←→ 換日）。"
        "按「✎ 編輯動線／怪手」可以直接拖動土車動線與怪手位置，改完按「💾 存檔」存到雲端。"
        "分區深度＝累計實挖方量（鬆方 ÷ 1.2）÷ 分區面積，屬估算；安全支撐依所在分區挖到該層支撐底下 0.5m 才出現。"
        "歷建、大門、洗車台、地磅、構台位置為預設值（render_anim.default_site）。第一次載入需要連網下載 three.js。"
    )
