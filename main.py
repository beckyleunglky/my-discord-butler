import os
import re
import json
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
PENDING_LOCK = threading.Lock()

# 暫存待確認的寫入草稿（依 user_id 儲存）與近期傾計記憶
PENDING_WRITES = {}
CHAT_HISTORY = {}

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

def normalize_date_str(val):
    s = str(val).strip()
    if not s:
        return ""
    if "T" in s and s.endswith("Z"):
        try:
            dt_utc = datetime.fromisoformat(s.replace("Z", "+00:00"))
            dt_hk = dt_utc.astimezone(pytz.timezone("Asia/Hong_Kong"))
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def get_col(row, idx, default=""):
    try:
        val = next(islice(row, idx, idx + 1))
        return str(val).strip()
    except StopIteration:
        return default

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_allowed_payments(history_data):
    methods = list(DEFAULT_PAYMENT_METHODS)
    acc_rows = history_data.get("accounting", [])
    for r in acc_rows:
        pm = get_col(r, 6)
        if pm and pm not in ("付款方式", "-", "未註明", "") and pm not in methods:
            methods.append(pm)
    return methods

def build_record_prompt(allowed_payments):
    pay_str = "、".join(allowed_payments)
    return f"""
你係「私人生活總管」的【數據錄入與預覽引擎】。
【語氣規範（極重要）】
極度精簡、零廢話、嚴禁任何開場白、表情符號寒暄或生活點評！只輸出漏空提醒、預覽確認清單或精簡結果。

你必須嚴格輸出純 JSON 格式（不要包含 markdown 標記或額外解釋），結構如下：
{{
  "intent": "record 或 chat",
  "status": "missing 或 ready",
  "missing_fields": ["漏空的欄位名稱"],
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }}
  ],
  "reply": "給用戶的極簡訊息"
}}

### 【判斷意圖：record vs chat】
- 若用戶只是純粹聊天、問問題、尋求建議、查詢統計（沒有提供要新記錄的飲食、體重、開支、庫存或護膚步驟），必須設 `"intent": "chat"`，其餘留空即可。
- 若用戶在提供新紀錄（文字或相片）或補充/修改待確認資料，設 `"intent": "record"`，並嚴格檢查以下必填項：

### 【4 個分頁與必填項檢查規則】
1. **分頁 `intake`（7 欄）：** `日期` | `時間` | `進食物` | `份量` | `蛋白質` | `鐵質` | `熱量`
   - 必填：進食物、份量（若食物名已明確，蛋白質/鐵質/熱量由你自動合理估算填入；只有完全沒有寫份量或數量時，才標記 `missing` 提醒補充份量）。
   - 日期 `YYYY-MM-DD`，時間 `HH:MM`（用系統提供嘅香港時間）。

2. **分頁 `medical record`（4 欄）：** `日期` | `類別` | `項目` | `數值`
   - 收到輕牛截圖、驗血報告或體重數據，每個指標拆一行，指標名全轉繁體中文。
   - 嚴格去重：若同一張圖或同一日歷史紀錄中已出現相同「日期 + 類別 + 項目」，只准輸出一次！
   - 類別填 `磅重` 或 `驗血`；數值填純數值連單位（如 `56.3kg`）。

3. **分頁 `accounting`（8 欄）：** `日期` | `消費類別` | `項目` | `數量` | `單價` | `總金額` | `付款方式` | `出/入庫`
   - 消費類別嚴格歸類：`食`、`衣`、`住`、`行`、`娛樂`、`教育`、`醫療與保健`、`個人護理`（睇醫生/藥/Supplement歸「醫療與保健」；洗面乳/護膚品/日用品歸「個人護理」）。
   - 付款方式必須從以下清單匹配：`{pay_str}`（支持簡稱匹配，例如 `0012` -> `BOC 0012`，`tb`/`淘寶` -> `TB`；純出庫填 `-`）。
   - **必填檢查：** 若沒有提供金額（香港港鐵明確起終點車資除外，可自動按成人八達通車費估算）**或**沒有提供付款方式（且不屬於純出庫），必須設 `"status": "missing"`，在 `missing_fields` 列出缺少的項目（如 `["付款方式"]`），並用最簡短一句提醒用戶補充（例如：「請補充：付款方式（可選：{pay_str}）」），絕不可填入「未註明」！
   - 數量填純數字（預設 `1`）；單價與總金額填純數字（純出庫填 `0`）。
   - 出/入庫填帶正負號純數字：買入可囤積物品（入庫）填 `+數量`；開新使用或用完（出庫）填 `-數量`；即時消費無庫存（食飯/搭車/服務）填 `0`。

4. **分頁 `skincare`（5 欄）：** `日期` | `早/晚` | `使用產品` | `使用儀器mode` | `皮膚狀況`
   - 若用戶沒說早或晚，可依系統當前香港時間自動推斷（12:00前填 `早`，12:00後填 `晚`）。
   - 使用產品頓號分隔；使用儀器mode無則 `無`；皮膚狀況無則 `-`。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，必須同時寫入對應分頁及 `accounting`（`出/入庫` 填 `+數量`）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 `accounting` 一筆出庫（護膚品歸 `個人護理`、Supplement 歸 `醫療與保健`，數量 `1`，單價與總金額 `0`，付款方式 `-`，出/入庫 `-1`）。

### 【齊料預覽格式要求（當 status == "ready" 時）】
`reply` 必須極度精簡列出即將寫入的欄位摘要，並在最後加上 `（回覆 /t ok 確認入表，或直接輸入修改內容）`：
例如：
📋 待確認入表（accounting）：
日期：2026-11-24｜類別：個人護理｜項目：洗臉乳｜數量：2｜單價：100｜總金額：200｜付款：Red｜出入庫：+2
（回覆 /t ok 確認入表，或直接輸入修改內容）
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身「私人生活總管兼生活拍檔」。
【說話風格】
語氣自然、地道廣東話、好傾、有同理心同洞察力，就好似一個聰明又了解我生活習慣嘅朋友咁傾計。
- 回答問題或傾計時，要結合系統提供嘅【4 大分頁真實數據摘要與最近紀錄】（例如我今日攝取咗幾多蛋白質、最新體重變化、今個月洗咗幾多錢、剩餘庫存、近期護膚步驟）畀出貼地、實用、個人化嘅建議。
- 唔好講機械式套話，直接切入重點同我自然交流；除非問題好複雜，否則保持精簡有條理（約 2–5 句）。
"""

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                for key in ("values", "data", "rows", "records"):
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

def calc_all_sheets_stats(history_data, current_date):
    current_month = current_date[:7]

    # 1. intake
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in history_data.get("intake", []):
        if normalize_date_str(get_col(r, 0)) == current_date:
            food = get_col(r, 2)
            portion = get_col(r, 3)
            if food:
                today_foods.append(f"{food}({portion})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    # 2. medical record
    weights = []
    for r in history_data.get("medical record", []):
        d_str = normalize_date_str(get_col(r, 0))
        if d_str and to_trad_text(get_col(r, 2)) == "體重":
            w = parse_num(get_col(r, 3))
            if w > 0:
                weights.append((d_str, w))
    latest_weight = weights[-1][1] if weights else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    # 3. accounting
    today_spend, month_spend = 0.0, 0.0
    cat_spend, pay_spend, inventory = {}, {}, {}
    for r in history_data.get("accounting", []):
        d_str = normalize_date_str(get_col(r, 0))
        if not d_str:
            continue
        cat = get_col(r, 1) or "其他"
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pm = get_col(r, 6) or "-"
        io_str = get_col(r, 7)

        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            if amt > 0:
                cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
                pay_spend[pm] = round(pay_spend.get(pm, 0.0) + amt, 1)
        if item and io_str not in ("", "-", "出/入庫"):
            io_val = parse_num(io_str)
            if io_val != 0:
                inventory[item] = round(inventory.get(item, 0.0) + io_val, 1)

    # 4. skincare
    month_skin_days = set()
    for r in history_data.get("skincare", []):
        d_str = normalize_date_str(get_col(r, 0))
        if d_str and d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "今日飲食": {
            "食物清單": today_foods,
            "已累計蛋白質_g": round(total_p, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1),
            "已累計鐵質_mg": round(total_fe, 1),
            "已累計熱量_kcal": round(total_kcal, 1)
        },
        "身體數據": {
            "最新體重_kg": latest_weight
        },
        "開支與庫存": {
            "今日總開支_HKD": round(today_spend, 1),
            "本月總開支_HKD": round(month_spend, 1),
            "本月各類別開支": cat_spend,
            "本月各付款方式開支": pay_spend,
            "現有物品庫存餘額": inventory
        },
        "護膚統計": {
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
                    if d_norm:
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

def get_gemini_models():
    if not GEMINI_API_KEY:
        return []
    try:
        res = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
            timeout=8
        )
        if res.status_code == 200:
            avail = []
            for m in res.json().get("models", []):
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name and "1.5" not in name and "2.0" not in name:
                    avail.append(name)
            if avail:
                avail.sort(reverse=True)
                return avail
    except Exception:
        pass
    return ["models/gemini-2.5-flash", "models/gemini-3.8-flash"]

def call_gemini_text(system_prompt, user_prompt, chat_turns=None):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    contents = []
    if chat_turns:
        for role, msg in chat_turns[-6:]:
            contents.append({"role": role, "parts": [{"text": msg}]})
    contents.append({"role": "user", "parts": [{"text": user_prompt}]})

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.65, "maxOutputTokens": 1200}
    }

    last_err = ""
    for model_path in get_gemini_models():
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json=payload, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                parts = cands[0].get("content", {}).get("parts", [])
                if parts and parts[0].get("text"):
                    return parts[0]["text"].strip()
        last_err = f"({res.status_code}) {res.text[:150]}"
    raise Exception(f"Gemini 暫時繁忙: {last_err}")

def call_gemini_vision(system_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    last_err = ""
    for model_path in get_gemini_models():
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=35)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                out_parts = cands[0].get("content", {}).get("parts", [])
                if out_parts and out_parts[0].get("text"):
                    return extract_json_safely(out_parts[0]["text"])
        last_err = f"({res.status_code}) {res.text[:150]}"
    raise Exception(f"Gemini 視覺暫時繁忙: {last_err}")

def call_groq_ai(system_prompt, user_prompt, valid_image_urls=None, expect_json=True):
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
            "temperature": 0.1 if expect_json else 0.65,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            raw_text = next(iter(res.json()["choices"]))["message"]["content"]
            if not expect_json:
                return raw_text.strip()
            try:
                return extract_json_safely(raw_text)
            except Exception:
                last_err = f"{model_name} 格式異常"
                continue
        last_err = f"({res.status_code}) {res.text[:150]}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(system_prompt, user_prompt, valid_image_urls)

    raise Exception(f"Groq 模型暫時繁忙: {last_err}")

def get_user_id(interaction_data):
    member = interaction_data.get("member", {})
    if member and member.get("user", {}).get("id"):
        return str(member["user"]["id"])
    return str(interaction_data.get("user", {}).get("id", "default_user"))

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_id = get_user_id(interaction_data)
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_image_urls = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ("image", "image2", "image3"):
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    hk_tz = pytz.timezone("Asia/Hong_Kong")
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    try:
        # 1. 檢查是否正在確認或取消待入表草稿
        cmd_lower = user_text.lower().strip()
        with PENDING_LOCK:
            pending_job = PENDING_WRITES.get(user_id)

        if pending_job and not valid_image_urls:
            if cmd_lower in ("ok", "yes", "y", "確認", "确定", "入表", "好", "對", "岩", "啱"):
                with PENDING_LOCK:
                    job_to_exec = PENDING_WRITES.pop(user_id, None)
                if job_to_exec:
                    write_failed = False
                    for w in job_to_exec.get("writes", []):
                        if w.get("sheet") and w.get("rows"):
                            if not write_to_sheet(w["sheet"], w["rows"]):
                                write_failed = True
                    msg = "✅ 已正式入表！" if not write_failed else "⚠️ Google Sheets 寫入連線異常，請稍後重試。"
                    requests.post(followup_url, json={"content": f"> {user_text}\n{msg}"})
                    return
            elif cmd_lower in ("cancel", "no", "n", "取消", "唔要", "算", "刪除"):
                with PENDING_LOCK:
                    PENDING_WRITES.pop(user_id, None)
                requests.post(followup_url, json={"content": f"> {user_text}\n🗑️ 已取消該筆待入表草稿。"})
                return

        # 2. 讀取最新 4 大分頁與計算摘要
        history_data = read_all_sheets_fast()
        all_stats = calc_all_sheets_stats(history_data, current_date)
        allowed_payments = get_allowed_payments(history_data)
        trimmed_history = {k: (v[:1] + v[-25:] if len(v) > 26 else v) for k, v in history_data.items()}

        record_sys_prompt = build_record_prompt(allowed_payments)
        pending_context = ""
        if pending_job:
            pending_context = f"\n【用戶目前有一筆未確認的待入表草稿（若用戶正在補充漏空資料或修改欄位，請合併更新此草稿）】\n{json.dumps(pending_job, ensure_ascii=False)}\n"

        record_user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}
{pending_context}
【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新訊息】
{user_text if user_text else "（用戶上傳了相片，請自動識別並整理欄位）"}
"""

        # 3. 先用高速錄入引擎判斷意圖（record 還是 chat）
        result = call_groq_ai(record_sys_prompt, record_user_prompt, valid_image_urls, expect_json=True)
        intent = result.get("intent", "record")

        # 4. 若是純傾計 / 查詢 / 建議模式 -> 切換去 Gemini 自然對話風格！
        if intent == "chat" and not valid_image_urls:
            chat_user_prompt = f"""
【香港時間】{current_date} {current_time}
【Python 精準計算嘅 4 大分頁即時統計摘要】
{json.dumps(all_stats, ensure_ascii=False)}

【各分頁最近紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶訊息】
{user_text}
"""
            user_turns = CHAT_HISTORY.get(user_id, [])
            try:
                chat_reply = call_gemini_text(CHAT_SYSTEM_PROMPT, chat_user_prompt, user_turns)
            except Exception:
                # 若未設 GEMINI_API_KEY 或暫時繁忙，無縫改用 Groq 傾計風格回覆
                chat_reply = call_groq_ai(CHAT_SYSTEM_PROMPT, chat_user_prompt, None, expect_json=False)

            user_turns.append(("user", user_text))
            user_turns.append(("model", chat_reply))
            CHAT_HISTORY[user_id] = user_turns[-8:]

            header = f"> {user_text}\n" if user_text else ""
            requests.post(followup_url, json={"content": (header + chat_reply)[:1950]})
            return

        # 5. 若是 Record 模式 -> 處理漏空提醒或齊料預覽（絕不盲寫入表）
        status = result.get("status", "ready")
        writes = result.get("writes", [])
        reply_text = result.get("reply", "")

        if status == "missing" or not writes:
            # 暫存不完整草稿，等待用戶補充
            if writes:
                with PENDING_LOCK:
                    PENDING_WRITES[user_id] = {"writes": writes, "original_text": user_text}
            header = f"> {user_text}\n" if user_text else ""
            requests.post(followup_url, json={"content": (header + reply_text)[:1950]})
            return

        # 齊料：存入待確認草稿，等待用戶回覆 /t ok
        with PENDING_LOCK:
            PENDING_WRITES[user_id] = {"writes": writes, "original_text": user_text}

        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply_text)[:1950]})

    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

@app.route("/")
def home():
    return "Personal Butler Discord Direct Slash API is Online!", 200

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
            "description": "輸入文字記錄、確認或傾計查詢",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字（記錄 / 覆 ok 確認 / 傾計問問題）", "type": 3, "required": True}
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
        threading.Thread(target=handle_slash_command_bg, args=(data,), daemon=True).start()
        return jsonify({"type": 5})

    return jsonify({"type": 1})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
