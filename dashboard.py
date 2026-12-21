"""前端展示层：Streamlit 只通过 requests 调用 FastAPI，不读取 SQLite。"""

from __future__ import annotations

import logging
import os
from typing import Any

import altair as alt
import pandas as pd
import requests
import streamlit as st

LOGGER = logging.getLogger(__name__)

API_BASE = os.getenv("BILI_API_BASE", "http://localhost:8000").rstrip("/")
REQUEST_TIMEOUT_SECONDS = 15.0

SORT_OPTIONS: dict[str, str] = {
    "播放量": "views",
    "点赞率": "like_rate",
    "投币率": "coin_rate",
    "收藏率": "fav_rate",
    "弹幕密度": "danmaku_density",
    "点赞数": "likes",
    "投币数": "coins",
    "收藏数": "favorites",
    "发布时间": "pubdate_ts",
}

SORT_ORDER_OPTIONS: dict[str, str] = {"降序": "desc", "升序": "asc"}

DURATION_BIN_ORDER: tuple[str, ...] = (
    "<3min",
    "3-10min",
    "10-30min",
    ">30min",
)


def api_get(path: str, params: dict[str, Any] | None = None) -> Any | None:
    """调用 FastAPI；失败时给出可见提示并返回 None，让页面继续渲染。"""

    url = f"{API_BASE}{path}"
    try:
        response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        LOGGER.warning("请求 %s 失败：%s", url, exc)
        st.error(
            f"无法获取后端接口 `{path}`：{exc}。"
            f"请确认 FastAPI 已启动并可访问 {API_BASE}。"
        )
    except ValueError as exc:
        LOGGER.warning("接口 %s 返回了无法解析的 JSON：%s", url, exc)
        st.error(f"后端接口 `{path}` 返回的 JSON 无法解析：{exc}")
    return None


def _missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _format_count(value: Any) -> str:
    """把播放量等大数格式化为易读的中文单位。"""

    if _missing(value):
        return "—"
    number = float(value)
    if abs(number) >= 100_000_000:
        return f"{number / 100_000_000:.2f} 亿"
    if abs(number) >= 10_000:
        return f"{number / 10_000:.2f} 万"
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.2f}"


def _format_percent(value: Any, digits: int = 2) -> str:
    if _missing(value):
        return "—"
    return f"{float(value):.{digits}%}"


def _format_duration(seconds: Any) -> str:
    if _missing(seconds):
        return "—"
    total = max(int(float(seconds)), 0)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _make_bar_chart(
    data: pd.DataFrame,
    label_column: str,
    value_column: str,
    label_title: str,
    value_title: str,
    number_format: str,
    color: str,
) -> alt.Chart:
    """用 API 返回的统计结果绘制横向柱状图，不在这里做分组汇总。"""

    height = max(280, 24 * len(data))
    return (
        alt.Chart(data)
        .mark_bar(color=color)
        .encode(
            y=alt.Y(
                f"{label_column}:N",
                title=label_title,
                sort="-x",
                axis=alt.Axis(labelLimit=190),
            ),
            x=alt.X(
                f"{value_column}:Q",
                title=value_title,
                axis=alt.Axis(format=number_format),
            ),
            tooltip=[
                alt.Tooltip(f"{label_column}:N", title=label_title),
                alt.Tooltip(
                    f"{value_column}:Q", title=value_title, format=number_format
                ),
            ],
        )
        .properties(height=height)
    )


def _make_heatmap(data: pd.DataFrame) -> alt.Chart:
    """把 /api/duration-partition 的交叉统计结果绘制为热力图。"""

    duration_order = [
        label for label in DURATION_BIN_ORDER if label in set(data["duration_bin"])
    ]
    partition_order = list(dict.fromkeys(data["partition"].astype(str).tolist()))
    threshold = float(data["video_count"].max()) * 0.55

    base = alt.Chart(data).encode(
        x=alt.X(
            "duration_bin:N",
            title="时长分箱",
            sort=duration_order,
            axis=alt.Axis(labelAngle=0),
        ),
        y=alt.Y("partition:N", title="分区", sort=partition_order),
    )
    rectangles = base.mark_rect().encode(
        color=alt.Color(
            "video_count:Q", title="视频数", scale=alt.Scale(scheme="blues")
        ),
        tooltip=[
            alt.Tooltip("partition:N", title="分区"),
            alt.Tooltip("duration_bin:N", title="时长分箱"),
            alt.Tooltip("video_count:Q", title="视频数", format=".0f"),
            alt.Tooltip("avg_views:Q", title="平均播放", format=",.2f"),
            alt.Tooltip("avg_like_rate:Q", title="平均点赞率", format=".2%"),
        ],
    )
    labels = base.mark_text(baseline="middle").encode(
        text=alt.Text("video_count:Q", format=".0f"),
        color=alt.condition(
            alt.datum.video_count > threshold,
            alt.value("white"),
            alt.value("#1f2937"),
        ),
    )
    return alt.layer(rectangles, labels).properties(
        height=max(260, 25 * len(partition_order))
    )


def _render_metrics(summary: dict[str, Any]) -> None:
    st.subheader("整体概览")
    columns = st.columns(5)
    columns[0].metric("视频总数", f"{int(summary.get('total_videos', 0)):,}")
    columns[1].metric("平均播放", _format_count(summary.get("avg_views")))
    columns[2].metric("平均点赞率", _format_percent(summary.get("avg_like_rate")))
    columns[3].metric("平均投币率", _format_percent(summary.get("avg_coin_rate")))
    columns[4].metric("上榜 UP 主数", f"{int(summary.get('up_count', 0)):,}")
    st.caption("指标卡为全量口径；下方图表与明细会随左侧筛选条件更新。")
    data_date = summary.get("data_date")
    if data_date:
        st.caption(f"数据日期：{data_date}（采集层按本地日期清理旧数据）")
    else:
        st.caption("数据日期：未知（尚未采集或 crawl_date 为空）")


def _render_partition_section(by_partition: Any) -> None:
    """分区表现：图表默认在前，格式化表格在第二个页签。"""

    if by_partition is None:
        st.info("分区统计暂不可用，请检查后端后重试。")
        return
    if not by_partition:
        st.info("当前筛选条件下暂无分区统计。")
        return

    frame = pd.DataFrame(by_partition)
    display = pd.DataFrame(
        {
            "排名": range(1, len(frame) + 1),
            "分区": frame["partition"].fillna("未知分区").astype(str),
            "视频数": pd.to_numeric(frame["video_count"], errors="coerce")
            .fillna(0)
            .astype(int),
            "平均播放量": frame["avg_views"].map(_format_count),
            "平均点赞率": frame["avg_like_rate"].map(_format_percent),
            "平均时长": frame["avg_duration_sec"].map(_format_duration),
        }
    )

    tab_chart, tab_table = st.tabs(["📊 图", "📋 表"])
    with tab_chart:
        chart_left, chart_right = st.columns(2)
        with chart_left:
            st.markdown("#### 各分区平均播放量")
            views_frame = frame.copy()
            views_frame["avg_views"] = pd.to_numeric(
                views_frame["avg_views"], errors="coerce"
            )
            st.altair_chart(
                _make_bar_chart(
                    views_frame,
                    "partition",
                    "avg_views",
                    "分区",
                    "平均播放量",
                    ".3~s",
                    "#4C78A8",
                ),
                width="stretch",
            )
        with chart_right:
            st.markdown("#### 各分区平均点赞率")
            rate_frame = frame.copy()
            rate_frame["avg_like_rate"] = pd.to_numeric(
                rate_frame["avg_like_rate"], errors="coerce"
            )
            rate_frame = rate_frame.dropna(subset=["avg_like_rate"])
            if not rate_frame.empty:
                st.altair_chart(
                    _make_bar_chart(
                        rate_frame,
                        "partition",
                        "avg_like_rate",
                        "分区",
                        "平均点赞率",
                        ".1%",
                        "#E45756",
                    ),
                    width="stretch",
                )
            else:
                st.info("当前筛选条件下暂无有效点赞率数据。")

    with tab_table:
        st.dataframe(
            display,
            hide_index=True,
            width="stretch",
            column_config={
                "排名": st.column_config.NumberColumn(width="small", format="%d"),
                "分区": st.column_config.TextColumn(width="medium"),
                "视频数": st.column_config.NumberColumn(width="small", format="%d"),
                "平均播放量": st.column_config.TextColumn(width="small"),
                "平均点赞率": st.column_config.TextColumn(width="small"),
                "平均时长": st.column_config.TextColumn(width="small"),
            },
        )
        st.caption("按平均播放量降序排列；分区口径为一级大类，缺失时回退到新版二级分区。")


def _render_duration_section(duration_rows: Any) -> None:
    """时长分箱 × 分区：热力图默认在前，格式化表格在第二个页签。"""

    if duration_rows is None:
        st.info("时长分箱数据暂不可用，请检查后端后重试。")
        return
    if not duration_rows:
        st.info("当前筛选条件下暂无时长分箱数据。")
        return

    frame = pd.DataFrame(duration_rows)
    frame["video_count"] = (
        pd.to_numeric(frame["video_count"], errors="coerce").fillna(0).astype(int)
    )

    table_frame = frame.copy()
    table_frame["_bin_order"] = pd.Categorical(
        table_frame["duration_bin"],
        categories=list(DURATION_BIN_ORDER),
        ordered=True,
    )
    table_frame = table_frame.sort_values(
        ["partition", "_bin_order"], kind="mergesort"
    ).reset_index(drop=True)

    display = pd.DataFrame(
        {
            "分区": table_frame["partition"].fillna("未知分区").astype(str),
            "时长分箱": table_frame["duration_bin"].astype(str),
            "视频数": table_frame["video_count"],
            "平均播放量": table_frame["avg_views"].map(_format_count),
            "平均点赞率": table_frame["avg_like_rate"].map(_format_percent),
        }
    )

    tab_chart, tab_table = st.tabs(["📊 图", "📋 表"])
    with tab_chart:
        st.altair_chart(_make_heatmap(frame), width="stretch")
        st.caption("色块内数字为该分区、该时长分箱的视频数；颜色越深表示视频越多。")

    with tab_table:
        st.dataframe(
            display,
            hide_index=True,
            width="stretch",
            column_config={
                "分区": st.column_config.TextColumn(width="medium"),
                "时长分箱": st.column_config.TextColumn(width="small"),
                "视频数": st.column_config.NumberColumn(width="small", format="%d"),
                "平均播放量": st.column_config.TextColumn(width="small"),
                "平均点赞率": st.column_config.TextColumn(width="small"),
            },
        )
        st.caption("按分区、时长分箱顺序排列；无视频的格子保留为 0。")


def _render_up_ranking(up_ranking: Any) -> None:
    """UP 主上榜 Top10：柱状图默认在前，中文化表格在第二个页签。"""

    st.subheader("UP 主上榜 Top10")
    if up_ranking is None:
        st.info("UP 主上榜数据暂不可用，请检查后端后重试。")
        return
    if not up_ranking:
        st.info("暂无 UP 主上榜数据。")
        return

    frame = pd.DataFrame(up_ranking)
    if "up_mid" in frame.columns:
        up_mid_num = pd.to_numeric(frame["up_mid"], errors="coerce")
    else:
        up_mid_num = pd.Series([None] * len(frame), index=frame.index)

    def _space_link(value: Any) -> str:
        if _missing(value) or float(value) <= 0:
            return ""
        return f"https://space.bilibili.com/{int(float(value))}"

    display = pd.DataFrame(
        {
            "排名": range(1, len(frame) + 1),
            "UP 主": frame["up_name"].fillna("未知UP主").astype(str),
            "上榜视频数": pd.to_numeric(frame["video_count"], errors="coerce")
            .fillna(0)
            .astype(int),
            "平均播放量": frame["avg_views"].map(_format_count),
            "UP 主主页": up_mid_num.map(_space_link),
        }
    )

    tab_chart, tab_table = st.tabs(["📊 图", "📋 表"])
    with tab_chart:
        up_frame = frame.copy()
        up_frame["video_count"] = pd.to_numeric(
            up_frame["video_count"], errors="coerce"
        ).fillna(0)
        st.altair_chart(
            _make_bar_chart(
                up_frame,
                "up_name",
                "video_count",
                "UP 主",
                "上榜视频数",
                ".0f",
                "#F58518",
            ),
            width="stretch",
        )

    with tab_table:
        st.dataframe(
            display,
            hide_index=True,
            width="stretch",
            column_config={
                "排名": st.column_config.NumberColumn(width="small", format="%d"),
                "UP 主": st.column_config.TextColumn(width="medium"),
                "上榜视频数": st.column_config.NumberColumn(
                    width="small", format="%d"
                ),
                "平均播放量": st.column_config.TextColumn(width="small"),
                "UP 主主页": st.column_config.LinkColumn(
                    display_text="打开主页", width="small"
                ),
            },
        )

    st.caption("UP 主排行按当前采集批次全量统计，不受侧边栏分区和播放量筛选影响。")


def _render_rcmd_comparison(rcmd_rows: Any) -> None:
    with st.expander("延伸分析：被标注“高点赞”的视频互动率是否更高？", expanded=False):
        st.caption(
            "按 rcmd_reason_type=3 分组，对比平均播放与互动率；"
            "数据来自 `/api/rcmd-comparison`，不在前端做 groupby。"
        )
        if rcmd_rows is None:
            return
        if not rcmd_rows:
            st.info("暂无推荐理由标注数据。")
            return
        table = pd.DataFrame(rcmd_rows)
        display = pd.DataFrame(
            {
                "分组": table["group"].fillna("未知").astype(str),
                "视频数": pd.to_numeric(table["video_count"], errors="coerce")
                .fillna(0)
                .astype(int),
                "平均播放": table["avg_views"].map(_format_count),
                "平均点赞率": table["avg_like_rate"].map(_format_percent),
                "平均投币率": table["avg_coin_rate"].map(_format_percent),
                "平均收藏率": table["avg_fav_rate"].map(_format_percent),
            }
        )
        st.dataframe(
            display,
            hide_index=True,
            width="stretch",
            column_config={
                "分组": st.column_config.TextColumn(width="medium"),
                "视频数": st.column_config.NumberColumn(width="small", format="%d"),
                "平均播放": st.column_config.TextColumn(width="small"),
                "平均点赞率": st.column_config.TextColumn(width="small"),
                "平均投币率": st.column_config.TextColumn(width="small"),
                "平均收藏率": st.column_config.TextColumn(width="small"),
            },
        )


def _build_detail_frame(videos: list[dict[str, Any]]) -> pd.DataFrame:
    """只做字段改名、单位转换和链接拼接，供 st.dataframe 展示。"""

    frame = pd.DataFrame(videos)
    top = frame["partition_top"].fillna("").astype(str)
    version_two = frame["partition_v2"].fillna("").astype(str)
    partition = top.where(top.ne(""), version_two).replace("", "未知分区")

    display = pd.DataFrame(
        {
            "标题": frame["title"].fillna("").astype(str),
            "UP 主": frame["up_name"].fillna("未知UP主").astype(str),
            "分区": partition,
            "播放量": pd.to_numeric(frame["views"], errors="coerce")
            .fillna(0)
            .astype("int64"),
            "点赞率 (%)": pd.to_numeric(frame["like_rate"], errors="coerce") * 100,
            "投币率 (%)": pd.to_numeric(frame["coin_rate"], errors="coerce") * 100,
            "收藏率 (%)": pd.to_numeric(frame["fav_rate"], errors="coerce") * 100,
            "时长": frame["duration_sec"].map(_format_duration),
            "时长分箱": frame["duration_bin"].fillna("未分箱").astype(str),
            "推荐理由": frame["rcmd_reason"].fillna("").astype(str),
            "B站链接": "https://www.bilibili.com/video/" + frame["bvid"].astype(str),
        }
    )
    return display


def main() -> None:
    st.set_page_config(
        page_title="B站综合热门数据分析中台",
        page_icon="📊",
        layout="wide",
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    st.title("B站综合热门数据分析中台")
    st.caption(
        "采集层 Scrapling → 存储层 SQLite → 加工层 Pandas → "
        "服务层 FastAPI → 展示层 Streamlit"
    )

    summary = api_get("/api/summary")
    all_partition_stats = api_get("/api/by-partition")
    if summary is None or all_partition_stats is None:
        st.info("后端暂不可用：请先运行 `python api.py`，然后刷新本页面。")
        return

    _render_metrics(summary)
    st.divider()

    partition_values = [
        row["partition"]
        for row in all_partition_stats
        if isinstance(row, dict) and row.get("partition")
    ]
    with st.sidebar:
        st.header("筛选条件")
        selected_partition = st.selectbox(
            "分区", options=["全部分区", *sorted(set(partition_values))]
        )
        min_views = st.number_input(
            "播放量下限",
            min_value=0,
            value=0,
            step=10_000,
            help="只保留播放量大于等于该值的视频。",
        )
        sort_label = st.selectbox("排序字段", options=list(SORT_OPTIONS))
        order_label = st.selectbox("排序方向", options=list(SORT_ORDER_OPTIONS))
        st.caption("分区优先使用 partition_top，缺失时回退到 partition_v2。")
        st.divider()
        st.markdown(f"[打开 FastAPI 接口文档]({API_BASE}/docs)")

    filter_params: dict[str, Any] = {"min_views": int(min_views)}
    if selected_partition != "全部分区":
        filter_params["partition"] = selected_partition

    by_partition = api_get("/api/by-partition", params=filter_params)
    videos = api_get(
        "/api/videos",
        params={
            **filter_params,
            "sort_by": SORT_OPTIONS[sort_label],
            "sort_order": SORT_ORDER_OPTIONS[order_label],
            "limit": 500,
        },
    )
    duration_rows = api_get("/api/duration-partition", params=filter_params)
    up_ranking = api_get("/api/up-ranking", params={"limit": 10})
    rcmd_rows = api_get("/api/rcmd-comparison")

    st.subheader("分区表现")
    left_detail, right_detail = "", ""
    if selected_partition != "全部分区":
        left_detail = f"分区：{selected_partition}"
    if int(min_views) > 0:
        right_detail = f"播放量 ≥ {int(min_views):,}"
    filter_summary = "；".join(part for part in (left_detail, right_detail) if part)
    if filter_summary:
        st.caption(f"当前筛选：{filter_summary}")
    _render_partition_section(by_partition)

    st.subheader("时长分箱 × 分区")
    _render_duration_section(duration_rows)

    _render_up_ranking(up_ranking)
    _render_rcmd_comparison(rcmd_rows)

    st.subheader("视频明细")
    if videos is None:
        st.info("视频明细暂不可用，请检查后端后重试。")
    elif not videos:
        st.info("当前筛选条件下没有视频，请降低播放量下限或切换分区。")
    else:
        detail_frame = _build_detail_frame(videos)
        st.caption(
            f"共 {len(detail_frame):,} 条；按“{sort_label}”{order_label}排列；"
            "数据来自 `/api/videos`。"
        )
        st.dataframe(
            detail_frame,
            hide_index=True,
            width="stretch",
            height=560,
            column_config={
                "标题": st.column_config.TextColumn(width="large"),
                "UP 主": st.column_config.TextColumn(width="medium"),
                "分区": st.column_config.TextColumn(width="small"),
                "播放量": st.column_config.NumberColumn(format="%d"),
                "点赞率 (%)": st.column_config.NumberColumn(format="%.2f"),
                "投币率 (%)": st.column_config.NumberColumn(format="%.2f"),
                "收藏率 (%)": st.column_config.NumberColumn(format="%.2f"),
                "时长": st.column_config.TextColumn(width="small"),
                "时长分箱": st.column_config.TextColumn(width="small"),
                "推荐理由": st.column_config.TextColumn(width="medium"),
                "B站链接": st.column_config.LinkColumn(
                    display_text="打开视频", width="small"
                ),
            },
        )


if __name__ == "__main__":
    main()