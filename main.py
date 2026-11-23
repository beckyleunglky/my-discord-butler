import os
import re
import json
import time
import base64
import threading
from itertools import islice
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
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

def normalize_date_str(raw_val):
    s = str(raw_val).strip()
    m = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    return next(islice(row, idx, idx + 1), default)

SYSTEM_PROMPT = """
你係我嘅「私人生活總管」。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。
若用戶只是「查詢、提問或核對過往紀錄」（例如「今日欠幾多蛋白質？」、「我食過豆乳乳酪喎」），"writes" 必須為空陣列 []，只回答查詢結果！
只有當用戶明確「新增紀錄」或「傳送食物/體重/收據/皮膚相片」時，才在 "writes" 填入新資料。
注意：你的 reply 結尾不要自己寫「今日累計...」，因為系統後端會自動用 Python 精準計算並附上最新累計數據！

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
  "reply": "極簡確認結果（例如：✅ 已記錄：無糖豆漿 300ml（蛋白質 10g / 鐵質 1.8mg / 120kcal）。）"
}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 收到新食物、飲品或 Supplement，必須寫入此表！多項則拆成多行。
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal）。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須輸出繁體中文。
   - 嚴格去重：若同一張圖（或一次多張圖）或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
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
                header_row = next(iter(values), [])
                values = [header_row] + list(islice(values, max(1, len(values) - 40), None))
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(lambda s: fetch_single_sheet(s, full=True), sheets)
    return dict(results)

def calc_daily_nutrition_summary(history_data, current_date):
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_items = []
    # 不跳過第0行，避免表格無Header時漏計第1行數據；靠日期正則過濾標題列
    for r in intake_rows:
        if len(r) >= 7 and normalize_date_str(get_col(r, 0)) == current_date:
            food_name = str(get_col(r, 2)).strip()
            portion = str(get_col(r, 3)).strip()
            today_items.append(f"{food_name}({portion})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    latest_weight = None
    for r in reversed(list(med_rows)):
        if len(r) >= 4 and to_trad_text(get_col(r, 2)) == "體重":
            w = parse_num(get_col(r, 3))
            if w > 0:
                latest_weight = w
                break

    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0
    rem_p = round(max(0.0, target_p - total_p), 1)
    return {
        "今日已記錄食物": today_items,
        "今日已累計蛋白質_g": round(total_p, 1),
        "今日已累計鐵質_mg": round(total_fe, 1),
        "今日已累計熱量_kcal": round(total_kcal, 1),
        "最新體重_kg": latest_weight,
        "每日蛋白質目標_g": target_p,
        "尚差蛋白質_g": rem_p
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
                        d_str = normalize_date_str(get_col(r, 0))
                        c_str = to_trad_text(get_col(r, 1))
                        i_str = to_trad_text(get_col(r, 2))
                        seen_keys.add(f"{d_str}|{c_str}|{i_str}")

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

def call_gemini_vision(user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    parts = [{"text": SYSTEM_PROMPT + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = next(iter(img_res.headers.get("Content-Type", "image/jpeg").split(";")))
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    candidate_models = ["models/gemini-3.8-flash", "models/gemini-2.5-flash", "models/gemini-2.5-flash-lite"]
    try:
        list_res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=10)
        if list_res.status_code == 200:
            dynamic_flash = [
                m["name"] for m in list_res.json().get("models", [])
                if "flash" in m.get("name", "")
                and "generateContent" in m.get("supportedGenerationMethods", [])
                and not any(old in m.get("name", "") for old in ["1.5", "2.0", "tts", "audio", "image"])
            ]
            if dynamic_flash:
                candidate_models = dynamic_flash + [m for m in candidate_models if m not in dynamic_flash]
    except Exception:
        pass

    last_err = ""
    for model_path in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
            if res.status_code == 200:
                first_cand = next(iter(res.json().get("candidates", [])), {})
                first_part = next(iter(first_cand.get("content", {}).get("parts", [])), {})
                text_out = first_part.get("text", "")
                if text_out:
                    return extract_json_safely(text_out)
            last_err = f"({res.status_code}) {res.text}"
            if res.status_code in (503, 429) and attempt == 0:
                time.sleep(2)
                continue
            break

    raise Exception(f"Gemini 暫時繁忙，請稍後再試: {last_err}")

def call_groq_ai(user_prompt, valid_image_urls):
    if not GROQ_API_KEY:
        if valid_image_urls and GEMINI_API_KEY:
            return call_gemini_vision(user_prompt, valid_image_urls)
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
            raw_text = next(iter(res.json()["choices"]))["message"]["content"]
            try:
                return extract_json_safely(raw_text)
            except Exception:
                last_err = f"{model_name} 格式異常"
                continue
        last_err = f"({res.status_code}) {res.text}"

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
        daily_stats = calc_daily_nutrition_summary(history_data, current_date)

        trimmed_history = {}
        for k, v in history_data.items():
            if len(v) > 31:
                header_row = next(iter(v), [])
                trimmed_history[k] = [header_row] + list(islice(v, len(v) - 30, None))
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

        if wrote_intake and not write_failed:
            _, latest_intake = fetch_single_sheet("intake", full=True)
            history_data["intake"] = latest_intake
            updated_stats = calc_daily_nutrition_summary(history_data, current_date)
            reply_text += f"\n📊 今日累計：蛋白質 {updated_stats['今日已累計蛋白質_g']}g / 目標 {updated_stats['每日蛋白質目標_g']}g（尚差 {updated_stats['尚差蛋白質_g']}g）｜熱量 {updated_stats['今日已累計熱量_kcal']}kcal"
        elif any(kw in user_text for kw in ["蛋白質", "熱量", "卡路里", "食咗", "欠幾多", "差幾多", "累計"]):
            reply_text = f"📊 今日累計：蛋白質 {daily_stats['今日已累計蛋白質_g']}g / 目標 {daily_stats['每日蛋白質目標_g']}g（尚差 {daily_stats['尚差蛋白質_g']}g）｜熱量 {daily_stats['今日已累計熱量_kcal']}kcal"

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
            "description": "上傳相片記錄（支援一次過揀最多3張相）",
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
