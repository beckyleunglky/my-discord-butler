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
PENDING_ACTIONS = {}
CHAT_HISTORY = []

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

def get_col(row, idx, default=""):
    val = next(islice(row, idx, idx + 1), default)
    return str(val).strip() if val is not None else default

def parse_num(val_str):
    m = re.search(r"[-+]?[\d.]+", str(val_str))
    try:
        return float(m.group()) if m else 0.0
    except Exception:
        return 0.0

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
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

def build_full_stats(history_data, current_date):
    current_month = current_date[:7]
    intake_rows = history_data.get("intake", [])
    med_rows = history_data.get("medical record", [])
    acc_rows = history_data.get("accounting", [])
    skin_rows = history_data.get("skincare", [])

    total_p, total_fe, total_kcal = 0.0, 0.0, 0.0
    today_foods = []
    for r in intake_rows:
        if normalize_date_str(get_col(r, 0)) == current_date:
            today_foods.append(f"{get_col(r, 1)} {get_col(r, 2)}({get_col(r, 3)}): 蛋白{get_col(r, 4)}, 鐵{get_col(r, 5)}, 熱量{get_col(r, 6)}")
            total_p += parse_num(get_col(r, 4))
            total_fe += parse_num(get_col(r, 5))
            total_kcal += parse_num(get_col(r, 6))

    weights = []
    today_med_count = 0
    for r in med_rows:
        d = normalize_date_str(get_col(r, 0))
        if d == current_date:
            today_med_count += 1
        if to_trad_text(get_col(r, 2)) == "體重":
            w = parse_num(get_col(r, 3))
            if w > 0:
                weights.append((d, w))
    latest_weight = weights[-1][1] if weights else None
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0
    rem_p = round(max(0.0, target_p - total_p), 1)

    today_spend, month_spend = 0.0, 0.0
    cat_spend, pay_spend, stock_map = {}, {}, {}
    custom_payments = set(DEFAULT_PAYMENTS)

    for r in acc_rows:
        d = normalize_date_str(get_col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            continue
        cat = get_col(r, 1, "其他")
        item = get_col(r, 2)
        amt = parse_num(get_col(r, 5))
        pay = get_col(r, 6)
        io_val = parse_num(get_col(r, 7))

        if pay and pay not in ["-", "未註明", "付款方式"]:
            custom_payments.add(pay)
        if d == current_date:
            today_spend += amt
        if d.startswith(current_month):
            month_spend += amt
            cat_spend[cat] = round(cat_spend.get(cat, 0.0) + amt, 1)
            if pay and pay != "-":
                pay_spend[pay] = round(pay_spend.get(pay, 0.0) + amt, 1)
        if item and io_val != 0:
            stock_map[item] = round(stock_map.get(item, 0.0) + io_val, 1)

    today_skin = []
    month_skin_days = set()
    for r in skin_rows:
        d = normalize_date_str(get_col(r, 0))
        if d == current_date:
            today_skin.append(f"{get_col(r, 1)}:{get_col(r, 2)}")
        if d.startswith(current_month):
            month_skin_days.add(d)

    return {
        "intake": {
            "今日食物": today_foods,
            "已累計蛋白質_g": round(total_p, 1),
            "已累計鐵質_mg": round(total_fe, 1),
            "已累計熱量_kcal": round(total_kcal, 1),
            "每日蛋白質目標_g": target_p,
            "尚差蛋白質_g": rem_p
        },
        "medical": {
            "最新體重_kg": latest_weight,
            "今日記錄指標數": today_med_count
        },
        "accounting": {
            "今日開支": round(today_spend, 1),
            "本月開支": round(month_spend, 1),
            "本月分類開支": cat_spend,
            "本月付款方式開支": pay_spend,
            "物品剩餘庫存": stock_map,
            "可用付款方式": sorted(list(custom_payments))
        },
        "skincare": {
            "今日護膚": today_skin,
            "本月護膚天數": len(month_skin_days)
        }
    }

def build_record_prompt(payments_list):
    pay_str = "、".join(payments_list)
    return f"""
你係我嘅「私人生活資料錄入員」，負責解析用戶要寫入 Google Sheets 嘅資料。
【最高鐵則（極度精簡、零廢話）】
1. 嚴禁講任何開場白、結尾廢話、點評或附帶統計摘要！
2. 嚴格輸出純 JSON（唔好加 markdown 標記），格式如下：
{{
  "intent": "record 或 chat",
  "missing_fields": ["若用戶漏提供必填項目，列出中文欄位名；若齊全或可合理估算則留空 []"],
  "writes": [
    {{
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [["欄位1", "欄位2", "..."]]
    }}
  ],
  "preview_text": "若 missing_fields 不為空，只用一句話提示缺少邊幾項請補充；若資料齊全，極簡條列即將寫入嘅所有欄位內容，最後加一句：回覆 ok 確認入表"
}}

### 【判斷 record 定 chat】
- 只要用戶喺度記錄飲食、體重/驗血、消費/出入庫、護膚，或者上傳相片，或補充剛才漏空嘅資料，intent 必須為 "record"。
- 只有當用戶純粹問問題、查數據、傾計或求建議時，intent 才設為 "chat"（writes 留空）。

### 【4 個分頁欄位與自動估算／漏空檢查規則】
1. **intake（7 欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量
   - 【重要自動估算規則】：只要用戶講出食物或飲品名稱（例如「雞扒湯烏冬、2隻煎蛋、熱檸蜜」），**絕對唔准當作漏空**！你必須自動按香港常見餐飲標準估算合理「份量（如 1碗、2隻、1杯）」、「蛋白質（如 32g）」、「鐵質（如 2.1mg）」、「熱量（如 680kcal）」並直接填入 rows 生成預覽！只有連食物名稱都無講先算 missing_fields。

2. **medical record（4 欄）：** 日期 | 類別 | 項目 | 數值
   - 必填：類別（磅重 或 驗血）、項目（繁體中文）、數值（連單位）。同一日相同項目自動去重。

3. **accounting（8 欄）：** 日期 | 消費類別 | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫
   - 消費類別嚴格選自：食、衣、住、行、娛樂、教育、醫療與保健、個人護理（洗面乳、護膚品、日用品歸「個人護理」）。
   - 付款方式嚴格選自：{pay_str}（支持簡稱自動對應，例如 0012 -> BOC 0012，淘寶/tb -> TB；若用戶無提付款方式且非港鐵預設八達通，必須列入 missing_fields 提醒補充！）。
   - 總金額：若用戶無提金額（港鐵成人八達通車程除外，港鐵無寫金額可自動按香港港鐵成人八達通車費估算並預設付款方式為 八達通），必須列入 missing_fields 提醒補充！
   - 出/入庫：買入可囤積物品填 +數量（如 +3）；開新/用完填 -數量（如 -1）；即時消費填 0。

4. **skincare（5 欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況
   - 必填：早/晚（若用戶未講且無法從時間判斷，可按當前時間 12:00 前為早、12:00 後為晚）、使用產品（若未提具體產品名則列入 missing_fields）。

### 【跨分頁連動】
- 買食材／Supplement／護膚品並附金額時，同時寫入對應分頁及 accounting（出/入庫 填 +數量）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，同步寫入 accounting 一筆出庫（護膚品歸 個人護理、Supplement 歸 醫療與保健，數量 1，單價 0，總金額 0，付款方式 -，出/入庫 -1）。
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活顧問兼好友（PersonalButler），識得睇住我份 Google Sheets 嘅真實數據，用自然、地道、貼地、有洞察力嘅廣東話同我傾計、分析同畀建議。
【說話風格】
- 像朋友面對面傾計咁自然流暢，唔好機械式背書，亦唔好講無謂客套開場白。
- 回答問題或畀建議時，主動結合系統提供嘅「4 大分頁即時統計與歷史紀錄」做精準分析（例如幫我度身訂造下餐食乜補夠尚差蛋白質、分析今個月邊類洗費最多、提醒護膚成分配搭等）。
- 純粹傾計或查詢時，唔好亂改試算表。
"""

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def get_valid_gemini_models():
    if not GEMINI_API_KEY:
        return []
    preferred = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-pro"]
    try:
        res = requests.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}", timeout=8)
        if res.status_code == 200:
            avail = []
            for m in res.json().get("models", []):
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "gemini" in name:
                    if not any(old in name for old in ["1.0", "1.5", "2.0", "lite", "vision", "embedding", "aqa", "imagen", "veo"]):
                        avail.append(name)
            ordered = [m for m in preferred if m in avail] + [m for m in avail if m not in preferred]
            if ordered:
                return ordered
    except Exception:
        pass
    return preferred

def call_gemini_api(sys_prompt, user_prompt, image_items=None):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")

    parts = [{"text": sys_prompt + "\n\n" + user_prompt}]
    for item in (image_items or []):
        if item.startswith("data:"):
            header, b64_data = item.split(",", 1)
            mime = header.split(";")[0].replace("data:", "")
            parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})
        else:
            img_res = requests.get(item, timeout=15)
            mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
            b64_data = base64.b64encode(img_res.content).decode("utf-8")
            parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})

    last_err = ""
    for model_name in get_valid_gemini_models():
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(endpoint, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                return next(iter(cands))["content"]["parts"][0]["text"]
        last_err = f"({res.status_code}) {res.text[:180]}"
    raise Exception(f"Gemini 模型繁忙: {last_err}")

def call_groq_api(sys_prompt, user_prompt, image_items=None):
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
            user_content.append({"type": "image_url", "image_url": {"url": item}})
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
            "temperature": 0.2,
            "max_tokens": 2048
        }
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            return next(iter(res.json()["choices"]))["message"]["content"]
        last_err = f"({res.status_code}) {res.text[:180]}"

    if image_items and GEMINI_API_KEY:
        return call_gemini_api(sys_prompt, user_prompt, image_items)
    raise Exception(f"Groq 模型繁忙: {last_err}")

def write_to_sheet(sheet_name, rows):
    with WRITE_LOCK:
        try:
            clean_rows = []
            seen_keys = set()
            if sheet_name == "medical record":
                _, latest_values = fetch_single_sheet("medical record")
                for r in latest_values:
                    d = normalize_date_str(get_col(r, 0))
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", d):
                        seen_keys.add(f"{d}|{to_trad_text(get_col(r, 1))}|{to_trad_text(get_col(r, 2))}")

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d = normalize_date_str(get_col(row, 0))
                    cat = to_trad_text(get_col(row, 1))
                    item = to_trad_text(get_col(row, 2))
                    val = to_trad_text(get_col(row, 3))
                    key = f"{d}|{cat}|{item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d, cat, item, val])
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

def process_user_message(session_key, user_text, image_items):
    clean_cmd = user_text.strip().lower()

    if clean_cmd in ["ok", "確認", "confirm", "好", "入表", "yes", "y"] and session_key in PENDING_ACTIONS:
        pending = PENDING_ACTIONS.pop(session_key)
        writes = pending.get("writes", [])
        if not writes:
            return "⚠️ 暫無待確認嘅資料"
        failed = False
        for w in writes:
            if not write_to_sheet(w.get("sheet"), w.get("rows", [])):
                failed = True
        return "❌ 寫入 Google Sheets 失敗，請稍後再試" if failed else "✅ 已正式寫入 Google Sheets！"

    if clean_cmd in ["cancel", "取消", "唔要", "no", "n"] and session_key in PENDING_ACTIONS:
        PENDING_ACTIONS.pop(session_key)
        return "🗑️ 已取消該筆預覽紀錄"

    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    history_data = read_all_sheets_fast()
    stats = build_full_stats(history_data, current_date)
    trimmed_history = {k: (v[-25:] if len(v) > 25 else v) for k, v in history_data.items()}

    prev_pending_ctx = ""
    if session_key in PENDING_ACTIONS:
        prev_pending_ctx = f"\n【用戶上一輪未確認的草稿預覽（若用戶正在補充缺少的資料或要求修改，請合併更新此草稿！）】\n{json.dumps(PENDING_ACTIONS[session_key], ensure_ascii=False)}\n"

    rec_sys = build_record_prompt(stats["accounting"]["可用付款方式"])
    rec_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}
{prev_pending_ctx}
【4 大分頁即時統計摘要】
{json.dumps(stats, ensure_ascii=False)}

【用戶最新輸入】
{user_text if user_text else "(用戶上傳了圖片)"}
"""
    raw_json_str = call_groq_api(rec_sys, rec_prompt, image_items)
    parsed = extract_json_safely(raw_json_str)

    if parsed.get("intent") == "record" or image_items:
        missing = parsed.get("missing_fields", [])
        writes = parsed.get("writes", [])
        preview_msg = parsed.get("preview_text", "")

        if missing:
            if writes:
                PENDING_ACTIONS[session_key] = {"writes": writes, "missing": missing}
            return preview_msg or f"⚠️ 缺少：{'、'.join(missing)}，請補充"

        if writes:
            PENDING_ACTIONS[session_key] = {"writes": writes, "missing": []}
            return preview_msg or "✅ 資料齊全，回覆 ok 確認入表"

        return preview_msg or "⚠️ 未識別到可寫入欄位，請補充說明"

    recent_chat = "\n".join(CHAT_HISTORY[-6:])
    chat_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date} {current_time}

【用戶 4 大分頁即時真實統計數據】
{json.dumps(stats, ensure_ascii=False)}

【最近分頁原始紀錄參考】
{json.dumps(trimmed_history, ensure_ascii=False)}

【近期對話紀錄】
{recent_chat}

【用戶最新提問/傾計】
{user_text}
"""
    if GEMINI_API_KEY:
        try:
            chat_reply = call_gemini_api(CHAT_SYSTEM_PROMPT, chat_prompt)
        except Exception:
            chat_reply = call_groq_api(CHAT_SYSTEM_PROMPT, chat_prompt)
    else:
        chat_reply = call_groq_api(CHAT_SYSTEM_PROMPT, chat_prompt)

    CHAT_HISTORY.append(f"用戶：{user_text}")
    CHAT_HISTORY.append(f"Butler：{chat_reply}")
    return chat_reply

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
    user_id = interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "discord_default"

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
        requests.post(followup_url, json={"content": (header + reply_text)[:1950]}, timeout=15)
    except Exception as e:
        traceback.print_exc()
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"}, timeout=15)

WEBAPP_HTML = """<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>PersonalButler</title>
<style>
  :root { --bg: #0f172a; --card: #1e293b; --accent: #38bdf8; --text: #f8fafc; --sub: #94a3b8; }
  * { box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); display: flex; flex-direction: column; height: 100dvh; }
  .header { padding: 14px 16px; background: var(--card); border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }
  .header h1 { margin: 0; font-size: 18px; color: var(--accent); }
  .stats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; padding: 10px 12px; background: #162032; }
  .stat-box { background: var(--card); padding: 8px; border-radius: 10px; text-align: center; border: 1px solid #334155; }
  .stat-label { font-size: 11px; color: var(--sub); }
  .stat-val { font-size: 15px; font-weight: 700; margin-top: 2px; color: #fff; }
  .chat { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 10px; }
  .msg { max-width: 85%; padding: 10px 14px; border-radius: 14px; line-height: 1.45; font-size: 15px; white-space: pre-wrap; word-break: break-word; }
  .msg.user { align-self: flex-end; background: #0284c7; color: #fff; border-bottom-right-radius: 4px; }
  .msg.bot { align-self: flex-start; background: var(--card); border: 1px solid #334155; border-bottom-left-radius: 4px; }
  .quick-bar { display: flex; gap: 6px; padding: 6px 12px; overflow-x: auto; background: #162032; }
  .q-btn { background: #334155; color: #e2e8f0; border: none; padding: 6px 12px; border-radius: 16px; font-size: 13px; white-space: nowrap; cursor: pointer; }
  .q-btn.ok { background: #059669; color: #fff; font-weight: 600; }
  .input-area { padding: 10px 12px; background: var(--card); border-top: 1px solid #334155; display: flex; gap: 8px; align-items: center; padding-bottom: max(10px, env(safe-area-inset-bottom)); }
  .cam-btn { background: #334155; border: none; color: #fff; width: 42px; height: 42px; border-radius: 50%; font-size: 20px; cursor: pointer; flex-shrink: 0; }
  input[type="text"], input[type="password"] { flex: 1; background: #0f172a; border: 1px solid #475569; color: #fff; padding: 10px 14px; border-radius: 20px; font-size: 15px; outline: none; }
  .send-btn { background: var(--accent); color: #0f172a; border: none; padding: 0 16px; height: 42px; border-radius: 20px; font-weight: 700; font-size: 15px; cursor: pointer; flex-shrink: 0; }
  .preview-imgs { display: flex; gap: 6px; padding: 4px 12px; background: #162032; }
  .preview-imgs img { width: 48px; height: 48px; object-fit: cover; border-radius: 8px; border: 1px solid var(--accent); }
  #login-screen { position: fixed; inset: 0; background: var(--bg); z-index: 99; display: flex; flex-direction: column; justify-content: center; align-items: center; padding: 24px; gap: 14px; }
</style>
</head>
<body>
<div id="login-screen">
  <h2 style="color:var(--accent);margin:0;">🤖 PersonalButler</h2>
  <p style="color:var(--sub);margin:0;font-size:14px;">請輸入專屬 PIN 密碼</p>
  <input type="password" id="pin-input" placeholder="輸入 PIN 碼" style="max-width:240px;text-align:center;" inputmode="numeric">
  <button class="send-btn" onclick="doLogin()" style="width:240px;">進入生活總管</button>
</div>

<div class="header">
  <h1>🤖 PersonalButler</h1>
  <button class="q-btn" onclick="loadStats()">🔄 刷新</button>
</div>
<div class="stats">
  <div class="stat-box"><div class="stat-label">尚差蛋白質</div><div class="stat-val" id="s-pro">-- g</div></div>
  <div class="stat-box"><div class="stat-label">今日開支</div><div class="stat-val" id="s-day">$--</div></div>
  <div class="stat-box"><div class="stat-label">本月開支</div><div class="stat-val" id="s-mon">$--</div></div>
</div>
<div class="chat" id="chat">
  <div class="msg bot">👋 隨時直接打字或按 📷 上傳最多 3 張相片！記帳會先預覽，覆 ok 先正式入表。</div>
</div>
<div class="preview-imgs" id="img-bar" style="display:none;"></div>
<div class="quick-bar">
  <button class="q-btn ok" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="q-btn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="q-btn" onclick="quickSend('今日仲差幾多蛋白質？下餐食乜好？')">🥩 蛋白質缺口</button>
  <button class="q-btn" onclick="quickSend('我仲剩返幾多庫存？')">📦 查庫存</button>
</div>
<div class="input-area">
  <input type="file" id="file-input" accept="image/*" multiple style="display:none;" onchange="handleFiles(this.files)">
  <button class="cam-btn" onclick="document.getElementById('file-input').click()">📷</button>
  <input type="text" id="msg-input" placeholder="輸入紀錄或傾計..." onkeydown="if(event.key==='Enter')sendMsg()">
  <button class="send-btn" onclick="sendMsg()">發送</button>
</div>

<script>
let pin = localStorage.getItem('pb_pin') || '';
let selectedImages = [];
if (pin) { verifyPin(pin, true); }

function doLogin() {
  const val = document.getElementById('pin-input').value.trim();
  if (val) verifyPin(val, false);
}

async function verifyPin(p, silent) {
  const res = await fetch('/api/stats', { headers: { 'X-App-Pin': p } });
  if (res.ok) {
    pin = p;
    localStorage.setItem('pb_pin', p);
    document.getElementById('login-screen').style.display = 'none';
    const d = await res.json();
    updateStatsUI(d);
  } else if (!silent) {
    alert('PIN 密碼錯誤');
  }
}

function updateStatsUI(d) {
  document.getElementById('s-pro').innerText = d.intake.尚差蛋白質_g + ' g';
  document.getElementById('s-day').innerText = '$' + d.accounting.今日開支;
  document.getElementById('s-mon').innerText = '$' + d.accounting.本月開支;
}

async function loadStats() {
  const res = await fetch('/api/stats', { headers: { 'X-App-Pin': pin } });
  if (res.ok) updateStatsUI(await res.json());
}

function handleFiles(files) {
  selectedImages = [];
  const bar = document.getElementById('img-bar');
  bar.innerHTML = '';
  const list = Array.from(files).slice(0, 3);
  if (!list.length) { bar.style.display = 'none'; return; }
  bar.style.display = 'flex';
  list.forEach(file => {
    const reader = new FileReader();
    reader.onload = e => {
      selectedImages.push(e.target.result);
      const img = document.createElement('img');
      img.src = e.target.result;
      bar.appendChild(img);
    };
    reader.readAsDataURL(file);
  });
}

function appendBubble(text, who) {
  const chat = document.getElementById('chat');
  const div = document.createElement('div');
  div.className = 'msg ' + who;
  div.innerText = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

function quickSend(txt) {
  document.getElementById('msg-input').value = txt;
  sendMsg();
}

async function sendMsg() {
  const inp = document.getElementById('msg-input');
  const text = inp.value.trim();
  if (!text && !selectedImages.length) return;
  appendBubble(text || '📷 [已傳送 ' + selectedImages.length + ' 張相片]', 'user');
  inp.value = '';
  const imgsToSend = [...selectedImages];
  selectedImages = [];
  document.getElementById('img-bar').style.display = 'none';
  document.getElementById('file-input').value = '';

  const loading = appendBubble('⏳ 處理中...', 'bot');
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-App-Pin': pin },
      body: JSON.stringify({ text: text, images: imgsToSend })
    });
    const data = await res.json();
    loading.innerText = data.reply || '⚠️ 無回應';
    loadStats();
  } catch (err) {
    loading.innerText = '⚠️ 連線異常，請重試';
  }
}
</script>
</body>
</html>"""

@app.route('/')
def home():
    return "Personal Butler API is Online!", 200

@app.route('/app')
def webapp_ui():
    return render_template_string(WEBAPP_HTML)

@app.route('/api/stats')
def api_stats():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    hk_tz = pytz.timezone('Asia/Hong_Kong')
    current_date = datetime.now(hk_tz).strftime("%Y-%m-%d")
    history_data = read_all_sheets_fast()
    return jsonify(build_full_stats(history_data, current_date))

@app.route('/api/chat', methods=['POST'])
def api_chat():
    if request.headers.get("X-App-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    text = str(body.get("text", "")).strip()
    images = body.get("images", [])
    try:
        reply = process_user_message("webapp_user", text, images)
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
            "description": "輸入文字記錄或查詢（無需再揀欄位）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [{"name": "text", "description": "直接打字", "type": 3, "required": True}]
        },
        {
            "name": "p",
            "description": "上傳最多3張相片記錄（無需再揀欄位）",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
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
