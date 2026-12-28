import os
import re
import json
import glob
import base64
import shutil
import hashlib
import urllib.parse
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlparse

DIST_DIR = "dist"
IMG_DIR = os.path.join(DIST_DIR, "images")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}

# 對應每組圖片代號的專屬新聞搜尋關鍵字補強（當指定網址抓取失敗時的第二道備援）
KEY_HINTS = {
    "IMG_IRAN_1": "美伊衝突 以色列 伊朗 川普 2026",
    "IMG_IRAN_2": "荷姆茲海峽 油輪 伊朗 中東",
    "IMG_FED_1": "聯準會 Fed 華許 美股 紐約證交所",
    "IMG_FED_2": "川普 簽署 法案 白宮",
    "IMG_USCN_1": "G20 邁阿密 川普 習近平",
    "IMG_USCN_2": "美中 晶片 貿易 談判",
    "IMG_UKR_1": "俄烏戰爭 無人機 烏克蘭 俄羅斯",
    "IMG_UKR_2": "烏克蘭 空襲 札波羅熱",
    "IMG_ASIA_1": "美軍 航艦 橫須賀 印太",
    "IMG_ASIA_2": "美軍 飛彈 印太 部署",
    "IMG_TWARMS_1": "台灣 F-16 Block 70 戰機 軍售",
    "IMG_TWARMS_2": "台灣 MQ-9B 無人機 空軍",
    "IMG_GLOBAL_1": "全球股市 紐約證交所 華爾街",
    "IMG_TWSTK_1": "台股 加權指數 台積電",
    "IMG_TWSTK_2": "輝達 黃仁勳 AI 晶片",
    "IMG_HOUSE_1": "台灣 房市 建案 房貸 央行",
    "IMG_HOUSE_2": "台北 住宅 房地產 建案",
}


def find_latest_briefing() -> str:
    """以檔名日期最新的 briefing_YYYY-MM-DD.html 為準；沒有日期檔時才退回 latest.html。

    不再依「是否內含 article: 指定網址」挑檔，否則較新的週報若只有 SVG 佔位圖，
    會被較舊但含指定網址的檔案蓋過。新檔沒有指定網址時，main() 會自動改用
    方案 A 關鍵字搜尋補圖。
    """
    dated = []
    for f in glob.glob("briefing_*.html"):
        m = re.fullmatch(r"briefing_(\d{4}-\d{2}-\d{2})\.html", os.path.basename(f))
        if m:
            dated.append((m.group(1), f))

    if dated:
        dated.sort(reverse=True)
        return dated[0][1]

    if os.path.exists("latest.html"):
        return "latest.html"

    raise FileNotFoundError("找不到 latest.html 或 briefing_YYYY-MM-DD.html")


def extract_article_images(article_url: str) -> list[str]:
    """從新聞來源頁面擷取 og:image、twitter:image 以及內文大型新聞照片（依優先順序回傳候選清單）"""
    found = []
    try:
        resp = requests.get(article_url, headers=HEADERS, timeout=15, allow_redirects=True)
        resp.raise_for_status()
        # Google News 中轉頁只有 Google 標誌，沒有新聞照片，直接略過
        if urlparse(resp.url).netloc == "news.google.com":
            return found
        soup = BeautifulSoup(resp.text, "lxml")

        # 1. Meta tags (og:image / twitter:image)
        for attr, val in [
            ("property", "og:image"),
            ("name", "twitter:image"),
            ("property", "og:image:secure_url"),
        ]:
            for tag in soup.find_all("meta", attrs={attr: val}):
                if tag and tag.get("content"):
                    u = urljoin(resp.url, tag["content"].strip())
                    if u not in found:
                        found.append(u)

        # 2. Fallback: 內文 <img> 標籤（過濾 logo / icon / svg / tracking pixel）
        for img in soup.select("article img, .article img, .story img, main img, img"):
            src = img.get("data-src") or img.get("data-original") or img.get("src") or ""
            src = src.strip()
            if not src or src.startswith("data:") or src.lower().endswith(".svg"):
                continue
            low = src.lower()
            if any(bad in low for bad in ["logo", "icon", "avatar", "banner", "ads", "pixel", "line_", "fb_"]):
                continue
            u = urljoin(resp.url, src)
            if u not in found:
                found.append(u)
            if len(found) >= 5:
                break
    except Exception as e:
        print(f"   [WARN] 解析新聞頁面失敗 ({article_url}): {e}")
    return found


def download_image_as_data_uri(img_url: str, used_hashes: set, referer: str | None = None) -> tuple[str | None, str | None]:
    """下載圖片並去重，同時存檔至 dist/images/ 並回傳 (相對路徑, data_uri)"""
    try:
        parsed = urlparse(img_url)
        ref = referer or f"{parsed.scheme}://{parsed.netloc}/"
        req_headers = {**HEADERS, "Referer": ref}
        resp = requests.get(img_url, headers=req_headers, timeout=18)
        resp.raise_for_status()
        content = resp.content
        if len(content) < 8_000:  # 過濾小於 8KB 的圖示或防盜連佔位圖
            print(f"   [WARN] 圖片過小略過 ({len(content)} bytes): {img_url}")
            return None, None

        digest = hashlib.sha256(content).hexdigest()[:12]
        if digest in used_hashes:
            print(f"   [WARN] 圖片重複略過 ({digest}): {img_url}")
            return None, None

        content_type = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        if not content_type.startswith("image/"):
            content_type = "image/jpeg"

        ext = ".png" if "png" in content_type else ".webp" if "webp" in content_type else ".jpg"
        filename = f"news_{digest}{ext}"
        filepath = os.path.join(IMG_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(content)

        used_hashes.add(digest)
        b64 = base64.b64encode(content).decode("ascii")
        data_uri = f"data:{content_type};base64,{b64}"
        return f"images/{filename}", data_uri
    except Exception as e:
        print(f"   [WARN] 下載圖片失敗 ({img_url}): {e}")
        return None, None


def fetch_from_c_target(val: str, used_hashes: set) -> tuple[str | None, str | None]:
    """方案 C 優先通道：直接從 AI 鎖定的 article:URL 或直接圖片網址抓取原圖"""
    if not isinstance(val, str):
        return None, None
    val = val.strip()
    if val.startswith("article:"):
        article_url = val[len("article:"):].strip()
        img_candidates = extract_article_images(article_url)
        for img_url in img_candidates:
            rel_path, data_uri = download_image_as_data_uri(img_url, used_hashes, referer=article_url)
            if data_uri:
                return rel_path, data_uri
    elif val.startswith("http://") or val.startswith("https://"):
        return download_image_as_data_uri(val, used_hashes)
    return None, None


def search_news_image(query: str, used_hashes: set) -> tuple[str | None, str | None]:
    """第二道備援：透過 Google News RSS 搜尋新聞並抓取不重複的 og:image"""
    encoded_q = urllib.parse.quote(query)
    rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    try:
        resp = requests.get(rss_url, headers=HEADERS, timeout=12)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        links = [
            item.find("link").text
            for item in root.findall(".//item")[:6]
            if item.find("link") is not None and item.find("link").text
        ]
        for link in links:
            for img_url in extract_article_images(link):
                rel_path, data_uri = download_image_as_data_uri(img_url, used_hashes)
                if data_uri:
                    return rel_path, data_uri
    except Exception as e:
        print(f"   [略過] RSS 搜尋失敗 ({query}): {e}")
    return None, None


def collect_slide_queries(soup: BeautifulSoup) -> dict[str, str]:
    """從簡報各投影片的標題與新聞卡片自動組合搜尋關鍵字（供 RSS 備援使用）"""
    queries = dict(KEY_HINTS)
    for slide in soup.select("section.slide[data-slide]"):
        slide_num = slide.get("data-slide")
        if slide_num == "0":
            continue
        img_tag = slide.select_one("img[data-img]")
        if not img_tag:
            continue
        key = img_tag.get("data-img", "")
        title_el = slide.select_one(".slide-title")
        fact_els = slide.select(".fact-title")
        tabs = slide.select(".photo-tab-btn")

        title_clean = re.sub(r"^.*?[：｜]\s*", "", title_el.get_text(strip=True)) if title_el else ""
        if key and fact_els:
            f1 = re.sub(r"^\d+/\d+(?:[–\-~]\d+(?:/\d+)?)?\s*", "", fact_els[0].get_text(strip=True))[:28]
            queries[key] = f"{title_clean} {f1}".strip()

        key_2 = key.replace("_1", "_2")
        if len(tabs) > 1 and len(fact_els) > 1:
            tab2_text = tabs[1].get_text(strip=True)
            f2 = re.sub(r"^\d+/\d+(?:[–\-~]\d+(?:/\d+)?)?\s*", "", fact_els[1].get_text(strip=True))[:24]
            queries[key_2] = f"{tab2_text} {f2}".strip()

    return queries


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    source_html = find_latest_briefing()
    print(f"正在處理完整簡報檔案: {source_html}")

    with open(source_html, "r", encoding="utf-8") as f:
        raw_html = f.read()

    # 1. 解析 HTML 裡的 const IMG = { ... }; 字典
    match = re.search(r"const\s+IMG\s*=\s*(\{.*?\});", raw_html, flags=re.DOTALL)
    if not match:
        raise ValueError("在 HTML 中找不到 const IMG = {...}; 圖片資料結構")

    img_dict: dict[str, str] = json.loads(match.group(1))
    soup = BeautifulSoup(raw_html, "lxml")
    queries_map = collect_slide_queries(soup)

    used_hashes = set()
    updated_count = 0

    for idx, (img_key, old_val) in enumerate(img_dict.items(), start=1):
        print(f"[{idx}/{len(img_dict)}] 處理 {img_key} ...")

        # 若已內嵌實景照片（JPEG/PNG/WebP base64），直接保留並登記雜湊，避免被 RSS 搜尋覆蓋
        if isinstance(old_val, str) and re.match(r"^data:image/(?:jpeg|png|webp);base64,", old_val):
            used_hashes.add(hashlib.sha256(old_val.encode("utf-8")).hexdigest()[:12])
            print("   ✔ [已內嵌實景圖] 直接保留，略過抓圖")
            continue

        # 第一優先：方案 C 指定新聞網址（article:https://... 或 https://...）
        rel_path, new_data_uri = fetch_from_c_target(old_val, used_hashes)
        if new_data_uri:
            img_dict[img_key] = new_data_uri
            updated_count += 1
            print(f"   ✔ [C選圖直抓] 已更新並去重 -> {rel_path}")
            continue

        # 第二備援：方案 A 關鍵字搜尋補圖
        query = queries_map.get(img_key, img_key)
        print(f"   → 啟動關鍵字備援搜尋: {query}")
        rel_path, new_data_uri = search_news_image(query, used_hashes)
        if new_data_uri:
            img_dict[img_key] = new_data_uri
            updated_count += 1
            print(f"   ✔ [關鍵字備援] 已更新並去重 -> {rel_path}")
        else:
            if isinstance(old_val, str) and old_val.startswith("data:image"):
                used_hashes.add(hashlib.sha256(old_val.encode("utf-8")).hexdigest()[:12])
            print(f"   ⚠ 無法取得新圖，保留原始值（前端將自動渲染資訊圖卡）")

    # 2. 將更新後的 IMG 字典寫回 HTML
    new_img_js = f"const IMG = {json.dumps(img_dict, ensure_ascii=False)};"
    updated_html = raw_html[:match.start()] + new_img_js + raw_html[match.end():]

    output_path = os.path.join(DIST_DIR, "index.html")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(updated_html)

    if source_html != "latest.html":
        shutil.copy(output_path, os.path.join(DIST_DIR, os.path.basename(source_html)))

    print(f"完成！共更新 {updated_count}/{len(img_dict)} 張不重複新聞照片，準備部署至 gh-pages。")


if __name__ == "__main__":
    main()
