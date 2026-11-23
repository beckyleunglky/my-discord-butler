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

PAYMENT_METHODS = [
    "八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"
]

PAYMENT_ALIASES = {
    "octopus": "八達通", "八達通": "八達通",
    "cash": "現金", "現金": "現金",
    "earnmore": "Earn more", "earn more": "Earn more", "em": "Earn more",
    "boc0012": "BOC 0012", "boc 0012": "BOC 0012", "0012": "BOC 0012", "boc": "BOC 0012",
    "easy": "Easy",
    "red": "Red",
    "clear": "Clear",
    "tb": "TB", "taobao": "TB", "淘寶": "TB"
}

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

def normalize_payment(pay_str, available_methods):
    raw = str(pay_str).strip()
    if not raw or raw == "-":
        return "-"
    low = raw.lower().replace(" ", "")
    for alias, canonical in PAYMENT_ALIASES.items():
        if low == alias.replace(" ", ""):
            return canonical
    for m in available_methods:
        if low == m.lower().replace(" ", ""):
            return m
    return raw

def get_col(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return str(val).strip()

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
    m = re.search(r"[-+]?[\d.]+", str(val_str))
    try:
        return float(m.group()) if m else 0.0
    except Exception:
        return 0.0

def build_system_prompt(available_payments):
    pay_list_str = "、".join(available_payments)
    return f"""
你係我嘅「私人生活總管」。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。
若用戶只是「查詢、提問或核對過往紀錄」（例如「今日食咗維他命B未？」、「今日用咗幾多錢？」、「最近體重點？」、「昨晚用咗咩護膚品？」），"writes" 必須為空陣列 []，只回答查詢結果！
只有當用戶明確「新增紀錄」或「傳送食物/體重/收據/皮膚相片」時，才在 "writes" 填入新資料。

你必須嚴格輸出純 JSON 格式（不要加任何其他解釋文字），結構如下：
{{
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }}
  ],
  "reply": "極簡確認結果"
}}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 收到新食物、飲品或 Supplement，必須寫入此表！多項則拆成多行。
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal）。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須輸出繁體中文。
   - 嚴格去重：若同一張圖或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位（如 56.3kg）。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）。若用戶記錄香港地鐵／巴士車資但未寫銀碼，請按最新香港成人八達通車費自動估算填入（例如港鐵黃大仙至葵芳成人八達通為 9.2），切勿反問「請提供金額」。
   - 付款方式 必須從以下指定選項中揀選最匹配一項：{pay_list_str}（例如 red 填 Red、0012 填 BOC 0012、tb 或淘寶 填 TB；若無提及填 未註明，純出庫填 -）。
   - 出/入庫 填帶正負號純數字：入庫填 +數量（如 +3）；出庫填 -數量（如 -1）；即時消費無庫存填 0。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（12:00 前 早，12:00 後 晚）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=12)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                for key in ["values", "data", "rows", "records"]:
                    if isinstance(data.get(key), list):
                        return sheet_name, data.get(key)
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_dynamic_payment_methods(acc_rows):
    methods = list(PAYMENT_METHODS)
    seen_low = {m.lower().replace(" ", "") for m in methods}
    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        pay = get_col(r, 6)
        if pay and pay not in ["-", "未註明", "付款方式"]:
            norm = normalize_payment(pay, methods)
            low = norm.lower().replace(" ", "")
            if low not in seen_low:
                seen_low.add(low)
                methods.append(norm)
    return methods

def calc_all_sheets_summary(history_data, current_date):
    current_month = current_date[:7]

    # 1. intake 統計
    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_items = []
    for r in intake_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if d_str == current_date:
            t_str = get_col(r, 1)
            food = get_col(r, 2)
            portion = get_col(r, 3)
            p_val = parse_num(get_col(r, 4))
            fe_val = parse_num(get_col(r, 5))
            kcal_val = parse_num(get_col(r, 6))
            today_items.append(f"{t_str} {food}({portion})")
            total_p += p_val
            total_fe += fe_val
            total_kcal += kcal_val

    # 2. medical record 統計（最新體重及最近體重變化）
    med_rows = history_data.get("medical record", [])
    weight_records = []
    today_med_items = []
    for r in med_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        item = to_trad_text(get_col(r, 2))
        val_str = to_trad_text(get_col(r, 3))
        if d_str == current_date:
            today_med_items.append(f"{item}:{val_str}")
        if item == "體重":
            w = parse_num(val_str)
            if w > 0:
                weight_records.append((d_str, w))

    latest_weight = weight_records[-1][1] if weight_records else None
    prev_weight = weight_records[-2][1] if len(weight_records) >= 2 else None
    weight_diff = round(latest_weight - prev_weight, 2) if (latest_weight and prev_weight) else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    # 3. accounting 統計（今日開支、本月開支、按類別/付款方式累計、庫存淨餘額）
    acc_rows = history_data.get("accounting", [])
    today_spend = 0.0
    month_spend = 0.0
    cat_spend = {}
    pay_spend = {}
    stock_map = {}
    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = get_col(r, 1) or "其他"
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pay = get_col(r, 6) or "未註明"
        stock_delta = parse_num(get_col(r, 7))

        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
            if amt > 0:
                pay_spend[pay] = round(pay_spend.get(pay, 0.0) + amt, 1)
        if item and stock_delta != 0:
            stock_map[item] = round(stock_map.get(item, 0.0) + stock_delta, 1)

    active_stocks = {k: int(v) if v.is_integer() else v for k, v in stock_map.items() if v != 0}

    # 4. skincare 統計（今日早晚護膚及本月總打卡次數）
    skin_rows = history_data.get("skincare", [])
    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        period = get_col(r, 1)
        prods = get_col(r, 2)
        mode = get_col(r, 3)
        if d_str == current_date:
            today_skin.append(f"{period}: {prods} (儀器:{mode})")
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "intake": {
            "今日已記錄食物": today_items,
            "今日累計蛋白質_g": round(total_p, 1),
            "今日累計鐵質_mg": round(total_fe, 1),
            "今日累計熱量_kcal": round(total_kcal, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1)
        },
        "medical_record": {
            "最新體重_kg": latest_weight,
            "與上次體重變化_kg": weight_diff,
            "今日已記錄指標數量": len(today_med_items)
        },
        "accounting": {
            "今日累計開支": round(today_spend, 1),
            "本月累計開支": round(month_spend, 1),
            "本月各類別開支": cat_spend,
            "本月各付款方式開支": pay_spend,
            "現有物品庫存結餘": active_stocks
        },
        "skincare": {
            "今日護膚紀錄": today_skin,
            "本月累計護膚天數": len(month_skin_days)
        }
    }

def write_to_sheet(sheet_name, rows, available_payments):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()

            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
                for r in latest_values:
                    d_str = normalize_date_str(get_col(r, 0))
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                        key = f"{d_str}|{to_trad_text(get_col(r, 1))}|{to_trad_text(get_col(r, 2))}"
                        seen_keys.add(key)

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d_str = normalize_date_str(get_col(row, 0))
                    trad_cat = to_trad_text(get_col(row, 1))
                    trad_item = to_trad_text(get_col(row, 2))
                    trad_val = to_trad_text(get_col(row, 3))
                    key = f"{d_str}|{trad_cat}|{trad_item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d_str, trad_cat, trad_item, trad_val])
                elif sheet_name == "accounting" and len(row) >= 7:
                    row_copy = list(row)
                    row_copy[6] = normalize_payment(row_copy[6], available_payments)
                    clean_rows.append(row_copy)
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
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_valid_gemini_models():
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        res = requests.get(url, timeout=10)
        if res.status_code == 200:
            models = res.json().get("models", [])
            valid = []
            for m in models:
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name and "1.5" not in name and "2.0" not in name:
                    valid.append(name)
            valid.sort(key=lambda x: ("3.8" not in x and "3" not in x, "lite" in x))
            if valid:
                return valid
    except Exception as e:
        print(f"查詢 Gemini 模型失敗: {e}")
    return ["models/gemini-3.8-flash", "models/gemini-2.5-flash"]

def call_gemini_vision(sys_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": sys_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    candidate_models = get_valid_gemini_models()
    last_err = ""
    for model_path in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=35)
            if res.status_code == 200:
                cands = res.json().get("candidates", [])
                if cands:
                    first_cand = next(iter(cands))
                    part_list = first_cand.get("content", {}).get("parts", [])
                    if part_list:
                        text_out = next(iter(part_list)).get("text", "")
                        return extract_json_safely(text_out)
            last_err = f"{model_path} ({res.status_code})"
            if res.status_code in [429, 503]:
                time.sleep(2)
            else:
                break
    raise Exception(f"Gemini 視覺暫時繁忙 ({last_err})，請稍後 10 秒再試。")

def call_groq_ai(sys_prompt, user_prompt, valid_image_urls):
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
        candidates = vision_first
    else:
        fast_direct = [m for m in avail_ids if any(k in m for k in ["70b", "maverick", "scout", "8b"])]
        candidates = fast_direct + [m for m in avail_ids if m not in fast_direct]
        user_content = user_prompt

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            raw_text = next(iter(res.json()["choices"]))["message"]["content"]
            try:
                return extract_json_safely(raw_text)
            except Exception:
                last_err = f"{model_name} 格式異常"
                continue
        last_err = f"({res.status_code}) {res.text}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(sys_prompt, user_prompt, valid_image_urls)

    raise Exception(f"AI 模型暫時繁忙: {last_err}")

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_image_urls = []

    for opt in options:
        opt_name = opt.get("name", "")
        if opt_name == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt_name.startswith("image"):
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    try:
        history_data = read_all_sheets_fast()
        available_payments = get_dynamic_payment_methods(history_data.get("accounting", []))
        sys_prompt = build_system_prompt(available_payments)
        all_stats_before = calc_all_sheets_summary(history_data, current_date)

        trimmed_history = {}
        for k, v in history_data.items():
            if len(v) > 35:
                head_row = next(islice(v, 0, 1), [])
                tail_rows = list(islice(v, len(v) - 34, None))
                trimmed_history[k] = [head_row] + tail_rows
            else:
                trimmed_history[k] = v

        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【Python 精準計算嘅 4 大分頁即時統計摘要（請務必以此為準回答查詢！）】
{json.dumps(all_stats_before, ensure_ascii=False)}

【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text if user_text else "（用戶上傳了相片，請自動識別並寫入對應表格）"}
"""
        result = call_groq_ai(sys_prompt, user_prompt, valid_image_urls)

        write_failed = False
        written_sheets = set()
        for write_job in result.get("writes", []):
            target_sheet = write_job.get("sheet")
            rows_to_add = write_job.get("rows", [])
            if target_sheet and rows_to_add:
                written_sheets.add(target_sheet)
                if not write_to_sheet(target_sheet, rows_to_add, available_payments):
                    write_failed = True

        # 寫入後重新讀取並精準計算 4 大分頁最新統計
        if written_sheets and not write_failed:
            latest_all = read_all_sheets_fast()
            stats = calc_all_sheets_summary(latest_all, current_date)
        else:
            stats = all_stats_before

        reply_text = result.get("reply", "✅ 已處理完成！")
        if write_failed:
            reply_text += "\n⚠️（Google Sheets 寫入時發生連線異常）"

        # 根據涉及的分頁或用戶查詢，自動附上對應分頁的 Python 硬算精準統計列
        q_low = user_text.lower()
        footer_lines = []

        if "intake" in written_sheets or any(k in q_low for k in ["蛋白", "熱量", "卡路里", "鐵質", "食咗", "飲食", "營養", "欠幾多"]):
            s_in = stats["intake"]
            footer_lines.append(
                f"📊 今日飲食：蛋白質 {s_in['今日累計蛋白質_g']}g / 目標 {s_in['每日蛋白質目標_g']}g（尚差 {s_in['尚差蛋白質_g']}g）｜熱量 {s_in['今日累計熱量_kcal']}kcal"
            )

        if "accounting" in written_sheets or any(k in q_low for k in ["錢", "開支", "洗咗", "消費", "幾多", "庫存", "剩返", "入庫", "出庫"]):
            s_acc = stats["accounting"]
            footer_lines.append(
                f"💰 開支累計：今日 ${s_acc['今日累計開支']}｜本月 ${s_acc['本月累計開支']}"
            )

        if "medical record" in written_sheets or any(k in q_low for k in ["體重", "體脂", "驗血", "磅重", "輕牛"]):
            s_med = stats["medical_record"]
            if s_med["最新體重_kg"]:
                diff_str = f"（較上次 {s_med['與上次體重變化_kg']:+}kg）" if s_med["與上次體重變化_kg"] is not None else ""
                footer_lines.append(
                    f"⚖️ 身體數據：最新體重 {s_med['最新體重_kg']}kg{diff_str}｜今日已錄 {s_med['今日已記錄指標數量']} 項指標"
                )

        if "skincare" in written_sheets or any(k in q_low for k in ["護膚", "skincare", "a醇", "精華", "美容儀", "rf", "ems", "面膜"]):
            s_sk = stats["skincare"]
            footer_lines.append(
                f"✨ 護膚統計：今日已錄 {len(s_sk['今日護膚紀錄'])} 次｜本月累計護膚 {s_sk['本月累計護膚天數']} 日"
            )

        if footer_lines:
            reply_text += "\n" + "\n".join(footer_lines)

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
            "description": "輸入文字記錄或查詢（無需再揀欄位）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援同時上傳最多3張圖）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第1張相（必選）", "type": 11, "required": True},
                {"name": "image2", "description": "第2張相（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第3張相（可選）", "type": 11, "required": False},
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
