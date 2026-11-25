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
from flask import Flask, request, jsonify, Response
from nacl.signing import VerifyKey
from nacl.exceptions import BadSignatureError

DISCORD_PUBLIC_KEY = os.environ.get("DISCORD_PUBLIC_KEY")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")
APP_PIN = os.environ.get("APP_PIN", "1234")

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_ACTIONS = {}
CHAT_HISTORY = {}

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
    if "T" in s and s.endswith("Z"):
        try:
            dt_utc = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    it = islice(row, idx, idx + 1)
    return next(it, default)

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=12)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                return sheet_name, data.get("values") or data.get("data") or []
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def filter_recent_3_days(history_data, now_hk):
    cutoff = (now_hk - timedelta(days=2)).strftime("%Y-%m-%d")
    trimmed = {}
    for sheet, rows in history_data.items():
        recent = []
        for idx, r in enumerate(rows):
            if idx == 0 and rows and not re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", str(get_col(r, 0, ""))):
                recent.append(r)
                continue
            d_str = normalize_date_str(get_col(r, 0, ""))
            if d_str >= cutoff:
                recent.append(r)
        trimmed[sheet] = recent
    return trimmed

def compute_python_stats(history_data, current_date):
    current_month = current_date[:7]

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in history_data.get("intake", []):
        if normalize_date_str(get_col(r, 0, "")) == current_date:
            today_foods.append(f"{get_col(r, 2)}({get_col(r, 4)})")
            total_p += parse_num(get_col(r, 4, 0))
            total_fe += parse_num(get_col(r, 5, 0))
            total_kcal += parse_num(get_col(r, 6, 0))

    weights = []
    for r in history_data.get("medical record", []):
        if to_trad_text(get_col(r, 2, "")) == "體重":
            w = parse_num(get_col(r, 3, 0))
            if w > 0:
                weights.append((normalize_date_str(get_col(r, 0, "")), w))
    latest_w = weights[-1][1] if weights else None
    target_p = round(latest_w * 1.6, 1) if latest_w else 100.0

    today_spend = 0.0
    month_spend = 0.0
    date_cat_totals = {}
    date_totals = {}
    inventory_map = {}

    for r in history_data.get("accounting", []):
        d_str = normalize_date_str(get_col(r, 0, ""))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = str(get_col(r, 1, "其他")).strip()
        item = str(get_col(r, 2, "")).strip()
        amt = parse_num(get_col(r, 5, 0))
        io_val = parse_num(get_col(r, 7, 0))

        if amt > 0:
            date_totals[d_str] = round(date_totals.get(d_str, 0.0) + amt, 2)
            date_cat_totals.setdefault(d_str, {})
            date_cat_totals[d_str][cat] = round(date_cat_totals[d_str].get(cat, 0.0) + amt, 2)
            if d_str == current_date:
                today_spend = round(today_spend + amt, 2)
            if d_str.startswith(current_month):
                month_spend = round(month_spend + amt, 2)

        if item and io_val != 0:
            inventory_map[item] = round(inventory_map.get(item, 0.0) + io_val, 2)

    return {
        "今日日期": current_date,
        "今日已食物": today_foods,
        "今日蛋白質_g": round(total_p, 1),
        "蛋白質目標_g": target_p,
        "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1),
        "今日熱量_kcal": round(total_kcal, 1),
        "最新體重_kg": latest_w,
        "今日總開支": today_spend,
        "本月總開支": month_spend,
        "各日期總開支": date_totals,
        "各日期分類小計": date_cat_totals,
        "物品淨庫存": inventory_map
    }

def detect_specific_date_query(user_text, current_date):
    t = user_text.strip()
    if "尋日" in t or "昨日" in t or "昨天" in t:
        dt = datetime.strptime(current_date, "%Y-%m-%d") - timedelta(days=1)
        return dt.strftime("%Y-%m-%d")
    if "今日" in t or "今天" in t:
        return current_date
    m_full = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", t)
    if m_full:
        return f"{int(m_full.group(1)):04d}-{int(m_full.group(2)):02d}-{int(m_full.group(3)):02d}"
    m_md = re.search(r"(\d{1,2})[月/-](\d{1,2})[日號]?", t)
    if m_md:
        return f"{current_date[:4]}-{int(m_md.group(1)):02d}-{int(m_md.group(2)):02d}"
    return None

def write_to_sheet(sheet_name, rows):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()
            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
                for r in latest_values:
                    d_norm = normalize_date_str(get_col(r, 0, ""))
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", d_norm):
                        key = f"{d_norm}|{to_trad_text(get_col(r, 1, ''))}|{to_trad_text(get_col(r, 2, ''))}"
                        seen_keys.add(key)

            for row in rows:
                if sheet_name == "medical record":
                    d_norm = normalize_date_str(get_col(row, 0, ""))
                    trad_cat = to_trad_text(get_col(row, 1, ""))
                    trad_item = to_trad_text(get_col(row, 2, ""))
                    trad_val = to_trad_text(get_col(row, 3, ""))
                    key = f"{d_norm}|{trad_cat}|{trad_item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d_norm, trad_cat, trad_item, trad_val])
                else:
                    clean_rows.append(row)

            if not clean_rows:
                return True
            res = requests.post(GAS_WEBAPP_URL, json={"action": "append", "sheet": sheet_name, "rows": clean_rows}, timeout=15)
            return res.status_code == 200
        except Exception as e:
            print(f"寫入失敗: {e}")
            return False

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_active_gemini_models():
    models = ["gemini-flash-latest", "gemini-pro-latest"]
    try:
        res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=8)
        if res.status_code == 200:
            for m in res.json().get("models", []):
                name = m.get("name", "").replace("models/", "")
                if "generateContent" in m.get("supportedGenerationMethods", []):
                    if ("flash" in name or "pro" in name) and not any(x in name for x in ["1.0", "1.5", "2.0", "2.5-pro", "2.5-flash-lite", "vision", "tts", "image"]):
                        if name not in models:
                            models.append(name)
    except Exception:
        pass
    return models

def call_gemini_text_or_vision(prompt_text, valid_image_urls=None, json_mode=False):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": prompt_text}]
    if valid_image_urls:
        for url in valid_image_urls:
            if url.startswith("data:"):
                header, b64 = url.split(",", 1)
                mime = header.split(";")[0].replace("data:", "")
            else:
                img_res = requests.get(url, timeout=15)
                mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                b64 = base64.b64encode(img_res.content).decode("utf-8")
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    payload = {"contents": [{"parts": parts}]}
    if json_mode:
        payload["generationConfig"] = {"response_mime_type": "application/json"}

    last_err = ""
    for m_name in get_active_gemini_models():
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(url, json=payload, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                return cands[0]["content"]["parts"][0]["text"].strip()
        last_err = f"({res.status_code}) {res.text[:160]}"
    raise Exception(f"Gemini 暫時繁忙: {last_err}")

def call_groq_ai(system_prompt, user_prompt, valid_image_urls=None, json_mode=True):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"
    models_res = requests.get(base_url + "/models", headers=headers, timeout=10)
    avail = [m["id"] for m in models_res.json().get("data", []) if not any(b in m["id"] for b in ["whisper", "guard", "tts", "safeguard", "orpheus", "compound"])]

    if valid_image_urls:
        user_content = [{"type": "text", "text": user_prompt}]
        for url in valid_image_urls:
            user_content.append({"type": "image_url", "image_url": {"url": url}})
        candidates = [m for m in avail if any(k in m for k in ["scout", "maverick", "vision", "llama-4"])] + avail
    else:
        candidates = [m for m in avail if any(k in m for k in ["70b", "maverick", "scout"])] + avail
        user_content = user_prompt

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}],
            "temperature": 0.1,
            "max_tokens": 1800
        }
        if json_mode and not valid_image_urls:
            payload["response_format"] = {"type": "json_object"}
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            return res.json()["choices"][0]["message"]["content"].strip()
        last_err = f"({res.status_code}) {res.text[:160]}"
    raise Exception(f"Groq 暫時繁忙: {last_err}")

RECORD_SYSTEM_PROMPT = """
你係「私人生活總管」嘅極速錄入解析器。
【重要規則】
1. 嚴禁任何開場白、點評或廢話！
2. 嚴格輸出純 JSON 格式：
{
  "intent": "record 或 chat",
  "missing_fields": ["若必填資料漏空則列出缺漏項目名稱，否則空陣列 []"],
  "writes": [
    {"sheet": "intake 或 medical record 或 accounting 或 skincare", "rows": [["欄位1", "欄位2", "..."]]}
  ],
  "preview_text": "用極簡清單列出即將寫入嘅欄位（例如：\n• 分頁：accounting\n• 日期：2026-11-26\n• 類別：娛樂\n• 項目：收納袋 × 1\n• 總金額：$12.9\n• 付款方式：八達通\n• 出/入庫：0）"
}
3. 若用戶係「問問題、查消費、傾計、求建議」，"intent" 必須填 "chat"，"writes" 留空 []。
4. 【4 大分頁規則】：
   - intake (7欄): 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
     * 只要有食物名，AI 必須自動估算標準份量與蛋白質(如 25g)、鐵質(如 2.1mg)、熱量(如 450kcal)，直接放入 writes 出預覽，絕不可將營養素列為 missing_fields！
   - medical record (4欄): 日期 | 類別(磅重/驗血) | 項目(全繁體) | 數值(連單位)。同日同項目只准輸出一行。
   - accounting (8欄): 日期 | 消費類別(食/衣/住/行/娛樂/教育/醫療與保健/個人護理) | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
     * 必填：項目、總金額（港鐵無寫銀碼可按成人八達通估算）、付款方式（嚴格限定指定選項，無提及必須放入 missing_fields 提醒用戶補充！）。
     * 出/入庫：買入可囤積物品填 +數量，開新/用完填 -數量，即時消費填 0。
   - skincare (5欄): 日期 | 早/晚 | 使用產品(頓號分隔) | 使用儀器mode(無則填無) | 皮膚狀況(無則填-)
     * 必填：使用產品。
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅「私人生活總管」（兼貼心生活顧問）。
【說話風格】
用自然、地道、聰明好傾嘅廣東話直接回答（唔好有機械人式死板開場白，亦唔好強制附帶冰冷底部 Summary）。
【消費查詢特別規則】
當用戶問某日或某月嘅消費時：
- 必須嚴格採用「Python 精準統計」入面嘅數字！
- **只列出「消費類別」小計同「總金額」**（例如：• 行：$92.0 / • 娛樂：$105.9 / 總計：$307.4），**絕對唔好列出逐件細項明細**！
"""

def process_user_message(user_id, user_text, valid_image_urls=None):
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")
    clean_cmd = user_text.strip().lower()

    if user_id in PENDING_ACTIONS and not valid_image_urls:
        if clean_cmd in ["ok", "okay", "確認", "好", "係", "yes", "y", "入表"]:
            pending = PENDING_ACTIONS.pop(user_id)
            ok_all = True
            for job in pending:
                if not write_to_sheet(job["sheet"], job["rows"]):
                    ok_all = False
            return "✅ 已正式寫入 Google Sheets。" if ok_all else "⚠️ Google Sheets 寫入時發生連線異常。"
        elif clean_cmd in ["cancel", "取消", "唔好", "算", "no", "n"]:
            PENDING_ACTIONS.pop(user_id, None)
            return "🗑️ 已取消該筆預覽紀錄。"

    history_data = read_all_sheets_fast()
    stats = compute_python_stats(history_data, current_date)
    recent_3d = filter_recent_3_days(history_data, now_hk)

    target_date = detect_specific_date_query(user_text, current_date)
    if target_date and any(k in user_text for k in ["消費", "用咗幾多", "洗咗幾多", "開支", "使費"]) and not valid_image_urls:
        cat_dict = stats["各日期分類小計"].get(target_date, {})
        day_total = stats["各日期總開支"].get(target_date, 0.0)
        if not cat_dict:
            return f"{target_date} 暫時未有消費紀錄。"
        lines = [f"📊 {target_date} 消費分類明細："]
        for c_name, c_val in cat_dict.items():
            lines.append(f"• {c_name}：${c_val:g}")
        lines.append("")
        lines.append(f"總消費：${day_total:g}")
        return "\n".join(lines)

    pay_methods = list(DEFAULT_PAYMENT_METHODS)
    for r in history_data.get("accounting", [])[1:]:
        pm = str(get_col(r, 6, "")).strip()
        if pm and pm not in ["-", "未註明", "付款方式"] and pm not in pay_methods:
            pay_methods.append(pm)

    context_block = f"""
【系統香港時間】{current_date} {current_time}
【指定付款方式清單】{", ".join(pay_methods)}
【Python 精準統計】{json.dumps(stats, ensure_ascii=False)}
【最近 3 日詳細紀錄參考】{json.dumps(recent_3d, ensure_ascii=False)}
【待確認草稿（若用戶正補充缺漏資料請合併）】{json.dumps(PENDING_ACTIONS.get(user_id, []), ensure_ascii=False)}
【用戶訊息】{user_text}
"""
    try:
        raw_json = call_groq_ai(RECORD_SYSTEM_PROMPT, context_block, valid_image_urls, json_mode=True)
    except Exception:
        raw_json = call_gemini_text_or_vision(RECORD_SYSTEM_PROMPT + "\n" + context_block, valid_image_urls, json_mode=True)

    parsed = extract_json_safely(raw_json)
    intent = parsed.get("intent", "chat")

    if intent == "record" or valid_image_urls:
        missing = parsed.get("missing_fields", [])
        writes = parsed.get("writes", [])
        if writes:
            PENDING_ACTIONS[user_id] = writes
        if missing:
            return f"⚠️ 仲差以下資料未填齊：{'、'.join(missing)}\n請直接補充，齊料後同你核對入表。"
        if writes:
            preview = parsed.get("preview_text", "").strip()
            return f"📋 請核對以下資料：\n{preview}\n\n回覆 ok 正式入表（或直接輸入修改內容 / 取消）。"

    history_chat = CHAT_HISTORY.get(user_id, [])[-6:]
    chat_prompt = f"{CHAT_SYSTEM_PROMPT}\n\n【Python 精準統計】{json.dumps(stats, ensure_ascii=False)}\n【最近 3 日紀錄】{json.dumps(recent_3d, ensure_ascii=False)}\n【近期對話】{json.dumps(history_chat, ensure_ascii=False)}\n【用戶提問】{user_text}"
    try:
        ans = call_gemini_text_or_vision(chat_prompt, None, json_mode=False)
    except Exception:
        ans = call_groq_ai(CHAT_SYSTEM_PROMPT, chat_prompt, None, json_mode=False)

    CHAT_HISTORY.setdefault(user_id, []).extend([{"role": "user", "text": user_text}, {"role": "assistant", "text": ans}])
    return ans

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_id = interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "discord_user"
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    valid_urls = []
    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att = resolved.get(opt.get("value"), {})
            if att.get("url"):
                valid_urls.append(att["url"])

    try:
        reply = process_user_message(user_id, user_text, valid_urls)
        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply)[:1950]})
    except Exception as e:
        traceback.print_exc()
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

@app.route("/")
def home():
    return "Personal Butler API is Online!", 200

@app.route("/setup")
def setup_commands():
    app_id = os.environ.get("DISCORD_APP_ID")
    bot_token = os.environ.get("DISCORD_TOKEN")
    if not app_id or not bot_token:
        return "Missing DISCORD_APP_ID or DISCORD_TOKEN", 400
    url = f"https://discord.com/api/v10/applications/{app_id}/commands"
    headers = {"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}
    commands_list = [
        {"name": "t", "description": "輸入文字記錄或傾計查詢", "integration_types": [0, 1], "contexts": [0, 1, 2],
         "options": [{"name": "text", "description": "直接打字", "type": 3, "required": True}]},
        {"name": "p", "description": "上傳最多3張相片記錄", "integration_types": [0, 1], "contexts": [0, 1, 2],
         "options": [
             {"name": "image", "description": "第1張相", "type": 11, "required": True},
             {"name": "image2", "description": "第2張相（可選）", "type": 11, "required": False},
             {"name": "image3", "description": "第3張相（可選）", "type": 11, "required": False},
             {"name": "text", "description": "補充說明（可選）", "type": 3, "required": False}
         ]}
    ]
    res = requests.put(url, headers=headers, json=commands_list)
    return jsonify({"status": res.status_code, "discord_response": res.json()})

@app.route("/interactions", methods=["POST"])
def interactions():
    sig = request.headers.get("X-Signature-Ed25519")
    ts = request.headers.get("X-Signature-Timestamp")
    body = request.data.decode("utf-8")
    if not sig or not ts or not DISCORD_PUBLIC_KEY:
        return "Invalid request", 401
    try:
        VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY)).verify(f"{ts}{body}".encode(), bytes.fromhex(sig))
    except BadSignatureError:
        return "Invalid signature", 401
    data = request.json
    if data.get("type") == 1:
        return jsonify({"type": 1})
    if data.get("type") == 2:
        threading.Thread(target=handle_slash_command_bg, args=(data,), daemon=True).start()
        return jsonify({"type": 5})
    return jsonify({"type": 1})

@app.route("/api/dashboard", methods=["POST"])
def api_dashboard():
    pin = (request.json or {}).get("pin", "")
    if str(pin) != str(APP_PIN):
        return jsonify({"error": "PIN 碼錯誤"}), 401
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
    history_data = read_all_sheets_fast()
    stats = compute_python_stats(history_data, current_date)
    return jsonify({
        "protein_left": stats["尚差蛋白質_g"],
        "today_spend": stats["今日總開支"],
        "month_spend": stats["本月總開支"]
    })

@app.route("/api/chat", methods=["POST"])
def api_chat():
    body = request.json or {}
    if str(body.get("pin", "")) != str(APP_PIN):
        return jsonify({"error": "PIN 碼錯誤"}), 401
    text = str(body.get("text", "")).strip()
    images = body.get("images", [])
    try:
        reply = process_user_message("webapp_owner", text, images)
        return jsonify({"reply": reply or "未有回應內容"})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"reply": f"⚠️ 處理異常：{str(e)}"})

WEBAPP_HTML = """<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Personal Butler</title>
<style>
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#0f172a; color:#f8fafc; display:flex; flex-direction:column; height:100dvh; }
  .header { padding:14px 16px; background:#1e293b; border-bottom:1px solid #334155; }
  .stats { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-top:8px; }
  .card { background:#0f172a; padding:10px 8px; border-radius:10px; text-align:center; border:1px solid #334155; }
  .card .val { font-size:17px; font-weight:700; color:#38bdf8; }
  .card .lbl { font-size:11px; color:#94a3b8; margin-top:2px; }
  #chat { flex:1; overflow-y:auto; padding:14px; display:flex; flex-direction:column; gap:10px; }
  .msg { max-width:85%; padding:10px 14px; border-radius:14px; font-size:14px; line-height:1.5; white-space:pre-wrap; word-break:break-word; }
  .user { align-self:flex-end; background:#2563eb; color:#fff; border-bottom-right-radius:4px; }
  .bot { align-self:flex-start; background:#1e293b; border:1px solid #334155; border-bottom-left-radius:4px; }
  .quick { display:flex; gap:6px; padding:8px 12px; overflow-x:auto; background:#0f172a; }
  .quick button { background:#1e293b; color:#e2e8f0; border:1px solid #334155; border-radius:16px; padding:6px 12px; font-size:12px; white-space:nowrap; }
  .input-bar { display:flex; gap:8px; padding:10px 12px; background:#1e293b; border-top:1px solid #334155; align-items:center; }
  .input-bar input[type="text"] { flex:1; background:#0f172a; border:1px solid #334155; color:#fff; padding:10px 12px; border-radius:20px; font-size:15px; outline:none; }
  .btn { background:#2563eb; color:#fff; border:none; border-radius:20px; padding:10px 16px; font-weight:600; font-size:14px; }
  #login-box { position:fixed; inset:0; background:#0f172a; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:14px; z-index:99; }
  #login-box input { padding:12px; border-radius:10px; border:1px solid #334155; background:#1e293b; color:#fff; text-align:center; font-size:18px; width:180px; }
</style>
</head>
<body>
<div id="login-box">
  <div style="font-size:20px;font-weight:700;">Personal Butler</div>
  <input type="password" id="pin-input" placeholder="輸入 PIN 碼" inputmode="numeric">
  <button class="btn" onclick="login()">解鎖進入</button>
</div>
<div class="header">
  <div style="display:flex;justify-content:space-between;align-items:center;">
    <span style="font-weight:700;font-size:16px;">Personal Butler</span>
    <span style="font-size:12px;color:#38bdf8;" onclick="loadStats()">↻ 刷新數據</span>
  </div>
  <div class="stats">
    <div class="card"><div class="val" id="s-pro">--</div><div class="lbl">尚差蛋白質(g)</div></div>
    <div class="card"><div class="val" id="s-day">--</div><div class="lbl">今日開支($)</div></div>
    <div class="card"><div class="val" id="s-mon">--</div><div class="lbl">本月開支($)</div></div>
  </div>
</div>
<div id="chat"><div class="msg bot">Hello！可以直接打字記帳、影相上傳，或者同我傾計。</div></div>
<div class="quick">
  <button onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button onclick="quickSend('取消')">🗑️ 取消</button>
  <button onclick="quickSend('今日消費')">💰 今日消費</button>
  <button onclick="quickSend('蛋白質缺口')">🥩 蛋白質缺口</button>
  <button onclick="quickSend('查庫存')">📦 查庫存</button>
</div>
<div class="input-bar">
  <label style="font-size:22px;cursor:pointer;">📷<input type="file" id="img-input" accept="image/*" multiple hidden onchange="previewFiles()"></label>
  <input type="text" id="msg-input" placeholder="輸入紀錄或問題..." onkeydown="if(event.key==='Enter')sendMsg()">
  <button class="btn" onclick="sendMsg()">發送</button>
</div>
<script>
let PIN = localStorage.getItem("butler_pin") || "";
if (PIN) { document.getElementById("login-box").style.display="none"; loadStats(); }
function login() {
  PIN = document.getElementById("pin-input").value.trim();
  localStorage.setItem("butler_pin", PIN);
  document.getElementById("login-box").style.display="none";
  loadStats();
}
async function loadStats() {
  const res = await fetch("/api/dashboard", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({pin:PIN})});
  if (res.status === 401) { localStorage.removeItem("butler_pin"); location.reload(); return; }
  const d = await res.json();
  document.getElementById("s-pro").innerText = d.protein_left + "g";
  document.getElementById("s-day").innerText = "$" + d.today_spend;
  document.getElementById("s-mon").innerText = "$" + d.month_spend;
}
function addBubble(text, cls) {
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerText = text;
  const chat = document.getElementById("chat");
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}
function previewFiles() {
  const files = document.getElementById("img-input").files;
  if (files.length) addBubble("📎 已選取 " + Math.min(files.length, 3) + " 張相片（按發送上傳）", "user");
}
function quickSend(txt) { document.getElementById("msg-input").value = txt; sendMsg(); }
async function sendMsg() {
  const inp = document.getElementById("msg-input");
  const fileInp = document.getElementById("img-input");
  const text = inp.value.trim();
  const files = Array.from(fileInp.files).slice(0, 3);
  if (!text && !files.length) return;
  if (text) addBubble(text, "user");
  inp.value = "";
  const images = [];
  for (const f of files) {
    const b64 = await new Promise(r => { const rd = new FileReader(); rd.onload = () => r(rd.result); rd.readAsDataURL(f); });
    images.push(b64);
  }
  fileInp.value = "";
  const wait = addBubble("思考中...", "bot");
  const res = await fetch("/api/chat", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({pin:PIN, text, images})});
  const d = await res.json();
  wait.innerText = d.reply || "完成";
  loadStats();
}
</script>
</body>
</html>
"""

@app.route("/app")
def webapp():
    return Response(WEBAPP_HTML, mimetype="text/html")

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
