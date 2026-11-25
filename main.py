import os
import re
import json
import base64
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
APP_PIN = os.environ.get("APP_PIN", "1234")

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_DRAFTS = {}
CHAT_HISTORY = {}

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]
CATEGORIES = ["食", "衣", "住", "行", "娛樂", "教育", "醫療與保健", "個人護理"]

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
    m = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

def get_col(row, idx, default=""):
    return row[idx] if idx < len(row) else default

def fetch_single_sheet(sheet_name, full=True):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                values = data
            else:
                values = data.get("values") or data.get("data") or []
            if not full and len(values) > 41:
                values = [values[0]] + values[-40:]
            return sheet_name, values
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}")
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(lambda s: fetch_single_sheet(s, full=True), sheets)
    return dict(results)

def build_full_stats(history_data, current_date):
    current_month = current_date[:7]

    intake_rows = history_data.get("intake", [])
    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if len(r) >= 7 and normalize_date_str(get_col(r, 0)) == current_date:
            today_foods.append(f"{get_col(r, 2)}({get_col(r, 3)})")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    med_rows = history_data.get("medical record", [])
    weights = []
    today_med_items = []
    for r in med_rows:
        if len(r) >= 4:
            d_str = normalize_date_str(get_col(r, 0))
            item_name = to_trad_text(get_col(r, 2))
            val_str = to_trad_text(get_col(r, 3))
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

    acc_rows = history_data.get("accounting", [])
    today_spend = 0.0
    month_spend = 0.0
    cat_spend = {}
    pay_spend = {}
    stock_map = {}
    known_payments = list(PAYMENT_METHODS)

    for r in acc_rows:
        if len(r) >= 6:
            d_str = normalize_date_str(get_col(r, 0))
            if not re.match(r"^20\d{2}-\d{2}-\d{2}$", d_str):
                continue
            cat = str(get_col(r, 1)).strip()
            item = str(get_col(r, 2)).strip()
            amt = parse_num(get_col(r, 5))
            pay = str(get_col(r, 6)).strip()
            stock_delta = parse_num(get_col(r, 7))

            if pay and pay not in ["-", "未註明"] and pay not in known_payments:
                known_payments.append(pay)

            if d_str == current_date:
                today_spend += amt
            if d_str.startswith(current_month):
                month_spend += amt
                if amt > 0:
                    cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
                    pay_spend[pay] = round(pay_spend.get(pay, 0.0) + amt, 1)

            if item and stock_delta != 0:
                stock_map[item] = round(stock_map.get(item, 0.0) + stock_delta, 1)

    skin_rows = history_data.get("skincare", [])
    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        if len(r) >= 3:
            d_str = normalize_date_str(get_col(r, 0))
            if not re.match(r"^20\d{2}-\d{2}-\d{2}$", d_str):
                continue
            if d_str == current_date:
                today_skin.append(f"{get_col(r, 1)}:{get_col(r, 2)}")
            if d_str.startswith(current_month):
                month_skin_days.add(d_str)

    return {
        "diet": {
            "today_foods": today_foods,
            "protein_g": round(total_p, 1),
            "iron_mg": round(total_fe, 1),
            "kcal": round(total_kcal, 1),
            "target_protein_g": target_p,
            "remaining_protein_g": round(max(0.0, target_p - total_p), 1)
        },
        "medical": {
            "latest_weight_kg": latest_weight,
            "weight_diff_kg": weight_diff,
            "today_items": today_med_items
        },
        "accounting": {
            "today_spend": round(today_spend, 1),
            "month_spend": round(month_spend, 1),
            "month_by_category": cat_spend,
            "month_by_payment": pay_spend,
            "stock_balance": {k: v for k, v in stock_map.items() if v != 0},
            "known_payments": known_payments
        },
        "skincare": {
            "today_routines": today_skin,
            "month_active_days": len(month_skin_days)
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
                    if len(r) >= 3:
                        d_norm = normalize_date_str(get_col(r, 0))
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

def get_record_system_prompt(known_payments):
    pay_str = "、".join(known_payments)
    return f"""
你係我嘅「私人生活總管（極速錄入模式）」。
【說話風格（極重要）】
極度精簡、直接了當，嚴禁任何開場白、表情廢話或生活點評！

【核心原則：先檢查漏空、齊料先預覽、確認先入表】
1. 判斷用戶意圖：
   - 若用戶只是「純聊天、問建議、查詢統計數據」（無提供新數據要寫入表格），"intent" 設為 "chat"，"writes" 留空 []。
   - 若用戶要「記錄新資料」或「修改剛才嘅待確認草稿」，"intent" 設為 "record"，並嚴格檢查以下必填欄位是否齊全！

2. 【4 個分頁欄位與必填檢查（漏空必問！）】
   - **intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
     * 必填：進食物、份量（若無寫份量，必須先問清楚份量，不可亂估！營養素由你自動估算）。
   - **medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
     * 必填：類別（磅重/驗血）、項目（繁體中文）、數值連單位。同日同項目自動去重。
   - **accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
     * 消費類別必須為：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（洗面乳/護膚品/日用品歸「個人護理」；睇醫生/藥物/Supplement歸「醫療與保健」）。
     * 付款方式必須為以下之一：{pay_str}（純出庫無消費填 `-`）。
     * 出/入庫：買入可囤積品填 `+數量`（如 `+2`）；開新/用完填 `-數量`（如 `-1`）；即時消費無庫存（食飯/搭車/娛樂等）填 `0`。
     * 必填檢查：若消費類別、項目、總金額、付款方式（香港地鐵成人八達通車費可自動按實價填入，其餘無寫金額或無寫付款方式必須先提醒漏空並詢問用戶！）。
   - **skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
     * 必填：早/晚（若用戶無寫明早上定晚上，必須先問清楚係早定晚，不可自行猜測！）、使用產品。

3. 【輸出 JSON 格式】
{{
  "intent": "record 或 chat",
  "status": "missing 或 preview",
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [["欄位1", "欄位2", "..."]]
    }}
  ],
  "reply": "若 status=missing，只用1句話指出漏咗邊項資料請補充；若 status=preview，極簡列出完整預覽清單並提示回覆 ok 確認入表"
}}
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身「私人生活總管兼生活顧問」。
【說話風格】
語氣像真人好朋友咁自然、貼地、地道廣東話，好傾又有洞察力，唔好死板背書，亦唔好講無謂客套開場白。
你手上已經有系統精準計算好嘅 4 大分頁真實統計數據（飲食營養、體重變化、開支與庫存、護膚天數），請直接結合呢啲真實數據回答用戶問題、傾計或提供具體實用建議（例如今晚食乜補蛋白質、護膚成分配搭、開支提醒等）。
"""

def call_gemini_text(system_prompt, user_prompt, history_msgs=None):
    if not GEMINI_API_KEY:
        return None
    models_to_try = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    contents = []
    if history_msgs:
        for m in history_msgs[-6:]:
            role = "user" if m["role"] == "user" else "model"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
    contents.append({"role": "user", "parts": [{"text": user_prompt}]})

    for m_name in models_to_try:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.6, "maxOutputTokens": 1500}
            }
            res = requests.post(url, json=payload, timeout=25)
            if res.status_code == 200:
                return res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as e:
            print(f"Gemini {m_name} 失敗: {e}")
    return None

def call_gemini_vision_record(sys_prompt, user_prompt, image_items):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": sys_prompt + "\n\n" + user_prompt}]
    for item in image_items:
        if "b64" in item:
            parts.append({"inline_data": {"mime_type": item.get("mime", "image/jpeg"), "data": item["b64"]}})
        elif "url" in item:
            img_res = requests.get(item["url"], timeout=15)
            mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
            b64 = base64.b64encode(img_res.content).decode("utf-8")
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    models_to_try = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    last_err = ""
    for m_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(url, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            text_out = res.json()["candidates"][0]["content"]["parts"][0]["text"]
            return extract_json_safely(text_out)
        last_err = f"({res.status_code}) {res.text[:150]}"
    raise Exception(f"Gemini 視覺模型繁忙: {last_err}")

def call_groq_record(sys_prompt, user_prompt, image_items):
    if not GROQ_API_KEY:
        if image_items and GEMINI_API_KEY:
            return call_gemini_vision_record(sys_prompt, user_prompt, image_items)
        raise Exception("未設定 GROQ_API_KEY")

    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"

    if image_items:
        user_content = [{"type": "text", "text": user_prompt}]
        for item in image_items:
            if "b64" in item:
                data_url = f"data:{item.get('mime', 'image/jpeg')};base64,{item['b64']}"
                user_content.append({"type": "image_url", "image_url": {"url": data_url}})
            elif "url" in item:
                user_content.append({"type": "image_url", "image_url": {"url": item["url"]}})
        candidates = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
    else:
        user_content = user_prompt
        candidates = ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct", "llama-3.1-8b-instant"]

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1,
            "max_tokens": 1800
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=25)
        if res.status_code == 200:
            raw_text = res.json()["choices"][0]["message"]["content"]
            try:
                return extract_json_safely(raw_text)
            except Exception:
                last_err = f"{model_name} JSON格式異常"
                continue
        last_err = f"({res.status_code}) {res.text[:150]}"

    if image_items and GEMINI_API_KEY:
        return call_gemini_vision_record(sys_prompt, user_prompt, image_items)

    raise Exception(f"AI 服務繁忙: {last_err}")

def call_groq_chat(user_prompt, history_msgs=None):
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    messages = [{"role": "system", "content": CHAT_SYSTEM_PROMPT}]
    if history_msgs:
        messages.extend(history_msgs[-6:])
    messages.append({"role": "user", "content": user_prompt})
    payload = {
        "model": "llama-3.3-70b-versatile",
        "messages": messages,
        "temperature": 0.6,
        "max_tokens": 1200
    }
    res = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=25)
    if res.status_code == 200:
        return res.json()["choices"][0]["message"]["content"].strip()
    return "暫時連線有少少繁忙，陣間再問我！"

def process_user_request(session_id, user_text, image_items=None):
    if image_items is None:
        image_items = []

    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    norm_cmd = user_text.lower().strip()
    if norm_cmd in ["ok", "確認", "yes", "好", "入表", "confirm"] and session_id in PENDING_DRAFTS:
        draft_writes = PENDING_DRAFTS.pop(session_id)
        for job in draft_writes:
            target_sheet = job.get("sheet")
            rows_to_add = job.get("rows", [])
            if target_sheet and rows_to_add:
                if not write_to_sheet(target_sheet, rows_to_add):
                    return "⚠️ Google Sheets 寫入時發生連線異常，請稍後再試。"
        return "✅ 已正式寫入 Google Sheets！"

    if norm_cmd in ["cancel", "取消", "唔要", "算"] and session_id in PENDING_DRAFTS:
        PENDING_DRAFTS.pop(session_id, None)
        return "🗑️ 已取消該筆待確認紀錄。"

    history_data = read_all_sheets_fast()
    full_stats = build_full_stats(history_data, current_date)
    known_payments = full_stats["accounting"]["known_payments"]
    trimmed_history = {k: ([v[0]] + v[-20:] if len(v) > 21 else v) for k, v in history_data.items()}

    draft_context = ""
    if session_id in PENDING_DRAFTS:
        draft_context = f"\n【目前有一筆待確認草稿（若用戶正在補充漏空資料或要求修改欄位，請整合此草稿並輸出最新完整預覽）】\n{json.dumps(PENDING_DRAFTS[session_id], ensure_ascii=False)}\n"

    rec_sys_prompt = get_record_system_prompt(known_payments)
    rec_user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}
{draft_context}
【各分頁最近紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶最新輸入】
{user_text if user_text else "（用戶上傳了相片，請識別並整理為表格紀錄）"}
"""

    parsed = call_groq_record(rec_sys_prompt, rec_user_prompt, image_items)
    intent = parsed.get("intent", "record")

    if intent == "chat" and not image_items and session_id not in PENDING_DRAFTS:
        chat_prompt = f"""
【系統真實香港時間 (UTC+8)】{current_date} {current_time}
【Python 精準計算嘅 4 大分頁實時統計數據】
{json.dumps(full_stats, ensure_ascii=False)}

【最近紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【用戶訊息】
{user_text}
"""
        user_hist = CHAT_HISTORY.get(session_id, [])
        reply = call_gemini_text(CHAT_SYSTEM_PROMPT, chat_prompt, user_hist)
        if not reply:
            reply = call_groq_chat(chat_prompt, user_hist)
        user_hist.append({"role": "user", "content": user_text})
        user_hist.append({"role": "assistant", "content": reply})
        CHAT_HISTORY[session_id] = user_hist[-8:]
        return reply

    status = parsed.get("status", "preview")
    writes = parsed.get("writes", [])
    reply_msg = parsed.get("reply", "")

    if status == "missing" or not writes:
        if writes:
            PENDING_DRAFTS[session_id] = writes
        return reply_msg if reply_msg else "⚠️ 資料未齊全，請補充缺少的欄位。"

    PENDING_DRAFTS[session_id] = writes
    preview_lines = ["📋 **請核對以下資料（回覆 `ok` 正式入表，或直接輸入修改）：**"]
    for job in writes:
        sh = job.get("sheet", "")
        for r in job.get("rows", []):
            preview_lines.append(f"• **[{sh}]** " + " | ".join(str(x) for x in r))
    return "\n".join(preview_lines)

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_obj = interaction_data.get("member", {}).get("user") or interaction_data.get("user") or {}
    session_id = str(user_obj.get("id", "discord_default"))
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved_attachments = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    image_items = []

    for opt in options:
        opt_name = opt.get("name", "")
        if opt_name == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt_name in ["image", "image2", "image3"]:
            att_id = opt.get("value")
            att_info = resolved_attachments.get(att_id, {})
            if att_info.get("url"):
                image_items.append({"url": att_info["url"]})

    try:
        reply_text = process_user_request(session_id, user_text, image_items)
        header = f"> {user_text}\n" if user_text else ""
        full_msg = header + reply_text
        requests.post(followup_url, json={"content": full_msg[:1950]})
    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

WEB_APP_HTML = """<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="私人總管">
<title>PersonalButler 私人總管</title>
<style>
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: #0f172a; color: #f8fafc; display: flex; flex-direction: column; height: 100dvh; }
  header { background: #1e293b; padding: 14px 16px; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }
  header h1 { margin: 0; font-size: 17px; font-weight: 700; color: #38bdf8; }
  .dash { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding: 10px 12px; background: #1e293b; border-bottom: 1px solid #334155; }
  .card { background: #0f172a; border: 1px solid #334155; border-radius: 10px; padding: 8px; text-align: center; }
  .card .lbl { font-size: 11px; color: #94a3b8; }
  .card .val { font-size: 14px; font-weight: 700; color: #f8fafc; margin-top: 3px; }
  #chat { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 14px; border-radius: 14px; font-size: 14px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }
  .user { align-self: flex-end; background: #2563eb; color: #fff; border-bottom-right-radius: 4px; }
  .bot { align-self: flex-start; background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 6px; padding: 8px 12px; overflow-x: auto; background: #0f172a; border-top: 1px solid #1e293b; }
  .qbtn { background: #1e293b; color: #38bdf8; border: 1px solid #334155; border-radius: 16px; padding: 6px 12px; font-size: 12px; white-space: nowrap; cursor: pointer; }
  .input-area { background: #1e293b; padding: 10px 12px; display: flex; gap: 8px; align-items: center; border-top: 1px solid #334155; padding-bottom: max(10px, env(safe-area-inset-bottom)); }
  #imgBtn { background: #334155; color: #f8fafc; border: none; border-radius: 10px; width: 40px; height: 40px; font-size: 18px; cursor: pointer; flex-shrink: 0; }
  #txtInput { flex: 1; background: #0f172a; color: #fff; border: 1px solid #334155; border-radius: 10px; padding: 10px 12px; font-size: 15px; outline: none; }
  #sendBtn { background: #38bdf8; color: #0f172a; border: none; border-radius: 10px; padding: 0 16px; height: 40px; font-weight: 700; font-size: 14px; cursor: pointer; flex-shrink: 0; }
  #previewBar { display: none; padding: 6px 12px; background: #1e293b; font-size: 12px; color: #38bdf8; align-items: center; justify-content: space-between; }
  #pinModal { position: fixed; inset: 0; background: #0f172a; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 99; padding: 20px; }
  #pinModal input { background: #1e293b; border: 1px solid #38bdf8; color: #fff; font-size: 20px; text-align: center; padding: 12px; border-radius: 12px; width: 200px; margin: 16px 0; }
  #pinModal button { background: #38bdf8; color: #0f172a; border: none; padding: 10px 28px; border-radius: 10px; font-weight: 700; font-size: 16px; }
</style>
</head>
<body>
<div id="pinModal">
  <h2 style="color:#38bdf8;margin:0;">🔐 私人生活總管</h2>
  <p style="color:#94a3b8;font-size:13px;">請輸入專屬 PIN 密碼解鎖</p>
  <input type="password" id="pinInput" inputmode="numeric" placeholder="••••">
  <button onclick="unlock()">進入 App</button>
</div>
<header>
  <h1>🤖 PersonalButler</h1>
  <button onclick="loadStats()" style="background:none;border:none;color:#94a3b8;font-size:13px;">🔄 刷新</button>
</header>
<div class="dash">
  <div class="card"><div class="lbl">尚差蛋白質</div><div class="val" id="dProtein">-- g</div></div>
  <div class="card"><div class="lbl">今日開支</div><div class="val" id="dTodaySpend">$--</div></div>
  <div class="card"><div class="lbl">本月開支</div><div class="val" id="dMonthSpend">$--</div></div>
</div>
<div id="chat">
  <div class="msg bot">👋 隨時直接打字或按 📷 上傳最多 3 張相片！記帳會先預覽，覆 ok 先正式入表。</div>
</div>
<div id="previewBar"><span id="fileCount">已選 0 張相</span><button onclick="clearImgs()" style="background:none;border:none;color:#f87171;">清除</button></div>
<div class="quick-bar">
  <button class="qbtn" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="qbtn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="qbtn" onclick="quickSend('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button>
  <button class="qbtn" onclick="quickSend('仲剩返幾多庫存？')">📦 查庫存</button>
</div>
<div class="input-area">
  <input type="file" id="fileInput" accept="image/*" multiple style="display:none" onchange="handleFiles(this.files)">
  <button id="imgBtn" onclick="document.getElementById('fileInput').click()">📷</button>
  <input type="text" id="txtInput" placeholder="直接打字記帳或傾計..." onkeydown="if(event.key==='Enter') sendMsg()">
  <button id="sendBtn" onclick="sendMsg()">發送</button>
</div>
<script>
let selectedImages = [];
let userPin = localStorage.getItem("butler_pin") || "";

function unlock() {
  const val = document.getElementById("pinInput").value.trim();
  if (!val) return;
  userPin = val;
  localStorage.setItem("butler_pin", userPin);
  checkAuth();
}

async function checkAuth() {
  if (!userPin) return;
  const res = await fetch("/api/stats", { headers: { "X-App-Pin": userPin } });
  if (res.status === 200) {
    document.getElementById("pinModal").style.display = "none";
    const data = await res.json();
    updateDash(data);
  } else {
    localStorage.removeItem("butler_pin");
    alert("PIN 密碼不正確");
  }
}

function updateDash(s) {
  if (!s || !s.diet) return;
  document.getElementById("dProtein").innerText = s.diet.remaining_protein_g + " g";
  document.getElementById("dTodaySpend").innerText = "$" + s.accounting.today_spend;
  document.getElementById("dMonthSpend").innerText = "$" + s.accounting.month_spend;
}

async function loadStats() {
  const res = await fetch("/api/stats", { headers: { "X-App-Pin": userPin } });
  if (res.ok) updateDash(await res.json());
}

function handleFiles(files) {
  selectedImages = [];
  const list = Array.from(files).slice(0, 3);
  list.forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      const parts = e.target.result.split(",");
      const mime = parts[0].match(/:(.*?);/)[1];
      selectedImages.push({ mime: mime, b64: parts[1] });
      document.getElementById("previewBar").style.display = "flex";
      document.getElementById("fileCount").innerText = `📷 已選 ${selectedImages.length} 張相片`;
    };
    reader.readAsDataURL(file);
  });
}

function clearImgs() {
  selectedImages = [];
  document.getElementById("fileInput").value = "";
  document.getElementById("previewBar").style.display = "none";
}

function appendMsg(text, cls) {
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerText = text;
  const chat = document.getElementById("chat");
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

function quickSend(txt) {
  document.getElementById("txtInput").value = txt;
  sendMsg();
}

async function sendMsg() {
  const inp = document.getElementById("txtInput");
  const text = inp.value.trim();
  if (!text && selectedImages.length === 0) return;

  const displayTxt = text || `[上傳了 ${selectedImages.length} 張相片]`;
  appendMsg(displayTxt, "user");
  inp.value = "";
  const imgsToSend = [...selectedImages];
  clearImgs();

  const loadingDiv = appendMsg("⏳ 處理中...", "bot");
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Pin": userPin },
      body: JSON.stringify({ text: text, images: imgsToSend })
    });
    const data = await res.json();
    loadingDiv.innerText = data.reply || "完成";
    if (data.stats) updateDash(data.stats);
  } catch (e) {
    loadingDiv.innerText = "⚠️ 連線失敗，請重試";
  }
}

if (userPin) checkAuth();
</script>
</body>
</html>
"""

@app.route('/')
def home():
    return "Personal Butler API & Web App Online! Visit /app for Web App.", 200

@app.route('/app')
def web_app():
    return WEB_APP_HTML, 200

@app.route('/api/stats')
def api_stats():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    hk_tz = pytz.timezone('Asia/Hong_Kong')
    current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
    history_data = read_all_sheets_fast()
    return jsonify(build_full_stats(history_data, current_date)), 200

@app.route('/api/chat', methods=['POST'])
def api_chat():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    text = str(body.get("text", "")).strip()
    images = body.get("images", [])
    try:
        reply = process_user_request("webapp_owner", text, images)
        hk_tz = pytz.timezone('Asia/Hong_Kong')
        current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
        stats = build_full_stats(read_all_sheets_fast(), current_date)
        return jsonify({"reply": reply, "stats": stats}), 200
    except Exception as e:
        return jsonify({"reply": f"⚠️ 處理異常：{str(e)}"}), 200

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
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [
                {"name": "text", "description": "直接打字", "type": 3, "required": True}
            ]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援一次過最多3張）",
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
