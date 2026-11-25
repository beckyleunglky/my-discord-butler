import os
import re
import json
import time
import base64
import threading
import itertools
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
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    val = next(itertools.islice(row, idx, idx + 1), default)
    return str(val).strip() if val is not None else default

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            raw = res.json()
            if isinstance(raw, list):
                return sheet_name, raw
            if isinstance(raw, dict):
                for key in ("values", "data", "rows", "result"):
                    if isinstance(raw.get(key), list):
                        return sheet_name, raw.get(key)
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def get_dynamic_payment_methods(acc_rows):
    methods = list(DEFAULT_PAYMENT_METHODS)
    for r in acc_rows:
        pm = get_col(r, 6)
        if pm and pm not in ("付款方式", "-", "未註明", "") and pm not in methods:
            methods.append(pm)
    return methods

def build_recent_rows_with_index(history_data, limit=35):
    indexed = {}
    for s_name, rows in history_data.items():
        if not rows:
            indexed[s_name] = []
            continue
        start_idx = 0
        first_c0 = get_col(next(iter(rows)), 0)
        if first_c0 in ("日期", "Date", "date"):
            start_idx = 1
        total_len = len(rows)
        begin = max(start_idx, total_len - limit)
        out = []
        for idx in range(begin, total_len):
            r = next(itertools.islice(rows, idx, idx + 1))
            clean_r = list(r)
            if clean_r:
                clean_r = [normalize_date_str(get_col(clean_r, 0))] + clean_r[1:]
            out.append({"row_index": idx + 1, "cells": clean_r})
        indexed[s_name] = out
    return indexed

def calc_all_sheets_summary(history_data, current_date):
    current_month = current_date[:7]
    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(get_col(r, 0)) == current_date:
            today_foods.append(f"{get_col(r, 2)}({get_col(r, 3)})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    med_rows = history_data.get("medical record", [])
    weights = []
    for r in med_rows:
        if to_trad_text(get_col(r, 2)) == "體重":
            w = parse_num(get_col(r, 3))
            if w > 0:
                weights.append((normalize_date_str(get_col(r, 0)), w))
    latest_w = weights[-1][1] if weights else None
    target_p = round(latest_w * 1.6, 1) if latest_w else 100.0

    acc_rows = history_data.get("accounting", [])
    today_spend, month_spend = 0.0, 0.0
    month_by_cat, month_by_pay, stock_map = {}, {}, {}
    for r in acc_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat = get_col(r, 1, "未分類")
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pay = get_col(r, 6, "-")
        stk = parse_num(get_col(r, 7))
        if d_str == current_date:
            today_spend += amt
        if d_str.startswith(current_month):
            month_spend += amt
            if amt > 0:
                month_by_cat[cat] = round(month_by_cat.get(cat, 0.0) + amt, 1)
                month_by_pay[pay] = round(month_by_pay.get(pay, 0.0) + amt, 1)
        if item and stk != 0:
            stock_map[item] = round(stock_map.get(item, 0.0) + stk, 1)

    skin_rows = history_data.get("skincare", [])
    month_skin_days = set()
    for r in skin_rows:
        d_str = normalize_date_str(get_col(r, 0))
        if d_str.startswith(current_month):
            month_skin_days.add(d_str)

    return {
        "intake": {
            "今日食物": today_foods,
            "今日蛋白質_g": round(total_p, 1),
            "蛋白質目標_g": target_p,
            "尚差蛋白質_g": round(max(0.0, target_p - total_p), 1),
            "今日熱量_kcal": round(total_kcal, 1)
        },
        "medical": {"最新體重_kg": latest_w},
        "accounting": {
            "今日開支": round(today_spend, 1),
            "本月開支": round(month_spend, 1),
            "本月分類明細": month_by_cat,
            "本月付款方式明細": month_by_pay,
            "庫存淨餘額": stock_map
        },
        "skincare": {"本月護膚總天數": len(month_skin_days)}
    }

def execute_sheet_operations(operations):
    with WRITE_LOCK:
        for op in operations:
            action = op.get("action", "append")
            sheet_name = op.get("sheet")
            if not sheet_name:
                continue
            try:
                if action == "append":
                    rows = op.get("rows", [])
                    clean_rows = []
                    seen_keys = set()
                    if sheet_name == "medical record":
                        _, latest_vals = fetch_single_sheet("medical record")
                        for r in latest_vals:
                            d0 = normalize_date_str(get_col(r, 0))
                            if re.match(r"^\d{4}-\d{2}-\d{2}$", d0):
                                seen_keys.add(f"{d0}|{to_trad_text(get_col(r, 1))}|{to_trad_text(get_col(r, 2))}")
                    for row in rows:
                        if sheet_name == "medical record" and len(row) >= 4:
                            d0 = normalize_date_str(get_col(row, 0))
                            c1 = to_trad_text(get_col(row, 1))
                            i2 = to_trad_text(get_col(row, 2))
                            v3 = to_trad_text(get_col(row, 3))
                            k = f"{d0}|{c1}|{i2}"
                            if k in seen_keys:
                                continue
                            seen_keys.add(k)
                            clean_rows.append([d0, c1, i2, v3])
                        else:
                            clean_rows.append(row)
                    if clean_rows:
                        res = requests.post(GAS_WEBAPP_URL, json={"action": "append", "sheet": sheet_name, "rows": clean_rows}, timeout=15)
                        if res.status_code != 200:
                            return False
                elif action == "update":
                    row_index = int(op.get("row_index", 0))
                    row_data = op.get("row", [])
                    if row_index >= 2 and row_data:
                        res = requests.post(GAS_WEBAPP_URL, json={"action": "update", "sheet": sheet_name, "row_index": row_index, "row": row_data}, timeout=15)
                        if res.status_code != 200:
                            return False
                elif action == "delete":
                    row_index = int(op.get("row_index", 0))
                    if row_index >= 2:
                        res = requests.post(GAS_WEBAPP_URL, json={"action": "delete", "sheet": sheet_name, "row_index": row_index}, timeout=15)
                        if res.status_code != 200:
                            return False
            except Exception as e:
                print(f"執行表格操作失敗: {e}")
                return False
        return True

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_valid_gemini_models():
    try:
        res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=10)
        if res.status_code == 200:
            models = []
            for m in res.json().get("models", []):
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name.lower() and "1.5" not in name and "2.0" not in name:
                    models.append(name)
            models.sort(key=lambda x: ("3.8" not in x and "3.5" not in x and "3.0" not in x, "lite" in x))
            if models:
                return models
    except Exception:
        pass
    return ["models/gemini-3.8-flash", "models/gemini-2.5-flash", "models/gemini-2.5-flash-lite"]

def call_gemini_text(system_prompt, user_prompt):
    if not GEMINI_API_KEY:
        return None
    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    for model_path in get_valid_gemini_models():
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            try:
                res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=25)
                if res.status_code == 200:
                    cands = res.json().get("candidates", [])
                    if cands:
                        p_list = cands.get("content", {}).get("parts", [])
                        if p_list:
                            return p_list.get("text", "").strip()
                if res.status_code in (429, 503):
                    time.sleep(1.5)
                    continue
                break
            except Exception:
                break
    return None

def call_gemini_vision(system_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=15)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    last_err = ""
    for model_path in get_valid_gemini_models():
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/{model_path}:generateContent?key={GEMINI_API_KEY}"
        for attempt in range(2):
            res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
            if res.status_code == 200:
                cands = res.json().get("candidates", [])
                if cands:
                    p_list = cands.get("content", {}).get("parts", [])
                    if p_list:
                        return extract_json_safely(p_list.get("text", ""))
            last_err = f"({res.status_code}) {res.text[:120]}"
            if res.status_code in (429, 503):
                time.sleep(1.5)
                continue
            break
    raise Exception(f"Gemini 視覺暫時繁忙: {last_err}")

def call_groq_json(system_prompt, user_prompt, valid_image_urls):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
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
        last_err = f"({res.status_code}) {res.text[:120]}"

    if valid_image_urls and GEMINI_API_KEY:
        return call_gemini_vision(system_prompt, user_prompt, valid_image_urls)
    raise Exception(f"AI 模型暫時繁忙: {last_err}")

def build_record_prompt(payment_methods):
    pay_str = "、".join(payment_methods)
    return f"""
你係私人資料庫錄入引擎。
【最高原則：極度精簡、零開場白、零點評、零廢話！】

你必須嚴格輸出純 JSON 格式：
{{
  "intent": "chat 或 missing_info 或 ready_to_confirm 或 direct_query",
  "missing_prompt": "若為 missing_info，用一句最簡短文字指出漏咗邊項必填資料",
  "preview_text": "若為 ready_to_confirm，逐行列出即將新增、修改或刪除嘅完整欄位內容",
  "operations": [
    {{
      "action": "append 或 update 或 delete",
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "row_index": 2,
      "rows": [["欄位1", "欄位2"]],
      "row": ["完整修改後的一行欄位"]
    }}
  ],
  "query_answer": "若為 direct_query，直接用最精簡數字或事實回答，不加任何寒暄"
}}

### 【意圖判斷規則】
1. **chat（純傾計／問建議／分析規劃）：** 用戶問食乜好、點配搭護膚、理財建議或閒聊 -> `"intent": "chat"`。
2. **direct_query（查數據／問統計）：** 問今日食咗幾多蛋白質、用咗幾多錢、剩幾多庫存 -> `"intent": "direct_query"`，直接用系統提供嘅統計摘要回答。
3. **修改或刪除過去紀錄：** 用戶要求改或刪過去紀錄（例如「尋日條地鐵改用 Red 畀」、「刪走今日條熱檸水」）：
   - 從帶 `row_index` 嘅歷史數據精準找出該行，設定 `"intent": "ready_to_confirm"`，在 `operations` 填入 `"action": "update"`（附完整 `row` 陣列及 `row_index`）或 `"action": "delete"`（附 `row_index`），在 `preview_text` 列出「修改前 vs 修改後」（或即將刪除項目）。
4. **新增紀錄（文字或相片）：**
   - **accounting（8 欄：日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫）：**
     - 消費類別：食、衣、住、行、娛樂、教育、醫療與保健、個人護理。
     - 付款方式必須匹配：{pay_str}（若用戶無提供付款方式且非純出庫，必須設為 `"missing_info"` 並提醒補充金額或付款方式；香港地鐵無寫銀碼可按成人八達通車費自動填入）。
     - 出/入庫：買入可囤積品填 `+數量`；開新／用完填 `-數量`；即時消費填 `0`。
   - **intake（7 欄：日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量）：** 有食物名即可估算並進 `"ready_to_confirm"`。
   - **medical record（4 欄：日期 | 類別 | 項目 | 數值）：** 指標轉繁體、同日去重後進 `"ready_to_confirm"`。
   - **skincare（5 欄：日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況）：** 齊全後進 `"ready_to_confirm"`。
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活拍檔兼私人顧問（識得睇我嘅飲食、體重驗血、開支庫存同護膚紀錄）。
請用自然、地道、輕鬆好傾嘅廣東話同我對話，語氣親切有洞察力，好似一個醒目又關心我嘅朋友咁，結合我嘅真實數據畀出實用建議，唔好講機械人式官腔。
"""

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    user_obj = interaction_data.get("member", {}).get("user") or interaction_data.get("user") or {}
    user_id = str(user_obj.get("id", "default_user"))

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
        pending = PENDING_ACTIONS.get(user_id)
        lower_cmd = user_text.lower().strip()

        if pending and not valid_image_urls:
            if lower_cmd in ("ok", "yes", "y", "確認", "确认", "好", "入表", "confirm"):
                ops = pending.get("operations", [])
                ok = execute_sheet_operations(ops)
                PENDING_ACTIONS.pop(user_id, None)
                msg = "✅ 已正式更新表格！" if ok else "⚠️ Google Sheets 更新失敗，請稍後再試。"
                requests.post(followup_url, json={"content": msg})
                return
            elif lower_cmd in ("cancel", "no", "取消", "唔要", "算"):
                PENDING_ACTIONS.pop(user_id, None)
                requests.post(followup_url, json={"content": "🗑️ 已取消。"})
                return

        history_data = read_all_sheets_fast()
        all_stats = calc_all_sheets_summary(history_data, current_date)
        pay_methods = get_dynamic_payment_methods(history_data.get("accounting", []))
        indexed_recent = build_recent_rows_with_index(history_data, limit=35)

        context_block = f"""
【系統香港時間】{current_date} {current_time}
【4 大分頁即時統計摘要】{json.dumps(all_stats, ensure_ascii=False)}
【各分頁最近 35 行紀錄（附真實行號 row_index，修改或刪除時請務必使用此 row_index）】{json.dumps(indexed_recent, ensure_ascii=False)}
"""
        if pending and not valid_image_urls:
            context_block += f"\n【用戶上一輪待確認草稿（若用戶正補充漏空資料或修改欄位，請合併並輸出最新 preview_text）】\n{json.dumps(pending, ensure_ascii=False)}\n"

        rec_prompt = build_record_prompt(pay_methods)
        user_payload = f"{context_block}\n【用戶最新訊息】\n{user_text}"
        res_json = call_groq_json(rec_prompt, user_payload, valid_image_urls)
        intent = res_json.get("intent", "chat")

        if intent == "missing_info":
            if res_json.get("operations"):
                PENDING_ACTIONS[user_id] = {"operations": res_json["operations"], "preview_text": res_json.get("preview_text", "")}
            reply = f"⚠️ {res_json.get('missing_prompt', '資料未齊全，請補充。')}"
        elif intent == "ready_to_confirm":
            ops = res_json.get("operations", [])
            preview = res_json.get("preview_text", "")
            PENDING_ACTIONS[user_id] = {"operations": ops, "preview_text": preview}
            reply = f"📋 **請確認以下操作：**\n{preview}\n\n（回覆 **`/t ok`** 確認執行，或直接輸入修改內容）"
        elif intent == "direct_query":
            reply = res_json.get("query_answer", "暫無相關數據。")
        else:
            u_hist = CHAT_HISTORY.get(user_id, [])
            hist_str = "\n".join([f"{m['role']}: {m['text']}" for m in u_hist[-6:]])
            chat_user_prompt = f"{context_block}\n【最近對話】\n{hist_str}\n\n【用戶】{user_text}"
            gem_reply = call_gemini_text(CHAT_SYSTEM_PROMPT, chat_user_prompt)
            reply = gem_reply if gem_reply else (res_json.get("query_answer") or "明白，有咩想傾隨時講！")
            u_hist.append({"role": "用戶", "text": user_text})
            u_hist.append({"role": "助理", "text": reply})
            CHAT_HISTORY[user_id] = u_hist[-10:]

        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply)[:1950]})

    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 系統提示：{str(e)}"})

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
            "description": "記錄、修改、查詢或傾計",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援同時最多 3 張）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "image", "description": "第 1 張相片", "type": 11, "required": True},
                {"name": "image2", "description": "第 2 張相片（可選）", "type": 11, "required": False},
                {"name": "image3", "description": "第 3 張相片（可選）", "type": 11, "required": False},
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
