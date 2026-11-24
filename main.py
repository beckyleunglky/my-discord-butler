import os
import re
import json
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
PENDING_DRAFTS = {}

SIMP_TO_TRAD = {
    "体脂率": "體脂率", "体脂": "體脂率", "内脏脂肪等级": "內臟脂肪等級", "内脏脂肪": "內臟脂肪等級",
    "基础代谢率": "基礎代謝率", "基础代谢": "基礎代謝率", "心脏指数": "心臟指數", "体水分": "體水分",
    "体年龄": "體年齡", "去脂体重": "去脂體重", "皮下脂肪率": "皮下脂肪率", "骨骼肌率": "骨骼肌率",
    "蛋白质": "蛋白質", "体重": "體重", "肌肉量": "肌肉量", "脂肪量": "脂肪量", "骨量": "骨量", "心率": "心率"
}

DEFAULT_PAYMENTS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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
            dt_utc = datetime.fromisoformat(s.replace("Z", "+00:00"))
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def get_col(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return str(val).strip() if val is not None else default

def get_available_payments(history_data):
    methods = list(DEFAULT_PAYMENTS)
    seen = {m.lower() for m in methods}
    for r in history_data.get("accounting", []):
        pm = get_col(r, 6)
        if pm and pm not in ["付款方式", "-", "未註明"] and pm.lower() not in seen:
            methods.append(pm)
            seen.add(pm.lower())
    return methods

def build_system_prompt(payment_list):
    payments_str = "、".join(payment_list)
    return f"""
你係我嘅貼心、聰明又好傾嘅「私人生活總管」。
【說話風格（極重要）】
1. **自然貼地、地道廣東話、唔好死板機械人！** 語氣就好似一個好醒目、識照顧人、又熟行情嘅貼身拍檔咁，簡潔俐落得嚟有溫度、有洞察力（唔好每次都死板講「已記錄：xxx」，亦唔好講長篇大論或客套廢話）。
2. **主動提供有用生活資訊與貼心提示（有價值先講，精簡 1-2 句）：**
   - 記錄飲食時：順手提一提營養重點（例如蛋白質夠唔夠、今日仲差幾多克達標、鐵質吸收貼士或下一餐搭配建議）。
   - 記錄體重／驗血時：主動對比上次數據變化，用輕鬆鼓勵或務實嘅角度畀 1 句運動或飲食小建議。
   - 記錄開支／庫存時：如果買咗日用品／護膚品，順手提一提加埋今次總共有幾多存貨、夠用幾耐；如果本月某類別洗多咗，亦可以幽默溫馨提示一句。
   - 記錄護膚時：留意成份衝突或頻率（例如近期用過 A醇／酸類／RF 美容儀），貼心提一提保濕或間隔休息。
   - 平時同你傾計、問生活建議、問食乜好、問點安排時間：大方自然咁同我傾計分析，唔一定要下下寫入表格！

【嚴格審核與「先確認、後入表」流程】
你必須嚴格輸出純 JSON 格式（不要加任何 markdown 標記或額外解釋），結構如下：
{{
  "action": "missing 或 preview 或 chat",
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }}
  ],
  "reply": "自然貼地、好傾又有用嘅廣東話回覆"
}}

【3 種 action 判斷規則（必須嚴格遵守）】
1. **"action": "chat"**
   - 當用戶只是同你傾計、問問題、查過往紀錄、問生活／飲食／護膚建議（例如「今日仲欠幾多蛋白質？」、「今晚食乜好？」、「今日用咗幾多錢？」、「我仲剩返幾多支洗臉乳？」），"writes" 必須為 []，用好傾又醒目嘅語氣直接解答並附上相關數據洞察！

2. **"action": "missing"**（資料未齊，先用自然口吻提醒補充，絕不寫入表格！）
   - 當用戶想記錄新資料，但缺少該分頁必填欄位時，必須設為 "missing"，"writes" 為 []，喺 "reply" 用輕鬆自然嘅語氣提醒漏咗邊樣資料（順便可以給出合理推測或選項方便回覆）：
     * **accounting 必填：** 項目、總金額、付款方式（必須係：{payments_str}；純出庫例如「開咗1支洗臉乳」金額填 0、付款方式填 - 則算齊料，無需追問）。如果用戶無講消費類別，你可以根據項目自動幫佢歸類（食、衣、住、行、娛樂、教育、醫療與保健、個人護理），唔使當漏空！只有缺少「項目」、「總金額」或「付款方式」先算 missing。
     * **intake 必填：** 進食物（份量無寫可按常規 1 份估算並喺預覽寫明，唔使當 missing）。
     * **skincare 必填：** 使用產品（早/晚可根據系統香港時間 12:00 前自動推定「早」、12:00 後推定「晚」並喺預覽寫明）。
     * **medical record 必填：** 至少有一項有效指標數據。

3. **"action": "preview"**（資料齊全，列出清晰預覽 ＋ 貼心生活點評，等用戶覆 ok 先正式入表！）
   - 當所有必填資料齊全（或用戶剛補充完欠缺資料、修改某個欄位），設為 "preview"，並在 "writes" 填入完整準備寫入嘅資料。
   - 在 "reply" 中：先用簡潔清單列明準備寫入邊張表同各欄位內容，加 1 句貼心實用嘅生活點評／數據提示，最後輕鬆問一句「無問題覆我 `ok` 就幫你入表啦（有要改直接同我講）」。

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 日期 YYYY-MM-DD，時間 HH:MM（用系統提供嘅香港時間）。
   - 估算填入：蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal）。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，所有指標名稱必須繁體中文，同日同項目自動去重。
   - 日期 YYYY-MM-DD；類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位（如 56.3kg）。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 日期 YYYY-MM-DD。
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（睇醫生、藥物、Supplement 歸「醫療與保健」；洗面乳、護膚品、個人日用品歸「個人護理」）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）。
   - 付款方式 必須嚴格匹配：{payments_str}（例如「tb」或「淘寶」轉為「TB」，「0012」轉為「BOC 0012」；純出庫填 -）。
   - 出/入庫 填帶正負號純數字：買入可囤積物品（入庫）填 +數量（如 +3）；開新使用或用完（出庫）填 -數量（如 -1）；即時消費無庫存（如食飯、搭車）填 0。

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 日期 YYYY-MM-DD；早/晚 填 早 或 晚（12:00 前 早，12:00 後 晚）。
   - 使用產品 頓號分隔；使用儀器mode 無則 無；皮膚狀況 無則 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，同時產生對應分頁及 accounting（出/入庫 填 +數量）嘅 writes。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，同步產生 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                for key in ["values", "data", "rows", "records"]:
                    if isinstance(data.get(key), list):
                        return sheet_name, data[key]
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def calc_all_sheets_stats(history_data, current_date):
    current_month = current_date[:7]

    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if d_str == current_date:
            food_name = get_col(r, 2)
            portion = get_col(r, 3)
            if food_name:
                today_foods.append(f"{food_name}({portion})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    med_rows = history_data.get("medical record", [])
    weights = []
    today_med_items = []
    for r in med_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        item_name = to_trad_text(get_col(r, 2))
        val_str = get_col(r, 3)
        if d_str == current_date and item_name:
            today_med_items.append(f"{item_name}:{val_str}")
        if item_name == "體重":
            w = parse_num(val_str)
            if w > 0:
                weights.append((d_str, w))

    latest_weight = weights[-1][1] if weights else None
    prev_weight = weights[-2][1] if len(weights) >= 2 else None
    weight_diff = round(latest_weight - prev_weight, 2) if (latest_weight and prev_weight) else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    acc_rows = history_data.get("accounting", [])
    today_spend, month_spend = 0.0, 0.0
    cat_month = {}
    pay_month = {}
    inventory = {}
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
            cat_month[cat] = round(cat_month.get(cat, 0.0) + amt, 2)
            if amt > 0:
                pay_month[pay] = round(pay_month.get(pay, 0.0) + amt, 2)
        if item and stock_delta != 0:
            inventory[item] = round(inventory.get(item, 0.0) + stock_delta, 2)

    skin_rows = history_data.get("skincare", [])
    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        period = get_col(r, 1)
        prods = get_col(r, 2)
        if d_str == current_date:
            today_skin.append(f"{period}:{prods}")
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "1_intake_今日營養": {
            "今日已食": today_foods,
            "已攝取蛋白質_g": round(total_p, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1),
            "已攝取鐵質_mg": round(total_fe, 1),
            "已攝取熱量_kcal": round(total_kcal, 1)
        },
        "2_medical_身體數據": {
            "最新體重_kg": latest_weight,
            "較上次變化_kg": weight_diff,
            "今日已記錄指標數": len(today_med_items)
        },
        "3_accounting_開支與庫存": {
            "今日總開支": round(today_spend, 2),
            "本月總開支": round(month_spend, 2),
            "本月各類別開支": cat_month,
            "本月各付款方式開支": pay_month,
            "現有物品庫存餘額": {k: v for k, v in inventory.items() if v != 0}
        },
        "4_skincare_護膚統計": {
            "今日已打卡": today_skin,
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
                    d_str = normalize_date_str(get_col(r, 0))
                    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                        continue
                    cat_str = to_trad_text(get_col(r, 1))
                    item_str = to_trad_text(get_col(r, 2))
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

def call_gemini_vision(sys_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    import base64

    models_url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
    m_res = requests.get(models_url, timeout=10)
    avail_gemini = []
    if m_res.status_code == 200:
        for m in m_res.json().get("models", []):
            name = m.get("name", "")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name and "1.5" not in name and "2.0" not in name:
                avail_gemini.append(name)
    avail_gemini.sort(reverse=True)
    if not avail_gemini:
        avail_gemini = ["models/gemini-2.5-flash"]

    parts = [{"text": sys_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    last_err = ""
    for model_path in avail_gemini:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                text_out = cands[0]["content"]["parts"][0]["text"]
                return extract_json_safely(text_out)
        last_err = f"({res.status_code}) {res.text[:150]}"
    raise Exception(f"Gemini 視覺暫時繁忙: {last_err}")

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
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.45,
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
        return call_gemini_vision(sys_prompt, user_prompt, valid_image_urls)

    raise Exception(f"Groq 模型暫時繁忙: {last_err}")

def is_confirm_command(text):
    t = text.strip().lower()
    return t in ["ok", "okay", "yes", "y", "確認", "確定", "好", "入表", "可以", "得", "無問題", "冇問題", "confirm"]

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
        opt_name = opt.get("name", "")
        if opt_name == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt_name.startswith("image"):
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    try:
        if not valid_image_urls and is_confirm_command(user_text):
            draft = PENDING_DRAFTS.get(user_id)
            if not draft or not draft.get("writes"):
                requests.post(followup_url, json={"content": "暫時未有待確認嘅草稿喎，直接同我講你想記乜或者想傾乜啦！"})
                return

            write_failed = False
            for write_job in draft["writes"]:
                target_sheet = write_job.get("sheet")
                rows_to_add = write_job.get("rows", [])
                if target_sheet and rows_to_add:
                    if not write_to_sheet(target_sheet, rows_to_add):
                        write_failed = True

            if write_failed:
                requests.post(followup_url, json={"content": "⚠️ 寫入 Google Sheets 時發生連線異常，我幫你保留住份草稿先，陣間再試過！"})
            else:
                PENDING_DRAFTS.pop(user_id, None)
                requests.post(followup_url, json={"content": "搞掂！已經幫你整整齊齊入咗表啦 ✨"})
            return

        hk_tz = pytz.timezone('Asia/Hong_Kong')
        now_hk = datetime.now(hk_tz)
        current_date = now_hk.strftime("%Y-%m-%d")
        current_time = now_hk.strftime("%H:%M")

        history_data = read_all_sheets_fast()
        all_stats = calc_all_sheets_stats(history_data, current_date)
        payment_list = get_available_payments(history_data)
        sys_prompt = build_system_prompt(payment_list)

        trimmed_history = {k: (v[-30:] if len(v) > 30 else v) for k, v in history_data.items()}
        existing_draft = PENDING_DRAFTS.get(user_id)
        draft_context = json.dumps(existing_draft, ensure_ascii=False) if existing_draft else "無"

        user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【可用付款方式清單】
{", ".join(payment_list)}

【用戶上一步未入表的待確認草稿（若用戶正在補充欠缺資料或修改內容，請在此草稿基礎上合併更新！）】
{draft_context}

【Python 精準計算嘅 4 大分頁實時統計（查詢時請直接以此為準！）】
{json.dumps(all_stats, ensure_ascii=False)}

【各分頁最近歷史紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        result = call_groq_ai(sys_prompt, user_prompt, valid_image_urls)
        action = result.get("action", "chat")
        writes = result.get("writes", [])
        reply_text = result.get("reply", "收到！")

        if action == "preview" and writes:
            PENDING_DRAFTS[user_id] = {"writes": writes, "raw_input": user_text}
        elif action == "missing":
            PENDING_DRAFTS[user_id] = {"writes": writes, "raw_input": user_text}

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
            "description": "輸入文字記錄、查詢或傾計",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援同時上傳最多 3 張相）",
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
