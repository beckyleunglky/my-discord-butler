import os
import re
import json
import base64
import threading
import traceback
from itertools import islice
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytz
import requests
from flask import Flask, request, jsonify, render_template_string
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

DISCORD_PUBLIC_KEY = os.environ.get("DISCORD_PUBLIC_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")
APP_PIN = os.environ.get("APP_PIN", "1234")

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_DRAFTS = {}
CHAT_HISTORY = []

DEFAULT_PAYMENTS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return str(val).strip() if val is not None else default

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            payload = res.json()
            if isinstance(payload, list):
                return sheet_name, payload
            if isinstance(payload, dict):
                return sheet_name, payload.get("values") or payload.get("data") or []
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_all_payment_methods(acc_rows):
    methods = list(DEFAULT_PAYMENTS)
    for r in acc_rows:
        pm = get_col(r, 6)
        if pm and pm not in ["付款方式", "-", "未註明"] and pm not in methods:
            methods.append(pm)
    return methods

def compute_all_stats(history_data, current_date):
    current_month = current_date[:7]
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])
    acc_rows = history_data.get("accounting", [])
    skin_rows = history_data.get("skincare", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(get_col(r, 0)) == current_date:
            food = get_col(r, 2)
            portion = get_col(r, 3)
            if food:
                today_foods.append(f"{food}({portion})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    weights = []
    today_med_items = []
    for r in med_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        item = to_trad_text(get_col(r, 2))
        val_raw = to_trad_text(get_col(r, 3))
        if d_str == current_date and item:
            today_med_items.append(f"{item}:{val_raw}")
        if item == "體重":
            w = parse_num(val_raw)
            if w > 0:
                weights.append((d_str, w))

    latest_weight = weights[-1][1] if weights else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0
    remain_p = round(max(0.0, target_p - total_p), 1)

    today_spend = 0.0
    month_spend = 0.0
    cat_breakdown = {}
    pay_breakdown = {}
    inventory = {}

    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = get_col(r, 1) or "其他"
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pm = get_col(r, 6) or "未註明"
        io_val = parse_num(get_col(r, 7))

        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            cat_breakdown[cat] = round(cat_breakdown.get(cat, 0.0) + amt, 1)
            if amt > 0:
                pay_breakdown[pm] = round(pay_breakdown.get(pm, 0.0) + amt, 1)
        if item and io_val != 0:
            inventory[item] = round(inventory.get(item, 0.0) + io_val, 1)

    active_inventory = {k: (int(v) if v.is_integer() else v) for k, v in inventory.items() if v != 0}

    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        if d_str == current_date:
            today_skin.append(f"{get_col(r, 1)}:{get_col(r, 2)}")
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "intake": {
            "今日食物": today_foods,
            "已攝取蛋白質_g": round(total_p, 1),
            "已攝取鐵質_mg": round(total_fe, 1),
            "已攝取熱量_kcal": round(total_kcal, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": remain_p
        },
        "medical": {
            "最新體重_kg": latest_weight,
            "今日已測指標": today_med_items
        },
        "accounting": {
            "今日開支": round(today_spend, 1),
            "本月開支": round(month_spend, 1),
            "本月各類別開支": cat_breakdown,
            "本月各付款方式開支": pay_breakdown,
            "現有庫存結餘": active_inventory
        },
        "skincare": {
            "今日護膚": today_skin,
            "本月護膚天數": len(month_skin_days)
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

def build_record_prompt(payment_methods):
    pm_str = "、".join(payment_methods)
    return f"""
你係我嘅「私人生活總管（極速錄入與預覽引擎）」。
【說話風格（極重要）】
極度精簡、直接了當！嚴禁講任何開場白、表情寒暄或點評廢話，亦嚴禁自動附帶任何底部統計 Summary。

你必須嚴格輸出純 JSON 格式：
{{
  "intent": "record 或 chat",
  "missing_fields": ["漏空的必填資料名稱，齊全則為空陣列 []"],
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [["欄位1", "欄位2", "..."]]
    }}
  ],
  "preview_text": "齊料時用極簡條列式列出即將寫入的資料，結尾加：回覆 ok 確認入表"
}}

### 【判斷意圖】
- 如果用戶只是問問題、查詢過往紀錄（例如「11月24日的消費」、「今日欠幾多蛋白質？」、「食乜好？」）或純粹傾計，將 "intent" 設為 "chat"（其餘留空）。
- 如果用戶要新增紀錄（飲食、體重、開支、庫存、護膚）或上傳圖片，將 "intent" 設為 "record"，並嚴格按以下規則處理：

### 【4 個分頁欄位與防漏空規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 只要用戶講出食物或飲品名，AI 必須自動補齊合理標準份量並自動估算蛋白質（如 10g）、鐵質（如 1.8mg）、熱量（如 120kcal），絕不可要求用戶填寫營養素！除非用戶完全無講食咗乜，否則 missing_fields 必為 []。

2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 類別 填 磅重 或 驗血；項目 填繁體指標名；數值 填純數值連單位。多張長截圖自動去重。

3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 消費類別 嚴格歸類為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（洗面乳、護膚品、日用品歸「個人護理」）。
   - 數量 填純數字（預設 1）；單價 與 總金額 填純數字（純出庫填 0）；出/入庫 填帶正負號純數字（買入囤貨填 +數量，開新/用完填 -數量，即時消費填 0）。
   - 付款方式 必須對應指定選項：{pm_str}（純出庫填 -）。
   - **必填檢查：** 若是開支消費（非純出庫），必須有「項目」、「總金額」（香港港鐵車資若無寫銀碼可按成人八達通標準車費自動估算）及「付款方式」。若缺少「總金額」或「付款方式」，必須放入 missing_fields 並留空 writes！

4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 必須有「早/晚」（若用戶未寫且無法由對話判斷，列入 missing_fields）及「使用產品」。使用儀器mode 無則填 無，皮膚狀況 無則填 -。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額與付款方式時，同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 與 總金額 0，付款方式 -，出/入庫 -1）。
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活拍檔兼顧問，用自然、地道、輕鬆好傾嘅香港廣東話同我對話（就好似醒目貼心嘅朋友咁）。
【對話原則】
1. 絕對唔好講機械人式開場白，直接切入重點回答問題。
2. 結合系統提供嘅「全表精準統計數據」與「歷史明細」精準回答查詢（例如查某一日嘅消費明細、分析飲食營養缺口、護膚配搭建議或庫存狀況），數字必須 100% 準確。
3. 除非我主動問起統計，否則唔好喺每次對話結尾硬塞冰冷嘅數據報表。
"""

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_active_gemini_models():
    # 優先使用官方永久指向最新現役版本的別名，完全不寫死過期舊版本號
    aliases = ["models/gemini-flash-latest", "models/gemini-pro-latest"]
    if not GEMINI_API_KEY:
        return aliases
    try:
        res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=8)
        if res.status_code == 200:
            dynamic_models = []
            for m in res.json().get("models", []):
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "gemini" in name:
                    if not any(old in name for old in ["1.0", "1.5", "2.0", "2.5-pro", "2.5-flash-lite", "vision", "embedding"]):
                        if name not in aliases:
                            dynamic_models.append(name)
            return aliases + dynamic_models
    except Exception:
        pass
    return aliases

def call_gemini_text_or_vision(sys_prompt, user_prompt, image_blobs=None):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": sys_prompt + "\n\n" + user_prompt}]
    if image_blobs:
        for mime, b64 in image_blobs:
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    models_to_try = get_active_gemini_models()
    last_err = ""
    for model_path in models_to_try:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            candidates = res.json().get("candidates", [])
            if candidates:
                return candidates[0]["content"]["parts"][0]["text"].strip()
        last_err = f"({res.status_code}) {res.text[:250]}"
    raise Exception(f"Gemini 暫時無法連線: {last_err}")

def call_groq_chat_fallback(sys_prompt, user_prompt):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"
    models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
    avail = [
        m["id"] for m in models_res.json().get("data", [])
        if not any(b in m["id"] for b in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
    ]
    preferred = [m for m in avail if any(k in m for k in ["70b", "maverick", "scout", "8b"])] + avail
    last_err = ""
    for m_id in preferred:
        payload = {
            "model": m_id,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt}
            ],
            "temperature": 0.4,
            "max_tokens": 1500
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=25)
        if res.status_code == 200:
            return res.json()["choices"][0]["message"]["content"].strip()
        last_err = f"({res.status_code}) {res.text[:200]}"
    raise Exception(f"備援模型繁忙: {last_err}")

def call_record_ai(sys_prompt, user_prompt, image_blobs=None):
    if GROQ_API_KEY:
        headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
        base_url = "https://api.groq.com/openai/v1"
        try:
            models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
            avail = [
                m["id"] for m in models_res.json().get("data", [])
                if not any(b in m["id"] for b in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
            ]
            if image_blobs:
                user_content = [{"type": "text", "text": user_prompt}]
                for mime, b64 in image_blobs:
                    user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                candidates = [m for m in avail if any(k in m for k in ["scout", "maverick", "vision", "llama-4", "vl"])] + avail
            else:
                user_content = user_prompt
                candidates = [m for m in avail if any(k in m for k in ["70b", "maverick", "scout", "8b"])] + avail

            for m_id in candidates:
                payload = {
                    "model": m_id,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_content}
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.1,
                    "max_tokens": 2048
                }
                res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
                if res.status_code == 200:
                    raw_text = res.json()["choices"][0]["message"]["content"]
                    try:
                        return extract_json_safely(raw_text)
                    except Exception:
                        continue
        except Exception as e:
            print(f"Groq 錄入切換備援: {e}")

    raw_gemini = call_gemini_text_or_vision(sys_prompt, user_prompt, image_blobs)
    return extract_json_safely(raw_gemini)

def process_user_message(session_id, user_text, image_blobs=None):
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    clean_cmd = user_text.strip().lower()
    draft = PENDING_DRAFTS.get(session_id)

    if draft and clean_cmd in ["ok", "確認", "确认", "yes", "y", "好", "入表", "確認入表"]:
        write_failed = False
        for job in draft.get("writes", []):
            if job.get("sheet") and job.get("rows"):
                if not write_to_sheet(job["sheet"], job["rows"]):
                    write_failed = True
        del PENDING_DRAFTS[session_id]
        return "⚠️ 寫入 Google Sheets 失敗，請稍後再試" if write_failed else "✅ 已正式寫入 Google Sheets"

    if draft and clean_cmd in ["cancel", "取消", "算了", "唔入", "del", "刪除"]:
        del PENDING_DRAFTS[session_id]
        return "🗑️ 已取消該筆待確認紀錄"

    history_data = read_all_sheets_fast()
    all_stats = compute_all_stats(history_data, current_date)
    payment_methods = get_all_payment_methods(history_data.get("accounting", []))
    trimmed_history = {k: ([v[0]] + v[-35:] if len(v) > 36 else v) for k, v in history_data.items()}

    combined_input = user_text
    if draft:
        combined_input = f"【用戶針對上一筆待確認預覽的補充或修改】\n上一筆預覽：{draft.get('preview_text')}\n用戶補充/修改：{user_text}"

    record_sys = build_record_prompt(payment_methods)
    record_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}

【各分頁現有歷史數據參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶輸入】
{combined_input if combined_input else "（用戶上傳了相片，請自動識別並歸類）"}
"""
    parsed = call_record_ai(record_sys, record_prompt, image_blobs)

    if parsed.get("intent") == "chat" and not image_blobs and not draft:
        recent_chat = "\n".join(CHAT_HISTORY[-6:])
        chat_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}（當前時間：{current_time}）

【4 大分頁即時統計摘要】
{json.dumps(all_stats, ensure_ascii=False)}

【各分頁完整歷史紀錄（可精準查詢任何日期明細）】
{json.dumps(history_data, ensure_ascii=False)}

【最近對話記憶】
{recent_chat}

【用戶最新訊息】
{user_text}
"""
        try:
            reply = call_gemini_text_or_vision(CHAT_SYSTEM_PROMPT, chat_prompt)
        except Exception:
            reply = call_groq_chat_fallback(CHAT_SYSTEM_PROMPT, chat_prompt)

        CHAT_HISTORY.append(f"用戶：{user_text}")
        CHAT_HISTORY.append(f"助手：{reply}")
        return reply

    missing = parsed.get("missing_fields", [])
    writes = parsed.get("writes", [])
    preview = parsed.get("preview_text", "").strip()

    if missing:
        PENDING_DRAFTS[session_id] = {"writes": writes, "preview_text": preview or combined_input}
        return f"⚠️ 缺少 {'、'.join(missing)}，請補充"

    if writes:
        PENDING_DRAFTS[session_id] = {"writes": writes, "preview_text": preview}
        return preview if preview else "資料已備妥，回覆 ok 確認入表"

    return parsed.get("preview_text") or "未能識別可寫入的紀錄，請再說明"

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_id = interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "default"
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    image_blobs = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                try:
                    img_res = requests.get(att_info["url"], timeout=15)
                    mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                    b64 = base64.b64encode(img_res.content).decode("utf-8")
                    image_blobs.append((mime, b64))
                except Exception as e:
                    print(f"下載圖片失敗: {e}")

    try:
        reply_text = process_user_message(f"discord_{user_id}", user_text, image_blobs)
        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply_text)[:1950]})
    except Exception as e:
        traceback.print_exc()
        requests.post(followup_url, json={"content": f"⚠️ 處理異常：{str(e)}"})

WEBAPP_HTML = """
<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>PersonalButler</title>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: #0f172a; color: #f8fafc; display: flex; flex-direction: column; height: 100dvh; }
  .header { background: #1e293b; padding: 14px 16px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; }
  .header h1 { margin: 0; font-size: 18px; color: #38bdf8; }
  .dashboard { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding: 10px 12px; background: #1e293b; border-bottom: 1px solid #334155; }
  .card { background: #0f172a; padding: 10px 8px; border-radius: 10px; text-align: center; border: 1px solid #334155; }
  .card .label { font-size: 11px; color: #94a3b8; margin-bottom: 4px; }
  .card .val { font-size: 15px; font-weight: 700; color: #f8fafc; }
  .chat-box { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 14px; border-radius: 14px; font-size: 14px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #2563eb; color: #fff; border-bottom-right-radius: 4px; }
  .msg.bot { align-self: flex-start; background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 6px; padding: 8px 12px; overflow-x: auto; background: #0f172a; border-top: 1px solid #1e293b; }
  .q-btn { background: #1e293b; color: #cbd5e1; border: 1px solid #334155; border-radius: 16px; padding: 6px 12px; font-size: 12px; white-space: nowrap; cursor: pointer; }
  .q-btn:active { background: #334155; }
  .input-area { background: #1e293b; padding: 10px 12px; display: flex; gap: 8px; align-items: center; border-top: 1px solid #334155; }
  .input-area input[type="text"] { flex: 1; background: #0f172a; border: 1px solid #334155; color: #fff; padding: 10px 12px; border-radius: 20px; font-size: 15px; outline: none; }
  .icon-btn { background: #334155; color: #fff; border: none; border-radius: 50%; width: 40px; height: 40px; font-size: 18px; cursor: pointer; display: flex; align-items: center; justify-content: center; }
  .send-btn { background: #38bdf8; color: #0f172a; font-weight: bold; }
  .preview-imgs { display: flex; gap: 6px; padding: 6px 12px; background: #1e293b; }
  .preview-imgs img { height: 48px; border-radius: 6px; border: 1px solid #38bdf8; }
  #login-screen { position: fixed; inset: 0; background: #0f172a; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 99; padding: 20px; }
  #login-screen input { padding: 12px; font-size: 18px; text-align: center; border-radius: 10px; border: 1px solid #334155; background: #1e293b; color: #fff; margin: 14px 0; width: 200px; }
  #login-screen button { padding: 10px 28px; font-size: 16px; border-radius: 10px; border: none; background: #38bdf8; color: #0f172a; font-weight: bold; cursor: pointer; }
</style>
</head>
<body>

<div id="login-screen">
  <h2 style="color:#38bdf8;margin:0;">🤖 PersonalButler</h2>
  <p style="color:#94a3b8;font-size:13px;">請輸入專屬 PIN 密碼</p>
  <input type="password" id="pin-input" placeholder="PIN 碼" inputmode="numeric">
  <button onclick="login()">進入總管</button>
</div>

<div class="header">
  <h1>🤖 PersonalButler</h1>
  <button class="q-btn" onclick="loadStats()">🔄 刷新</button>
</div>

<div class="dashboard">
  <div class="card"><div class="label">尚差蛋白質</div><div class="val" id="stat-p">-- g</div></div>
  <div class="card"><div class="label">今日開支</div><div class="val" id="stat-today">$--</div></div>
  <div class="card"><div class="label">本月開支</div><div class="val" id="stat-month">$--</div></div>
</div>

<div class="chat-box" id="chat-box">
  <div class="msg bot">👋 隨時直接打字或按 📷 上傳最多 3 張相片！記帳會先預覽，覆 ok 先正式入表。</div>
</div>

<div class="preview-imgs" id="img-preview" style="display:none;"></div>

<div class="quick-bar">
  <button class="q-btn" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="q-btn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="q-btn" onclick="quickSend('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button>
  <button class="q-btn" onclick="quickSend('現有庫存結餘係幾多？')">📦 查庫存</button>
</div>

<div class="input-area">
  <input type="file" id="file-input" accept="image/*" multiple style="display:none" onchange="handleFiles(this.files)">
  <button class="icon-btn" onclick="document.getElementById('file-input').click()">📷</button>
  <input type="text" id="msg-input" placeholder="輸入記帳、飲食或問題..." onkeypress="if(event.key==='Enter') sendMsg()">
  <button class="icon-btn send-btn" onclick="sendMsg()">➤</button>
</div>

<script>
let savedPin = localStorage.getItem("butler_pin") || "";
let selectedImages = [];

if (savedPin) {
  document.getElementById("login-screen").style.display = "none";
  loadStats();
}

function login() {
  const pin = document.getElementById("pin-input").value.trim();
  if (!pin) return;
  localStorage.setItem("butler_pin", pin);
  savedPin = pin;
  document.getElementById("login-screen").style.display = "none";
  loadStats();
}

async function loadStats() {
  try {
    const res = await fetch("/api/stats", { headers: { "X-App-Pin": savedPin } });
    if (res.status === 401) {
      localStorage.removeItem("butler_pin");
      location.reload();
      return;
    }
    const data = await res.json();
    document.getElementById("stat-p").innerText = data.intake["尚差蛋白質_g"] + " g";
    document.getElementById("stat-today").innerText = "$" + data.accounting["今日開支"];
    document.getElementById("stat-month").innerText = "$" + data.accounting["本月開支"];
  } catch (e) {}
}

function handleFiles(files) {
  selectedImages = [];
  const prev = document.getElementById("img-preview");
  prev.innerHTML = "";
  const list = Array.from(files).slice(0, 3);
  if (!list.length) { prev.style.display = "none"; return; }
  prev.style.display = "flex";
  list.forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      const dataUrl = e.target.result;
      const parts = dataUrl.split(",");
      const mime = parts[0].match(/:(.*?);/)[1];
      selectedImages.push({ mime: mime, b64: parts[1] });
      const img = document.createElement("img");
      img.src = dataUrl;
      prev.appendChild(img);
    };
    reader.readAsDataURL(file);
  });
}

function appendMsg(text, cls) {
  const box = document.getElementById("chat-box");
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerText = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return div;
}

function quickSend(txt) {
  document.getElementById("msg-input").value = txt;
  sendMsg();
}

async function sendMsg() {
  const input = document.getElementById("msg-input");
  const text = input.value.trim();
  if (!text && !selectedImages.length) return;

  appendMsg(text || `[傳送了 ${selectedImages.length} 張相片]`, "user");
  input.value = "";
  const imgsToSend = [...selectedImages];
  selectedImages = [];
  document.getElementById("img-preview").style.display = "none";
  document.getElementById("file-input").value = "";

  const loadingDiv = appendMsg("⏳ 處理中...", "bot");
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Pin": savedPin },
      body: JSON.stringify({ text: text, images: imgsToSend })
    });
    if (res.status === 401) {
      localStorage.removeItem("butler_pin");
      location.reload();
      return;
    }
    const data = await res.json();
    loadingDiv.innerText = data.reply || "完成";
    loadStats();
  } catch (e) {
    loadingDiv.innerText = "⚠️ 連線超時，請重試";
  }
}
</script>
</body>
</html>
"""

@app.route("/")
def home():
    return "Personal Butler API & WebApp is Online!", 200

@app.route("/app")
def webapp():
    return render_template_string(WEBAPP_HTML)

@app.route("/api/stats")
def api_stats():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
    history_data = read_all_sheets_fast()
    return jsonify(compute_all_stats(history_data, current_date))

@app.route("/api/chat", methods=["POST"])
def api_chat():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    user_text = str(body.get("text", "")).strip()
    imgs = body.get("images", [])
    image_blobs = [(i.get("mime", "image/jpeg"), i.get("b64", "")) for i in imgs if i.get("b64")]
    try:
        reply = process_user_message("webapp_owner", user_text, image_blobs)
        return jsonify({"reply": reply})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"reply": f"⚠️ 處理異常：{str(e)}"})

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
