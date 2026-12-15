import os
import re
import glob
import shutil
import hashlib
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
    """優先尋找最新日期的 briefing_YYYY-MM-DD.html，否則退回 latest.html"""
    files = sorted(glob.glob("briefing_*.html"), reverse=True)
    if files:
        return files[0]
    if os.path.exists("latest.html"):
        return "latest.html"
    raise FileNotFoundError("找不到 briefing_*.html 或 latest.html")


def extract_og_image(article_url: str) -> str | None:
    """從新聞來源頁面擷取 og:image 或 twitter:image"""
    try:
        resp = requests.get(article_url, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        for attr, val in [("property", "og:image"), ("name", "twitter:image")]:
            tag = soup.find("meta", attrs={attr: val})
            if tag and tag.get("content"):
                return urljoin(article_url, tag["content"].strip())
    except Exception as e:
        print(f"[略過] 無法解析來源圖片 ({article_url}): {e}")
    return None


def download_image(img_url: str, fallback_src: str) -> str:
    """下載圖片至 dist/images/ 並去重，回傳網頁相對路徑"""
    try:
        resp = requests.get(img_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        content = resp.content
        if len(content) < 5_000:  # 過濾小於 5KB 的追蹤像素或錯誤圖
            return fallback_src

        digest = hashlib.sha256(content).hexdigest()[:12]
        content_type = resp.headers.get("Content-Type", "")
        ext = ".png" if "png" in content_type else ".webp" if "webp" in content_type else ".jpg"
        filename = f"news_{digest}{ext}"
        filepath = os.path.join(IMG_DIR, filename)

        if not os.path.exists(filepath):
            with open(filepath, "wb") as f:
                f.write(content)
        return f"images/{filename}"
    except Exception as e:
        print(f"[略過] 圖片下載失敗 ({img_url}): {e}")
        return fallback_src


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    source_html = find_latest_briefing()
    print(f"正在處理簡報檔案: {source_html}")

    with open(source_html, "r", encoding="utf-8") as f:
        soup = BeautifulSoup(f.read(), "lxml")

    used_hashes = set()
    img_tags = soup.find_all("img")

    for idx, img in enumerate(img_tags, start=1):
        old_src = img.get("src", "")
        # 尋找圖片所屬卡片/區塊內的新聞來源超連結 (<a href="http...">)
        container = img.find_parent(["article", "section", "div", "figure", "li"])
        source_link = None
        if container:
            for a in container.find_all("a", href=True):
                href = a["href"].strip()
                if href.startswith("http") and "drive.google.com" not in href and "github.io" not in href:
                    source_link = href
                    break

        if source_link:
            og_img_url = extract_og_image(source_link)
            if og_img_url:
                new_src = download_image(og_img_url, old_src)
                if new_src != old_src and new_src not in used_hashes:
                    img["src"] = new_src
                    used_hashes.add(new_src)
                    print(f"[{idx}/{len(img_tags)}] 已更新圖片: {new_src}")

    output_path = os.path.join(DIST_DIR, "index.html")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(str(soup))

    # 同步保留一份具日期的檔案方便查詢
    if source_html != "latest.html":
        shutil.copy(output_path, os.path.join(DIST_DIR, os.path.basename(source_html)))

    print("打包完成，準備部署至 gh-pages。")


if __name__ == "__main__":
    main()
