import os
import re
import glob
import shutil
import hashlib
import urllib.parse
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

DIST_DIR = "dist"
IMG_DIR = os.path.join(DIST_DIR, "images")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def find_latest_briefing() -> str:
    """優先尋找最新日期的 briefing_YYYY-MM-DD.html（排除 summary），否則退回 latest.html"""
    files = [
        f for f in sorted(glob.glob("briefing_*.html"), reverse=True)
        if "summary" not in f.lower()
    ]
    if files:
        return files[0]
    if os.path.exists("latest.html"):
        return "latest.html"
    raise FileNotFoundError("找不到 briefing_YYYY-MM-DD.html 或 latest.html")


def extract_og_image(article_url: str) -> str | None:
    """從新聞來源頁面擷取 og:image 或 twitter:image"""
    try:
        resp = requests.get(article_url, headers=HEADERS, timeout=12, allow_redirects=True)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        for attr, val in [("property", "og:image"), ("name", "twitter:image")]:
            tag = soup.find("meta", attrs={attr: val})
            if tag and tag.get("content"):
                return urljoin(resp.url, tag["content"].strip())
    except Exception as e:
        print(f"[略過] 無法解析來源圖片 ({article_url}): {e}")
    return None


def search_news_image_by_query(query: str, used_hashes: set) -> str | None:
    """透過 Google News RSS 依關鍵字搜尋新聞，並抓取不重複的代表圖"""
    encoded_q = urllib.parse.quote(query)
    rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    try:
        resp = requests.get(rss_url, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        links = [item.find("link").text for item in root.findall(".//item")[:5] if item.find("link") is not None]
        for link in links:
            og_img = extract_og_image(link)
            if og_img:
                saved = download_image(og_img, used_hashes)
                if saved:
                    return saved
    except Exception as e:
        print(f"[略過] 關鍵字搜尋失敗 ({query}): {e}")
    return None


def download_image(img_url: str, used_hashes: set) -> str | None:
    """下載圖片至 dist/images/，若符合大小且未重複則回傳相對路徑"""
    try:
        resp = requests.get(img_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        content = resp.content
        if len(content) < 8_000:  # 過濾小於 8KB 的縮圖、Logo 或追蹤像素
            return None

        digest = hashlib.sha256(content).hexdigest()[:12]
        if digest in used_hashes:
            return None  # 圖片去重

        content_type = resp.headers.get("Content-Type", "")
        ext = ".png" if "png" in content_type else ".webp" if "webp" in content_type else ".jpg"
        filename = f"news_{digest}{ext}"
        filepath = os.path.join(IMG_DIR, filename)

        with open(filepath, "wb") as f:
            f.write(content)
        used_hashes.add(digest)
        return f"images/{filename}"
    except Exception:
        return None


def build_query_from_container(container) -> str:
    """從卡片/投影片區塊萃取出最適合搜尋新聞照片的關鍵字"""
    if not container:
        return ""
    heading = container.find(["h1", "h2", "h3"])
    title_text = heading.get_text(" ", strip=True) if heading else ""
    # 去掉開頭的「1｜」、「2.」等編號
    title_text = re.sub(r"^\d+\s*[｜|．.\-]\s*", "", title_text)

    # 擷取內文第一點或圖說作為補充關鍵字
    li = container.find(["li", "figcaption", "p"])
    detail_text = li.get_text(" ", strip=True)[:35] if li else ""
    return f"{title_text} {detail_text}".strip()


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    source_html = find_latest_briefing()
    print(f"正在處理完整簡報檔案: {source_html}")

    with open(source_html, "r", encoding="utf-8") as f:
        soup = BeautifulSoup(f.read(), "lxml")

    used_hashes = set()
    img_tags = soup.find_all("img")
    print(f"共偵測到 {len(img_tags)} 張圖片標籤")

    for idx, img in enumerate(img_tags, start=1):
        container = img.find_parent(["article", "section", "div", "figure", "li"])
        new_src = None

        # 1. 優先尋找區塊內的外部新聞連結 (<a href="http...">)
        if container:
            for a in container.find_all("a", href=True):
                href = a["href"].strip()
                if href.startswith("http") and "drive.google.com" not in href and "github.io" not in href:
                    og_img_url = extract_og_image(href)
                    if og_img_url:
                        new_src = download_image(og_img_url, used_hashes)
                        if new_src:
                            break

        # 2. 若區塊內沒有超連結（例如僅標註 <span class="src"> 媒體名稱），改用標題+內文搜尋新聞圖
        if not new_src:
            query = build_query_from_container(container) or img.get("alt", "").strip()
            if query:
                new_src = search_news_image_by_query(query, used_hashes)

        if new_src:
            img["src"] = new_src
            print(f"[{idx}/{len(img_tags)}] 已更新並去重圖片 -> {new_src}")
        else:
            print(f"[{idx}/{len(img_tags)}] 保留原圖: {img.get('src', '')[:60]}")

    output_path = os.path.join(DIST_DIR, "index.html")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(str(soup))

    if source_html != "latest.html":
        shutil.copy(output_path, os.path.join(DIST_DIR, os.path.basename(source_html)))

    print("打包完成，準備部署至 gh-pages。")


if __name__ == "__main__":
    main()
