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
APP_PIN = os.environ.get("APP_PIN", "1234").strip()

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_STAGING = {}
CHAT_HISTORY = {}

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

def parse_num(val_str):
    m = re.search(r"[-+]?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    it = islice(row, idx, idx + 1)
    val = next(it, default)
    return str(val).strip() if val is not None else default

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            payload = res.json()
            if isinstance(payload, list):
                return sheet_name, payload
            if isinstance(payload, dict):
                for k in ["values", "data", "rows", "records"]:
                    if isinstance(payload.get(k), list):
                        return sheet_name, payload[k]
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_dynamic_payment_methods(acc_rows):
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
        d = normalize_date_str(get_col(r, 0))
        if d == current_date:
            food = get_col(r, 2)
            portion = get_col(r, 3)
            today_foods.append(f"{food}({portion})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    weights = []
    today_med_items = []
    for r in med_rows:
        d = normalize_date_str(get_col(r, 0))
        item = to_trad_text(get_col(r, 2))
        val_str = to_trad_text(get_col(r, 3))
        if d == current_date and item:
            today_med_items.append(f"{item}:{val_str}")
        if item == "體重":
            w = parse_num(val_str)
            if w > 0:
                weights.append((d, w))

    latest_weight = weights[-1][1] if weights else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0
    rem_p = round(max(0.0, target_p - total_p), 1)

    today_spend, month_spend = 0.0, 0.0
    cat_spend = {}
    pay_spend = {}
    stock_map = {}

    for r in acc_rows:
        d = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            continue
        cat = get_col(r, 1)
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pm = get_col(r, 6)
        stk = parse_num(get_col(r, 7))

        if d == current_date:
            today_spend += amt
        if d.startswith(current_month):
            month_spend += amt
            if cat:
                cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
            if pm and pm != "-":
                pay_spend[pm] = round(pay_spend.get(pm, 0.0) + amt, 1)
        if item and stk != 0:
            stock_map[item] = int(round(stock_map.get(item, 0) + stk))

    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            continue
        ampm = get_col(r, 1)
        prods = get_col(r, 2)
        if d == current_date:
            today_skin.append(f"{ampm}:{prods}")
        if d.startswith(current_month):
            month_skin_days.add(d)

    return {
        "intake": {
            "今日已記錄食物": today_foods,
            "今日累計蛋白質_g": round(total_p, 1),
            "今日累計鐵質_mg": round(total_fe, 1),
            "今日累計熱量_kcal": round(total_kcal, 1),
            "最新體重_kg": latest_weight,
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": rem_p
        },
        "medical": {
            "最新體重_kg": latest_weight,
            "今日已記錄指標": today_med_items
        },
        "accounting": {
            "今日開支": round(today_spend, 1),
            "本月開支": round(month_spend, 1),
            "本月各類別開支": cat_spend,
            "本月各付款方式開支": pay_spend,
            "現有物品庫存結餘": stock_map
        },
        "skincare": {
            "今日護膚紀錄": today_skin,
            "本月護膚總天數": len(month_skin_days)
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
                    d = normalize_date_str(get_col(r, 0))
                    cat = to_trad_text(get_col(r, 1))
                    item = to_trad_text(get_col(r, 2))
                    if d and item:
                        seen_keys.add(f"{d}|{cat}|{item}")

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d = normalize_date_str(get_col(row, 0))
                    trad_cat = to_trad_text(get_col(row, 1))
                    trad_item = to_trad_text(get_col(row, 2))
                    trad_val = to_trad_text(get_col(row, 3))
                    key = f"{d}|{trad_cat}|{trad_item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d, trad_cat, trad_item, trad_val])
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
你係一個「極度精簡、零廢話」嘅資料錄入員。
【嚴格規則】
1. 絕對唔准講任何開場白、點評或結尾廢話，只報缺失提醒、預覽內容或確認結果！
2. 絕對唔准喺回覆底部自動加任何統計 Summary（除非用戶主動問統計）。
3. **【入表前漏空檢查 ＋ 預覽確認機制（極重要！）】**
   - 收到新紀錄時，必須先檢查該分頁嘅必填資料是否齊全：
     - **intake（7 欄：日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量）：** 用戶只要講出食物名（就算無寫「1碗」、「1杯」或無寫營養素），你都要自動按常見港式標準份量（預設 1 份 / 1 碗 / 1 杯）及常識估算蛋白質（如 `28g`）、鐵質（如 `2.5mg`）、熱量（如 `520kcal`）幫佢填齊！**絕對唔准叫用戶自己填蛋白質、鐵質或熱量！** 只有當連食物名都睇唔出時先問。
     - **medical record（4 欄：日期 | 類別 | 項目 | 數值）：** 收到輕牛截圖、驗血報告或體重數據即屬齊料；所有指標轉繁體中文並嚴格同日去重。
     - **accounting（8 欄：日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫）：**
       - 若用戶無講「總金額」（除港鐵已知成人八達通車費外）或無講「付款方式」，必須設 `"status": "missing"` 並簡短提醒漏空邊項，例如：「缺少 付款方式（可選：{pm_list_str}），請補充」。
       - 消費類別嚴格歸類：`食`、`衣`、`住`、`行`、`娛樂`、`教育`、`醫療與保健`、`個人護理`。
       - 付款方式優先匹配：`{pm_list_str}`。
       - 出/入庫填帶正負號純數字：入庫填 `+數量`（如 `+3`）；出庫填 `-數量`（如 `-1`）；即時消費填 `0`。
     - **skincare（5 欄：日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況）：** 12:00前自動預設 `早`、12:00後預設 `晚`，儀器無則 `無`，皮膚狀況無則 `-`，齊料即出預覽。
   - 只要資料齊全（含 AI 自動估算營養後齊全），**必須先設 `"status": "preview"`**，唔准直接入表！喺 `"reply"` 用極簡清單列出即將寫入嘅所有欄位內容，最尾加上一句：`回覆 ok 確認入表`。

你必須嚴格輸出純 JSON 格式（唔好加 markdown ```json 標記）：
{{
  "intent": "record 或 chat",
  "status": "missing 或 preview 或 chat",
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }}
  ],
  "reply": "極簡提示或完整預覽清單"
}}
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活總管拍檔，語氣自然、地道廣東話、聰明好傾又有洞察力（好似朋友兼私人顧問咁傾計）。
【對話規則】
1. 結合系統提供嘅 4 大分頁真實統計數據與歷史紀錄回答問題，直接了當、有溫度、唔好講官腔套話，亦唔好每次強行喺最底加冷冰冰嘅格式 Summary。
2. 回答飲食、體重、理財或護膚建議時，要具體貼地（例如結合香港常見食物或佢現有護膚品庫存畀實用建議）。
3. 直接輸出自然對話文字即可（唔需要 JSON 格式）。
"""

def call_gemini_text_or_vision(system_text, user_text, valid_image_urls=None, expect_json=False):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    candidate_models = ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-3.8-flash"]
    try:
        m_res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=8)
        if m_res.status_code == 200:
            dynamic_flash = [
                m["name"].replace("models/", "") for m in m_res.json().get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])
                and "flash" in m["name"]
                and "lite" not in m["name"]
                and "2.0" not in m["name"]
                and "1.5" not in m["name"]
            ]
            if dynamic_flash:
                candidate_models = list(dict.fromkeys(dynamic_flash + candidate_models))
    except Exception:
        pass

    parts = [{"text": system_text + "\n\n" + user_text}]
    if valid_image_urls:
        for item in valid_image_urls:
            if item.startswith("data:"):
                header, b64_data = item.split(",", 1)
                mime = header.split(";")[0].replace("data:", "")
                parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})
            else:
                img_res = requests.get(item, timeout=15)
                mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                b64 = base64.b64encode(img_res.content).decode("utf-8")
                parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    gen_config = {"temperature": 0.2 if expect_json else 0.7}
    if expect_json:
        gen_config["responseMimeType"] = "application/json"

    last_err = ""
    for model_name in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(
            endpoint,
            json={"contents": [{"parts": parts}], "generationConfig": gen_config},
            timeout=30
        )
        if res.status_code == 200:
            text_out = res.json()["candidates"][0]["content"]["parts"][0]["text"]
            return extract_json_safely(text_out) if expect_json else text_out.strip()
        last_err = f"({res.status_code}) {res.text[:160]}"

    raise Exception(f"Gemini 模型暫時繁忙: {last_err}")

def call_groq_record_or_chat(system_text, user_text, valid_image_urls=None, expect_json=True):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    base_url = "https://api.groq.com/openai/v1"

    if valid_image_urls:
        candidates = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
        user_content = [{"type": "text", "text": user_text}]
        for url in valid_image_urls:
            user_content.append({"type": "image_url", "image_url": {"url": url}})
    else:
        candidates = ["llama-3.3-70b-versatile", "meta-llama/llama-4-maverick-17b-128e-instruct"]
        user_content = user_text

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1 if expect_json else 0.7,
            "max_tokens": 2048
        }
        if expect_json and not valid_image_urls:
            payload["response_format"] = {"type": "json_object"}

        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=25)
        if res.status_code == 200:
            raw_text = res.json()["choices"][0]["message"]["content"]
            try:
                return extract_json_safely(raw_text) if expect_json else raw_text.strip()
            except Exception:
                last_err = f"{model_name} JSON 格式異常"
                continue
        last_err = f"({res.status_code}) {res.text[:160]}"

    raise Exception(last_err)

def is_chat_intent(user_text, valid_image_urls):
    if valid_image_urls:
        return False
    t = user_text.strip()
    if any(k in t for k in ["?", "？", "點算", "點樣", "好唔好", "建議", "推薦", "點解", "邊隻", "邊款", "傾下", "今日欠", "仲差", "洗咗", "用咗幾多", "剩返", "幾多日", "食咗未", "有無食"]):
        if not any(w in t for w in ["買咗", "食咗", "飲咗", "用咗", "開咗", "車資", "地鐵", "巴士", "的士", "Uber", "早餐", "午餐", "晚餐", "下午茶", "宵夜"]):
            return True
    return False

def process_user_message(session_key, user_text, valid_image_urls):
    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")
    clean_cmd = user_text.strip().lower()

    if clean_cmd in ["ok", "確認", "confirm", "yes", "好", "入表", "確定"]:
        staged = PENDING_STAGING.pop(session_key, None)
        if not staged:
            return "目前無待確認嘅紀錄。"
        write_failed = False
        for job in staged.get("writes", []):
            sheet = job.get("sheet")
            rows = job.get("rows", [])
            if sheet and rows:
                if not write_to_sheet(sheet, rows):
                    write_failed = True
        return "⚠️ Google Sheets 寫入時發生連線異常，請稍後再試。" if write_failed else "✅ 已正式入表！"

    if clean_cmd in ["取消", "cancel", "no", "唔要", "算了"]:
        if PENDING_STAGING.pop(session_key, None):
            return "🗑️ 已取消該筆待確認紀錄。"
        return "目前無待取消嘅紀錄。"

    history_data = read_all_sheets_fast()
    all_stats = compute_all_stats(history_data, current_date)
    payment_methods = get_dynamic_payment_methods(history_data.get("accounting", []))
    trimmed_history = {k: (v[-25:] if len(v) > 25 else v) for k, v in history_data.items()}

    prev_pending = PENDING_STAGING.get(session_key)
    prev_context = f"\n【上一輪未完成／待確認紀錄（若用戶正在補充資料或修改欄位，請合併並輸出最新完整預覽）】\n{json.dumps(prev_pending, ensure_ascii=False)}\n" if prev_pending else ""

    if is_chat_intent(user_text, valid_image_urls):
        past_msgs = CHAT_HISTORY.get(session_key, [])[-6:]
        chat_prompt = f"""
【香港真實時間】{current_date} {current_time}
【4 大分頁實時精準統計】
{json.dumps(all_stats, ensure_ascii=False)}
【最近紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}
【近期對話】
{json.dumps(past_msgs, ensure_ascii=False)}

用戶訊息：{user_text}
"""
        try:
            if GEMINI_API_KEY:
                reply = call_gemini_text_or_vision(CHAT_SYSTEM_PROMPT, chat_prompt, expect_json=False)
            else:
                reply = call_groq_record_or_chat(CHAT_SYSTEM_PROMPT, chat_prompt, expect_json=False)
        except Exception:
            reply = call_groq_record_or_chat(CHAT_SYSTEM_PROMPT, chat_prompt, expect_json=False)

        CHAT_HISTORY.setdefault(session_key, []).extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": reply}
        ])
        return reply

    rec_sys = build_record_prompt(payment_methods)
    rec_prompt = f"""
【香港真實時間】{current_date} {current_time}
【4 大分頁實時精準統計】
{json.dumps(all_stats, ensure_ascii=False)}
【最近紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}
{prev_context}
用戶最新輸入：{user_text if user_text else "（用戶上傳了相片，請自動識別並生成預覽）"}
"""
    try:
        result = call_groq_record_or_chat(rec_sys, rec_prompt, valid_image_urls, expect_json=True)
    except Exception:
        if GEMINI_API_KEY:
            result = call_gemini_text_or_vision(rec_sys, rec_prompt, valid_image_urls, expect_json=True)
        else:
            raise

    intent = result.get("intent", "record")
    status = result.get("status", "preview")
    writes = result.get("writes", [])
    reply_text = result.get("reply", "")

    if intent == "chat" and not writes:
        if GEMINI_API_KEY:
            try:
                return call_gemini_text_or_vision(CHAT_SYSTEM_PROMPT, rec_prompt, expect_json=False)
            except Exception:
                pass
        return reply_text

    if writes:
        PENDING_STAGING[session_key] = {"status": status, "writes": writes}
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
    valid_image_urls = []

    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                valid_image_urls.append(att_info["url"])

    try:
        reply_text = process_user_message(f"discord_{user_id}", user_text, valid_image_urls)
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
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { background: #0f172a; color: #f8fafc; height: 100dvh; display: flex; flex-direction: column; }
  #pin-screen { position: fixed; inset: 0; background: #0f172a; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 50; padding: 24px; }
  #pin-screen h2 { margin-bottom: 16px; font-size: 22px; }
  #pin-input { background: #1e293b; border: 1px solid #334155; color: #fff; font-size: 24px; text-align: center; padding: 12px; border-radius: 12px; width: 200px; letter-spacing: 6px; margin-bottom: 16px; }
  .btn-primary { background: #3b82f6; color: #fff; border: none; padding: 12px 28px; border-radius: 12px; font-size: 16px; font-weight: 600; cursor: pointer; }
  header { background: #1e293b; padding: 14px 16px; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }
  header h1 { font-size: 18px; font-weight: 700; }
  .stats-bar { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding: 10px 12px; background: #1e293b; border-bottom: 1px solid #334155; }
  .stat-card { background: #0f172a; padding: 8px; border-radius: 10px; text-align: center; border: 1px solid #334155; }
  .stat-label { font-size: 11px; color: #94a3b8; }
  .stat-val { font-size: 15px; font-weight: 700; color: #38bdf8; margin-top: 2px; }
  #chat-box { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
  .msg { max-width: 85%; padding: 12px 14px; border-radius: 16px; font-size: 15px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #2563eb; color: #fff; border-bottom-right-radius: 4px; }
  .msg.bot { align-self: flex-start; background: #1e293b; color: #f1f5f9; border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 8px; padding: 8px 12px; overflow-x: auto; background: #0f172a; }
  .q-btn { background: #1e293b; color: #cbd5e1; border: 1px solid #334155; padding: 6px 12px; border-radius: 20px; font-size: 13px; white-space: nowrap; cursor: pointer; }
  .input-area { background: #1e293b; padding: 10px 12px; border-top: 1px solid #334155; display: flex; gap: 8px; align-items: center; padding-bottom: max(10px, env(safe-area-inset-bottom)); }
  #text-input { flex: 1; background: #0f172a; border: 1px solid #334155; color: #fff; padding: 10px 14px; border-radius: 20px; font-size: 15px; outline: none; }
  .icon-btn { background: #334155; color: #fff; border: none; width: 40px; height: 40px; border-radius: 50%; font-size: 18px; display: flex; align-items: center; justify-content: center; cursor: pointer; }
  .send-btn { background: #3b82f6; }
  #preview-strip { display: none; padding: 6px 12px; background: #1e293b; gap: 8px; align-items: center; font-size: 13px; color: #38bdf8; }
</style>
</head>
<body>
<div id="pin-screen">
  <h2>🔐 PersonalButler</h2>
  <input type="password" id="pin-input" inputmode="numeric" placeholder="••••" maxlength="12">
  <button class="btn-primary" onclick="unlock()">解鎖進入</button>
</div>

<header>
  <h1>🤖 PersonalButler</h1>
  <button onclick="loadStats()" style="background:none;border:none;color:#38bdf8;font-size:13px;cursor:pointer;">🔄 刷新</button>
</header>

<div class="stats-bar">
  <div class="stat-card"><div class="stat-label">尚差蛋白質</div><div class="stat-val" id="st-protein">-- g</div></div>
  <div class="stat-card"><div class="stat-label">今日開支</div><div class="stat-val" id="st-today">$--</div></div>
  <div class="stat-card"><div class="stat-label">本月開支</div><div class="stat-val" id="st-month">$--</div></div>
</div>

<div id="chat-box">
  <div class="msg bot">👋 隨時直接打字或按 📷 上傳最多 3 張相片！記帳會先預覽，覆 ok 先正式入表。</div>
</div>

<div class="quick-bar">
  <button class="q-btn" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="q-btn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="q-btn" onclick="quickSend('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button>
  <button class="q-btn" onclick="quickSend('我仲剩返幾多庫存？')">📦 查庫存</button>
</div>

<div id="preview-strip"><span id="img-count"></span><button onclick="clearImgs()" style="background:none;border:none;color:#f87171;margin-left:auto;cursor:pointer;">清除相片</button></div>

<div class="input-area">
  <input type="file" id="file-input" accept="image/*" multiple style="display:none" onchange="handleFiles(this.files)">
  <button class="icon-btn" onclick="document.getElementById('file-input').click()">📷</button>
  <input type="text" id="text-input" placeholder="打字記帳、飲食或傾計..." onkeypress="if(event.key==='Enter') sendMsg()">
  <button class="icon-btn send-btn" onclick="sendMsg()">➤</button>
</div>

<script>
let pin = localStorage.getItem('pb_pin') || '';
let selectedImages = [];

if (pin) { verifyPin(pin, true); }

function unlock() {
  const val = document.getElementById('pin-input').value.trim();
  if (val) verifyPin(val, false);
}

async function verifyPin(p, silent) {
  const res = await fetch('/api/stats', { headers: { 'X-App-Pin': p } });
  if (res.ok) {
    pin = p;
    localStorage.setItem('pb_pin', p);
    document.getElementById('pin-screen').style.display = 'none';
    const data = await res.json();
    updateStatsUI(data);
  } else if (!silent) {
    alert('密碼錯誤');
  }
}

function updateStatsUI(data) {
  if (!data || !data.intake) return;
  document.getElementById('st-protein').innerText = data.intake['尚差蛋白質_g'] + ' g';
  document.getElementById('st-today').innerText = '$' + data.accounting['今日開支'];
  document.getElementById('st-month').innerText = '$' + data.accounting['本月開支'];
}

async function loadStats() {
  const res = await fetch('/api/stats', { headers: { 'X-App-Pin': pin } });
  if (res.ok) updateStatsUI(await res.json());
}

function handleFiles(files) {
  selectedImages = [];
  const list = Array.from(files).slice(0, 3);
  list.forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      selectedImages.push(e.target.result);
      document.getElementById('preview-strip').style.display = 'flex';
      document.getElementById('img-count').innerText = `📎 已選 ${selectedImages.length} 張相片`;
    };
    reader.readAsDataURL(file);
  });
}

function clearImgs() {
  selectedImages = [];
  document.getElementById('file-input').value = '';
  document.getElementById('preview-strip').style.display = 'none';
}

function appendMsg(text, cls) {
  const box = document.getElementById('chat-box');
  const div = document.createElement('div');
  div.className = 'msg ' + cls;
  div.innerText = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return div;
}

function quickSend(txt) {
  document.getElementById('text-input').value = txt;
  sendMsg();
}

async function sendMsg() {
  const input = document.getElementById('text-input');
  const txt = input.value.trim();
  if (!txt && selectedImages.length === 0) return;

  appendMsg(txt || `[傳送了 ${selectedImages.length} 張相片]`, 'user');
  input.value = '';
  const imgsToSend = [...selectedImages];
  clearImgs();

  const loadingDiv = appendMsg('⏳ 處理中...', 'bot');
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-App-Pin': pin },
      body: JSON.stringify({ text: txt, images: imgsToSend })
    });
    const data = await res.json();
    loadingDiv.innerText = data.reply || '⚠️ 無回應';
    if (txt.toLowerCase() === 'ok' || txt === '確認') loadStats();
  } catch (e) {
    loadingDiv.innerText = '⚠️ 網路連線異常';
  }
}
</script>
</body>
</html>
"""

@app.route('/')
def home():
    return "Personal Butler Discord & WebApp API is Online!", 200

@app.route('/app')
def webapp():
    return render_template_string(WEBAPP_HTML)

@app.route('/api/stats')
def api_stats():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    hk_tz = pytz.timezone('Asia/Hong_Kong')
    current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
    history_data = read_all_sheets_fast()
    return jsonify(compute_all_stats(history_data, current_date))

@app.route('/api/chat', methods=['POST'])
def api_chat():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    user_text = str(body.get("text", "")).strip()
    images = body.get("images", [])
    try:
        reply = process_user_message("webapp_owner", user_text, images)
        return jsonify({"reply": reply})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"reply": f"⚠️ 處理異常：{str(e)}"})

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
            "description": "輸入文字記錄或傾計（無需再揀欄位）",
            "integration_types": [0, 1],
            "contexts": [0, 1, 2],
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳最多3張相片記錄（無需再揀欄位）",
            "integration_types": [0, 1],
            "contexts": [0, 1, 2],
            "options": [
                {"name": "image", "description": "第1張相", "type": 11, "required": True},
                {"name": "image2", "description": "第2張相（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第3張相（可選）", "type": 11, "required": False},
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
