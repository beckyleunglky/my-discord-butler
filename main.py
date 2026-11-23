import os
import re
import json
import base64
import itertools
import threading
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

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def normalize_payment(val, user_text=""):
    combined = f"{val} {user_text}".lower()
    mapping = [
        (["八達通", "octopus"], "八達通"),
        (["現金", "cash"], "現金"),
        (["earn more", "earnmore", "安信"], "Earn more"),
        (["boc 0012", "boc0012", "0012", "中銀0012"], "BOC 0012"),
        (["easy", "dbs easy"], "Easy"),
        (["red", "hsbc red"], "Red"),
        (["clear", "citi clear"], "Clear"),
        (["tb", "taobao", "淘寶"], "TB")
    ]
    for keywords, canonical in mapping:
        for kw in keywords:
            if kw in combined:
                return canonical
    v_clean = str(val).strip()
    if v_clean and v_clean not in ["未註明", "未知", "無", "None", "null"]:
        return v_clean
    return "未註明"

SYSTEM_PROMPT = """
你係我嘅「私人生活總管」（香港背景）。
【說話風格（極重要）】
極度精簡、直接了當，問乜答乜，嚴禁講任何開場白（如「你好」）或結尾廢話（如「請隨時告訴我」）。
若用戶只是「查詢、提問或核對過往紀錄」（例如「今日食咗維他命B未？」、「今日欠幾多蛋白質？」），"writes" 必須為空陣列 []，只根據歷史數據直接回答！
只有當用戶明確「新增紀錄」或「傳送食物/體重/收據/皮膚相片」時，才在 "writes" 填入新資料。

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
  "reply": "極簡確認結果"
}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 收到新食物、飲品或 Supplement，必須寫入此表！多項則拆成多行。
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal）。
   - reply 只需簡報已記錄項目及營養數值（系統會自動在結尾附上精準全日營養累計）。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須輸出繁體中文。
   - 嚴格去重：若同一張圖或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位（如 56.3kg）。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - 交通車資自動計算：若用戶記錄香港地鐵／巴士／渡輪車資但未寫銀碼（例如「車資 地鐵黃大仙葵芳 八達通」），請直接按香港最新成人車費（如港鐵黃大仙至葵芳成人八達通 $9.2）自動填入單價與總金額，切勿反問「請提供金額」！
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）。
   - 付款方式 必須優先從用戶訊息識別並標準化為以下指定選項之一：八達通、現金、Earn more、BOC 0012、Easy、Red、Clear、TB（或歷史表中已出現過的新增付款方式）；若訊息確實無提及任何付款工具才填 未註明，純出庫填 -。
   - 出/入庫 填帶正負號純數字：入庫填 +數量（如 +3）；出庫填 -數量（如 -1）；即時消費無庫存填 0。
   - reply 只報已記帳項目、金額、付款方式及本月累計開支。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（12:00 前 早，12:00 後 晚）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def extract_rows_from_response(resp_json):
    if isinstance(resp_json, list):
        return resp_json
    if isinstance(resp_json, dict):
        for k in ["values", "data", "rows", "records", "result"]:
            if isinstance(resp_json.get(k), list):
                return resp_json[k]
    return []

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=12)
        if res.status_code == 200:
            values = extract_rows_from_response(res.json())
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_col(row, idx):
    return next(itertools.islice(row, idx, idx + 1), "")

def parse_num(val_str):
    m = re.search(r"[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_dynamic_payment_methods(history_data):
    methods = list(PAYMENT_METHODS)
    acc_rows = history_data.get("accounting", [])
    for r in acc_rows:
        if len(r) >= 7:
            pm = str(get_col(r, 6)).strip()
            if pm and pm not in ["付款方式", "未註明", "-", ""] and pm not in methods:
                methods.append(pm)
    return methods

def calc_daily_nutrition_summary(history_data, current_date):
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_items = []
    for r in intake_rows:
        if len(r) >= 7:
            d_str = normalize_date_str(get_col(r, 0))
            if d_str == current_date:
                food_name = str(get_col(r, 2)).strip()
                portion = str(get_col(r, 3)).strip()
                today_items.append(f"{food_name}({portion})")
                total_p += parse_num(get_col(r, 4))
                total_fe += parse_num(get_col(r, 5))
                total_kcal += parse_num(get_col(r, 6))

    latest_weight = None
    for r in reversed(med_rows):
        if len(r) >= 4:
            item_name = to_trad_text(get_col(r, 2))
            if item_name == "體重":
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

def write_to_sheet(sheet_name, rows, user_text=""):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()

            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
                for r in latest_values:
                    if len(r) >= 3:
                        d_str = normalize_date_str(get_col(r, 0))
                        cat_str = to_trad_text(get_col(r, 1))
                        item_str = to_trad_text(get_col(r, 2))
                        if re.match(r"\d{4}-\d{2}-\d{2}", d_str):
                            seen_keys.add(f"{d_str}|{cat_str}|{item_str}")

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
                elif sheet_name == "accounting" and len(row) >= 8:
                    row_list = list(row)
                    io_val = str(get_col(row_list, 7)).strip()
                    if io_val != "-1":
                        row_list[6] = normalize_payment(get_col(row_list, 6), user_text)
                    clean_rows.append(row_list)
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
    default_models = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        res = requests.get(url, timeout=8)
        if res.status_code == 200:
            models = res.json().get("models", [])
            valid = []
            for m in models:
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name and not any(old in name for old in ["1.0", "1.5", "2.0", "tts", "audio", "image"]):
                    valid.append(name)
            if valid:
                valid.sort(reverse=True)
                return valid
    except Exception:
        pass
    return default_models

def call_gemini_vision(user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": SYSTEM_PROMPT + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    gemini_models = get_valid_gemini_models()
    last_err = ""
    for g_model in gemini_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{g_model}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            cand = next(iter(res.json()["candidates"]))
            part = next(iter(cand["content"]["parts"]))
            return extract_json_safely(part["text"])
        last_err = f"({res.status_code}) {res.text[:180]}"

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
        last_err = f"({res.status_code}) {res.text[:180]}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(user_prompt, valid_image_urls)

    raise Exception(f"AI 模型暫時繁忙: {last_err}")

def is_nutrition_related(user_text, writes):
    if any(w.get("sheet") == "intake" for w in writes):
        return True
    nutri_keywords = ["蛋白", "熱量", "卡路里", "kcal", "鐵質", "食咗", "飲咗", "早餐", "午餐", "晚餐", "宵夜", "飲食", "營養", "維他命", "supplement", "補充劑"]
    t_lower = user_text.lower()
    return any(kw in t_lower for kw in nutri_keywords)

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
        dynamic_payments = get_dynamic_payment_methods(history_data)

        trimmed_history = {}
        for k, v in history_data.items():
            if len(v) > 35:
                trimmed_history[k] = list(itertools.islice(v, 0, 1)) + list(itertools.islice(v, len(v) - 34, len(v)))
            else:
                trimmed_history[k] = v

        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【可用付款方式清單（包含預設及歷史新增選項）】
{json.dumps(dynamic_payments, ensure_ascii=False)}

【Python 精準計算嘅今日營養與體重目標摘要】
{json.dumps(daily_stats, ensure_ascii=False)}

【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        result = call_groq_ai(user_prompt, valid_image_urls)
        writes = result.get("writes", [])

        write_failed = False
        has_intake_write = False
        for write_job in writes:
            target_sheet = write_job.get("sheet")
            rows_to_add = write_job.get("rows", [])
            if target_sheet and rows_to_add:
                if target_sheet == "intake":
                    has_intake_write = True
                if not write_to_sheet(target_sheet, rows_to_add, user_text):
                    write_failed = True

        reply_text = result.get("reply", "✅ 已處理完成！")

        if is_nutrition_related(user_text, writes):
            if has_intake_write:
                _, updated_intake = fetch_single_sheet("intake")
                history_data["intake"] = updated_intake
                daily_stats = calc_daily_nutrition_summary(history_data, current_date)

            stats_line = (
                f"\n📊 今日累計：蛋白質 {daily_stats['今日已累計蛋白質_g']}g / "
                f"目標 {daily_stats['每日蛋白質目標_g']}g（尚差 {daily_stats['尚差蛋白質_g']}g）｜"
                f"熱量 {daily_stats['今日已累計熱量_kcal']}kcal"
            )
            if "今日累計" not in reply_text:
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
            "description": "上傳相片記錄（支援一次最多3張圖）",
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
