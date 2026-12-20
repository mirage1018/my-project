"""Streamlit 版轻量爬虫工作台（requests + BeautifulSoup）。

Streamlit Community Cloud 无法运行本地自建 HTTP 服务，也不适合安装需要浏览器的
Crawl4AI / Playwright 栈，因此这里提供一个纯 Python 静态抓取页面模块：输入网址，
抓取标题、描述、正文与链接数，结果可在页面内查看和下载 CSV。
"""

from __future__ import annotations

import time
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}
MAX_URLS = 20


def _normalize_urls(raw: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for line in str(raw or "").splitlines():
        item = line.strip()
        if not item:
            continue
        if not item.startswith(("http://", "https://")):
            item = "https://" + item
        parsed = urlparse(item)
        if not parsed.netloc:
            continue
        if item in seen:
            continue
        seen.add(item)
        urls.append(item)
        if len(urls) >= MAX_URLS:
            break
    return urls


def _crawl_one(url: str, timeout: float = 15.0) -> dict:
    started = time.time()
    try:
        response = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        response.raise_for_status()
        encoding = response.apparent_encoding or response.encoding
        response.encoding = encoding
        soup = BeautifulSoup(response.text, "lxml")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        h1 = " / ".join(
            node.get_text(" ", strip=True) for node in soup.find_all("h1")[:3]
        )
        description = ""
        meta = soup.find("meta", attrs={"name": "description"})
        if meta and meta.get("content"):
            description = str(meta["content"]).strip()
        for tag in soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        paragraphs = [
            node.get_text(" ", strip=True)
            for node in soup.find_all(["p", "li", "h2", "h3"])
        ]
        text = "\n".join(p for p in paragraphs if p)
        links = {
            urljoin(url, a.get("href"))
            for a in soup.find_all("a", href=True)
            if str(a.get("href")).startswith(("http", "/"))
        }
        return {
            "url": url,
            "status": "成功",
            "status_code": response.status_code,
            "title": title[:200],
            "heading": h1[:200],
            "description": description[:300],
            "text_length": len(text),
            "text": text[:2000],
            "links": len(links),
            "seconds": round(time.time() - started, 2),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "url": url,
            "status": "失败",
            "status_code": "",
            "title": "",
            "heading": "",
            "description": "",
            "text_length": 0,
            "text": "",
            "links": 0,
            "seconds": round(time.time() - started, 2),
            "error": f"{type(exc).__name__}: {exc}"[:300],
        }


def render_crawler() -> None:
    st.markdown("## 🕷 爬虫工作台")
    st.caption(
        "轻量静态抓取：输入网址后抓取 HTML 标题、描述、正文与链接数（不执行 JavaScript）。"
        f"一次最多 {MAX_URLS} 个网址；完整爬虫功能请使用本地 `web_app.py`。"
    )

    urls_text = st.text_area(
        "目标链接（每行一个）",
        height=130,
        key="crawl_urls",
        placeholder="https://example.com\nhttps://news.example.com/article/1",
    )
    with st.expander("抓取说明与限制", expanded=False):
        st.markdown(
            "- 仅对公开可访问的静态 HTML 页面有效，登录页、SPA 页面可能抓不到正文；\n"
            "- 抓取在 Streamlit 服务器端执行，每个链接超时 15 秒；\n"
            "- 请遵守目标站点的 robots 协议与使用条款，不要高频抓取。"
        )

    start = st.button("🚀 开始抓取", type="primary", key="crawl_start")
    if start:
        urls = _normalize_urls(urls_text)
        if not urls:
            st.warning("请至少输入一个有效的网址（http:// 或 https:// 开头）。")
        else:
            rows: list[dict] = []
            progress = st.progress(0.0, text="准备抓取…")
            for index, url in enumerate(urls):
                progress.progress(
                    index / len(urls),
                    text=f"正在抓取 {index + 1}/{len(urls)}：{url}",
                )
                rows.append(_crawl_one(url))
            progress.progress(1.0, text="抓取完成")
            st.session_state.crawl_result = rows
            ok = sum(1 for row in rows if row["status"] == "成功")
            st.session_state.crawl_logs = [
                f"{time.strftime('%H:%M:%S')} 完成 {len(rows)} 个链接：成功 {ok}，失败 {len(rows) - ok}"
            ]

    rows = st.session_state.get("crawl_result")
    if not rows:
        st.info("还没有抓取结果。输入网址后点击「开始抓取」。")
        return

    frame = pd.DataFrame(rows)
    ok = int((frame["status"] == "成功").sum())
    failed = len(frame) - ok
    col1, col2, col3 = st.columns(3)
    col1.metric("总数", len(frame))
    col2.metric("成功", ok)
    col3.metric("失败", failed)

    st.dataframe(
        frame[["url", "status", "status_code", "title", "links", "text_length", "seconds", "error"]],
        use_container_width=True,
        hide_index=True,
    )
    st.download_button(
        "⬇ 下载结果 CSV",
        data=frame.to_csv(index=False).encode("utf-8-sig"),
        file_name="crawl_result.csv",
        mime="text/csv",
        key="crawl_download",
    )
    with st.expander("查看抓取正文预览"):
        for row in rows:
            st.markdown(f"**{row['url']}** — {row['title'] or '（无标题）'}")
            if row["text"]:
                st.text(row["text"])
            elif row["error"]:
                st.error(row["error"])
