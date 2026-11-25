import os
import re
import json
import time
import base64
import threading
import traceback
from itertools import islice
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytz
import requests

_FARE_CACHE = {"mtr": None, "bus": None}

def lookup_hk_transit_fare(query_text):
    try:
        # 1. 查詢香港政府 Open Data 港鐵車費 CSV
        if any(k in query_text for k in ["地鐵", "港鐵", "MTR", "mtr", "站"]):
            if _FARE_CACHE["mtr"] is None:
                url = "https://mtr.com.hk"
                _FARE_CACHE["mtr"] = requests.get(url, timeout=8).content.decode("utf-8-sig").splitlines()
            for line in _FARE_CACHE["mtr"][1:]:
                cols = line.split(",")
                if len(cols) >= 6 and cols[0] in query_text and cols[2] in query_text and cols[0] != cols[2]:
                    return f"港鐵官方成人八達通車費（{cols[0]}↔{cols[2]}）：${cols[5]}"
        # 2. 查詢香港政府 Open Data 巴士路線正價（九巴/城巴/隧巴）
        m = re.search(r"\b([A-Za-z]?\d{1,3}[A-Za-z]?)\b", query_text)
        if m and any(k in query_text for k in ["巴士", "九巴", "城巴", "隧巴", "bus", "BUS"]):
            route = m.group(1).upper()
            if _FARE_CACHE["bus"] is None:
                url = "https://data.gov.hk"
                _FARE_CACHE["bus"] = requests.get(url, timeout=10).json().get("features", [])
            fares = sorted({
                str(f["properties"]["FULL_FARE"])
                for f in _FARE_CACHE["bus"]
                if str(f.get("properties", {}).get("ROUTE_NAMEE", "")).upper() == route
            })
            if fares:
                return f"運輸署官方 {route} 號巴士成人正價（視乎方向/分段）：${' / $'.join(fares)}"
    except Exception:
        pass
    return ""


from flask import Flask, request, jsonify, render_template_string
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

DISCORD_PUBLIC_KEY = os.environ.get("DISCORD_PUBLIC_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")
APP_PIN = os.environ.get("APP_PIN", "1234").strip()

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_STAGING = {}
CHAT_MEMORY = []

DEFAULT_PAYMENT_METHODS = [
    "八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"
]

SIMP_TO_TRAD = {
    "体脂率": "體脂率", "体脂": "體脂率", "内脏脂肪等级": "內臟脂肪等級", "内脏脂肪": "內臟脂肪等級",
    "基础代谢率": "基礎代謝率", "基础代谢": "基礎代謝率", "心脏指数": "心臟指數", "体水分": "體水分",
    "体年龄": "體年齡", "去脂体重": "去脂體重", "皮下脂肪率": "皮下脂肪率", "骨骼肌率": "骨骼肌率",
    "蛋白质": "蛋白質", "体重": "體重", "肌肉量": "肌肉量", "脂肪量": "脂肪量", "骨量": "骨量", "心率": "心率"
}

def to_trad_text(text):
    res = str(text).strip()
    for simp, trad in SIMP_TO_TRAD.items():
        res = res.replace(simp, trad)
    return res.replace("岁", "歲")

def col_val(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return "" if val is None else str(val).strip()

def normalize_date_str(val):
    s = str(val).strip()
    if not s:
        return ""
    if "T" in s and s.endswith("Z"):
        try:
            dt_utc = datetime.fromisoformat(s.replace("Z", "+00:00"))
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    s = str(val_str).replace(",", "")
    m = re.search(r"-?[\d.]+", s)
    return float(m.group()) if m else 0.0

def get_hk_now():
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    return datetime.now(hk_tz)

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=12)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                for key in ("values", "data", "rows", "result"):
                    if isinstance(data.get(key), list):
                        return sheet_name, data.get(key)
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_recent_3_days_history(history_data, now_hk):
    valid_dates = {
        now_hk.strftime("%Y-%m-%d"),
        (now_hk - timedelta(days=1)).strftime("%Y-%m-%d"),
        (now_hk - timedelta(days=2)).strftime("%Y-%m-%d"),
    }
    recent = {}
    for sheet, rows in history_data.items():
        kept = []
        for idx, r in enumerate(rows):
            if idx == 0 and not normalize_date_str(col_val(r, 0)):
                kept.append(r)
                continue
            d_str = normalize_date_str(col_val(r, 0))
            if d_str in valid_dates:
                kept.append(r)
        recent[sheet] = kept
    return recent

def compute_all_stats(history_data, current_date):
    current_month = current_date[:7]
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])
    acc_rows = history_data.get("accounting", [])
    skin_rows = history_data.get("skincare", [])

    # 1. intake
    today_p, today_fe, today_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(col_val(r, 0)) == current_date:
            today_foods.append(f"{col_val(r, 2)}({col_val(r, 4)})")
            today_p += parse_num(col_val(r, 4))
            today_fe += parse_num(col_val(r, 5))
            today_kcal += parse_num(col_val(r, 6))

    # 2. medical record
    weights = []
    today_med_items = []
    for r in med_rows:
        d = normalize_date_str(col_val(r, 0))
        item = to_trad_text(col_val(r, 2))
        val_str = col_val(r, 3)
        if d == current_date and item:
            today_med_items.append(f"{item}: {val_str}")
        if item == "體重":
            w = parse_num(val_str)
            if w > 0:
                weights.append((d, w))

    latest_w = weights[-1][1] if weights else None
    target_p = round(latest_w * 1.6, 1) if latest_w else 100.0
    rem_p = round(max(0.0, target_p - today_p), 1)

    # 3. accounting
    today_spend = 0.0
    month_spend = 0.0
    month_by_cat = {}
    daily_by_cat = {}
    daily_totals = {}
    inventory = {}
    used_methods = set(DEFAULT_PAYMENT_METHODS)

    for r in acc_rows:
        d = normalize_date_str(col_val(r, 0))
        if not d:
            continue
        cat = col_val(r, 1) or "其他"
        item = col_val(r, 2)
        amt = parse_num(col_val(r, 5))
        pm = col_val(r, 6)
        stock_delta = parse_num(col_val(r, 7))

        if pm and pm not in ("-", "未註明", "付款方式"):
            used_methods.add(pm)

        daily_totals[d] = round(daily_totals.get(d, 0.0) + amt, 1)
        if d not in daily_by_cat:
            daily_by_cat[d] = {}
        daily_by_cat[d][cat] = round(daily_by_cat[d].get(cat, 0.0) + amt, 1)

        if d == current_date:
            today_spend += amt
        if d.startswith(current_month):
            month_spend += amt
            month_by_cat[cat] = round(month_by_cat.get(cat, 0.0) + amt, 1)

        if item and stock_delta != 0:
            inventory[item] = round(inventory.get(item, 0.0) + stock_delta, 1)

    # 4. skincare
    today_skin = []
    month_skin_dates = set()
    for r in skin_rows:
        d = normalize_date_str(col_val(r, 0))
        if not d:
            continue
        if d == current_date:
            today_skin.append(f"{col_val(r, 1)}: {col_val(r, 2)}")
        if d.startswith(current_month):
            month_skin_dates.add(d)

    return {
        "current_date": current_date,
        "today_foods": today_foods,
        "today_p": round(today_p, 1),
        "today_fe": round(today_fe, 1),
        "today_kcal": round(today_kcal, 1),
        "latest_w": latest_w,
        "target_p": target_p,
        "rem_p": rem_p,
        "today_med_items": today_med_items,
        "today_spend": round(today_spend, 1),
        "month_spend": round(month_spend, 1),
        "month_by_cat": month_by_cat,
        "daily_totals": daily_totals,
        "daily_by_cat": daily_by_cat,
        "inventory": inventory,
        "payment_methods": sorted(list(used_methods)),
        "today_skin": today_skin,
        "month_skin_days": len(month_skin_dates)
    }

def try_direct_date_spend_query(user_text, stats, now_hk):
    t = user_text.strip()
    if any(k in t for k in ["買咗", "買了", "食咗", "吃了", "搭", "坐", "畀咗", "付了", "用咗八達通", "用red", "用tb"]):
        if "?" not in t and "？" not in t and "幾多" not in t and "多少" not in t and "總" not in t:
            return None

    spend_keywords = ["消費", "開支", "用咗幾多", "用了多少", "洗咗幾多", "花了多少", "總額", "食咗幾多錢", "吃了多少錢"]
    if not any(k in t for k in spend_keywords):
        return None

    target_date = None
    if "今日" in t or "今天" in t:
        target_date = now_hk.strftime("%Y-%m-%d")
    elif "尋日" in t or "昨日" in t or "昨天" in t:
        target_date = (now_hk - timedelta(days=1)).strftime("%Y-%m-%d")
    elif "前日" in t or "前天" in t:
        target_date = (now_hk - timedelta(days=2)).strftime("%Y-%m-%d")
    else:
        m = re.search(r"(?:(\d{4})[-/年])?(\d{1,2})[-/月](\d{1,2})日?", t)
        if m:
            yr = int(m.group(1)) if m.group(1) else now_hk.year
            mo = int(m.group(2))
            dy = int(m.group(3))
            target_date = f"{yr:04d}-{mo:02d}-{dy:02d}"

    if not target_date:
        return None

    cat_map = stats["daily_by_cat"].get(target_date, {})
    total = stats["daily_totals"].get(target_date, 0.0)

    if any(k in t for k in ["食咗幾多錢", "吃了多少錢", "飲食開支", "食飯錢"]):
        food_amt = cat_map.get("食", 0.0)
        return f"📅 {target_date} 飲食（食）開支：${food_amt:g}"

    if not cat_map:
        return f"📅 {target_date} 暫無消費紀錄（總消費：$0）。"

    lines = [f"📅 {target_date} 消費分類明細："]
    for cat, val in cat_map.items():
        lines.append(f"• {cat}：${val:g}")
    lines.append(f"💰 總消費：${total:g}")
    return "\n".join(lines)

def normalize_payment_method(raw_pm, allowed_list):
    s = str(raw_pm).strip()
    if not s or s in ("-", "未註明"):
        return s
    low = s.lower().replace(" ", "")
    mapping = {
        "八達通": "八達通", "octopus": "八達通",
        "現金": "現金", "cash": "現金",
        "earnmore": "Earn more",
        "boc0012": "BOC 0012", "0012": "BOC 0012", "boc": "BOC 0012",
        "easy": "Easy",
        "red": "Red",
        "clear": "Clear",
        "tb": "TB", "taobao": "TB", "淘寶": "TB"
    }
    if low in mapping:
        return mapping[low]
    for item in allowed_list:
        if item.lower().replace(" ", "") == low:
            return item
    return s

def normalize_writes_data(writes, allowed_pm):
    for job in writes:
        sheet = job.get("sheet")
        new_rows = []
        for r in job.get("rows", []):
            row_list = list(r)
            if sheet == "medical record" and len(row_list) >= 4:
                row_list[0] = normalize_date_str(row_list[0])
                row_list[1] = to_trad_text(row_list[1])
                row_list[2] = to_trad_text(row_list[2])
                row_list[3] = to_trad_text(row_list[3])
            elif sheet == "accounting" and len(row_list) >= 8:
                row_list[0] = normalize_date_str(row_list[0])
                row_list[6] = normalize_payment_method(row_list[6], allowed_pm)
            elif sheet in ("intake", "skincare") and len(row_list) >= 1:
                row_list[0] = normalize_date_str(row_list[0])
            new_rows.append(row_list)
        job["rows"] = new_rows
    return writes

def format_preview_message(writes):
    lines = ["📋 預覽確認（回覆 ok 入表 / 取消）："]
    for job in writes:
        sheet = job.get("sheet", "")
        for r in job.get("rows", []):
            if sheet == "intake":
                lines.append(f"• [飲食] {col_val(r,0)} {col_val(r,1)} | {col_val(r,2)} ({col_val(r,3)}) | 蛋白 {col_val(r,4)} / 鐵 {col_val(r,5)} / {col_val(r,6)}")
            elif sheet == "medical record":
                lines.append(f"• [身體] {col_val(r,0)} | {col_val(r,1)} | {col_val(r,2)}: {col_val(r,3)}")
            elif sheet == "accounting":
                lines.append(f"• [記帳] {col_val(r,0)} | {col_val(r,1)} | {col_val(r,2)} x{col_val(r,3)} | 單價 {col_val(r,4)} / 總額 ${col_val(r,5)} | {col_val(r,6)} | 庫存 {col_val(r,7)}")
            elif sheet == "skincare":
                lines.append(f"• [護膚] {col_val(r,0)} ({col_val(r,1)}) | {col_val(r,2)} | 儀器: {col_val(r,3)} | 膚況: {col_val(r,4)}")
    return "\n".join(lines)

def write_to_sheet(sheet_name, rows):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()
            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
                for r in latest_values:
                    d_norm = normalize_date_str(col_val(r, 0))
                    if d_norm:
                        key = f"{d_norm}|{to_trad_text(col_val(r, 1))}|{to_trad_text(col_val(r, 2))}"
                        seen_keys.add(key)

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d_norm = normalize_date_str(col_val(row, 0))
                    trad_cat = to_trad_text(col_val(row, 1))
                    trad_item = to_trad_text(col_val(row, 2))
                    trad_val = to_trad_text(col_val(row, 3))
                    key = f"{d_norm}|{trad_cat}|{trad_item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d_norm, trad_cat, trad_item, trad_val])
                else:
                    clean_rows.append(row)

            if not clean_rows:
                return True
            payload = {"action": "append", "sheet": sheet_name, "rows": clean_rows}
            res = requests.post(GAS_WEBAPP_URL, json=payload, timeout=15)
            return res.status_code == 200
        except Exception as e:
            print(f"寫入 {sheet_name} 失敗: {e}")
            return False

def extract_json_safely(raw_text):
    if not raw_text:
        raise Exception("模型回傳空白內容")
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end + 1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_active_gemini_models():
    if not GEMINI_API_KEY:
        return []
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        res = requests.get(url, timeout=8)
        if res.status_code == 200:
            models = res.json().get("models", [])
            valid = []
            for m in models:
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" not in methods:
                    continue
                if any(old in name for old in ["1.0", "1.5", "2.0", "2.5-flash-lite", "2.5-pro", "vision", "embedding", "aqa"]):
                    continue
                valid.append(name)
            flash_models = [n for n in valid if "flash" in n]
            other_models = [n for n in valid if "flash" not in n]
            ordered = flash_models + other_models
            if ordered:
                return ordered[:4]
    except Exception as e:
        print(f"查詢 Gemini 模型清單失敗: {e}")
    return ["models/gemini-flash-latest", "models/gemini-pro-latest"]

def call_gemini_raw(prompt_text, image_data_list=None, json_mode=True):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    parts = [{"text": prompt_text}]
    if image_data_list:
        for mime, b64 in image_data_list:
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    gen_config = {"temperature": 0.2 if json_mode else 0.7}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"

    candidates = get_active_gemini_models()
    last_err = ""
    for model_path in candidates:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            try:
                res = requests.post(
                    endpoint,
                    json={"contents": [{"parts": parts}], "generationConfig": gen_config},
                    timeout=30
                )
                if res.status_code == 200:
                    data = res.json()
                    cands = data.get("candidates", [])
                    if cands:
                        part_list = cands[0].get("content", {}).get("parts", [])
                        text_out = "".join(p.get("text", "") for p in part_list).strip()
                        if text_out:
                            return text_out
                last_err = f"({res.status_code}) {res.text[:160]}"
                if res.status_code in (429, 503):
                    time.sleep(1.5)
                    continue
                break
            except Exception as ex:
                last_err = str(ex)
                break
    raise Exception(f"Gemini 暫時繁忙: {last_err}")

def call_groq_raw(system_msg, user_msg, image_data_list=None, json_mode=True):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    base_url = "https://api.groq.com/openai/v1"

    try:
        models_res = requests.get(base_url + "/models", headers=headers, timeout=8)
        avail_ids = [
            m["id"] for m in models_res.json().get("data", [])
            if not any(bad in m["id"] for bad in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
        ]
    except Exception:
        avail_ids = ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct"]

    if image_data_list:
        user_content = [{"type": "text", "text": user_msg}]
        for mime, b64 in image_data_list:
            user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        vision_first = [m for m in avail_ids if any(k in m for k in ["scout", "maverick", "vision", "llama-4", "vl"])]
        candidates = vision_first[:3]
    else:
        fast_first = [m for m in avail_ids if any(k in m for k in ["70b", "maverick", "scout", "8b"])]
        candidates = (fast_first + [m for m in avail_ids if m not in fast_first])[:3]
        user_content = user_msg

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1 if json_mode else 0.7,
            "max_tokens": 2048
        }
        if json_mode and not image_data_list:
            payload["response_format"] = {"type": "json_object"}
        try:
            res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=28)
            if res.status_code == 200:
                choices = res.json().get("choices", [])
                if choices:
                    content = choices[0].get("message", {}).get("content", "").strip()
                    if content:
                        return content
            last_err = f"({res.status_code}) {res.text[:160]}"
        except Exception as ex:
            last_err = str(ex)
    raise Exception(f"Groq 暫時繁忙: {last_err}")

RECORD_SYSTEM_PROMPT = """
你係「私人生活總管」嘅【精準資料錄入與分類引擎】。
【嚴格規則】
1. 絕對唔准講任何開場白、點評、分析或廢話！
2. 判斷用戶意圖：
   - 如果用戶只係問問題、傾計、查數據或閒聊（唔包含新食物、新開支、新體重或新護膚記錄），必須回傳：{"mode": "chat"}
   - 如果用戶要記錄新資料（或上傳了食物/體重/收據/護膚圖片），必須嚴格輸出 JSON：
     {
       "mode": "record",
       "missing_fields": ["若必填資料漏空則列出缺漏項目名稱，齊料則為空陣列 []"],
       "reply": "若漏空則極簡提醒缺邊項（例如：⚠️ 請補充：總金額、付款方式）；若齊料則留空字串",
       "writes": [
         {"sheet": "intake 或 medical record 或 accounting 或 skincare", "rows": [["欄1", "欄2", "..."]]}
       ]
     }

【4 大分頁必填與自動補全規則】
1. intake（7 欄）：日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 只要用戶講出食物或飲品名，AI 必須自動估算標準份量、蛋白質(如 25g)、鐵質(如 2.1mg)、熱量(如 450kcal)，missing_fields 必須為 []，絕不反問營養素！
2. medical record（4 欄）：日期 | 類別 | 項目 | 數值
   - 類別填「磅重」或「驗血」；項目與數值必須全部轉為繁體中文；同一張圖相同項目只輸出一次。
3. accounting（8 欄）：日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 消費類別嚴格為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理。
   - 若無提供「總金額」或「付款方式」，必須列入 missing_fields 並先提醒補充（付款方式與金額均為必填，漏空必先提醒！香港地鐵車資若無寫金額可按成人八達通車費自動填寫，但付款方式仍須檢查）。
   - 出/入庫：囤積品買入填 +數量；開新/用完填 -數量；即時消費填 0。
4. skincare（5 欄）：日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 必須有「早」或「晚」及「使用產品」，漏空則列入 missing_fields。

【跨分頁連動】
- 買食材/Supplement/護膚品並附金額時，同步寫入對應分頁及 accounting（出/入庫填 +數量）。
"""

def process_user_request(user_id, user_text, image_data_list=None):
    global CHAT_MEMORY
    now_hk = get_hk_now()
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")
    t_clean = user_text.strip()
    t_low = t_clean.lower()

    # 1. 處理暫存預覽確認或取消
    if user_id in PENDING_STAGING:
        if t_low in ("ok", "yes", "y", "確認", "确定", "入表", "好", "對", "啱"):
            writes = PENDING_STAGING.pop(user_id)
            ok_all = True
            for job in writes:
                if not write_to_sheet(job["sheet"], job["rows"]):
                    ok_all = False
            if ok_all:
                return "✅ 已正式寫入 Google Sheets！"
            return "⚠️ 寫入 Google Sheets 時發生連線異常，請稍後再試。"
        elif t_low in ("cancel", "no", "n", "取消", "唔好", "算了", "放棄"):
            PENDING_STAGING.pop(user_id)
            return "🗑️ 已取消該筆預覽紀錄。"

    history_data = read_all_sheets()
    stats = compute_all_stats(history_data, current_date)

    # 2. 優先處理指定日期消費分類查詢（Python 硬算，絕不漏數、只列分類明細）
    if not image_data_list and t_clean:
        direct_spend = try_direct_date_spend_query(t_clean, stats, now_hk)
        if direct_spend:
            return direct_spend

    recent_3d = get_recent_3_days_history(history_data, now_hk)

    # 3. 判斷錄入 vs 傾計
    record_prompt = f"""
【系統真實香港時間】{current_date} {current_time}
【可用付款方式清單】{json.dumps(stats["payment_methods"], ensure_ascii=False)}
【最近 3 日歷史紀錄參考】{json.dumps(recent_3d, ensure_ascii=False)}
【用戶訊息】{t_clean if t_clean else "（用戶上傳了圖片，請識別並整理為表格紀錄）"}
"""
    parsed = None
    try:
        if image_data_list and GEMINI_API_KEY:
            raw_json = call_gemini_raw(RECORD_SYSTEM_PROMPT + "\n" + record_prompt, image_data_list, json_mode=True)
        else:
            raw_json = call_groq_raw(RECORD_SYSTEM_PROMPT, record_prompt, image_data_list, json_mode=True)
        parsed = extract_json_safely(raw_json)
    except Exception as e1:
        try:
            if GEMINI_API_KEY:
                raw_json = call_gemini_raw(RECORD_SYSTEM_PROMPT + "\n" + record_prompt, image_data_list, json_mode=True)
                parsed = extract_json_safely(raw_json)
            else:
                raise e1
        except Exception as e2:
            if image_data_list:
                return f"⚠️ 圖片識別暫時繁忙：{str(e2)}"
            parsed = {"mode": "chat"}

    # 4. 錄入模式（漏空提醒 ➔ 齊料預覽確認）
    if parsed and parsed.get("mode") == "record":
        missing = parsed.get("missing_fields", [])
        if missing:
            msg = parsed.get("reply", "").strip()
            return msg if msg else f"⚠️ 請補充以下資料先可以入表：{', '.join(missing)}"

        writes = parsed.get("writes", [])
        if writes:
            writes = normalize_writes_data(writes, stats["payment_methods"])
            PENDING_STAGING[user_id] = writes
            return format_preview_message(writes)

    # 5. 傾計／查詢模式（優先使用 Gemini 自然地道廣東話回覆，失敗則無縫 fallback 去 Groq）
    chat_sys = f"""
你係我嘅貼身生活總管兼聰明拍檔，用自然、地道、親切精準嘅香港廣東話同我傾計同解答問題。
【重要規則】
1. 唔好講空洞廢話（例如只覆「完成」），要直接針對問題畀出有用、具體嘅答案或建議。
2. 回答消費統計時，除非我特別問逐件明細，否則一律只列「消費類別小計」同「總消費」，唔好列逐件細項。
3. 所有數字必須嚴格根據以下【Python 精準背景統計】同【最近 3 日紀錄】，絕不可自己亂作數字！

【系統真實香港時間】{current_date} {current_time}
【Python 精準背景統計（全表硬算）】
- 今日飲食累計：蛋白質 {stats["today_p"]}g / 目標 {stats["target_p"]}g（尚差 {stats["rem_p"]}g），鐵質 {stats["today_fe"]}mg，熱量 {stats["today_kcal"]}kcal；今日已食：{", ".join(stats["today_foods"]) if stats["today_foods"] else "暫無"}
- 最新體重：{stats["latest_w"]}kg；今日身體指標：{", ".join(stats["today_med_items"]) if stats["today_med_items"] else "暫無"}
- 今日總開支：${stats["today_spend"]:g}；本月累計總開支：${stats["month_spend"]:g}；本月分類開支：{json.dumps(stats["month_by_cat"], ensure_ascii=False)}
- 每日開支總額表：{json.dumps(stats["daily_totals"], ensure_ascii=False)}
- 每日分類開支表：{json.dumps(stats["daily_by_cat"], ensure_ascii=False)}
- 現有物品庫存結餘：{json.dumps(stats["inventory"], ensure_ascii=False)}
- 今日護膚：{", ".join(stats["today_skin"]) if stats["today_skin"] else "暫無"}（本月累計護膚 {stats["month_skin_days"]} 日）

【最近 3 日詳細紀錄】
{json.dumps(recent_3d, ensure_ascii=False)}
"""
    mem_str = "\n".join(CHAT_MEMORY[-6:])
    full_chat_prompt = f"{chat_sys}\n\n【近期對話】\n{mem_str}\n\n用戶：{t_clean}\n助理："

    reply_text = ""
    try:
        if GEMINI_API_KEY:
            reply_text = call_gemini_raw(full_chat_prompt, image_data_list=None, json_mode=False)
        else:
            reply_text = call_groq_raw(chat_sys, t_clean, image_data_list=None, json_mode=False)
    except Exception:
        try:
            reply_text = call_groq_raw(chat_sys, t_clean, image_data_list=None, json_mode=False)
        except Exception as ex_final:
            return f"⚠️ 系統暫時繁忙，請稍後再試（{str(ex_final)[:80]}）"

    reply_text = reply_text.strip()
    if not reply_text or reply_text in ("完成", "完成。", "OK", "ok"):
        reply_text = "收到！請問你想查詢邊一日嘅開支、飲食定庫存數據？"

    CHAT_MEMORY.append(f"用戶：{t_clean}")
    CHAT_MEMORY.append(f"助理：{reply_text}")
    if len(CHAT_MEMORY) > 12:
        CHAT_MEMORY = CHAT_MEMORY[-12:]

    return reply_text

WEB_APP_HTML = """<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>私人生活總管</title>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { background: #0f172a; color: #f8fafc; height: 100dvh; display: flex; flex-direction: column; }
  #login-screen { display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100%; padding: 24px; }
  #login-screen h2 { margin-bottom: 16px; font-size: 22px; }
  #pin-input { padding: 14px; font-size: 20px; text-align: center; border-radius: 12px; border: 1px solid #334155; background: #1e293b; color: #fff; width: 200px; margin-bottom: 14px; letter-spacing: 6px; }
  #login-btn { padding: 12px 32px; font-size: 16px; border-radius: 12px; border: none; background: #3b82f6; color: #fff; font-weight: 600; cursor: pointer; }
  #app-screen { display: none; flex-direction: column; height: 100%; }
  .dashboard { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding: 12px; background: #1e293b; border-bottom: 1px solid #334155; }
  .card { background: #0f172a; padding: 10px 8px; border-radius: 10px; text-align: center; border: 1px solid #334155; }
  .card-title { font-size: 11px; color: #94a3b8; margin-bottom: 4px; }
  .card-val { font-size: 16px; font-weight: 700; color: #38bdf8; }
  #chat-box { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 14px; border-radius: 16px; font-size: 15px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #2563eb; color: #fff; border-bottom-right-radius: 4px; }
  .msg.bot { align-self: flex-start; background: #1e293b; color: #f1f5f9; border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 6px; padding: 8px 12px; overflow-x: auto; background: #0f172a; border-top: 1px solid #1e293b; }
  .q-btn { white-space: nowrap; padding: 6px 12px; border-radius: 16px; border: 1px solid #334155; background: #1e293b; color: #e2e8f0; font-size: 13px; cursor: pointer; }
  .input-bar { display: flex; align-items: center; gap: 8px; padding: 10px 12px; background: #1e293b; border-top: 1px solid #334155; }
  #msg-input { flex: 1; padding: 10px 14px; border-radius: 20px; border: 1px solid #334155; background: #0f172a; color: #fff; font-size: 15px; outline: none; }
  .icon-btn { background: #334155; border: none; color: #fff; width: 40px; height: 40px; border-radius: 50%; font-size: 18px; cursor: pointer; display: flex; align-items: center; justify-content: center; }
  #send-btn { background: #2563eb; }
  #img-preview { font-size: 12px; color: #38bdf8; padding: 0 14px 6px; display: none; }
</style>
</head>
<body>
<div id="login-screen">
  <h2>🔐 私人生活總管</h2>
  <input type="password" id="pin-input" placeholder="PIN" inputmode="numeric">
  <button id="login-btn" onclick="doLogin()">登入</button>
</div>

<div id="app-screen">
  <div class="dashboard">
    <div class="card"><div class="card-title">尚差蛋白質</div><div class="card-val" id="d-pro">-- g</div></div>
    <div class="card"><div class="card-title">今日開支</div><div class="card-val" id="d-today">$--</div></div>
    <div class="card"><div class="card-title">本月開支</div><div class="card-val" id="d-month">$--</div></div>
  </div>
  <div id="chat-box">
    <div class="msg bot">👋 嗨！直接打字記帳、記錄飲食/護膚，或者按 📷 上傳相片（最多3張）都得！</div>
  </div>
  <div id="img-preview"></div>
  <div class="quick-bar">
    <button class="q-btn" onclick="sendQuick('ok')">✅ ok 確認入表</button>
    <button class="q-btn" onclick="sendQuick('取消')">🗑️ 取消</button>
    <button class="q-btn" onclick="sendQuick('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button>
    <button class="q-btn" onclick="sendQuick('我仲剩返幾多庫存？')">📦 查庫存</button>
  </div>
  <div class="input-bar">
    <input type="file" id="file-input" accept="image/*" multiple style="display:none" onchange="handleFiles(this.files)">
    <button class="icon-btn" onclick="document.getElementById('file-input').click()">📷</button>
    <input type="text" id="msg-input" placeholder="輸入紀錄或問題..." onkeydown="if(event.key==='Enter') sendMsg()">
    <button class="icon-btn" id="send-btn" onclick="sendMsg()">➤</button>
  </div>
</div>

<script>
let savedPin = localStorage.getItem("butler_pin") || "";
let selectedImages = [];

if (savedPin) { verifyAndBoot(savedPin); }

function doLogin() {
  const pin = document.getElementById("pin-input").value.trim();
  if (!pin) return;
  verifyAndBoot(pin);
}

async function verifyAndBoot(pin) {
  try {
    const res = await fetch("/api/dashboard", { headers: { "X-App-Pin": pin } });
    if (res.status === 200) {
      savedPin = pin;
      localStorage.setItem("butler_pin", pin);
      document.getElementById("login-screen").style.display = "none";
      document.getElementById("app-screen").style.display = "flex";
      const data = await res.json();
      updateCards(data);
    } else {
      localStorage.removeItem("butler_pin");
      alert("PIN 密碼錯誤");
    }
  } catch (e) { alert("連線失敗"); }
}

function updateCards(d) {
  document.getElementById("d-pro").innerText = (d.rem_p ?? "--") + " g";
  document.getElementById("d-today").innerText = "$" + (d.today_spend ?? "--");
  document.getElementById("d-month").innerText = "$" + (d.month_spend ?? "--");
}

async function refreshDashboard() {
  const res = await fetch("/api/dashboard", { headers: { "X-App-Pin": savedPin } });
  if (res.status === 200) updateCards(await res.json());
}

function handleFiles(files) {
  selectedImages = [];
  const list = Array.from(files).slice(0, 3);
  if (!list.length) return;
  const prev = document.getElementById("img-preview");
  prev.style.display = "block";
  prev.innerText = `已選取 ${list.length} 張相片準備發送`;
  list.forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      const parts = e.target.result.split(",");
      const mime = parts[0].match(/:(.*?);/)[1];
      selectedImages.push({ mime: mime, b64: parts[1] });
    };
    reader.readAsDataURL(file);
  });
}

function appendMsg(text, who) {
  const box = document.getElementById("chat-box");
  const div = document.createElement("div");
  div.className = "msg " + who;
  div.innerText = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return div;
}

function sendQuick(txt) {
  document.getElementById("msg-input").value = txt;
  sendMsg();
}

async function sendMsg() {
  const inp = document.getElementById("msg-input");
  const text = inp.value.trim();
  if (!text && !selectedImages.length) return;

  appendMsg(text || `[傳送了 ${selectedImages.length} 張相片]`, "user");
  inp.value = "";
  const imgsToSend = [...selectedImages];
  selectedImages = [];
  document.getElementById("file-input").value = "";
  document.getElementById("img-preview").style.display = "none";

  const loadingDiv = appendMsg("⏳ 處理中...", "bot");
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Pin": savedPin },
      body: JSON.stringify({ text: text, images: imgsToSend })
    });
    const data = await res.json();
    loadingDiv.innerText = data.reply || "⚠️ 無回應";
    refreshDashboard();
  } catch (e) {
    loadingDiv.innerText = "⚠️ 網路連線超時，請再試一次。";
  }
}
</script>
</body>
</html>
"""

@app.route("/")
def home():
    return "Personal Butler API is Online!", 200

@app.route("/app")
def web_app():
    return render_template_string(WEB_APP_HTML)

@app.route("/api/dashboard")
def api_dashboard():
    pin = request.headers.get("X-App-Pin", "")
    if pin != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    now_hk = get_hk_now()
    history_data = read_all_sheets()
    stats = compute_all_stats(history_data, now_hk.strftime("%Y-%m-%d"))
    return jsonify({
        "rem_p": stats["rem_p"],
        "today_spend": stats["today_spend"],
        "month_spend": stats["month_spend"]
    })

@app.route("/api/chat", methods=["POST"])
def api_chat():
    pin = request.headers.get("X-App-Pin", "")
    if pin != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    text = str(body.get("text", "")).strip()
    imgs = body.get("images", [])
    image_data_list = [(im.get("mime", "image/jpeg"), im.get("b64", "")) for im in imgs if im.get("b64")]
    reply = process_user_request("webapp_owner", text, image_data_list)
    return jsonify({"reply": reply})

def handle_discord_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
    user_id = str(interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "discord_user")

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    image_data_list = []

    for opt in options:
        name = opt.get("name")
        if name == "text":
            user_text = str(opt.get("value", "")).strip()
        elif name in ("image", "image2", "image3"):
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            url = att_info.get("url")
            if url:
                try:
                    img_res = requests.get(url, timeout=15)
                    mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                    b64 = base64.b64encode(img_res.content).decode("utf-8")
                    image_data_list.append((mime, b64))
                except Exception as e:
                    print(f"下載圖片失敗: {e}")

    try:
        reply_text = process_user_request(user_id, user_text, image_data_list)
        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply_text)[:1950]})
    except Exception as e:
        traceback.print_exc()
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

@app.route("/setup")
def setup_commands():
    app_id = os.environ.get("DISCORD_APP_ID")
    bot_token = os.environ.get("DISCORD_TOKEN")
    if not app_id or not bot_token:
        return "Missing DISCORD_APP_ID or DISCORD_TOKEN", 400

    url = f"https://discord.com/api/v10/applications/{app_id}/commands"
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}

    commands_list = [
        {
            "name": "t",
            "description": "輸入文字記錄或查詢",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（最多3張）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第1張相片", "type": 11, "required": True},
                {"name": "image2", "description": "第2張相片（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第3張相片（可選）", "type": 11, "required": False},
                {"name": "text", "description": "補充說明（可選）", "type": 3, "required": False}
            ]
        }
    ]
    res = requests.put(url, headers=headers, json=commands_list)
    return jsonify({"status": res.status_code, "discord_response": res.json()})

@app.route("/interactions", methods=["POST"])
def interactions():
    signature = request.headers.get("X-Signature-Ed25519")
    timestamp = request.headers.get("X-Signature-Timestamp")
    body = request.data.decode("utf-8")

    if not signature or not timestamp or not DISCORD_PUBLIC_KEY:
        return "Invalid request", 401

    try:
        verify_key = VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY))
        verify_key.verify(f"{timestamp}{body}".encode(), bytes.fromhex(signature))
    except BadSignatureError:
        return "Invalid signature", 401

    data = request.json
    if data.get("type") == 1:
        return jsonify({"type": 1})

    if data.get("type") == 2:
        threading.Thread(target=handle_discord_bg, args=(data,), daemon=True).start()
        return jsonify({"type": 5})

    return jsonify({"type": 1})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
