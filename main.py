import os
import re
import json
import base64
import threading
import traceback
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

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]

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
            dt_hk = dt_utc + timedelta(hours=8)
            return dt_hk.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return s

def fetch_single_sheet(sheet_name):
    try:
        res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=8)
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                return sheet_name, data
            if isinstance(data, dict):
                return sheet_name, data.get("values") or data.get("data") or []
    except Exception as e:
        print(f"讀取 {sheet_name} 失敗: {e}", flush=True)
    return sheet_name, []

def read_all_sheets_fast():
    sheets = ["intake", "medical record", "accounting", "skincare"]
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = executor.map(fetch_single_sheet, sheets)
    return dict(results)

def build_indexed_recent_rows(sheet_rows, limit=25):
    indexed = []
    for idx, r in enumerate(sheet_rows):
        row_num = idx + 1
        if idx == 0 and r and any(h in str(r[0]) for h in ["日期", "Date", "date"]):
            indexed.append({"row_index": row_num, "header": r})
            continue
        clean_r = list(r)
        if clean_r:
            clean_r[0] = normalize_date_str(clean_r[0])
        indexed.append({"row_index": row_num, "data": clean_r})
    if len(indexed) > limit + 1:
        return [indexed[0]] + indexed[-limit:]
    return indexed

def execute_sheet_operations(ops):
    with WRITE_LOCK:
        for op in ops:
            action = op.get("action", "append")
            sheet_name = op.get("sheet")
            if not sheet_name:
                continue
            if action == "append":
                rows = op.get("rows", [])
                clean_rows = []
                seen_keys = set()
                if sheet_name == "medical record":
                    _, latest_values = fetch_single_sheet("medical record")
                    for r in latest_values:
                        if len(r) >= 3:
                            d_str = normalize_date_str(r[0])
                            if re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                                seen_keys.add(f"{d_str}|{to_trad_text(r[1])}|{to_trad_text(r[2])}")
                for row in rows:
                    if sheet_name == "medical record" and len(row) >= 4:
                        d_str = normalize_date_str(row[0])
                        t_cat = to_trad_text(row[1])
                        t_item = to_trad_text(row[2])
                        t_val = to_trad_text(row[3])
                        key = f"{d_str}|{t_cat}|{t_item}"
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        clean_rows.append([d_str, t_cat, t_item, t_val])
                    else:
                        clean_rows.append(row)
                if clean_rows:
                    res = requests.post(GAS_WEBAPP_URL, json={"action": "append", "sheet": sheet_name, "rows": clean_rows}, timeout=12)
                    if res.status_code != 200:
                        return False
            elif action == "update":
                row_index = op.get("row_index")
                row_data = op.get("row", [])
                if row_index and row_data:
                    res = requests.post(GAS_WEBAPP_URL, json={"action": "update", "sheet": sheet_name, "row_index": int(row_index), "row": row_data}, timeout=12)
                    if res.status_code != 200:
                        return False
            elif action == "delete":
                row_index = op.get("row_index")
                if row_index:
                    res = requests.post(GAS_WEBAPP_URL, json={"action": "delete", "sheet": sheet_name, "row_index": int(row_index)}, timeout=12)
                    if res.status_code != 200:
                        return False
        return True

def extract_json_safely(raw_text):
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(cleaned[start:end+1])
    raise Exception("AI 未回傳有效 JSON 格式")

def call_gemini_text(system_prompt, user_prompt):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    candidates = ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    last_err = ""
    for m_name in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
        payload = {"contents": [{"parts": [{"text": system_prompt + "\n\n" + user_prompt}]}]}
        try:
            res = requests.post(url, json=payload, timeout=18)
            if res.status_code == 200:
                return res.json()["candidates"][0]["content"]["parts"][0]["text"]
            last_err = f"({res.status_code}) {res.text[:120]}"
        except Exception as ex:
            last_err = str(ex)
    raise Exception(f"Gemini 繁忙: {last_err}")

def call_groq_ai(system_prompt, user_prompt, valid_image_urls=None):
    if not GROQ_API_KEY:
        raise Exception("未設定 GROQ_API_KEY")
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    base_url = "https://api.groq.com/openai/v1"
    if valid_image_urls:
        user_content = [{"type": "text", "text": user_prompt}]
        for url in valid_image_urls:
            user_content.append({"type": "image_url", "image_url": {"url": url}})
        candidates = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]
    else:
        user_content = user_prompt
        candidates = ["llama-3.3-70b-versatile", "meta-llama/llama-4-scout-17b-16e-instruct", "llama-3.1-8b-instant"]

    last_err = ""
    for model_name in candidates:
        payload = {
            "model": model_name,
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}],
            "temperature": 0.1,
            "max_tokens": 1500
        }
        try:
            res = requests.post(base_url + "/chat/completions", headers=headers, json=payload, timeout=18)
            if res.status_code == 200:
                return res.json()["choices"][0]["message"]["content"]
            last_err = f"({res.status_code}) {res.text[:120]}"
        except Exception as ex:
            last_err = str(ex)
    raise Exception(f"Groq 繁忙: {last_err}")

def call_gemini_vision(system_prompt, user_prompt, valid_image_urls):
    if not GEMINI_API_KEY:
        raise Exception("未設定 GEMINI_API_KEY")
    parts = [{"text": system_prompt + "\n\n" + user_prompt}]
    for url in valid_image_urls:
        img_res = requests.get(url, timeout=12)
        mime = img_res.headers.get("Content-Type", "image/jpeg").split(";")[0]
        b64 = base64.b64encode(img_res.content).decode("utf-8")
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    for m_name in ["gemini-3.8-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={GEMINI_API_KEY}"
        res = requests.post(url, json={"contents": [{"parts": parts}]}, timeout=20)
        if res.status_code == 200:
            return res.json()["candidates"][0]["content"]["parts"][0]["text"]
    raise Exception("Gemini 視覺辨識暫時繁忙")

RECORD_SYSTEM_PROMPT = """
你係「私人生活總管」嘅【極速錄入與修改引擎】。
【極度精簡原則（最高優先）】
嚴禁講任何開場白、表情符號廢話或結尾寒暄，直接輸出重點！

你必須嚴格輸出純 JSON 格式：
{
  "intent": "chat 或 missing 或 preview",
  "missing_msg": "若 intent 為 missing，直接列出欠缺的必填欄位請用戶補充（例如：請補充：付款方式（八達通 / 現金 / Earn more / BOC 0012 / Easy / Red / Clear / TB））",
  "preview_msg": "若 intent 為 preview，極簡列出即將寫入/修改/刪除的完整欄位核對清單，最後加一句：回覆 ok 確認入表，或直接輸入修改內容。",
  "operations": [
    {
      "action": "append 或 update 或 delete",
      "sheet": "intake 或 medical record 或 accounting 或 skincare",
      "row_index": 15,
      "rows": [["欄位1", "欄位2"]],
      "row": ["完整更新後的一行欄位"]
    }
  ]
}

### 【判斷規則】
1. 若用戶只是純傾計、問問題、問建議、查統計或核對過往資料（並非要新增、修改或刪除紀錄），"intent" 必須設為 "chat"，"operations" 設為 []。
2. 若用戶要「修改」或「刪除」過去紀錄，從歷史數據找出對應 "row_index"（第1行標題是1，數據由2起），action 用 "update" 或 "delete"，"intent" 設為 "preview"。
3. 若用戶要「新增紀錄」：
   - **intake（7欄）：** 日期 | 時間 | 進食物 | 份量 | 蛋白質 | 鐵質 | 熱量（有食物名即齊料，營養由你自動估算）
   - **medical record（4欄）：** 日期 | 類別 | 項目 | 數值（繁體中文，同日同項目自動去重）
   - **accounting（8欄）：** 日期 | 消費類別(食/衣/住/行/娛樂/教育/醫療與保健/個人護理) | 項目 | 數量 | 單價 | 總金額 | 付款方式 | 出/入庫(+數量/-數量/0)
     - 必填檢查：若無金額（港鐵車資除外，港鐵無寫金額自動按八達通成人車費估算）或有消費金額卻無提及付款方式（指定選項：八達通、現金、Earn more、BOC 0012、Easy、Red、Clear、TB），"intent" 設為 "missing"！
   - **skincare（5欄）：** 日期 | 早/晚 | 使用產品 | 使用儀器mode | 皮膚狀況（無提及早/晚預設依時間：12:00前早，12:00後晚）
   - 齊料後 "intent" 必須設為 "preview"，絕對不可跳過預覽！
"""

CHAT_SYSTEM_PROMPT = """
你係我嘅貼身生活拍檔兼私人顧問（說話自然、地道廣東話、輕鬆好傾、有洞察力，像聰明貼心的朋友，不死板、不講機械人套話）。
請根據用戶的4個Google Sheets分頁真實歷史數據，自然回答用戶的問題、統計查詢或生活/飲食/護膚/理財建議。直接回答重點，語氣自然流暢。
"""

def handle_slash_command_bg(interaction_data):
    app_id = interaction_data.get("application_id")
    token = interaction_data.get("token")
    user_id = str(interaction_data.get("member", {}).get("user", {}).get("id") or interaction_data.get("user", {}).get("id") or "default")
    followup_url = f"https://discord.com/api/v10/webhooks/{app_id}/{token}"

    try:
        data = interaction_data.get("data", {})
        options = data.get("options", [])
        resolved_attachments = data.get("resolved", {}).get("attachments", {})

        user_text = ""
        valid_image_urls = []
        for opt in options:
            if opt.get("name") == "text":
                user_text = str(opt.get("value", "")).strip()
            elif opt.get("name") == "image":
                att_id = opt.get("value")
                att_info = resolved_attachments.get(att_id, {})
                if att_info.get("url"):
                    valid_image_urls.append(att_info["url"])

        lower_txt = user_text.lower().strip()

        # 處理確認入表指令
        if lower_txt in ["ok", "okay", "yes", "y", "確認", "确定", "好", "入表", "確定"] and not valid_image_urls:
            pending = PENDING_ACTIONS.get(user_id)
            if not pending:
                requests.post(followup_url, json={"content": "目前無待確認的紀錄。"}, timeout=10)
                return
            success = execute_sheet_operations(pending["operations"])
            PENDING_ACTIONS.pop(user_id, None)
            msg = "✅ 已寫入 Google Sheets。" if success else "⚠️ 寫入失敗，請檢查 Apps Script 部署版本。"
            requests.post(followup_url, json={"content": msg}, timeout=10)
            return

        if lower_txt in ["cancel", "no", "取消", "算了", "唔入"] and not valid_image_urls:
            PENDING_ACTIONS.pop(user_id, None)
            requests.post(followup_url, json={"content": "已取消該筆暫存紀錄。"}, timeout=10)
            return

        hk_tz = pytz.timezone("Asia/Hong_Kong")
        now_hk = datetime.now(hk_tz)
        current_date = now_hk.strftime("%Y-%m-%d")
        current_time = now_hk.strftime("%H:%M")

        history_data = read_all_sheets_fast()
        indexed_history = {k: build_indexed_recent_rows(v, limit=25) for k, v in history_data.items()}

        pending_context = ""
        if user_id in PENDING_ACTIONS:
            pending_context = f"\n【用戶上一筆尚未確認的暫存操作（若用戶正在補充資料或要求修改，請合併更新後重新輸出 preview）】\n{json.dumps(PENDING_ACTIONS[user_id], ensure_ascii=False)}\n"

        record_prompt = f"""【香港時間】{current_date} {current_time}
{pending_context}
【各分頁最近紀錄（含 row_index）】
{json.dumps(indexed_history, ensure_ascii=False)}

【用戶最新輸入】
{user_text}
"""
        if valid_image_urls:
            try:
                raw_out = call_groq_ai(RECORD_SYSTEM_PROMPT, record_prompt, valid_image_urls)
            except Exception:
                raw_out = call_gemini_vision(RECORD_SYSTEM_PROMPT, record_prompt, valid_image_urls)
        else:
            raw_out = call_groq_ai(RECORD_SYSTEM_PROMPT, record_prompt)

        parsed = extract_json_safely(raw_out)
        intent = parsed.get("intent", "chat")

        if intent == "missing":
            if parsed.get("operations"):
                PENDING_ACTIONS[user_id] = {"operations": parsed["operations"], "input": user_text}
            reply = parsed.get("missing_msg", "資料未齊全，請補充欠缺項目。")
            requests.post(followup_url, json={"content": reply[:1950]}, timeout=10)
            return

        if intent == "preview":
            ops = parsed.get("operations", [])
            PENDING_ACTIONS[user_id] = {"operations": ops, "input": user_text}
            reply = parsed.get("preview_msg", "請回覆 ok 確認入表。")
            requests.post(followup_url, json={"content": reply[:1950]}, timeout=10)
            return

        # 若為純傾計或查詢，切換至 Gemini 自然對話模式
        user_chats = CHAT_HISTORY.get(user_id, [])[-6:]
        chat_prompt = f"""【香港時間】{current_date} {current_time}
【用戶4個分頁真實數據（已轉為香港日期）】
{json.dumps(indexed_history, ensure_ascii=False)}

【最近對話】
{json.dumps(user_chats, ensure_ascii=False)}

【用戶最新訊息】
{user_text}
"""
        try:
            chat_reply = call_gemini_text(CHAT_SYSTEM_PROMPT, chat_prompt)
        except Exception:
            chat_reply = call_groq_ai(CHAT_SYSTEM_PROMPT, chat_prompt)

        user_chats.append({"user": user_text, "assistant": chat_reply})
        CHAT_HISTORY[user_id] = user_chats[-6:]

        requests.post(followup_url, json={"content": chat_reply[:1950]}, timeout=10)

    except Exception as e:
        err_detail = traceback.format_exc()
        print(f"背景處理錯誤:\n{err_detail}", flush=True)
        try:
            requests.post(followup_url, json={"content": f"⚠️ 處理時發生小狀況：{str(e)}"}, timeout=10)
        except Exception:
            pass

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
        {
            "name": "t",
            "description": "輸入文字記錄、修改或傾計查詢",
            "integration_types": list(range(2)),
            "contexts": list(range(3)),
            "options": [{"name": "text", "description": "直接打字", "type": 3, "required": True}]
        },
        {
            "name": "p",
            "description": "上傳相片記錄（支援同時選最多3張）",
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
    res = requests.put(url, headers=headers, json=commands_list, timeout=15)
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
