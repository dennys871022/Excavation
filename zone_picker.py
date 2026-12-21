"""用地圖「點選」出土分區（台北港批量指派、FDA 登記共用）。

點一下分區＝選取，再點一下同一個分區＝取消（不是框選，拖曳只會平移地圖）。
用法：在 multiselect 之前呼叫 zone_map_picker(...)，multiselect 用同一個 key。
地圖上的點選會同步到 multiselect；multiselect 手動增減也會反映回地圖的橘色高亮。
"""
import plotly.graph_objects as go
import streamlit as st

from zones import zone_stage_state

COLOR_TODO = "#2b7de9"      # 本階段未開始
COLOR_DOING = "#f0a500"     # 本階段未完成（已開挖、還沒挖滿）
COLOR_DONE = "#2e9e5b"      # 本階段已完成（挖滿）
COLOR_IDLE = "#b0b7c3"      # 本階段無開挖目標
COLOR_PICK = "#ff8c00"      # 已選取
COLOR_OPEN, COLOR_FULL = COLOR_TODO, COLOR_DONE   # 舊名稱，留著相容


def _status(code, df_results, stage_idx, excavated_dict):
    if stage_idx is None:
        return COLOR_TODO, "不限階段"
    state, got, target = zone_stage_state(code, df_results, stage_idx, excavated_dict)
    if state is None:
        return COLOR_IDLE, "本階段無開挖目標"
    if state == "done":
        return COLOR_DONE, "本階段已完成"
    if state == "doing":
        return COLOR_DOING, f"本階段未完成：累計已挖 {got:,.0f}／{target:,.0f} m³（剩 {target - got:,.0f}）"
    return COLOR_TODO, f"本階段未開始：剩 {target - got:,.0f} m³"


def zone_map_picker(df_results, target_key, stage_idx=None, excavated_dict=None, chart_key=None, height=420, marker_size=24):
    """畫出可點選的分區地圖，並把選取結果寫入 st.session_state[target_key]（需在對應 multiselect 之前呼叫）。"""
    if df_results is None or df_results.empty:
        return
    excavated_dict = excavated_dict or {}
    chart_key = chart_key or f"{target_key}_map"
    ver_key = f"{chart_key}_ver"
    st.session_state.setdefault(ver_key, 0)

    codes = df_results["分區代號"].tolist()
    current = [c for c in st.session_state.get(target_key, []) if c in codes]
    stat = [_status(c, df_results, stage_idx, excavated_dict) for c in codes]

    fig = go.Figure()
    # 底色方塊：同顏色的分區合併成一條 trace（用 None 分隔），比逐區 add_shape 快很多（每次點選都會重畫）
    by_color = {}
    for (_, r), (color, _txt) in zip(df_results.iterrows(), stat):
        xs, ys = by_color.setdefault(color, ([], []))
        xs += [r["x_min"], r["x_max"], r["x_max"], r["x_min"], r["x_min"], None]
        ys += [r["y_min"], r["y_min"], r["y_max"], r["y_max"], r["y_min"], None]
    for color, (xs, ys) in by_color.items():
        fig.add_trace(go.Scatter(x=xs, y=ys, mode="lines", line=dict(color=color, width=1), fill="toself",
                                 fillcolor=color, opacity=0.25, hoverinfo="skip", showlegend=False))
    marker_curve = len(by_color)
    fig.add_trace(go.Scatter(
        x=df_results["x_center"], y=df_results["y_center"], mode="markers+text",
        text=codes, textposition="middle center", textfont=dict(size=9, color="black"),
        marker=dict(size=marker_size, color=[s[0] for s in stat], opacity=0.55, line=dict(width=1, color="white")),
        selected=dict(marker=dict(color=COLOR_PICK, opacity=1.0, size=marker_size + 2)),
        unselected=dict(marker=dict(opacity=0.45)),
        selectedpoints=[codes.index(c) for c in current] if current else None,
        hovertext=[f"{c}<br>{s[1]}" for c, s in zip(codes, stat)], hoverinfo="text", showlegend=False,
    ))
    fig.update_layout(
        dragmode="pan", height=height, margin=dict(l=10, r=10, t=10, b=10),
        xaxis=dict(visible=False), yaxis=dict(visible=False, scaleanchor="x", scaleratio=1),
    )

    picked = None
    try:
        ev = st.plotly_chart(
            fig, use_container_width=True, key=f"{chart_key}_{st.session_state[ver_key]}",
            on_select="rerun", selection_mode=("points",),
            config={"scrollZoom": True, "displayModeBar": False},
        )
        pts = (ev or {}).get("selection", {}).get("points", []) if ev else []
        picked = [codes[p["point_index"]] for p in pts
                  if p.get("curve_number") == marker_curve and p.get("point_index") is not None and p["point_index"] < len(codes)]
    except TypeError:
        st.plotly_chart(fig, use_container_width=True, config={"scrollZoom": True})
        st.caption("⚠️ 目前的 Streamlit 版本不支援地圖點選，請改用下方清單選擇分區。")

    # 每次點擊＝切換該分區的選取狀態；處理完就換一個新的圖表key，讓圖上的暫時選取歸零，
    # 這樣下一次不管點哪個分區（包含剛點過的）都是一次全新的點擊，可以逐區累加或取消。
    if picked:
        chosen = [c for c in st.session_state.get(target_key, []) if c in codes]
        for c in picked:
            if c in chosen:
                chosen.remove(c)
            else:
                chosen.append(c)
        keep = [c for c in st.session_state.get(target_key, []) if c not in codes]   # 例如「開挖前土方」
        st.session_state[target_key] = keep + [c for c in codes if c in chosen]
        st.session_state[ver_key] += 1
        st.rerun()

    c1, c2 = st.columns([3, 1])
    with c1:
        st.caption("🖱️ 直接點分區選取，再點一次取消（可一區一區累加）。"
                   "　🟩 已完成　🟨 未完成　🟦 未開始　⬜ 本階段無開挖目標　🟧 已選取")
    with c2:
        if st.button("清除地圖選取", key=f"{chart_key}_clear", use_container_width=True):
            st.session_state[target_key] = [c for c in st.session_state.get(target_key, []) if c not in codes]
            st.session_state[ver_key] += 1
            st.rerun()
