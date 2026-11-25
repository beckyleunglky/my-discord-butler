import os
import re
import json
import base64
import threading
from collections import defaultdict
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

def normalize_date_str(val):
    s = str(val).strip()
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})", s)
    if m_iso and s.endswith("Z"):
        dt_utc = datetime.strptime(f"{m_iso.group(1)} {m_iso.group(2)}:{m_iso.group(3)}", "%Y-%m-%d %H:%M")
        return (dt_utc + timedelta(hours=8)).strftime("%Y-%m-%d")
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def parse_num(val_str):
    m = re.search(r"-?[\d.]+", str(val_str))
    return float(m.group()) if m else 0.0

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

def filter_recent_3_days(history_data, now_hk):
    cutoff = (now_hk - timedelta(days=2)).strftime("%Y-%m-%d")
    recent = {}
    for sheet, rows in history_data.items():
        if not rows:
            recent[sheet] = []
            continue
        kept = []
        for idx, r in enumerate(rows):
            if not r:
                continue
            d_str = normalize_date_str(r[0])
            if idx == 0 and not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                kept.append(r)
            elif re.match(r"^\d{4}-\d{2}-\d{2}$", d_str) and d_str >= cutoff:
                fixed_r = list(r)
                fixed_r[0] = d_str
                kept.append(fixed_r)
        recent[sheet] = kept
    return recent

def build_python_stats(history_data, now_hk):
    today_str = now_hk.strftime("%Y-%m-%d")
    month_str = now_hk.strftime("%Y-%m")

    # 1. 體重與每日蛋白質目標
    latest_weight = None
    for r in reversed(history_data.get("medical record", [])):
        if len(r) >= 4 and to_trad_text(r[2]) == "體重":
            w = parse_num(r[3])
            if w > 0:
                latest_weight = w
                break
    target_p = round(latest_weight * 1.6, 1) if latest_weight else 100.0

    # 2. 今日飲食累計
    today_p, today_fe, today_kcal = 0.0, 0.0, 0.0
    for r in history_data.get("intake", []):
        if len(r) >= 7 and normalize_date_str(r[0]) == today_str:
            today_p += parse_num(r[4])
            today_fe += parse_num(r[5])
            today_kcal += parse_num(r[6])

    # 3. 開支硬算（按日期與消費類別分類小計 + 庫存淨額 + 付款方式清單）
    daily_cat_totals = defaultdict(lambda: defaultdict(float))
    daily_totals = defaultdict(float)
    month_cat_totals = defaultdict(float)
    month_total = 0.0
    inventory = defaultdict(float)
    payments = list(DEFAULT_PAYMENTS)

    for r in history_data.get("accounting", []):
        if len(r) >= 6:
            d_str = normalize_date_str(r[0])
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                continue
            cat = str(r[1]).strip() or "未分類"
            item = str(r[2]).strip()
            amt = parse_num(r[5])
            pay = str(r[6]).strip() if len(r) >= 7 else ""
            stock_delta = parse_num(r[7]) if len(r) >= 8 else 0.0

            if pay and pay not in ["-", "未註明"] and pay not in payments:
                payments.append(pay)

            if amt > 0:
                daily_cat_totals[d_str][cat] += amt
                daily_totals[d_str] += amt
                if d_str.startswith(month_str):
                    month_cat_totals[cat] += amt
                    month_total += amt

            if item and stock_delta != 0:
                inventory[item] += stock_delta

    daily_breakdown = {}
    for d_str, cats in sorted(daily_cat_totals.items())[-14:]:
        daily_breakdown[d_str] = {
            "分類小計": {k: round(v, 2) for k, v in cats.items()},
            "當日總計": round(daily_totals[d_str], 2)
        }

    return {
        "dashboard": {
            "rem_protein": round(max(0.0, target_p - today_p), 1),
            "today_spend": round(daily_totals[today_str], 1),
            "month_spend": round(month_total, 1)
        },
        "stats_for_ai": {
            "今日日期": today_str,
            "最新體重_kg": latest_weight,
            "每日蛋白質目標_g": target_p,
            "今日已攝取蛋白質_g": round(today_p, 1),
            "今日尚差蛋白質_g": round(max(0.0, target_p - today_p), 1),
            "今日已攝取熱量_kcal": round(today_kcal, 1),
            "各日期消費分類明細_請嚴格按此數字回答查詢": daily_breakdown,
            "本月消費分類明細": {k: round(v, 2) for k, v in month_cat_totals.items()},
            "本月總開支": round(month_total, 2),
            "現有庫存淨額": {k: round(v, 1) for k, v in inventory.items() if v != 0},
            "可用付款方式": payments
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
                    if len(r) >= 3:
                        key = f"{normalize_date_str(r[0])}|{to_trad_text(r[1])}|{to_trad_text(r[2])}"
                        seen_keys.add(key)

            for row in rows:
                if sheet_name == "medical record" and len(row) >= 4:
                    d_str = normalize_date_str(row[0])
                    cat = to_trad_text(row[1])
                    item = to_trad_text(row[2])
                    val = to_trad_text(row[3])
                    key = f"{d_str}|{cat}|{item}"
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    clean_rows.append([d_str, cat, item, val])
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

RECORD_PROMPT = """
你係我嘅「私人生活總管」極速錄入引擎。
【說話風格（極重要）】
極度精簡、直接了當，嚴禁講任何開場白、表情符號廢話或生活點評，只報漏空提醒或欄位預覽！

你必須嚴格輸出純 JSON 格式：
{
  "intent": "record 或 chat",
  "missing_fields": ["若必填資料有漏空，列出中文欄位名；若齊全則為空陣列 []"],
  "writes": [
    {
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "rows": [["欄位1", "欄位2", "..."]]
    }
  ],
  "reply": "極簡提示或預覽清單"
}

【判斷原則】
1. 若用戶係提問、查詢數據（如「11月24日的消費」、「欠幾多蛋白質」、「仲有幾多洗臉乳」）或日常傾計，設 "intent": "chat"，"writes": []。
2. 只有當用戶要「新增紀錄」或「傳送相片」時，設 "intent": "record"：
   - **intake（7欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量。只要有食物名，AI 必須自動補齊合理份量並估算蛋白質(如 25g)、鐵質(如 2.1mg)、熱量(如 450kcal)，**絕不可因欠營養素而列為漏空**！
   - **medical record（4欄）：** 日期 | 類別(磅重/驗血) | 項目(全繁體) | 數值(連單位)。同日同項目去重。
   - **accounting（8欄）：** 日期 | 消費類別(食/衣/住/行/娛樂/教育/醫療與保健/個人護理) | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫(+數量/-數量/0)。
     * 必填檢查：若無寫「總金額」（非純出庫）或無寫「付款方式」（須匹配可用付款方式清單，如 0012->BOC 0012, 淘寶->TB），必須填入 missing_fields 並先提醒補充，不可猜測！
   - **skincare（5欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode(無則無) | 皮膚狀況(無則-)。
   - **跨分頁連動：** 買食物/Supplement/護膚品附金額時，同步寫入對應表及 accounting（出/入庫填 +數量）；開新/用完產品時同步寫入 accounting 出庫（金額0、付款-、出/入庫-1）。
   - 當 missing_fields 為空且有 writes 時，reply 必須簡潔列出即將寫入嘅欄位內容，最後加一句：「確認請回覆 ok（或直接輸入修改內容）。」
"""

CHAT_PROMPT = """
你係我嘅「私人生活總管」貼身顧問，用自然、地道、聰明嘅香港廣東話回答問題或傾計。
【極重要查詢規則】
1. 當用戶查詢某日或本月消費（例如「11月24日的消費」），**必須嚴格直接引用【Python 硬算統計】入面「各日期消費分類明細」嘅數字**！
2. **只列出「消費類別」小計同「總計」（例如：行：$92.0、娛樂：$105.9、住：$38.0、食：$71.5，總計：$307.4），嚴禁列出逐件商品細項！**
3. 查詢蛋白質、庫存或體重時，同樣嚴格以【Python 硬算統計】為準，簡潔清晰回答。
"""

def call_gemini_text_or_vision(system_txt, user_txt, image_items=None):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    # 使用官方永久指向最新現役版本的別名，永不過期 404
    aliases = ["gemini-flash-latest", "gemini-pro-latest"]
    parts = [{"text": system_txt + "\n\n" + user_txt}]
    if image_items:
        for mime, b64 in image_items:
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    last_err = ""
    for model_alias in aliases:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_alias}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(url, json={"contents": [{"parts": parts}]}, timeout=30)
        if res.status_code == 200:
            cands = res.json().get("candidates", [])
            if cands:
                return cands[0]["content"]["parts"][0]["text"]
        last_err = f"({res.status_code}) {res.text[:200]}"
    raise Exception(f"Gemini 繁忙: {last_err}")

def call_groq_ai(system_txt, user_txt, image_items=None, expect_json=True):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"

    if image_items:
        user_content = [{"type": "text", "text": user_txt}]
        for mime, b64 in image_items:
            user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        candidates = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
    else:
        user_content = user_txt
        candidates = ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct", "llama-3.1-8b-instant"]

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [
                {"role": "system", "content": system_txt},
                {"role": "user", "content": user_content}
            ],
            "temperature": 0.1 if expect_json else 0.4,
            "max_tokens": 2048
        }
        if expect_json and not image_items:
            payload["response_format"] = {"type": "json_object"}
        res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=30)
        if res.status_code == 200:
            raw = res.json()["choices"][0]["message"]["content"]
            if expect_json:
                try:
                    return extract_json_safely(raw)
                except Exception:
                    last_err = f"{model_name} JSON解析失敗"
                    continue
            return raw
        last_err = f"({res.status_code}) {res.text[:200]}"
    raise Exception(f"Groq 繁忙: {last_err}")

def process_user_request(session_id, user_text, image_items=None):
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    now_hk = datetime.now(hk_tz)
    clean_cmd = user_text.strip().lower()

    # 1. 處理待確認的入表草稿
    if session_id in PENDING_WRITES and not image_items:
        if clean_cmd in ["ok", "確認", "好", "yes", "y", "入表"]:
            pending = PENDING_WRITES.pop(session_id)
            ok_all = True
            for job in pending:
                if not write_to_sheet(job["sheet"], job["rows"]):
                    ok_all = False
            return "✅ 已正式寫入 Google Sheets！" if ok_all else "⚠️ 寫入 Google Sheets 時發生連線異常。"
        elif clean_cmd in ["取消", "cancel", "no", "n", "唔要"]:
            PENDING_WRITES.pop(session_id, None)
            return "🗑️ 已取消該筆預覽紀錄。"

    history_data = read_all_sheets_fast()
    stats_bundle = build_python_stats(history_data, now_hk)
    recent_3_days = filter_recent_3_days(history_data, now_hk)

    # 若有上一次待確認預覽，附上供用戶直接說「付款方式改用 Red」修改
    pending_ctx = ""
    if session_id in PENDING_WRITES:
        pending_ctx = f"\n【用戶上一輪待確認預覽（若用戶正在補充漏空或修改欄位，請合併更新此預覽）】\n{json.dumps(PENDING_WRITES[session_id], ensure_ascii=False)}"

    prompt_payload = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{now_hk.strftime("%Y-%m-%d")}
當前時間：{now_hk.strftime("%H:%M")}

【Python 硬算統計（查詢時請絕對以此為準）】
{json.dumps(stats_bundle["stats_for_ai"], ensure_ascii=False)}

【最近 3 日各分頁明細參考】
{json.dumps(recent_3_days, ensure_ascii=False)}
{pending_ctx}

【用戶最新輸入】
{user_text if user_text else "（用戶上傳了圖片，請辨識並整理紀錄）"}
"""

    # 2. 先走極速錄入與意圖識別引擎
    try:
        parsed = call_groq_ai(RECORD_PROMPT, prompt_payload, image_items=image_items, expect_json=True)
    except Exception:
        if image_items and GEMINI_API_KEY:
            raw_gem = call_gemini_text_or_vision(RECORD_PROMPT, prompt_payload, image_items=image_items)
            parsed = extract_json_safely(raw_gem)
        else:
            raise

    if parsed.get("intent") == "record" or image_items:
        missing = parsed.get("missing_fields", [])
        writes = parsed.get("writes", [])
        if missing:
            if writes:
                PENDING_WRITES[session_id] = writes
            return f"⚠️ 尚欠必填資料：**{'、'.join(missing)}**\n請直接補充（例如：`付款方式 Red`）。"
        if writes:
            PENDING_WRITES[session_id] = writes
            return parsed.get("reply", "請確認以上預覽內容，回覆 ok 入表。")

    # 3. 查詢 / 傾計模式 -> 優先走 Gemini 最新現役別名，繁忙時無縫切換 Groq
    CHAT_HISTORY.append(f"用戶：{user_text}")
    if len(CHAT_HISTORY) > 6:
        del CHAT_HISTORY[:-6]

    chat_context = prompt_payload + "\n【近期對話】\n" + "\n".join(CHAT_HISTORY)
    try:
        reply = call_gemini_text_or_vision(CHAT_PROMPT, chat_context)
    except Exception:
        reply = call_groq_ai(CHAT_PROMPT, chat_context, expect_json=False)

    CHAT_HISTORY.append(f"總管：{reply}")
    return reply

# ================= Web App 前端介面 =================
HTML_APP = """<!DOCTYPE html>
<html lang="zh-HK">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>私人生活總管</title>
<style>
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#0f172a; color:#f8fafc; display:flex; flex-direction:column; height:100dvh; }
  .header { background:#1e293b; padding:12px 16px; border-bottom:1px solid #334155; }
  .title { font-size:16px; font-weight:700; margin-bottom:10px; display:flex; justify-content:space-between; align-items:center; }
  .cards { display:grid; grid-template-columns:repeat(3,1fr); gap:8px; }
  .card { background:#0f172a; padding:8px; border-radius:10px; text-align:center; border:1px solid #334155; }
  .card-val { font-size:16px; font-weight:700; color:#38bdf8; }
  .card-lbl { font-size:11px; color:#94a3b8; margin-top:2px; }
  .chat { flex:1; overflow-y:auto; padding:14px; display:flex; flex-direction:column; gap:10px; }
  .msg { max-width:85%; padding:10px 14px; border-radius:14px; font-size:14px; line-height:1.5; white-space:pre-wrap; word-break:break-word; }
  .user { align-self:flex-end; background:#2563eb; color:#fff; border-bottom-right-radius:4px; }
  .bot { align-self:flex-start; background:#1e293b; border:1px solid #334155; border-bottom-left-radius:4px; }
  .quick { display:flex; gap:6px; padding:6px 12px; overflow-x:auto; background:#0f172a; }
  .qbtn { background:#1e293b; color:#e2e8f0; border:1px solid #334155; border-radius:16px; padding:5px 11px; font-size:12px; white-space:nowrap; cursor:pointer; }
  .bar { display:flex; gap:8px; padding:10px 12px; background:#1e293b; border-top:1px solid #334155; align-items:center; }
  input[type=text] { flex:1; background:#0f172a; border:1px solid #334155; color:#fff; padding:10px 12px; border-radius:20px; font-size:15px; outline:none; }
  .icon-btn { background:#334155; color:#fff; border:none; border-radius:50%; width:38px; height:38px; font-size:18px; cursor:pointer; display:flex; align-items:center; justify-content:center; }
  .send-btn { background:#2563eb; }
  #login { position:fixed; inset:0; background:#0f172a; display:flex; flex-direction:column; align-items:center; justify-content:center; z-index:99; padding:20px; }
  #login input { width:200px; text-align:center; font-size:20px; letter-spacing:4px; margin:14px 0; padding:10px; border-radius:12px; background:#1e293b; border:1px solid #475569; color:#fff; }
  #login button { background:#2563eb; color:#fff; border:none; padding:10px 28px; border-radius:12px; font-size:16px; font-weight:600; }
  #img-badge { font-size:11px; color:#38bdf8; padding:0 14px 4px; display:none; }
</style>
</head>
<body>
<div id="login">
  <div style="font-size:22px;font-weight:700;">🔒 私人生活總管</div>
  <input type="password" id="pin" placeholder="輸入 PIN 碼" inputmode="numeric">
  <button onclick="unlock()">進入系統</button>
</div>

<div class="header">
  <div class="title"><span>🤖 私人生活總管</span><span style="font-size:12px;color:#4ade80;" onclick="loadStats()">↻ 刷新</span></div>
  <div class="cards">
    <div class="card"><div class="card-val" id="d-pro">--</div><div class="card-lbl">尚差蛋白質(g)</div></div>
    <div class="card"><div class="card-val" id="d-day">--</div><div class="card-lbl">今日開支($)</div></div>
    <div class="card"><div class="card-val" id="d-mon">--</div><div class="card-lbl">本月開支($)</div></div>
  </div>
</div>

<div class="chat" id="chat">
  <div class="msg bot">已連線！直接打字記帳／問問題，或按 📷 一次揀最多 3 張相片。</div>
</div>

<div id="img-badge"></div>
<div class="quick">
  <button class="qbtn" onclick="quickSend('ok')">✅ ok 確認入表</button>
  <button class="qbtn" onclick="quickSend('取消')">🗑️ 取消</button>
  <button class="qbtn" onclick="quickSend('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button>
  <button class="qbtn" onclick="quickSend('我仲剩返幾多庫存？')">📦 查庫存</button>
</div>

<div class="bar">
  <input type="file" id="files" accept="image/*" multiple style="display:none" onchange="onFiles()">
  <button class="icon-btn" onclick="document.getElementById('files').click()">📷</button>
  <input type="text" id="txt" placeholder="輸入紀錄或問題..." onkeydown="if(event.key==='Enter')sendMsg()">
  <button class="icon-btn send-btn" onclick="sendMsg()">➤</button>
</div>

<script>
let PIN = localStorage.getItem("butler_pin") || "";
if (PIN) { document.getElementById("login").style.display = "none"; loadStats(); }

function unlock() {
  PIN = document.getElementById("pin").value.trim();
  if (!PIN) return;
  localStorage.setItem("butler_pin", PIN);
  document.getElementById("login").style.display = "none";
  loadStats();
}

async function loadStats() {
  try {
    const r = await fetch("/api/stats", { headers: { "X-Pin": PIN } });
    if (r.status === 401) { localStorage.removeItem("butler_pin"); location.reload(); return; }
    const d = await r.json();
    document.getElementById("d-pro").innerText = d.rem_protein;
    document.getElementById("d-day").innerText = d.today_spend;
    document.getElementById("d-mon").innerText = d.month_spend;
  } catch(e) {}
}

function onFiles() {
  const f = document.getElementById("files").files;
  const b = document.getElementById("img-badge");
  if (f.length > 0) {
    b.style.display = "block";
    b.innerText = `📎 已選取 ${Math.min(f.length, 3)} 張相片`;
  } else { b.style.display = "none"; }
}

function addBubble(text, cls) {
  const c = document.getElementById("chat");
  const d = document.createElement("div");
  d.className = "msg " + cls;
  d.innerText = text;
  c.appendChild(d);
  c.scrollTop = c.scrollHeight;
  return d;
}

function quickSend(t) { document.getElementById("txt").value = t; sendMsg(); }

async function sendMsg() {
  const inp = document.getElementById("txt");
  const fileInp = document.getElementById("files");
  const text = inp.value.trim();
  const files = Array.from(fileInp.files).slice(0, 3);
  if (!text && files.length === 0) return;

  addBubble(text || `📷 上傳了 ${files.length} 張相片`, "user");
  inp.value = "";
  const loading = addBubble("⏳ 處理中...", "bot");

  const images = [];
  for (const f of files) {
    const b64 = await new Promise(res => {
      const reader = new FileReader();
      reader.onload = () => res(reader.result.split(",")[1]);
      reader.readAsDataURL(f);
    });
    images.push({ mime: f.type || "image/jpeg", data: b64 });
  }
  fileInp.value = "";
  onFiles();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Pin": PIN },
      body: JSON.stringify({ text, images })
    });
    if (res.status === 401) { localStorage.removeItem("butler_pin"); location.reload(); return; }
    const data = await res.json();
    loading.innerText = data.reply || "完成";
    loadStats();
  } catch (e) {
    loading.innerText = "⚠️ 連線異常，請重試。";
  }
}
</script>
</body>
</html>"""

@app.route("/")
def home():
    return "Personal Butler Web App & Discord API is Online!", 200

@app.route("/app")
def web_app():
    return render_template_string(HTML_APP)

@app.route("/api/stats")
def api_stats():
    if request.headers.get("X-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    hk_tz = pytz.timezone("Asia/Hong_Kong")
    stats = build_python_stats(read_all_sheets_fast(), datetime.now(hk_tz))
    return jsonify(stats["dashboard"])

@app.route("/api/chat", methods=["POST"])
def api_chat():
    if request.headers.get("X-Pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    body = request.json or {}
    text = str(body.get("text", "")).strip()
    imgs = [(i.get("mime", "image/jpeg"), i.get("data", "")) for i in body.get("images", []) if i.get("data")]
    try:
        reply = process_user_request("webapp_owner", text, image_items=imgs if imgs else None)
        return jsonify({"reply": reply})
    except Exception as e:
        return jsonify({"reply": f"⚠️ 處理異常：{str(e)}"})

def handle_discord_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"
    user_id = str(interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "discord_user")

    data = interaction_data.get("data", {})
    options = data.get("options", [])
    resolved = data.get("resolved", {}).get("attachments", {})

    user_text = ""
    image_items = []
    for opt in options:
        if opt.get("name") == "text":
            user_text = str(opt.get("value", "")).strip()
        elif opt.get("name") in ["image", "image2", "image3"]:
            att = resolved.get(opt.get("value"), {})
            if att.get("url"):
                try:
                    img_res = requests.get(att["url"], timeout=15)
                    mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
                    b64 = base64.b64encode(img_res.content).decode("utf-8")
                    image_items.append((mime, b64))
                except Exception:
                    pass

    try:
        reply = process_user_request(f"discord_{user_id}", user_text, image_items=image_items if image_items else None)
        header = f"> {user_text}\n" if user_text else ""
        requests.post(followup_url, json={"content": (header + reply)[:1950]})
    except Exception as e:
        requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"})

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
            "description": "輸入文字記錄或查詢",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [{"name": "text", "description": "直接打字", "type": 3, "required": True}]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（最多3張）",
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

@app.route("/interactions", methods=["POST"])
def interactions():
    signature = request.headers.get("X-Signature-Ed25519")
    timestamp = request.headers.get("X-Signature-Timestamp")
    body = request.data.decode("utf-8")
    if not signature or not timestamp or not DISCORD_PUBLIC_KEY:
        return "Invalid request", 401
    try:
        VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY)).verify(f"{timestamp}{body}".encode(), bytes.fromhex(signature))
    except BadSignatureError:
        return "Invalid signature", 401

    data = request.json
    if data.get("type") == 1:
        return jsonify({"type": 1})
    if data.get("type") == 2:
        threading.Thread(target=handle_discord_bg, args=(data,), daemon=True).start()
        return jsonify({"type": 5})
    return jsonify({"type": 1})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port)
