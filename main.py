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

def nth(iterable, index, default=""):
    return next(islice(iterable, index, index + 1), default)

def normalize_date_str(val):
    s = str(val).strip()
    if not s:
        return ""
    m_iso = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})T", s)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        dt_utc = datetime(y, mo, d, tzinfo=pytz.utc)
        if "T" in s and ("16:00" in s or "17:00" in s or "18:00" in s or "19:00" in s or "20:00" in s or "21:00" in s or "22:00" in s or "23:00" in s):
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

SYSTEM_PROMPT = """
你係我嘅「私人生活總管」。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。
若用戶只是「查詢、提問或核對過往紀錄」（例如「今日欠幾多蛋白質？」、「我食過豆乳乳酪喎」），"writes" 必須為空陣列 []，只回答查詢結果！
只有當用戶明確「新增紀錄」或「傳送食物/體重/收據/皮膚相片」時，才在 "writes" 填入新資料。
注意：不要在 reply 自己編造今日累計數字（系統會自動附上最準確的統計行），你只需確認已記錄的項目名稱及單次估算數值即可。

你必須嚴格輸出純 JSON 格式（不要加任何其他解釋文字），結構如下：
{
  "writes": [
    {
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }
  ],
  "reply": "極簡確認結果（例如：✅ 已記錄：維他命B 2粒、豆乳乳酪 150g（蛋白質 5.4g / 鐵質 0.6mg / 135kcal）。）"
}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 收到新食物、飲品或 Supplement，必須寫入此表！多項則拆成多行，每一行必須有齊 7 欄，不可留空。
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g，無則 0g）、鐵質（如 1.8mg，無則 0mg）、熱量（如 120kcal，無則 0kcal）。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須輸出繁體中文。
   - 嚴格去重：若同一張圖或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位（如 56.3kg）。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）；付款方式 填支付工具（無提及填 未註明，純出庫填 -）。
   - 出/入庫 填帶正負號純數字：入庫填 +數量（如 +3）；出庫填 -數量（如 -1）；即時消費無庫存填 0。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（12:00 前 早，12:00 後 晚）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def fetch_single_sheet(sheet_name, full=False):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            values = res.json().get("values", [])
            if not full and len(values) > 41:
                header_row = nth(values, 0, [])
                tail_rows = list(islice(values, len(values) - 40, None))
                values = [header_row] + tail_rows
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(lambda s: fetch_single_sheet(s, full=True), sheets)
    return dict(results)

def parse_num(val_str):
    m = re.search(r"[-+]?\d*\.?\d+", str(val_str))
    return float(m.group()) if m else 0.0

def calc_daily_nutrition_summary(history_data, current_date):
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_items = []
    for r in intake_rows:
        if len(r) < 5:
            continue
        row_date = normalize_date_str(nth(r, 0, ""))
        if row_date == current_date:
            food_name = str(nth(r, 2, "")).strip()
            portion = str(nth(r, 3, "")).strip()
            p_val = parse_num(nth(r, 4, "0"))
            fe_val = parse_num(nth(r, 5, "0"))
            kcal_val = parse_num(nth(r, 6, "0"))
            today_items.append(f"{food_name}({portion}: {p_val}g蛋白, {kcal_val}kcal)")
            total_p += p_val
            total_fe += fe_val
            total_kcal += kcal_val

    latest_weight = None
    for r in reversed(med_rows):
        if len(r) >= 4 and to_trad_text(nth(r, 2, "")) == "體重":
            w = parse_num(nth(r, 3, "0"))
            if w > 0:
                latest_weight = w
                break

    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0
    remain_p = round(max(0.0, target_p - total_p), 1)
    return {
        "今日日期": current_date,
        "今日已記錄食物": today_items,
        "今日已累計蛋白質_g": round(total_p, 1),
        "今日已累計鐵質_mg": round(total_fe, 1),
        "今日已累計熱量_kcal": round(total_kcal, 1),
        "最新體重_kg": latest_weight,
        "每日蛋白質目標_g": target_p,
        "尚差蛋白質_g": remain_p
    }

def write_to_sheet(sheet_name, rows):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()

            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record", full=True)
                for r in latest_values:
                    if len(r) >= 3:
                        d_norm = normalize_date_str(nth(r, 0, ""))
                        c_trad = to_trad_text(nth(r, 1, ""))
                        i_trad = to_trad_text(nth(r, 2, ""))
                        if re.match(r"^\d{4}-\d{2}-\d{2}$", d_norm):
                            seen_keys.add(f"{d_norm}|{c_trad}|{i_trad}")

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d_norm = normalize_date_str(nth(row, 0, ""))
                    trad_cat = to_trad_text(nth(row, 1, ""))
                    trad_item = to_trad_text(nth(row, 2, ""))
                    trad_val = to_trad_text(nth(row, 3, ""))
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

def get_latest_gemini_models():
    default_models = ["models/gemini-3.8-flash", "models/gemini-2.5-flash", "models/gemini-2.5-flash-lite"]
    try:
        res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=8)
        if res.status_code == 200:
            avail = []
            for m in res.json().get("models", []):
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name and not any(old in name for old in ["1.5", "2.0", "8b", "thinking", "image"]):
                    avail.append(name)
            avail.sort(reverse=True)
            if avail:
                return avail
    except Exception:
        pass
    return default_models

def call_gemini_vision(user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": SYSTEM_PROMPT + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = nth(img_res.headers.get("Content-Type", "image/jpeg").split(";"), 0, "image/jpeg")
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    models_to_try = get_latest_gemini_models()
    last_err = ""
    for model_path in models_to_try:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=35)
            if res.status_code == 200:
                first_cand = nth(res.json().get("candidates", []), 0, {})
                first_part = nth(first_cand.get("content", {}).get("parts", []), 0, {})
                text_out = first_part.get("text", "")
                return extract_json_safely(text_out)
            last_err = f"({res.status_code}) {res.text[:250]}"
            if res.status_code in (503, 429) and attempt == 0:
                time.sleep(2)
                continue
            break
    raise Exception(f"Gemini 暫時繁忙，請稍後再試: {last_err}")

def call_groq_ai(user_prompt, valid_image_urls):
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
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            raw_text = nth(res.json().get("choices", []), 0, {}).get("message", {}).get("content", "")
            try:
                return extract_json_safely(raw_text)
            except Exception:
                last_err = f"{model_name} 格式異常"
                continue
        last_err = f"({res.status_code}) {res.text[:250]}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(user_prompt, valid_image_urls)

    raise Exception(f"Groq 模型暫時繁忙: {last_err}")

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
        elif opt_name in ("image", "image2", "image3"):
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
        daily_stats = calc_daily_nutrition_summary(history_data, current_date)

        trimmed_history = {}
        for k, v in history_data.items():
            if len(v) > 35:
                trimmed_history[k] = [nth(v, 0, [])] + list(islice(v, len(v) - 34, None))
            else:
                trimmed_history[k] = v

        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【Python 精準計算嘅今日營養與體重目標摘要】
{json.dumps(daily_stats, ensure_ascii=False)}

【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        result = call_groq_ai(user_prompt, valid_image_urls)

        write_failed = False
        wrote_intake = False
        for write_job in result.get("writes", []):
            target_sheet = write_job.get("sheet")
            rows_to_add = write_job.get("rows", [])
            if target_sheet and rows_to_add:
                if target_sheet == "intake":
                    wrote_intake = True
                if not write_to_sheet(target_sheet, rows_to_add):
                    write_failed = True

        reply_text = result.get("reply", "✅ 已處理完成！")

        is_nutrition_query = any(kw in user_text for kw in ["蛋白質", "熱量", "卡路里", "鐵質", "食咗", "食過", "欠幾多", "差幾多", "累計", "累積"])
        if wrote_intake or is_nutrition_query:
            if wrote_intake:
                _, latest_intake = fetch_single_sheet("intake", full=True)
                history_data["intake"] = latest_intake
            latest_stats = calc_daily_nutrition_summary(history_data, current_date)
            # 若剛寫入但 GAS 緩存未即時反映，加上本次寫入的估算值
            if wrote_intake and latest_stats["今日已累計蛋白質_g"] == daily_stats["今日已累計蛋白質_g"]:
                for wj in result.get("writes", []):
                    if wj.get("sheet") == "intake":
                        for nr in wj.get("rows", []):
                            latest_stats["今日已累計蛋白質_g"] = round(latest_stats["今日已累計蛋白質_g"] + parse_num(nth(nr, 4, "0")), 1)
                            latest_stats["今日已累計熱量_kcal"] = round(latest_stats["今日已累計熱量_kcal"] + parse_num(nth(nr, 6, "0")), 1)
                latest_stats["尚差蛋白質_g"] = round(max(0.0, latest_stats["每日蛋白質目標_g"] - latest_stats["今日已累計蛋白質_g"]), 1)

            stats_line = (
                f"\n📊 今日累計：蛋白質 {latest_stats['今日已累計蛋白質_g']}g / "
                f"目標 {latest_stats['每日蛋白質目標_g']}g（尚差 {latest_stats['尚差蛋白質_g']}g）｜"
                f"熱量 {latest_stats['今日已累計熱量_kcal']}kcal"
            )
            if "📊 今日累計" not in reply_text:
                reply_text += stats_line

        if write_failed:
            reply_text += "\n⚠️（Google Sheets 寫入時發生連線異常）"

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
            "description": "上傳相片記錄（支援一次選最多3張相）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第1張相片（必選）", "type": 11, "required": True},
                {"name": "image2", "description": "第2張相片（可選，適合長截圖）", "type": 11, "required": False},
                {"name": "image3", "description": "第3張相片（可選）", "type": 11, "required": False},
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
