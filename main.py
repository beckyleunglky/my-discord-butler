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
PENDING_WRITES = {}
CHAT_HISTORY = {}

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

def col(row, idx, default=""):
    for i, val in enumerate(row):
        if i == idx:
            return str(val).strip()
    return default

def normalize_date_str(raw_val):
    s = str(raw_val).strip()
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
    m = re.search(r"[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def parse_signed_num(val_str):
    m = re.search(r"[+-]?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def fetch_single_sheet(sheet_name, full=False):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            raw_json = res.json()
            if isinstance(raw_json, list):
                values = raw_json
            elif isinstance(raw_json, dict):
                values = raw_json.get("values") or raw_json.get("data") or raw_json.get("rows") or []
            else:
                values = []
            if not full and len(values) > 41:
                header = list(islice(values, 0, 1))
                tail = list(islice(values, max(1, len(values) - 40), None))
                values = header + tail
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(lambda s: fetch_single_sheet(s, full=True), sheets)
    return dict(results)

def get_all_payment_methods(acc_rows):
    methods = list(DEFAULT_PAYMENTS)
    for r in acc_rows:
        pm = col(r, 6)
        if pm and pm not in ["付款方式", "-", "未註明"] and pm not in methods:
            methods.append(pm)
    return methods

def calc_all_sheets_summary(history_data, current_date):
    current_month = current_date[:7]
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])
    acc_rows = history_data.get("accounting", [])
    skin_rows = history_data.get("skincare", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        d_str = normalize_date_str(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        if d_str == current_date:
            today_foods.append(f"{col(r,2)}({col(r,3)})")
            total_p += parse_num(col(r, 4))
            total_fe += parse_num(col(r, 5))
            total_kcal += parse_num(col(r, 6))

    weights = []
    today_med_items = []
    for r in med_rows:
        d_str = normalize_date_str(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        item_name = to_trad_text(col(r, 2))
        val_str = to_trad_text(col(r, 3))
        if d_str == current_date:
            today_med_items.append(f"{item_name}:{val_str}")
        if item_name == "體重":
            w = parse_num(val_str)
            if w > 0:
                weights.append((d_str, w))

    latest_weight = weights[-1][1] if weights else None
    prev_weight = weights[-2][1] if len(weights) >= 2 else None
    weight_diff = round(latest_weight - prev_weight, 2) if (latest_weight and prev_weight) else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    today_spend, month_spend = 0.0, 0.0
    cat_spend = {}
    pay_spend = {}
    inventory = {}
    for r in acc_rows:
        d_str = normalize_date_str(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = col(r, 1) or "其他"
        item = col(r, 2)
        amt = parse_num(col(r, 5))
        pm = col(r, 6) or "未註明"
        stock_delta = parse_signed_num(col(r, 7))
        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 2)
            if pm != "-":
                pay_spend[pm] = round(pay_spend.get(pm, 0.0) + amt, 2)
        if item and stock_delta != 0:
            inventory[item] = round(inventory.get(item, 0.0) + stock_delta, 1)

    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)
        if d_str == current_date:
            today_skin.append(f"{col(r,1)}:{col(r,2)}")

    return {
        "intake": {
            "今日食物": today_foods,
            "已累計蛋白質_g": round(total_p, 1),
            "已累計鐵質_mg": round(total_fe, 1),
            "已累計熱量_kcal": round(total_kcal, 1),
            "蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1)
        },
        "medical_record": {
            "最新體重_kg": latest_weight,
            "較上次變化_kg": weight_diff,
            "今日已記錄指標": today_med_items
        },
        "accounting": {
            "今日開支": round(today_spend, 2),
            "本月開支": round(month_spend, 2),
            "本月各類別開支": cat_spend,
            "本月各付款方式開支": pay_spend,
            "現有物品淨庫存": inventory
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
                _, latest_values = fetch_single_sheet("medical record", full=True)
                for r in latest_values:
                    d_str = normalize_date_str(col(r, 0))
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                        seen_keys.add(f"{d_str}|{to_trad_text(col(r, 1))}|{to_trad_text(col(r, 2))}")
            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d_str = normalize_date_str(col(row, 0))
                    trad_cat = to_trad_text(col(row, 1))
                    trad_item = to_trad_text(col(row, 2))
                    trad_val = to_trad_text(col(row, 3))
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

def build_record_prompt(payment_methods):
    pm_list_str = "、".join(payment_methods)
    return f"""
你係我嘅「私人生活資料錄入員」。
【說話風格（極重要）】
極度精簡、直接了當，嚴禁講任何開場白、表情符號廢話或結尾點評，只報漏空提醒、預覽欄位或確認結果！

【核心鐵律：漏空先提醒 ➔ 齊料先預覽 ➔ 用戶確認先入表】
1. 若用戶提供嘅資料有「必填欄位漏空」（例如記帳漏咗「總金額」或「付款方式」、護膚漏咗「早/晚」），status 必須填 "missing"，"writes" 留空 []，喺 "reply" 直接指出漏咗邊項資料請用戶補充。
   （例外：香港地鐵車資若已寫起點與終點及付款方式但無寫銀碼，請自動按最新港鐵成人八達通車費估算填入，唔算漏空。）
2. 若所有必填資料已齊全，status 必須填 "preview"，"writes" 填入完整預備寫入資料，喺 "reply" 逐行簡潔列出即將寫入嘅所有欄位內容，最後加一句：「確認請覆 ok（或輸入修改內容）」！
3. 若用戶係針對剛才預覽發出修改指令，請合併修改並再出一次 "preview"。

嚴格輸出純 JSON 格式：
{{
  "status": "missing 或 preview",
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [["欄位1", "欄位2", "..."]]
    }}
  ],
  "reply": "極簡漏空提醒 或 完整欄位預覽清單"
}}

### 【4 個分頁與嚴格欄位規則】
1. **分頁 intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量（全必填，估算營養值，如 10g、1.8mg、120kcal）
2. **分頁 medical record（4 欄）：** 日期 | 類別 | 項目 | 數值（類別填 磅重 或 驗血，指標全轉繁體，同日去重）
3. **分頁 accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 消費類別嚴格填：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（洗面乳、護膚品、日用品歸「個人護理」）。
   - 付款方式必須由以下指定選項匹配：{pm_list_str}（若用戶無提及且非純出庫，必須判為 missing 提醒補充付款方式！若用戶提及「0012」自動轉「BOC 0012」、「淘寶/tb」轉「TB」）。
   - 出/入庫填帶正負號純數字：入庫填 +數量（如 +3）；開新/用完出庫填 -數量（如 -1）；即時消費無庫存填 0。
4. **分頁 skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況（早/晚 必填，12:00 前早、12:00 後晚；儀器無填 無；狀況無填 -）

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，同步寫入對應分頁及 accounting（出/入庫填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價與總金額 0，付款方式 -，出/入庫 -1）。
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活顧問拍檔，說話風格自然、地道、聰明有洞察力（像一位細心又風趣嘅朋友，用自然流暢嘅廣東話對答）。
1. 根據系統提供嘅 4 大分頁真實統計數據與最近紀錄，精準回答用戶嘅查詢、健康飲食建議、護膚配搭分析或理財開支疑問。
2. 回答精準有重點，適時主動畀 1 句實用建議，唔好機械式背誦數據，亦唔好寫成又長又悶嘅報告。
"""

def get_valid_gemini_models():
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        res = requests.get(url, timeout=10)
        if res.status_code == 200:
            models = []
            for m in res.json().get("models", []):
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "gemini" in name:
                    if not any(bad in name for bad in ["1.0", "1.5", "2.0", "2.5-flash-lite", "embedding", "imagen", "veo", "aqa", "tts"]):
                        models.append(name)
            preferred = [m for m in models if "flash" in m and "lite" not in m]
            lites = [m for m in models if "lite" in m]
            others = [m for m in models if m not in preferred and m not in lites]
            if preferred or lites or others:
                return preferred + lites + others
    except Exception as e:
        print(f"查詢 Gemini 模型清單失敗: {e}")
    return ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-pro"]

def call_gemini_engine(user_prompt, system_instruction, image_items=None):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": system_instruction + "\n\n" + user_prompt}]
    if image_items:
        for item in image_items:
            if item.get("b64"):
                parts.append({"inline_data": {"mime_type": item.get("mime", "image/jpeg"), "data": item["b64"]}})
            elif item.get("url"):
                img_res = requests.get(item["url"], timeout=15)
                mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                b64 = base64.b64encode(img_res.content).decode("utf-8")
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    candidate_models = get_valid_gemini_models()
    last_err = ""
    for m_name in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                return cands[0]["content"]["parts"][0]["text"].strip()
        last_err = f"({res.status_code}) {res.text[:250]}"
    raise Exception(f"Gemini 模型暫時繁忙: {last_err}")

def call_groq_engine(user_prompt, system_instruction, image_items=None):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"
    models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
    avail_ids = [
        m["id"] for m in models_res.json().get("data", [])
        if not any(bad in m["id"] for bad in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])
    ]
    if image_items:
        user_content = [{"type": "text", "text": user_prompt}]
        for item in image_items:
            if item.get("b64"):
                data_uri = f"data:{item.get('mime', 'image/jpeg')};base64,{item['b64']}"
                user_content.append({"type": "image_url", "image_url": {"url": data_uri}})
            elif item.get("url"):
                user_content.append({"type": "image_url", "image_url": {"url": item["url"]}})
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
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.2,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            return res.json()["choices"][0]["message"]["content"].strip()
        last_err = f"({res.status_code}) {res.text[:250]}"
    raise Exception(f"Groq 模型暫時繁忙: {last_err}")

def is_record_intent(user_text, has_images, has_pending):
    if has_images or has_pending:
        return True
    t = user_text.strip()
    if any(t.endswith(q) or t.startswith(q) for q in ["?", "？", "點算", "好唔好", "幾多", "邊度", "點解", "可唔可以", "有咩", "仲差", "剩返", "幫我睇", "分析", "建議"]):
        return False
    record_hints = [
        "食咗", "飲咗", "早餐", "午餐", "晚餐", "下午茶", "宵夜", "買咗", "洗咗", "車資", "地鐵", "巴士", "的士", "uber",
        "八達通", "現金", "earn more", "0012", "easy", "red", "clear", "tb", "淘寶", "開咗", "用完", "體重", "kg",
        "護膚", "用咗", "精華", "洗面", "面霜", "類別", "$", "蚊", "元", "ml", "g", "粒", "支", "盒"
    ]
    tl = t.lower()
    return any(k in tl for k in record_hints)

def format_preview_lines(writes):
    lines = ["📋 **請確認以下寫入內容：**"]
    for w in writes:
        sh = w.get("sheet", "")
        for r in w.get("rows", []):
            lines.append(f"• `[{sh}]` " + " | ".join(str(x) for x in r))
    lines.append("\n確認入表請覆 **`ok`**（取消請覆 **`取消`**，或直接打修改內容）")
    return "\n".join(lines)

def process_user_request(session_key, user_text, image_items=None):
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    cmd = user_text.strip().lower()
    if cmd in ["ok", "確認", "confirm", "yes", "好", "入表"]:
        pending = PENDING_WRITES.pop(session_key, None)
        if not pending:
            return "目前無待確認嘅紀錄。"
        write_failed = False
        for write_job in pending:
            target_sheet = write_job.get("sheet")
            rows_to_add = write_job.get("rows", [])
            if target_sheet and rows_to_add:
                if not write_to_sheet(target_sheet, rows_to_add):
                    write_failed = True
        return "⚠️ Google Sheets 寫入連線異常，請稍後再試。" if write_failed else "✅ 已確認並正式寫入 Google Sheets！"

    if cmd in ["取消", "cancel", "no", "唔要", "算"]:
        if PENDING_WRITES.pop(session_key, None):
            return "🗑️ 已取消該筆待寫入紀錄。"
        return "目前無待取消嘅紀錄。"

    history_data = read_all_sheets_fast()
    all_stats = calc_all_sheets_summary(history_data, current_date)
    payment_methods = get_all_payment_methods(history_data.get("accounting", []))
    has_images = bool(image_items)
    pending_existing = PENDING_WRITES.get(session_key)

    if is_record_intent(user_text, has_images, bool(pending_existing)):
        record_sys = build_record_prompt(payment_methods)
        pending_ctx = f"\n【用戶上一筆待確認預覽（若用戶正在補充漏空或修改，請與此合併）】\n{json.dumps(pending_existing, ensure_ascii=False)}" if pending_existing else ""
        user_prompt = f"【系統真實香港時間】日期：{current_date}｜時間：{current_time}{pending_ctx}\n【用戶最新輸入】{user_text}"
        try:
            raw_out = call_groq_engine(user_prompt, record_sys, image_items)
            result = extract_json_safely(raw_out)
        except Exception as e:
            if GEMINI_API_KEY:
                raw_out = call_gemini_engine(user_prompt, record_sys, image_items)
                result = extract_json_safely(raw_out)
            else:
                raise e

        status = result.get("status", "preview")
        writes = result.get("writes", [])
        if status == "missing" or not writes:
            return result.get("reply", "請補充漏空資料。")
        PENDING_WRITES[session_key] = writes
        return format_preview_lines(writes)
    else:
        trimmed_history = {}
        for k, v in history_data.items():
            if len(v) > 26:
                trimmed_history[k] = list(islice(v, 0, 1)) + list(islice(v, len(v) - 25, None))
            else:
                trimmed_history[k] = v

        past_turns = CHAT_HISTORY.get(session_key, [])[-6:]
        conv_str = "\n".join([f"{m['role']}: {m['text']}" for m in past_turns])
        chat_prompt = f"""
【系統真實香港時間】日期：{current_date}｜時間：{current_time}
【4 大分頁精準統計】{json.dumps(all_stats, ensure_ascii=False)}
【各分頁最近紀錄參考】{json.dumps(trimmed_history, ensure_ascii=False)}
【近期對話】{conv_str}
【用戶提問】{user_text}
"""
        if GEMINI_API_KEY:
            try:
                reply_text = call_gemini_engine(chat_prompt, CHAT_SYSTEM_PROMPT, None)
            except Exception:
                reply_text = call_groq_engine(chat_prompt, CHAT_SYSTEM_PROMPT, None)
        else:
            reply_text = call_groq_engine(chat_prompt, CHAT_SYSTEM_PROMPT, None)

        past_turns.append({"role": "User", "text": user_text})
        past_turns.append({"role": "Butler", "text": reply_text})
        CHAT_HISTORY[session_key] = past_turns[-8:]
        return reply_text

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_id = interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "default_user"
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    image_items = []
    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                image_items.append({"url": att_info["url"]})

    try:
        reply_text = process_user_request(f"discord_{user_id}", user_text, image_items)
        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply_text)[:1950]})
    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 處理異常：{str(e)}"})

WEBAPP_HTML = """
<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Personal Butler</title>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: #0f172a; color: #f8fafc; display: flex; flex-direction: column; height: 100dvh; }
  .header { background: #1e293b; padding: 14px 16px; border-bottom: 1px solid #334155; }
  .title-row { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
  .title { font-size: 18px; font-weight: 700; color: #38bdf8; }
  .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  .stat-card { background: #0f172a; padding: 8px; border-radius: 10px; text-align: center; border: 1px solid #334155; }
  .stat-val { font-size: 15px; font-weight: 700; color: #34d399; }
  .stat-lbl { font-size: 11px; color: #94a3b8; margin-top: 2px; }
  .chat-box { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 14px; border-radius: 16px; font-size: 14px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #0284c7; color: #fff; border-bottom-right-radius: 4px; }
  .msg.bot { align-self: flex-start; background: #1e293b; color: #f1f5f9; border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 6px; padding: 8px 12px; overflow-x: auto; background: #0f172a; }
  .q-btn { background: #1e293b; color: #cbd5e1; border: 1px solid #334155; padding: 6px 12px; border-radius: 99px; font-size: 12px; white-space: nowrap; cursor: pointer; }
  .q-btn.ok { background: #059669; color: #fff; border-color: #059669; font-weight: 600; }
  .input-area { background: #1e293b; padding: 10px 12px; display: flex; gap: 8px; align-items: center; border-top: 1px solid #334155; }
  .cam-btn { background: #334155; color: #f8fafc; border: none; border-radius: 12px; width: 42px; height: 42px; font-size: 20px; cursor: pointer; display: flex; align-items: center; justify-content: center; position: relative; }
  .badge { position: absolute; top: -4px; right: -4px; background: #ef4444; color: #fff; font-size: 10px; border-radius: 50%; width: 18px; height: 18px; display: none; align-items: center; justify-content: center; font-weight: bold; }
  input[type="text"] { flex: 1; background: #0f172a; border: 1px solid #334155; color: #fff; padding: 10px 14px; border-radius: 12px; font-size: 15px; outline: none; }
  .send-btn { background: #0284c7; color: #fff; border: none; border-radius: 12px; padding: 0 16px; height: 42px; font-weight: 600; font-size: 14px; cursor: pointer; }
  #login-overlay { position: fixed; inset: 0; background: #0f172a; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 99; padding: 20px; }
  #login-overlay input { width: 200px; text-align: center; font-size: 20px; letter-spacing: 4px; margin: 16px 0; }
</style>
</head>
<body>
<div id="login-overlay">
  <div style="font-size:22px;font-weight:700;color:#38bdf8;">🔐 Personal Butler</div>
  <div style="font-size:13px;color:#94a3b8;margin-top:6px;">請輸入專屬 PIN 密碼</div>
  <input type="password" id="pin-input" placeholder="••••" inputmode="numeric">
  <button class="send-btn" onclick="unlock()">進入總管</button>
</div>

<div class="header">
  <div class="title-row">
    <div class="title">🤖 Personal Butler</div>
    <button class="q-btn" onclick="refreshStats()">🔄 刷新</button>
  </div>
  <div class="stats">
    <div class="stat-card"><div class="stat-val" id="st-prot">--</div><div class="stat-lbl">尚差蛋白質(g)</div></div>
    <div class="stat-card"><div class="stat-val" id="st-today">--</div><div class="stat-lbl">今日開支($)</div></div>
    <div class="stat-card"><div class="stat-val" id="st-month">--</div><div class="stat-lbl">本月開支($)</div></div>
  </div>
</div>

<div class="chat-box" id="chat">
  <div class="msg bot">可以直接打字記帳、按 📷 一次揀最多 3 張相，或者隨時同我傾計！</div>
</div>

<div class="quick-bar">
  <button class="q-btn ok" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="q-btn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="q-btn" onclick="quickSend('今日仲差幾多蛋白質？')">🥩 蛋白質缺口</button>
  <button class="q-btn" onclick="quickSend('幫我睇下現有物品庫存仲剩幾多？')">📦 查庫存</button>
</div>

<div class="input-area">
  <button class="cam-btn" onclick="document.getElementById('file-inp').click()">📷<span class="badge" id="img-badge">0</span></button>
  <input type="file" id="file-inp" accept="image/*" multiple style="display:none" onchange="onFilesSelected(this)">
  <input type="text" id="msg-inp" placeholder="輸入紀錄或問題..." onkeydown="if(event.key==='Enter') sendMsg()">
  <button class="send-btn" id="send-btn" onclick="sendMsg()">發送</button>
</div>

<script>
let savedPin = localStorage.getItem("butler_pin") || "";
let selectedImages = [];

if (savedPin) {
  document.getElementById("pin-input").value = savedPin;
  unlock(true);
}

async function unlock(silent=false) {
  const pin = document.getElementById("pin-input").value.trim();
  const res = await fetch("/api/stats", { headers: { "X-App-Pin": pin } });
  if (res.ok) {
    savedPin = pin;
    localStorage.setItem("butler_pin", pin);
    document.getElementById("login-overlay").style.display = "none";
    const data = await res.json();
    updateStatsUI(data);
  } else if (!silent) {
    alert("密碼錯誤！");
  }
}

function updateStatsUI(d) {
  if (!d || !d.intake) return;
  document.getElementById("st-prot").innerText = d.intake["尚差蛋白質_g"] + "g";
  document.getElementById("st-today").innerText = "$" + d.accounting["今日開支"];
  document.getElementById("st-month").innerText = "$" + d.accounting["本月開支"];
}

async function refreshStats() {
  const res = await fetch("/api/stats", { headers: { "X-App-Pin": savedPin } });
  if (res.ok) updateStatsUI(await res.json());
}

function onFilesSelected(inp) {
  selectedImages = [];
  const files = Array.from(inp.files).slice(0, 3);
  const badge = document.getElementById("img-badge");
  if (files.length > 0) {
    badge.style.display = "flex";
    badge.innerText = files.length;
    files.forEach(f => {
      const reader = new FileReader();
      reader.onload = e => {
        const parts = e.target.result.split(",");
        const mime = parts[0].match(/:(.*?);/)[1];
        selectedImages.push({ mime: mime, b64: parts[1] });
      };
      reader.readAsDataURL(f);
    });
  } else {
    badge.style.display = "none";
  }
}

function appendMsg(text, cls) {
  const chat = document.getElementById("chat");
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerText = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

function quickSend(txt) {
  document.getElementById("msg-inp").value = txt;
  sendMsg();
}

async function sendMsg() {
  const inp = document.getElementById("msg-inp");
  const text = inp.value.trim();
  if (!text && selectedImages.length === 0) return;
  const label = text + (selectedImages.length ? ` [附上 ${selectedImages.length} 張相]` : "");
  appendMsg(label, "user");
  inp.value = "";
  const imgsToSend = [...selectedImages];
  selectedImages = [];
  document.getElementById("file-inp").value = "";
  document.getElementById("img-badge").style.display = "none";

  const loadingDiv = appendMsg("⏳ 處理中...", "bot");
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Pin": savedPin },
      body: JSON.stringify({ text: text, images: imgsToSend })
    });
    const data = await res.json();
    loadingDiv.innerText = data.reply || data.error || "完成";
    refreshStats();
  } catch (e) {
    loadingDiv.innerText = "⚠️ 連線失敗：" + e.message;
  }
}
</script>
</body>
</html>
"""

@app.route("/")
def home():
    return "Personal Butler Discord & Web App API is Online!", 200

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
    return jsonify(calc_all_sheets_summary(history_data, current_date))

@app.route("/api/chat", methods=["POST"])
def api_chat():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    user_text = str(body.get("text", "")).strip()
    images = body.get("images", [])
    try:
        reply = process_user_request("webapp_owner", user_text, images)
        return jsonify({"reply": reply})
    except Exception as e:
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
            "description": "上傳相片記錄（支援一次最多3張相）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第1張相（必填）", "type": 11, "required": True},
                {"name": "image2", "description": "第2張相（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第3張相（可選）", "type": 11, "required": False},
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
