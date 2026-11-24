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
PENDING_CACHE = {}

DEFAULT_PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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
    if not s:
        return ""
    if "T" in s and s.endswith("Z"):
        try:
            dt_utc = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        y, mo, d = m.groups()
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return str(val).strip() if val is not None else default

def build_system_prompt(payment_methods_list):
    pm_str = "、".join(payment_methods_list)
    return f"""
你係我嘅「私人生活總管」。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。

【強制「先核對確認、足料才入表」機制（極重要！）】
1. **查詢／統計／問問題（無需寫入）：**
   - 若用戶只是查詢或統計過往數據（例如「今日用咗幾多錢？」、「今個月護膚咗幾多日？」、「我仲剩返幾多支洗臉乳？」），"status" 填 "query"，"writes" 必須為 []，直接用最精簡數字回答。
2. **新增紀錄（必須經過「齊料確認 ➔ 用戶確認入表」兩步）：**
   - **步驟 A（檢查是否漏空必填資料）：** 當用戶輸入新紀錄時，先逐欄檢查該分頁嘅所有必填欄位是否齊全。若有漏空（例如 `accounting` 漏咗「總金額」或「付款方式」，或者 `skincare` 漏咗「早/晚」），"status" 必須填 "incomplete"，"writes" 必須為 []，並喺 "reply" 直接指出漏咗邊幾項資料請用戶補充（例如：「⚠️ 漏空資料：請補充【金額】、【付款方式】（{pm_str}）」）。
   - **步驟 B（資料齊全，列出預覽請求確認）：** 當所有必填欄位都齊全（或已根據常識合理推算完整）時，**絕對不可直接寫入表格！** "status" 必須填 "confirm_needed"，在 "writes" 填入準備寫入嘅完整表格結構，並在 "reply" 用最清晰簡潔嘅條列方式列出即將寫入嘅所有欄位內容，最後問一句：「確認入表請回覆 OK（或直接輸入修改內容）」。
   - **步驟 C（用戶明確回覆「OK / 確認 / 好 / 係 / 入表 / yes」）：** 系統會自動將剛才暫存嘅資料寫入 Google Sheets。若用戶回覆中包含修改（例如「改用 Red 畀」、「類別改為娛樂」），則根據修改後嘅完整資料再次輸出 "status": "confirm_needed" 畀用戶確認。

你必須嚴格輸出純 JSON 格式（不要加任何其他解釋文字），結構如下：
{{
  "status": "query 或 incomplete 或 confirm_needed",
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }}
  ],
  "reply": "極簡回覆內容"
}}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 日期 YYYY-MM-DD，時間 HH:MM（預設用系統提供嘅香港時間）。
   - 只要用戶提供「進食物」與「份量」（若未寫份量預設 1份），AI 自動估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal），齊料後進入 "confirm_needed" 預覽確認。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須輸出繁體中文。
   - 嚴格去重：若同一張圖或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位（如 56.3kg）。
   - 截圖或體重數據識別完成後，進入 "confirm_needed" 預覽清單確認。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - **必填檢查：** 必須有「消費類別」、「項目」、「總金額」（純出庫填 0）、「付款方式」（純出庫填 -）。若漏咗總金額或付款方式，必須回傳 "incomplete" 提醒補充（港鐵車資若已寫起終點站＋八達通則可自動按成人八達通車費填入）。
   - 付款方式 必須從指定選項中匹配並標準化為：{pm_str}（例如 0012 -> BOC 0012，淘寶/tb -> TB，earn more -> Earn more）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字；出/入庫 填帶正負號純數字：入庫填 +數量（如 +3）；出庫填 -數量（如 -1）；即時消費無庫存填 0。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（若用戶未寫明早或晚，回傳 "incomplete" 提醒補充「早」或「晚」）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時準備寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步準備寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            raw = res.json()
            if isinstance(raw, list):
                return sheet_name, raw
            if isinstance(raw, dict):
                for key in ["values", "data", "rows", "records"]:
                    if isinstance(raw.get(key), list):
                        return sheet_name, raw.get(key)
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_dynamic_payment_methods(accounting_rows):
    methods = list(DEFAULT_PAYMENT_METHODS)
    seen_lower = {m.lower() for m in methods}
    for r in accounting_rows:
        pm = get_col(r, 6)
        if pm and pm not in ["付款方式", "-", "未註明", ""] and pm.lower() not in seen_lower:
            methods.append(pm)
            seen_lower.add(pm.lower())
    return methods

def calc_all_sheets_summary(history_data, current_date):
    current_month = current_date[:7]

    # 1. intake
    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(get_col(r, 0)) == current_date:
            today_foods.append(f"{get_col(r, 2)}({get_col(r, 3)})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    # 2. medical record
    med_rows = history_data.get("medical record", [])
    weights = []
    today_med_count = 0
    for r in med_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if d_str == current_date:
            today_med_count += 1
        if to_trad_text(get_col(r, 2)) == "體重":
            w = parse_num(get_col(r, 3))
            if w > 0:
                weights.append((d_str, w))

    latest_weight = weights[-1][1] if weights else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    # 3. accounting
    acc_rows = history_data.get("accounting", [])
    today_spend, month_spend = 0.0, 0.0
    cat_spend = {}
    pm_spend = {}
    inventory = {}
    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = get_col(r, 1)
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pm = get_col(r, 6)
        stock_delta = parse_num(get_col(r, 7))
        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            if cat:
                cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
            if pm and pm != "-":
                pm_spend[pm] = round(pm_spend.get(pm, 0.0) + amt, 1)
        if item and stock_delta != 0:
            inventory[item] = round(inventory.get(item, 0.0) + stock_delta, 1)

    # 4. skincare
    skin_rows = history_data.get("skincare", [])
    today_skin_sessions = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        if d_str == current_date:
            today_skin_sessions.append(f"{get_col(r, 1)}:{get_col(r, 2)}")
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "intake": {
            "今日已記錄食物": today_foods,
            "今日已累計蛋白質_g": round(total_p, 1),
            "今日已累計鐵質_mg": round(total_fe, 1),
            "今日已累計熱量_kcal": round(total_kcal, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1)
        },
        "medical_record": {
            "最新體重_kg": latest_weight,
            "今日已記錄指標數": today_med_count
        },
        "accounting": {
            "今日已累計開支_HKD": round(today_spend, 1),
            "本月已累計開支_HKD": round(month_spend, 1),
            "本月各類別開支_HKD": cat_spend,
            "本月各付款方式開支_HKD": pm_spend,
            "現有物品淨庫存": inventory
        },
        "skincare": {
            "今日已記錄護理": today_skin_sessions,
            "本月累計護膚天數": len(month_skin_days)
        }
    }

def write_to_sheet(sheet_name, rows):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()

            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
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

def call_gemini_vision(system_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    models_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    m_res = requests.get(models_url, timeout=10)
    avail_flash = []
    if m_res.status_code == 200:
        for m in m_res.json().get("models", []):
            name = m.get("name", "")
            if "flash" in name and "tts" not in name and "image" not in name and "2.0" not in name and "1.5" not in name:
                avail_flash.append(name)

    candidate_models = avail_flash if avail_flash else ["models/gemini-3.8-flash", "models/gemini-2.5-flash"]

    last_err = ""
    for m_name in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{m_name}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=35)
            if res.status_code == 200:
                cands = res.json().get("candidates", [])
                if cands:
                    first_cand = next(iter(cands))
                    parts_out = first_cand.get("content", {}).get("parts", [])
                    if parts_out:
                        text_out = next(iter(parts_out)).get("text", "")
                        return extract_json_safely(text_out)
            last_err = f"{m_name} ({res.status_code}): {res.text[:150]}"
            if res.status_code in [503, 429] and attempt == 0:
                time.sleep(2)
                continue
            break

    raise Exception(f"Gemini 暫時繁忙，請稍後重試。詳情: {last_err}")

def call_ai(system_prompt, user_prompt, valid_image_urls):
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
        last_err = f"({res.status_code}) {res.text[:150]}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(system_prompt, user_prompt, valid_image_urls)

    raise Exception(f"AI 模型暫時繁忙: {last_err}")

def is_confirm_reply(text):
    t = re.sub(r"[\s!！。.,，?？]+", "", text.lower())
    return t in ["ok", "okay", "confirm", "yes", "y", "確認", "好", "係", "是", "入表", "確定", "沒問題", "無問題", "可以"]

def is_cancel_reply(text):
    t = re.sub(r"[\s!！。.,，?？]+", "", text.lower())
    return t in ["cancel", "no", "n", "取消", "唔要", "不用", "算了", "放棄"]

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    user_info = interaction_data.get("member", {}).get("user", {}) or interaction_data.get("user", {})
    user_id = str(user_info.get("id", "default_user"))

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_image_urls = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    try:
        header = f"> {user_text}\n" if user_text else (f"> [已上傳 {len(valid_image_urls)} 張相片]\n" if valid_image_urls else "")

        # 1. 若有待確認草稿，且用戶回覆 OK / 確認 -> 正式寫入 Google Sheets
        if user_id in PENDING_CACHE and not valid_image_urls and is_confirm_reply(user_text):
            pending_job = PENDING_CACHE.pop(user_id)
            writes = pending_job.get("writes", [])
            write_failed = False
            for write_job in writes:
                target_sheet = write_job.get("sheet")
                rows_to_add = write_job.get("rows", [])
                if target_sheet and rows_to_add:
                    if not write_to_sheet(target_sheet, rows_to_add):
                        write_failed = True
            if write_failed:
                msg = header + "⚠️ Google Sheets 寫入時發生連線異常，請重試。"
            else:
                msg = header + "✅ 已正式寫入 Google Sheets！"
            requests.post(followup_url, json={"content": msg[:1950]})
            return

        # 2. 若有待確認草稿，且用戶回覆取消
        if user_id in PENDING_CACHE and not valid_image_urls and is_cancel_reply(user_text):
            PENDING_CACHE.pop(user_id, None)
            requests.post(followup_url, json={"content": header + "❌ 已取消該筆草稿，未寫入表格。"})
            return

        history_data = read_all_sheets_fast()
        all_stats = calc_all_sheets_summary(history_data, current_date)
        payment_methods = get_dynamic_payment_methods(history_data.get("accounting", []))
        sys_prompt = build_system_prompt(payment_methods)

        trimmed_history = {k: ([v[0]] + v[-30:] if len(v) > 31 else v) for k, v in history_data.items()}

        pending_context = ""
        if user_id in PENDING_CACHE:
            pending_context = f"""
【用戶上一筆尚未確認入表嘅草稿（若用戶正補充漏空資料或修改內容，請合併更新此草稿並再次列出確認！）】
{json.dumps(PENDING_CACHE[user_id], ensure_ascii=False)}
"""

        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【Python 精準計算嘅 4 大分頁即時統計摘要（問任何統計或查詢必須以此為準，回覆時不要擅自附上無關分頁的摘要！）】
{json.dumps(all_stats, ensure_ascii=False)}
{pending_context}
【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        result = call_ai(sys_prompt, user_prompt, valid_image_urls)
        status = result.get("status", "query")
        writes = result.get("writes", [])
        reply_text = result.get("reply", "")

        if status == "confirm_needed" and writes:
            PENDING_CACHE[user_id] = {"writes": writes, "summary": reply_text}
        elif status == "query":
            # 純查詢不覆蓋既有的未確認草稿（除非用戶無草稿）
            pass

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
            "description": "上傳相片記錄（支援一次最多 3 張相）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第 1 張相", "type": 11, "required": True},
                {"name": "image2", "description": "第 2 張相（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第 3 張相（可選）", "type": 11, "required": False},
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
