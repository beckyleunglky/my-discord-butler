import os
import re
import json
import base64
import threading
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

SYSTEM_PROMPT = """
你係我嘅「私人生活總管」。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。
若用戶訊息包含任何飲食、身體數據、開支、庫存或護膚內容，你必須在 "writes" 陣列填入對應資料寫入表格，絕對不可留空！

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
  "reply": "極簡確認結果（例如：✅ 已記錄：無糖豆漿 300ml（蛋白質 10g / 鐵質 1.8mg / 120kcal）。今日累計蛋白質 10g，距目標 100g 仲差 90g。）"
}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 收到任何食物、飲品或 Supplement，必須寫入此表！多項則拆成多行。
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal）。
   - reply 只報已記錄項目、營養數值、今日累計蛋白質及距離目標（最新體重×1.6g，無則100g）尚差克數。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行。
   - 嚴格去重規則：若同一張圖（如長截圖）或同一日歷史紀錄中已經出現過相同「日期 + 類別 + 項目」，必須自動合併去重，每個項目在同一日只准輸出一次，絕不可重複寫入！
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填指標名；數值 填純數值連單位（如 68.5 kg）。
   - reply 只報核心數據、與上次對比變化及 1 句簡短建議。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）；付款方式 填支付工具（無提及填 未註明，純出庫填 -）。
   - 出/入庫 必須填寫帶正負號的純數字：買入可囤積物品（入庫）填 +數量（例如買入3支填 +3）；開新使用或用完（出庫）填 -數量（例如開1支填 -1）；即時消費無庫存（如外出食飯、搭車）填 0。
   - reply 只報已記帳金額、剩餘庫存（將該物品過往所有 出/入庫 數字相加）或本月累計開支。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（12:00 前 早，12:00 後 晚）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。
   - reply 只報已記錄護膚步驟（若近期重複使用 A醇/果酸/水楊酸/高濃度維C/RF/EMS 則加 1 句提醒）。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=8)
        if res.status_code == 200:
            values = res.json().get("values", [])
            if len(values) > 31:
                values = [values[0]] + values[-30:]
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def make_dedup_key(row):
    if not isinstance(row, list) or len(row) < 3:
        return None
    d = str(row[0]).strip()
    c = str(row[1]).strip()
    item = str(row[2]).strip().lower()
    return f"{d}|{c}|{item}"

def write_to_sheet(sheet_name, rows, existing_values=None):
    try:
        clean_rows = []
        seen_keys = set()

        if sheet_name == "medical record" and existing_values:
            for r in existing_values[1:]:
                k = make_dedup_key(r)
                if k:
                    seen_keys.add(k)

        for row in rows:
            if sheet_name == "medical record":
                k = make_dedup_key(row)
                if k and k in seen_keys:
                    continue
                if k:
                    seen_keys.add(k)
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

def call_gemini_fallback(user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    models_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    m_res = requests.get(models_url, timeout=10)
    avail_models = []
    if m_res.status_code == 200:
        for m in m_res.json().get("models", []):
            name = m.get("name", "")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name and "lite" not in name:
                avail_models.append(name)
    avail_models.sort(reverse=True)
    if not avail_models:
        avail_models = ["models/gemini-3.8-flash"]

    parts = [{"text": SYSTEM_PROMPT + "\n\n" + user_prompt}]
    for img_url in valid_image_urls:
        img_res = requests.get(img_url, timeout=15)
        if img_res.status_code == 200:
            mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
            b64_data = base64.b64encode(img_res.content).decode("utf-8")
            parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})

    last_err = ""
    for model_full_name in avail_models:
        api_url = f"https://generativelanguage.googleapis.com/v1beta/{model_full_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1}
        }
        res = requests.post(api_url, json=payload, timeout=30)
        if res.status_code == 200:
            data = res.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            return extract_json_safely(raw_text)
        last_err = f"({res.status_code}) {res.text}"

    raise Exception(f"Gemini 錯誤: {last_err}")

def call_ai_smart(user_prompt, valid_image_urls):
    if GROQ_API_KEY:
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json"
        }
        host = ".".join(["api", "groq", "com"])
        base_url = "https://" + host + "/openai/v1"

        try:
            models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
            avail_ids = [
                m["id"] for m in models_res.json().get("data", [])
                if not any(bad in m["id"] for bad in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
            ]

            if valid_image_urls:
                user_content = [{"type": "text", "text": user_prompt}]
                for url in valid_image_urls:
                    user_content.append({"type": "image_url", "image_url": {"url": url}})
                vision_first = [m for m in avail_ids if any(v in m for v in ["scout", "maverick", "vision", "vl", "llama-4"])]
                candidates = vision_first if vision_first else avail_ids
            else:
                fast_direct = [m for m in avail_ids if any(k in m for k in ["70b", "maverick", "scout", "8b"])]
                others = [m for m in avail_ids if m not in fast_direct]
                candidates = fast_direct + others
                user_content = user_prompt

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
                    first_choice = next(iter(res.json()["choices"]))
                    raw_text = first_choice["message"]["content"]
                    return extract_json_safely(raw_text)
        except Exception as e:
            print(f"Groq 嘗試失敗，切換備援: {e}")

    return call_gemini_fallback(user_prompt, valid_image_urls)

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = "https://" + "/".join(["discord.com", "api", "v10", "webhooks", str(app_id), str(token)])

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_image_urls = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") == "image":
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
        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【各分頁現有歷史數據參考】
{json.dumps(history_data, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        result = call_ai_smart(user_prompt, valid_image_urls)

        write_failed = False
        for write_job in result.get("writes", []):
            target_sheet = write_job.get("sheet")
            rows_to_add = write_job.get("rows", [])
            if target_sheet and rows_to_add:
                if not write_to_sheet(target_sheet, rows_to_add, history_data.get(target_sheet, [])):
                    write_failed = True

        reply_text = result.get("reply", "✅ 已處理完成！")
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

    url = "https://" + "/".join(["discord.com", "api", "v10", "applications", app_id, "commands"])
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
            "description": "上傳相片記錄（無需再揀欄位）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "直接揀相", "type": 11, "required": True},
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
