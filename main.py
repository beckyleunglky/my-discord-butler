import os
import re
import json
import time
import base64
import threading
from itertools import islice
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytz
import requests
from flask import Flask, request, jsonify
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

DISCORD_PUBLIC_KEY = os.environ.get("DISCORD_PUBLIC_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_RECORDS = {}
CHAT_HISTORY = {}

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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

def normalize_date_str(val):
    s = str(val).strip()
    if "T" in s and s.endswith("Z"):
        try:
            dt_utc = datetime.fromisoformat(s.replace("Z", "+00:00"))
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    it = islice(row, idx, idx + 1)
    return next(it, default)

def fetch_single_sheet(sheet_name, full=True):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                values = data
            elif isinstance(data, dict):
                values = data.get("values") or data.get("data") or []
            else:
                values = []
            if not full and len(values) > 41:
                header = next(iter(values), [])
                tail = list(islice(values, len(values) - 40, None))
                values = [header] + tail
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(lambda s: fetch_single_sheet(s, full=True), sheets)
    return dict(results)

def get_dynamic_payment_methods(accounting_rows):
    methods = list(PAYMENT_METHODS)
    for r in accounting_rows:
        pm = str(get_col(r, 6, "")).strip()
        if pm and pm not in ["付款方式", "-", "未註明"] and pm not in methods:
            methods.append(pm)
    return methods

def build_full_analytics(history_data, current_date):
    current_month = current_date[:7]

    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(get_col(r, 0)) == current_date:
            food_name = str(get_col(r, 2, "")).strip()
            portion = str(get_col(r, 3, "")).strip()
            today_foods.append(f"{food_name}({portion})")
            total_p += parse_num(get_col(r, 4, 0))
            total_fe += parse_num(get_col(r, 5, 0))
            total_kcal += parse_num(get_col(r, 6, 0))

    med_rows = history_data.get("medical record", [])
    weights = []
    today_med_items = []
    for r in med_rows:
        d_str = normalize_date_str(get_col(r, 0))
        item = to_trad_text(get_col(r, 2, ""))
        val = to_trad_text(get_col(r, 3, ""))
        if d_str == current_date and item:
            today_med_items.append(f"{item}:{val}")
        if item == "體重":
            w = parse_num(val)
            if w > 0:
                weights.append((d_str, w))

    latest_weight = weights[-1][1] if weights else None
    prev_weight = weights[-2][1] if len(weights) >= 2 else None
    weight_diff = round(latest_weight - prev_weight, 2) if (latest_weight and prev_weight) else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    acc_rows = history_data.get("accounting", [])
    today_spend, month_spend = 0.0, 0.0
    cat_spend = {}
    pay_spend = {}
    inventory = {}

    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = str(get_col(r, 1, "")).strip()
        item = str(get_col(r, 2, "")).strip()
        amt = parse_num(get_col(r, 5, 0))
        pm = str(get_col(r, 6, "")).strip()
        stock_delta = parse_num(get_col(r, 7, 0))

        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            if cat:
                cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 2)
            if pm and pm != "-":
                pay_spend[pm] = round(pay_spend.get(pm, 0.0) + amt, 2)
        if item and stock_delta != 0:
            inventory[item] = round(inventory.get(item, 0.0) + stock_delta, 2)

    skin_rows = history_data.get("skincare", [])
    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        tod = str(get_col(r, 1, "")).strip()
        prods = str(get_col(r, 2, "")).strip()
        if d_str == current_date:
            today_skin.append(f"{tod}:{prods}")
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "intake_stats": {
            "今日食物": today_foods,
            "已攝取蛋白質_g": round(total_p, 1),
            "已攝取鐵質_mg": round(total_fe, 1),
            "已攝取熱量_kcal": round(total_kcal, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1)
        },
        "medical_stats": {
            "最新體重_kg": latest_weight,
            "上次體重_kg": prev_weight,
            "體重變化_kg": weight_diff,
            "今日已錄指標": today_med_items
        },
        "accounting_stats": {
            "今日開支": round(today_spend, 2),
            "本月開支": round(month_spend, 2),
            "本月各類別開支": cat_spend,
            "本月各付款方式開支": pay_spend,
            "現有庫存結餘": {k: v for k, v in inventory.items() if v != 0}
        },
        "skincare_stats": {
            "今日護膚": today_skin,
            "本月護膚天數": len(month_skin_days)
        }
    }

def format_indexed_history(history_data):
    indexed = {}
    for sheet_name, rows in history_data.items():
        total = len(rows)
        start_idx = max(0, total - 35)
        items = []
        for idx in range(start_idx, total):
            row_num = idx + 1
            r = rows[idx]
            if row_num == 1 and not re.match(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}", str(get_col(r, 0)).strip()):
                continue
            cleaned_r = [normalize_date_str(c) if i == 0 else str(c) for i, c in enumerate(r)]
            items.append({"row_index": row_num, "values": cleaned_r})
        indexed[sheet_name] = items
    return indexed

def execute_sheet_operations(operations):
    with WRITE_LOCK:
        try:
            for op in operations:
                action = op.get("action", "append")
                sheet_name = op.get("sheet")
                if not sheet_name:
                    continue

                if action == "append":
                    rows = op.get("rows", [])
                    clean_rows = []
                    seen_keys = set()
                    if sheet_name == "medical record":
                        _, latest_values = fetch_single_sheet("medical record", full=True)
                        for r in latest_values:
                            d_norm = normalize_date_str(get_col(r, 0))
                            if re.match(r"^\d{4}-\d{2}-\d{2}$", d_norm):
                                key = f"{d_norm}|{to_trad_text(get_col(r, 1))}|{to_trad_text(get_col(r, 2))}"
                                seen_keys.add(key)

                    for row in rows:
                        if sheet_name == "medical record" and len(row) >= 4:
                            d_norm = normalize_date_str(get_col(row, 0))
                            trad_cat = to_trad_text(get_col(row, 1))
                            trad_item = to_trad_text(get_col(row, 2))
                            trad_val = to_trad_text(get_col(row, 3))
                            key = f"{d_norm}|{trad_cat}|{trad_item}"
                            if key in seen_keys:
                                continue
                            seen_keys.add(key)
                            clean_rows.append([d_norm, trad_cat, trad_item, trad_val])
                        else:
                            clean_rows.append(row)

                    if clean_rows:
                        payload = {"action": "append", "sheet": sheet_name, "rows": clean_rows}
                        res = requests.post(GAS_WEBAPP_URL, json=payload, timeout=15)
                        if res.status_code != 200:
                            return False

                elif action == "update":
                    row_index = op.get("row_index")
                    new_row = op.get("row", [])
                    if row_index and new_row:
                        payload = {"action": "update", "sheet": sheet_name, "row_index": int(row_index), "row": new_row}
                        res = requests.post(GAS_WEBAPP_URL, json=payload, timeout=15)
                        if res.status_code != 200:
                            return False

                elif action == "delete":
                    row_index = op.get("row_index")
                    if row_index:
                        payload = {"action": "delete", "sheet": sheet_name, "row_index": int(row_index)}
                        res = requests.post(GAS_WEBAPP_URL, json=payload, timeout=15)
                        if res.status_code != 200:
                            return False
            return True
        except Exception as e:
            print(f"操作試算表失敗: {e}")
            return False

def get_record_system_prompt(payment_methods_list):
    pm_str = "、".join(payment_methods_list)
    return f"""
你係我嘅「私人生活總管（數據錄入與修改專員）」。
【說話風格（極度嚴格）】
極度精簡、直接了當，嚴禁講任何開場白（如「你好」、「好的」）、結尾廢話（如「請隨時告訴我」）或任何營養／理財點評！只報缺漏提醒、預覽清單或確認結果！

【核心鐵律 1：漏空必填資料先提醒，絕不盲目入表】
收到用戶新增紀錄時，必須先檢查該分頁所有必填欄位是否齊全（不可自己亂猜金額或付款方式）：
- intake（7 欄）：日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量（食物名稱與大概份量齊全即可估算營養素；若連食咗乜都唔清楚則追問）。
- medical record（4 欄）：日期 | 類別（磅重/驗血） | 項目 | 數值（缺項目或數值必須追問）。
- accounting（8 欄）：日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
  * 消費類別必須為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（洗面乳、護膚品、個人日用品歸「個人護理」）。
  * 付款方式必須為以下之一：{pm_str}（支持簡稱匹配，如 0012 -> BOC 0012，tb -> TB；若是「純出庫 / 用完 / 開新產品」則付款方式填 "-" 且金額填 0）。
  * 若為消費買嘢但漏咗「總金額」或「付款方式」，必須設 "status": "missing_info"，喺 "reply" 直接指出漏咗邊一項請用戶補充！
  * 出/入庫 填帶正負號純數字：買入可囤積物品填 +數量（如 +3）；開新/用完填 -數量（如 -1）；即時消費無庫存填 0。
- skincare（5 欄）：日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
  * 若漏咗「早/晚」或「使用產品」，必須設 "status": "missing_info" 追問（儀器與皮膚狀況無提及可預設「無」與「-」）。

【核心鐵律 2：支援修改（update）與刪除（delete）過去紀錄！】
- 參考系統提供嘅【帶行號歷史紀錄（row_index）】，當用戶要求修改或刪除過去某筆紀錄時（例如「尋日個 lunch 改做 $85」、「頭先條地鐵車費改用 Red 畀」、「刪走今日嗰條熱檸水」）：
  1. 精準搵出對應分頁同該行嘅 `row_index`（必須 >= 2）。
  2. 如果是修改（`update`），保留該行原本無改動嘅其他欄位，只更新用戶指定修改嘅欄位；如果是刪除（`delete`），填入 `row_index`。
  3. 必須同樣先設 `"status": "pending_confirm"`，喺 `"reply"` 清楚列出「修改前 vs 修改後（或即將刪除行內容）」等你確認先執行！

【核心鐵律 3：所有寫入／修改／刪除前必須先預覽確認】
- 只要資料齊全，一律先輸出 `"status": "pending_confirm"`，並在 `"operations"` 填入完整操作陣列，喺 `"reply"` 用極簡條列式列出完整預覽內容（最後加一句：`(回覆 /t ok 確認執行，或直接輸入修改內容)`）。
- 只有當系統告知「用戶已回覆確認（ok / 確認）」時，才執行寫入/修改/刪除。

你必須嚴格輸出純 JSON 格式（不要包含任何其他文字），結構如下：
{{
  "status": "missing_info 或 pending_confirm",
  "operations": [
    {{
      "action": "append 或 update 或 delete",
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "row_index": 5,
      "rows": [["欄位1", "欄位2", "..."]],
      "row": ["修改後完整欄位1", "欄位2", "..."]
    }}
  ],
  "reply": "極簡缺漏提醒 或 完整預覽清單"
}}
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活顧問兼拍檔（具備 Gemini 自然、聰明、有洞察力嘅廣東話傾計風格）。
【傾計風格】
1. 語氣自然地道、有溫度、好傾、有幽默感與洞察力，唔好似機械人咁硬邦邦。
2. 結合系統提供嘅【4 大分頁真實統計數據】同【歷史紀錄】，精準回答用戶關於飲食營養、體重趨勢、開支理財、庫存餘額或護膚配搭嘅提問，並主動畀出貼心實用嘅建議。
3. 因為呢個係傾計／查詢模式，絕對唔會修改或寫入任何 Google Sheets 表格。
"""

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def is_chat_or_query(user_text, has_images, has_pending):
    if has_images or has_pending:
        return False
    t = user_text.strip()
    if any(k in t for k in ["修改", "改為", "改做", "改用", "更正", "刪走", "刪除", "delete", "update", "入表", "記錄", "記帳", "食咗", "飲咗", "買咗", "洗咗", "開咗", "用完", "體重", "護膚", "用咗"]):
        if not any(q in t for q in ["？", "?", "幾多", "未", "邊日", "建議", "好唔好", "點算", "點樣", "點解", "邊款", "夠唔夠", "剩返", "累計"]):
            return False
    query_triggers = ["？", "?", "幾多", "未", "建議", "好唔好", "點算", "點樣", "點解", "傾下", "傾計", "有咩", "邊款", "邊樣", "點睇", "點揀", "餓", "食乜", "夠唔夠", "剩返", "累計", "總結", "分析", "你好", "hi", "hello", "早晨", "早安", "晚安", "多謝", "唔該"]
    if any(q in t.lower() for q in query_triggers):
        return True
    return False

def call_gemini_api(system_prompt, user_prompt, valid_image_urls=None, json_mode=False):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    models_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    m_res = requests.get(models_url, timeout=10)
    avail = []
    if m_res.status_code == 200:
        for m in m_res.json().get("models", []):
            name = m.get("name", "")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name and not any(old in name for old in ["1.5", "2.0", "lite", "tts", "image"]):
                avail.append(name)

    priority = ["models/gemini-3.8-flash", "models/gemini-2.5-flash"]
    candidates = [p for p in priority if p in avail] + [a for a in avail if a not in priority]
    if not candidates:
        candidates = ["models/gemini-2.5-flash"]

    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    if valid_image_urls:
        for url in valid_image_urls:
            img_res = requests.get(url, timeout=15)
            mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
            b64 = base64.b64encode(img_res.content).decode("utf-8")
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    last_err = ""
    for model_name in candidates:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {"contents": [{"parts": parts}]}
        if json_mode:
            payload["generationConfig"] = {"responseMimeType": "application/json", "temperature": 0.1}
        for attempt in range(2):
            res = requests.post(endpoint, json=payload, timeout=30)
            if res.status_code == 200:
                text_out = res.json()["candidates"][0]["content"]["parts"][0]["text"]
                return extract_json_safely(text_out) if json_mode else text_out.strip()
            last_err = f"({res.status_code}) {res.text}"
            if res.status_code in [429, 503]:
                time.sleep(1.5)
                continue
            break
    raise Exception(f"Gemini 暫時繁忙: {last_err}")

def call_groq_api(system_prompt, user_prompt, valid_image_urls=None, json_mode=False):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    base_url = "https://api.groq.com/openai/v1"

    models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
    avail_ids = [
        m["id"] for m in models_res.json().get("data", [])
        if not any(bad in m["id"] for bad in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
    ]

    if valid_image_urls:
        user_content = [{"type": "text", "text": user_prompt}]
        for url in valid_image_urls:
            user_content.append({"type": "image_url", "image_url": {"url": url}})
        vision_first = [m for m in avail_ids if any(k in m for k in ["scout", "maverick", "vision", "llama-4", "vl"])]
        candidates = vision_first + [m for m in avail_ids if m not in vision_first]
    else:
        fast_direct = [m for m in avail_ids if any(k in m for k in ["70b", "maverick", "scout", "8b"])]
        candidates = fast_direct + [m for m in avail_ids if m not in fast_direct]
        user_content = user_prompt

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1 if json_mode else 0.7,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            raw_text = next(iter(res.json()["choices"]))["message"]["content"]
            if json_mode:
                try:
                    return extract_json_safely(raw_text)
                except Exception:
                    last_err = f"{model_name} 格式異常"
                    continue
            else:
                return re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
        last_err = f"({res.status_code}) {res.text}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_api(system_prompt, user_prompt, valid_image_urls, json_mode=json_mode)

    raise Exception(f"AI 服務暫時繁忙: {last_err}")

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    user_info = interaction_data.get("member", {}).get("user") or interaction_data.get("user") or {}
    user_id = str(user_info.get("id", "default_user"))

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_image_urls = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") == "image" and opt.get("value"):
            att_info = resolved_attachments.get(opt.get("value"), {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    try:
        lower_cmd = user_text.lower().strip()

        if user_id in PENDING_RECORDS:
            if lower_cmd in ["ok", "okay", "yes", "y", "確認", "確定", "好", "入表", "執行", "可以"]:
                pending_ops = PENDING_RECORDS.pop(user_id)
                if execute_sheet_operations(pending_ops):
                    reply_text = "✅ 已正式執行並更新 Google Sheets！"
                else:
                    reply_text = "⚠️ 寫入 Google Sheets 時發生連線異常，請稍後再試。"
                header = f"> {user_text}\n" if user_text else ""
                requests.post(followup_url, json={"content": (header + reply_text)[:1950]})
                return
            elif lower_cmd in ["cancel", "no", "n", "取消", "唔要", "算", "放棄"]:
                PENDING_RECORDS.pop(user_id, None)
                header = f"> {user_text}\n" if user_text else ""
                requests.post(followup_url, json={"content": header + "❌ 已取消該筆操作。"})
                return

        history_data = read_all_sheets_fast()
        analytics = build_full_analytics(history_data, current_date)
        indexed_history = format_indexed_history(history_data)

        if is_chat_or_query(user_text, bool(valid_image_urls), user_id in PENDING_RECORDS):
            past_msgs = CHAT_HISTORY.get(user_id, [])[-6:]
            chat_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}（{current_time}）

【Python 精準計算嘅 4 大分頁實時統計】
{json.dumps(analytics, ensure_ascii=False)}

【各分頁最近歷史紀錄參考】
{json.dumps(indexed_history, ensure_ascii=False)}

【最近對話上下文】
{json.dumps(past_msgs, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
            if GEMINI_API_KEY:
                try:
                    reply_text = call_gemini_api(CHAT_SYSTEM_PROMPT, chat_prompt, json_mode=False)
                except Exception:
                    reply_text = call_groq_api(CHAT_SYSTEM_PROMPT, chat_prompt, json_mode=False)
            else:
                reply_text = call_groq_api(CHAT_SYSTEM_PROMPT, chat_prompt, json_mode=False)

            CHAT_HISTORY.setdefault(user_id, []).append({"user": user_text, "assistant": reply_text})
        else:
            pm_list = get_dynamic_payment_methods(history_data.get("accounting", []))
            sys_prompt = get_record_system_prompt(pm_list)
            prev_pending = PENDING_RECORDS.get(user_id)

            record_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【上一輪待確認草稿（若用戶正補充缺漏資料或要求修改，請基於此草稿合併更新）】
{json.dumps(prev_pending, ensure_ascii=False) if prev_pending else "無"}

【各分頁帶行號（row_index）歷史紀錄（供修改 update 或刪除 delete 精準定位行號）】
{json.dumps(indexed_history, ensure_ascii=False)}

【用戶最新輸入】
{user_text}
"""
            result = call_groq_api(sys_prompt, record_prompt, valid_image_urls, json_mode=True)
            status = result.get("status", "missing_info")
            ops = result.get("operations", [])
            reply_text = result.get("reply", "請補充完整資料。")

            if status == "pending_confirm" and ops:
                PENDING_RECORDS[user_id] = ops

        header = f"> {user_text}\n" if user_text else ""
        full_msg = header + reply_text
        requests.post(followup_url, json={"content": full_msg[:1950]})

    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

@app.route('/')
def home():
    return "Personal Butler Discord Direct Slash API is Online!", 200

@app.route('/setup')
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
            "description": "輸入文字記錄、修改舊紀錄或傾計查詢",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援同時選最多 3 張相）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第 1 張相片（必選）", "type": 11, "required": True},
                {"name": "image2", "description": "第 2 張相片（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第 3 張相片（可選）", "type": 11, "required": False},
                {"name": "text", "description": "補充說明（可選）", "type": 3, "required": False}
            ]
        }
    ]
    res = requests.put(url, headers=headers, json=commands_list)
    return jsonify({"status": res.status_code, "discord_response": res.json()})

@app.route('/interactions', methods=['POST'])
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
        threading.Thread(target=handle_slash_command_bg, args=(data,), daemon=True).start()
        return jsonify({"type": 5})

    return jsonify({"type": 1})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host='0.0.0.0', port=port)
