# === [PART 1/5] START ===
import os, re, json, base64, threading, itertools, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytz, requests
from flask import Flask, request, jsonify, render_template_string

GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")
APP_PIN = os.environ.get("APP_PIN", "1234")

app = Flask(__name__)
WRITE_LOCK = threading.Lock()
PENDING_ACTIONS = {}

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]
SIMP_TO_TRAD = {
    "体脂率": "體脂率", "体脂": "體脂率", "内脏脂肪等级": "內臟脂肪等級", "内脏脂肪": "內臟脂肪等級",
    "基础代谢率": "基礎代謝率", "基础代谢": "基礎代謝率", "心脏指数": "心臟指數", "体水分": "體水分",
    "体年龄": "體年齡", "去脂体重": "去脂體重", "皮下脂肪率": "皮下脂肪率", "骨骼肌率": "骨骼肌率",
    "蛋白质": "蛋白質", "体重": "體重", "肌肉量": "肌肉量", "脂肪量": "脂肪量", "骨量": "骨量", "心率": "心率"
}
# === [PART 1/5] END ===


# === [PART 2/5] START ===
def col(row, idx):
    return next(itertools.islice(row, idx, idx + 1), "")

def to_trad(text):
    s = str(text).strip()
    for k, v in SIMP_TO_TRAD.items():
        s = s.replace(k, v)
    return s.replace("岁", "歲")

def norm_date(val):
    s = str(val).strip()
    if "T" in s and s.endswith("Z"):
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00")) + timedelta(hours=8)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else s

def parse_num(val):
    m = re.search(r"[-+]?[\d.]+", str(val))
    return float(m.group()) if m else 0.0

def lookup_saved_fare(text, history):
    clean_in = re.sub(r"(\d{1,2}月\d{1,2}[日號]?|\d{1,2}[:：點時]\d{0,2}|八達通|現金|地鐵|港鐵|巴士|小巴|的士|[，,。.\s])", "", text)
    if len(clean_in) < 2:
        return ""
    for r in reversed(history.get("accounting", [])):
        if isinstance(r, list) and len(r) >= 6 and str(col(r, 1)).strip() == "行":
            hist_item = str(col(r, 2)).strip()
            amt = parse_num(col(r, 5))
            if amt > 0 and clean_in in hist_item.replace(" ", ""):
                return f"常用車資記憶（{hist_item}）：${amt}"
    return ""

def fetch_sheet(name):
    try:
        r = requests.get(GAS_WEBAPP_URL, params={"sheet": name}, timeout=10)
        if r.status_code == 200:
            d = r.json()
            if isinstance(d, list):
                return name, d
            if isinstance(d, dict):
                return name, d.get("values") or d.get("data") or []
    except Exception:
        pass
    return name, []

def read_all_sheets():
    sheets = ["intake", "medical record", "accounting", "skincare", "chat_logs"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        return dict(ex.map(fetch_sheet, sheets))

def write_rows(sheet, rows):
    with WRITE_LOCK:
        try:
            clean, seen = [], set()
            if sheet == "medical record":
                _, existing = fetch_sheet("medical record")
                for r in existing:
                    if isinstance(r, list) and len(r) >= 3:
                        seen.add(f"{norm_date(col(r, 0))}|{to_trad(col(r, 1))}|{to_trad(col(r, 2))}")
            for row in rows:
                if sheet == "medical record" and len(row) >= 4:
                    d_s, c_s, i_s, v_s = norm_date(col(row, 0)), to_trad(col(row, 1)), to_trad(col(row, 2)), to_trad(col(row, 3))
                    key = f"{d_s}|{c_s}|{i_s}"
                    if key in seen:
                        continue
                    seen.add(key)
                    clean.append([d_s, c_s, i_s, v_s])
                else:
                    clean.append(row)
            if not clean:
                return True
            res = requests.post(GAS_WEBAPP_URL, json={"action": "append", "sheet": sheet, "rows": clean}, timeout=15)
            return res.status_code == 200
        except Exception:
            return False
# === [PART 2/5] END ===


# === [PART 3/5] START ===
def filter_recent_3_days(history, cur_date):
    try:
        base_dt = datetime.strptime(cur_date, "%Y-%m-%d")
        valid_dates = {(base_dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(3)}
    except Exception:
        valid_dates = {cur_date}
    trimmed = {}
    for k, rows in history.items():
        recent = [r for r in rows if isinstance(r, list) and len(r) > 0 and norm_date(col(r, 0)) in valid_dates]
        trimmed[k] = list(itertools.islice(reversed(recent), 0, 25))[::-1]
    return trimmed

def compute_stats(history, cur_date):
    cur_month = "".join(itertools.islice(cur_date, 0, 7))
    p_sum, iron_sum, kcal_sum = 0.0, 0.0, 0.0
    today_foods = []

    for r in history.get("intake", []):
        if not isinstance(r, list) or len(r) < 5:
            continue
        raw_d = str(col(r, 0)).strip()
        d_clean = norm_date(raw_d)
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_clean):
            m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", raw_d)
            if m:
                d_clean = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        if d_clean == cur_date:
            food_name = str(col(r, 2)).strip()
            p_val = parse_num(col(r, 4))
            i_val = parse_num(col(r, 5)) if len(r) > 5 else 0.0
            k_val = parse_num(col(r, 6)) if len(r) > 6 else 0.0
            p_sum += p_val
            iron_sum += i_val
            kcal_sum += k_val
            today_foods.append(f"{food_name}(P:{p_val}g, Fe:{i_val}mg, {k_val}kcal)")

    weight = None
    blood_records = {}
    for r in reversed(history.get("medical record", [])):
        if not isinstance(r, list) or len(r) < 4:
            continue
        d_m = norm_date(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_m):
            continue
        cat_m = to_trad(col(r, 1))
        item_m = to_trad(col(r, 2))
        val_raw = to_trad(col(r, 3))
        item_low = item_m.strip().lower()
        cat_low = cat_m.strip().lower()
        if any(k in item_low for k in ("體重", "weight")) or any(k in cat_low for k in ("磅重", "body measurement", "體格測量")):
            if weight is None and item_low in ("體重", "weight", "體重(kg)", "body weight"):
                w = parse_num(val_raw)
                if 30.0 <= w <= 250.0:
                    weight = w
        elif item_m and item_m not in blood_records:
            blood_records[item_m] = {"cat": cat_m, "date": d_m, "value": val_raw, "num": parse_num(val_raw)}

    target_p = round(weight * 1.6, 1) if weight else 85.0
    target_kcal = round(weight * 28.0, 0) if weight else 1600.0
    target_iron = 15.0
    health_notes = ["膽固醇管理重點：補鐵及蛋白質時優先選低飽和脂肪食材（瘦肉、魚、豆類），避免動物內臟及高脂加工肉"]

    for k, info in blood_records.items():
        kl = k.lower()
        num_v = info.get("num", 0.0)
        if any(w in kl for w in ("血紅素", "血色素", "haemoglobin", "hemoglobin", "hb")) and 0 < num_v < 11.7:
            target_iron = 20.0
            health_notes.insert(0, f"最新{k}({info.get('value')})低於參考值，每日鐵質目標已自動上調至 20mg")
        elif any(w in kl for w in ("鐵蛋白", "ferritin")) and 0 < num_v < 45.0:
            if target_iron < 18.0:
                target_iron = 18.0
                health_notes.insert(0, f"最新{k}({info.get('value')})偏近下限，每日鐵質目標已自動上調至 18mg")
        elif any(w in kl for w in ("iron saturation", "鐵飽和度")) and 0 < num_v < 14.0:
            if target_iron < 18.0:
                target_iron = 18.0
                health_notes.insert(0, f"最新{k}({info.get('value')})偏低，每日鐵質目標已自動上調至 18mg")

    today_spend, month_spend = 0.0, 0.0
    cat_month, stock_map = {}, {}
    used_pays = set(PAYMENT_METHODS)

    for r in history.get("accounting", []):
        if not isinstance(r, list) or len(r) < 6:
            continue
        d_str = norm_date(col(r, 0))
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
            continue
        cat, item = str(col(r, 1)).strip(), str(col(r, 2)).strip()
        amt = parse_num(col(r, 5))
        pay = str(col(r, 6)).strip() if len(r) > 6 else ""
        stk = parse_num(col(r, 7)) if len(r) > 7 else 0.0

        if pay and pay not in ["-", "未註明"]:
            used_pays.add(pay)
        if d_str == cur_date:
            today_spend += amt
        if d_str.startswith(cur_month):
            month_spend += amt
            cat_month[cat] = round(cat_month.get(cat, 0.0) + amt, 1)
        if stk != 0 and item:
            stock_map[item] = round(stock_map.get(item, 0.0) + stk, 1)

    return {
        "today_intake_count": len(today_foods),
        "today_intake_items": today_foods,
        "protein_today": round(p_sum, 1),
        "protein_target": target_p,
        "protein_left": round(max(0.0, target_p - p_sum), 1),
        "iron_today": round(iron_sum, 1),
        "iron_target": target_iron,
        "iron_left": round(max(0.0, target_iron - iron_sum), 1),
        "kcal_today": round(kcal_sum, 1),
        "kcal_target": target_kcal,
        "kcal_left": round(max(0.0, target_kcal - kcal_sum), 1),
        "weight_kg": weight,
        "target_formula": f"體重 {weight}kg × 1.6g 蛋白 / × 28 kcal" if weight else "未讀取到體重，暫用預設值",
        "health_focus": health_notes,
        "latest_blood_tests": {f"[{v['cat']}]{k}": f"{v['value']} ({v['date']})" for k, v in blood_records.items()},
        "today_spend": round(today_spend, 1),
        "month_spend": round(month_spend, 1),
        "month_by_cat": cat_month,
        "stock": {k: v for k, v in stock_map.items() if v != 0},
        "payment_methods": sorted(list(used_pays))
    }

def check_date_spend_query(text, history, cur_date):
    if not any(k in text for k in ["消費", "用咗幾多", "洗咗幾多", "開支", "食咗幾多錢", "使咗幾多"]):
        return None
    target_d = None
    if "今日" in text or "今天" in text:
        target_d = cur_date
    elif "尋日" in text or "昨天" in text or "昨日" in text:
        target_d = (datetime.strptime(cur_date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        m = re.search(r"(\d{1,2})月(\d{1,2})[日號]?", text)
        if m:
            year_prefix = "".join(itertools.islice(cur_date, 0, 4))
            target_d = f"{year_prefix}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    if not target_d:
        return None

    by_cat, total = {}, 0.0
    for r in history.get("accounting", []):
        if isinstance(r, list) and len(r) >= 6 and norm_date(col(r, 0)) == target_d:
            cat = str(col(r, 1)).strip() or "其他"
            amt = parse_num(col(r, 5))
            if amt > 0:
                by_cat[cat] = round(by_cat.get(cat, 0.0) + amt, 1)
                total = round(total + amt, 1)

    if "食" in text:
        return f"📅 {target_d} 飲食總消費：${by_cat.get('食', 0.0)}"
    if not by_cat:
        return f"📅 {target_d} 暫無消費紀錄（總額：$0.0）。"
    lines = [f"📅 {target_d} 分類消費明細："] + [f"• {c}：${v}" for c, v in by_cat.items()] + [f"💰 總消費：${total}"]
    return "\n".join(lines)
# === [PART 3/5] END ===


# === [PART 4A/5] START ===
RECORD_PROMPT = """你係私人生活助手 Genie。嚴格輸出純 JSON（不加任何多餘解釋文字）：
{"intent": "record 或 query", "missing": ["漏填必填欄名"], "writes": [{"sheet": "分頁名", "rows": [["欄1", "欄2"]]}], "preview": "極簡預覽摘要", "reply": ""}
規則：
1. intake(7欄): 日期(YYYY-MM-DD)|時間(HH:MM)|進食物|份量|蛋白質(如25g)|鐵質(如2.5mg)|熱量(如450kcal)。只要有食物名必須自動估算份量與營養並出預覽，絕不列入 missing。
2. medical record(4欄): 日期|類別(Body Measurement 或 報告化驗大類如CBC/Iron Profile/TFTN/COR/Hormone/LFT/Lipid Profile)|項目|數值(連單位)。同日同項目去重。
3. accounting(8欄): 日期|消費類別(食/衣/住/行/娛樂/教育/醫療與保健/個人護理)|項目|數量|單價|總金額|付款方式|出/入庫(+數量/-數量/0)。
   - 若系統已提供「常用車資記憶」（如 $9.2），直接採用該銀碼出預覽；若無寫銀碼且無常用車資記憶，將「總金額」列入 missing。
   - 若消費無寫付款方式（非純出庫），將「付款方式」列入 missing；若有寫則標準化為可用付款方式。
   - 開新產品或用完產品同步寫一筆出庫（單價0,總金額0,付款方式-,出/入庫-1）。
4. skincare(5欄): 日期|早/晚|使用產品|使用儀器mode(無則無)|皮膚狀況(無則-)。
5. 若用戶同時輸入飲食與銀碼（如晚餐滑蛋豬扒丼$67八達通），必須同時生成 intake 與 accounting 兩筆 writes 預覽。
6. 若用戶在修改剛才預覽內容，結合上文待確認預覽輸出更新後的完整 writes 與 preview，missing 設為 []。
7. 若 intent 為 query（詢問建議/閒聊/每日營養分析），writes 與 missing 設為 []，reply 用自然地道廣東話精簡回答（如查詢今日分析，必須同時列出蛋白質、鐵質及卡路里 Kcal 攝取與目標對比）。"""

CHAT_ONLY_PROMPT = """你係用戶最貼心、醒目又好傾嘅私人 Consultant 兼助手 Genie（唯讀模式：你只會讀取用戶 Google Sheets 數據作參考，絕對不會寫入或修改任何表格）。
嚴格輸出純 JSON：{"reply": "你的回覆"}
要求：
1. 若系統有提供「專屬 Project 人設/目標」，優先按該角色與目標協助用戶；否則以貼心、自然、地道、有人情味嘅香港廣東話陪用戶傾計、分析或給建議。
2. 系統提供嘅全表統計與最近3日紀錄只作「暗中背景參考」，除非用戶主動問起「今日欠幾多／進度如何／統計」，否則傾計或給飲食建議時，絕對唔好主動報出今日欠幾多蛋白質、鐵質、卡路里或開支數字，直接自然給出建議或回應話題即可。
3. 絕不要求用戶回覆 ok 入表。"""

def load_cloud_projects():
    _, rows = fetch_sheet("chat_logs")
    projects = {
        "record": {"id": "record", "name": "📝 Record", "mode": "record", "persona": "", "msgs": []},
        "advisor": {"id": "advisor", "name": "💬 Consultant", "mode": "chat", "persona": "貼心私人生活與健康理財 Consultant", "msgs": []}
    }
    for r in rows:
        if not isinstance(r, list) or len(r) < 5:
            continue
        pid = str(col(r, 0)).strip()
        if not pid or pid == "ProjectID":
            continue
        pname = str(col(r, 1)).strip() or pid
        if pid == "record":
            pname = "📝 Record"
        elif pid == "advisor":
            pname = "💬 Consultant"
        persona = str(col(r, 2)).strip()
        role = str(col(r, 3)).strip()
        content = str(col(r, 4)).strip()
        if pid not in projects:
            projects[pid] = {"id": pid, "name": pname, "mode": "chat", "persona": persona, "msgs": []}
        if persona:
            projects[pid]["persona"] = persona
        if role in ("u", "b") and content:
            projects[pid]["msgs"].append({"role": role, "text": content})
    for p in projects.values():
        p["msgs"] = list(itertools.islice(reversed(p["msgs"]), 0, 40))[::-1]
    return projects

def save_chat_turn(pid, pname, persona, role, text, ts):
    if text:
        write_rows("chat_logs", [[pid, pname, persona, role, text, ts]])

def get_live_groq_models(g_host, headers, need_vision):
    try:
        m_url = urllib.parse.urlunparse(("https", g_host, "/openai/v1/models", "", "", ""))
        mr = requests.get(m_url, headers=headers, timeout=10)
        if mr.status_code == 200:
            ids = [x.get("id", "") for x in mr.json().get("data", []) if x.get("id")]
            bad = ("whisper", "guard", "tts", "embed", "rerank", "orpheus")
            chat_ids = [m for m in ids if not any(b in m.lower() for b in bad)]
            if need_vision:
                vis = [m for m in chat_ids if any(k in m.lower() for k in ("vision", "scout", "maverick", "llava"))]
                return list(dict.fromkeys(vis + chat_ids))
            top = [m for m in chat_ids if any(k in m.lower() for k in ("70b", "llama-4", "qwen", "gpt-oss"))]
            return list(dict.fromkeys(top + chat_ids))
    except Exception:
        pass
    return []

def get_live_gemini_models(m_host, m_key):
    try:
        m_url = urllib.parse.urlunparse(("https", m_host, "/v1beta/models", "", f"key={m_key}", ""))
        mr = requests.get(m_url, timeout=10)
        if mr.status_code == 200:
            res = []
            for item in mr.json().get("models", []):
                if "generateContent" in item.get("supportedGenerationMethods", []):
                    name = item.get("name", "").replace("models/", "")
                    if "flash" in name.lower() and "image" not in name.lower() and "tts" not in name.lower():
                        res.append(name)
            return list(dict.fromkeys(reversed(res)))
    except Exception:
        pass
    return ["gemini-flash-latest"]
# === [PART 4A/5] END ===




# === [PART 4B/5] START ===
def clean_reply_text(txt):
    if not txt:
        return ""
    s = str(txt).replace("\\r\\n", "\n").replace("\\n", "\n")
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()

def call_ai(prompt_text, img_b64_list=None, sys_prompt=RECORD_PROMPT):
    import time
    errs = []
    g_key = os.environ.get("GROQ_API_KEY")
    m_key = os.environ.get("GEMINI_API_KEY")

    if g_key:
        g_host = "".join(["api", ".groq", ".com"])
        groq_url = urllib.parse.urlunparse(("https", g_host, "/openai/v1/chat/completions", "", "", ""))
        headers = {"Authorization": f"Bearer {g_key}", "Content-Type": "application/json"}
        content = [{"type": "text", "text": prompt_text}]
        for item in (img_b64_list or []):
            content.append({"type": "image_url", "image_url": {"url": f"data:{item.get('mime','image/jpeg')};base64,{item.get('data','')}"}})
        for m_id in itertools.islice(get_live_groq_models(g_host, headers, bool(img_b64_list)), 0, 4):
            try:
                payload = {
                    "model": m_id,
                    "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": content if img_b64_list else prompt_text}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.4 if sys_prompt == CHAT_ONLY_PROMPT else 0.1
                }
                r = requests.post(groq_url, headers=headers, json=payload, timeout=20)
                if r.status_code == 200:
                    raw = r.json().get("choices", [{}]).pop(0).get("message", {}).get("content", "")
                    s, e = raw.find("{"), raw.rfind("}")
                    if s != -1 and e > s:
                        return json.loads(raw[s:e+1])
                else:
                    errs.append(f"Groq({m_id}):{r.status_code}")
            except Exception as ex:
                errs.append(f"Groq:{str(ex)}")

    if m_key:
        m_host = "".join(["generativelanguage", ".googleapis", ".com"])
        parts = [{"text": sys_prompt + "\n\n" + prompt_text}]
        for item in (img_b64_list or []):
            parts.append({"inline_data": {"mime_type": item.get("mime", "image/jpeg"), "data": item.get("data", "")}})
        for model in itertools.islice(get_live_gemini_models(m_host, m_key), 0, 3):
            try:
                url = urllib.parse.urlunparse(("https", m_host, f"/v1beta/models/{model}:generateContent", "", f"key={m_key}", ""))
                body = {"contents": [{"parts": parts}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4 if sys_prompt == CHAT_ONLY_PROMPT else 0.1}}
                r = requests.post(url, json=body, timeout=25)
                if r.status_code == 200:
                    cands = r.json().get("candidates", [])
                    if cands:
                        txt = cands.pop(0).get("content", {}).get("parts", [{}]).pop(0).get("text", "")
                        s, e = txt.find("{"), txt.rfind("}")
                        if s != -1 and e > s:
                            return json.loads(txt[s:e+1])
                else:
                    errs.append(f"Gemini({model}):{r.status_code}")
                    time.sleep(1)
            except Exception as ex:
                errs.append(f"Gemini:{str(ex)}")

    raise Exception("AI 服務繁忙 (" + ", ".join(errs) + ")")

def process_message(user_id, text, img_b64_list=None, proj=None):
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    cur_date, cur_time = hk_now.strftime("%Y-%m-%d"), hk_now.strftime("%H:%M")
    ts_str = f"{cur_date} {cur_time}"
    proj = proj or {"id": "record", "name": "📝 Record", "mode": "record", "persona": ""}
    pid, pname, mode, persona = proj.get("id", "record"), proj.get("name", "📝 Record"), proj.get("mode", "chat"), proj.get("persona", "")
    clean_cmd = text.strip().lower()

    history = read_all_sheets()
    stats = compute_stats(history, cur_date)
    recent_3d = filter_recent_3_days(history, cur_date)

    past_msgs = [m for m in history.get("chat_logs", []) if isinstance(m, list) and len(m) >= 5 and str(col(m, 0)).strip() == pid]
    recent_chat = "\n".join([f"{'用戶' if col(m,3)=='u' else '助手'}: {col(m,4)}" for m in itertools.islice(reversed(past_msgs), 0, 12)][::-1])

    user_disp = text or f"[傳送 {len(img_b64_list or [])} 張相片]"
    save_chat_turn(pid, pname, persona, "u", user_disp, ts_str)

    if mode == "chat":
        prompt = f"香港時間：{ts_str}\n專屬 Project 名稱：{pname}\n專屬 Project 人設/目標：{persona}\n排版要求：回覆必須使用清晰分段、短句與項目符號（•），每段之間空一行，直接先答核心結論，禁止長篇大論擠成一團。\n全表背景統計：{json.dumps(stats, ensure_ascii=False)}\n最近3日明細：{json.dumps(recent_3d, ensure_ascii=False)}\n最近對話上下文：\n{recent_chat}\n用戶說：{text}"
        res = call_ai(prompt, img_b64_list, sys_prompt=CHAT_ONLY_PROMPT)
        rep = clean_reply_text(res.get("reply") or "收到！")
        save_chat_turn(pid, pname, persona, "b", rep, ts_str)
        return rep

    if clean_cmd in ["ok", "確認", "好", "入表", "yes"]:
        pending = PENDING_ACTIONS.pop(user_id, None)
        if not pending:
            rep = "目前沒有待確認的紀錄。"
        else:
            ok_all = all(write_rows(w.get("sheet"), w.get("rows", [])) for w in pending if w.get("sheet") and w.get("rows"))
            rep = "✅ 已正式寫入 Google Sheets！" if ok_all else "⚠️ 寫入失敗，請檢查連線。"
        save_chat_turn(pid, pname, persona, "b", rep, ts_str)
        return rep

    if clean_cmd in ["取消", "cancel", "唔要", "放棄"]:
        PENDING_ACTIONS.pop(user_id, None)
        rep = "🗑️ 已取消該筆待確認紀錄。"
        save_chat_turn(pid, pname, persona, "b", rep, ts_str)
        return rep

    if not img_b64_list:
        spend_ans = check_date_spend_query(text, history, cur_date)
        if spend_ans:
            save_chat_turn(pid, pname, persona, "b", spend_ans, ts_str)
            return spend_ans

    fare_hint = lookup_saved_fare(text, history)
    prev_pending = PENDING_ACTIONS.get(user_id)
    prompt = f"香港時間：{ts_str}\n可用付款方式：{stats.get('payment_methods')}\n常用車資記憶：{fare_hint}\n全表背景統計：{json.dumps(stats, ensure_ascii=False)}\n最近3日明細：{json.dumps(recent_3d, ensure_ascii=False)}\n最近對話上下文：\n{recent_chat}\n待確認上文：{json.dumps(prev_pending, ensure_ascii=False)}\n用戶輸入：{text}"
    res = call_ai(prompt, img_b64_list, sys_prompt=RECORD_PROMPT)

    if res.get("intent") == "query":
        rep = clean_reply_text(res.get("reply") or "收到。")
    elif res.get("missing"):
        rep = f"⚠️ 請先補充以下資料再入表：**{ '、'.join(res.get('missing')) }**"
    elif res.get("writes"):
        PENDING_ACTIONS[user_id] = res.get("writes")
        pretty = [f"• [{w.get('sheet','')}] " + " | ".join(str(x) for x in r) for w in res.get("writes") for r in w.get("rows", [])]
        rep = f"📋 **預覽確認（回覆 `ok` 入表 / `取消`）：**\n" + "\n".join(pretty)
    else:
        rep = clean_reply_text(res.get("reply") or "⚠️ 無法識別內容，請補充銀碼或項目細節。")

    save_chat_turn(pid, pname, persona, "b", rep, ts_str)
    return rep
# === [PART 4B/5] END ===


# === [PART 5A/5] START ===
HTML_HEAD = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#1e293b">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Genie">
<link rel="icon" type="image/png" href="/icon.png">
<link rel="apple-touch-icon" href="/icon.png">
<link rel="manifest" href="/manifest.json">
<title>Genie</title><style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;width:100%;height:100dvh;max-height:100dvh;overflow:hidden;position:fixed;inset:0;font-family:-apple-system,sans-serif;background:#0f172a;color:#f8fafc;display:flex;flex-direction:column}
.tabs{flex-shrink:0;display:flex;gap:6px;padding:8px 12px;overflow-x:auto;background:#1e293b;border-bottom:1px solid #334155;align-items:center;z-index:10}
.tab{background:#0f172a;color:#cbd5e1;border:1px solid #334155;padding:6px 12px;border-radius:18px;font-size:13px;white-space:nowrap;cursor:pointer}
.tab.active{background:#2563eb;color:#fff;border-color:#3b82f6;font-weight:600}
.tab.add{background:#059669;color:#fff;border:none;font-weight:700}
#chat{flex:1;min-height:0;overflow-y:auto;-webkit-overflow-scrolling:touch;padding:12px;display:flex;flex-direction:column;gap:10px}
.msg{max-width:85%;padding:10px 14px;border-radius:14px;white-space:pre-wrap;line-height:1.45;font-size:15px}
.u{align-self:flex-end;background:#2563eb}.b{align-self:flex-start;background:#1e293b;border:1px solid #334155}
.bar{flex-shrink:0;display:flex;gap:6px;padding:8px 12px 4px;overflow-x:auto;background:#1e293b;border-top:1px solid #334155}.chip{background:#334155;color:#fff;border:none;padding:6px 12px;border-radius:16px;font-size:13px;white-space:nowrap;cursor:pointer}
.chip.danger{background:#991b1b;color:#fff}
.inp{flex-shrink:0;display:flex;gap:8px;padding:6px 10px calc(8px + env(safe-area-inset-bottom));background:#1e293b;align-items:center}input[type=text]{flex:1;min-width:0;padding:10px 12px;border-radius:20px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:15px}
button.send{flex-shrink:0;background:#2563eb;color:#fff;border:none;padding:10px 16px;border-radius:20px;font-weight:600;cursor:pointer}
</style></head><body>
<div class="tabs" id="tabs"></div>
<div id="chat"><div class="msg b">⏳ 正在連線並同步 Google Sheets 數據...</div></div>
<div class="bar" id="chips"></div>
<div class="inp"><label style="font-size:22px;cursor:pointer;padding:2px 4px;flex-shrink:0">📷<input type="file" id="imgs" accept="image/*" multiple hidden></label>
<input type="text" id="txt" placeholder="輸入訊息或紀錄..." onkeydown="if(event.key==='Enter')sendMsg()">
<button class="send" onclick="sendMsg()">發送</button></div>
"""
# === [PART 5A/5] END ===


# === [PART 5B/5] START ===
HTML_JS_1 = """<script>
let pin = localStorage.getItem("butler_pin") || prompt("請輸入專屬 PIN 密碼：");
if(pin) localStorage.setItem("butler_pin", pin);
let projects = {}, curId = "record";
let closedTabs = JSON.parse(localStorage.getItem("butler_closed_tabs") || "[]");

function getProj(id){ return Object.prototype.hasOwnProperty.call(projects, id) ? Reflect.get(projects, id) : null; }

async function loadAll(){
  try {
    let r = await fetch("/api/dash?pin=" + encodeURIComponent(pin || ""));
    if(r.status === 401){ localStorage.removeItem("butler_pin"); alert("PIN 錯誤"); location.reload(); return; }
    if(!r.ok) throw new Error("HTTP " + r.status);
    let d = await r.json();
    projects = d.projects || {};
    curId = "record";
    renderTabs(); renderChat();
  } catch(e) {
    document.getElementById("chat").innerHTML = "";
    addMsg("⚠️ 載入失敗（" + e.message + "），請重新整理頁面再試。", "b");
  }
}

function renderTabs(){
  let box = document.getElementById("tabs"); box.innerHTML = "";
  let ordered = [];
  let pRec = getProj("record"), pAdv = getProj("advisor");
  if(pRec) ordered.push(pRec);
  if(pAdv) ordered.push(pAdv);
  Object.values(projects).forEach(p => {
    if(p.id !== "record" && p.id !== "advisor" && !closedTabs.includes(p.id)){
      ordered.push(p);
    }
  });
  ordered.forEach(p => {
    let b = document.createElement("button");
    b.className = "tab" + (p.id === curId ? " active" : "");
    b.innerText = p.name;
    b.onclick = () => { curId = p.id; renderTabs(); renderChat(); };
    box.appendChild(b);
  });
  let add = document.createElement("button");
  add.className = "tab add"; add.innerText = "➕ Project";
  add.onclick = openOrCreateProject;
  box.appendChild(add);
}

function makeChip(label, cmd, isDanger){
  let btn = document.createElement("button");
  btn.className = isDanger ? "chip danger" : "chip";
  btn.innerText = label;
  btn.onclick = cmd ? () => quick(cmd) : closeCurrentProject;
  return btn;
}

function renderChat(){
  let p = getProj(curId) || getProj("record"), c = document.getElementById("chat"), bar = document.getElementById("chips");
  if(!p) return;
  c.innerHTML = ""; bar.innerHTML = "";
  let welcome = p.mode === "record"
    ? "👋 Record 模式：直接輸入飲食、消費、體重或上傳相片（支持預覽確認入表）。"
    : "💬 Consultant 模式（唯讀 Sheets）：" + p.name + (p.persona ? "（" + p.persona + "）" : "") + "，隨時開始傾計！";
  addMsg(welcome, "b");
  (p.msgs || []).forEach(m => addMsg(m.text, m.role));

  if(p.mode === "record"){
    bar.appendChild(makeChip("✅ Confirm", "ok", false));
    bar.appendChild(makeChip("🗑️ Cancel", "取消", false));
    bar.appendChild(makeChip("📊 Daily Analysis", "分析我今日攝取嘅蛋白質、鐵質同卡路里(Kcal)進度及缺口", false));
    bar.appendChild(makeChip("📦 Inventory", "仲有幾多存貨？", false));
  } else {
    if(curId !== "advisor") bar.appendChild(makeChip("📁 Close Project", null, true));
    bar.appendChild(makeChip("🥗 晚餐建議", "按我今日數據，晚餐食咩好？", false));
    bar.appendChild(makeChip("💰 理財分析", "幫我分析下今個月洗費狀況", false));
    bar.appendChild(makeChip("📝 總結重點", "總結我哋剛才傾嘅重點", false));
  }
}

function closeCurrentProject(){
  let p = getProj(curId);
  if(!p || !confirm("要關閉並收起「" + p.name + "」嗎？（所有對話仍保留，隨時可按「➕ Project」重開）")) return;
  if(!closedTabs.includes(curId)) closedTabs.push(curId);
  localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
  curId = "record";
  renderTabs(); renderChat();
}
"""
# === [PART 5B/5] END ===





# === [PART 5C/5] START ===
HTML_JS_2 = """async function openOrCreateProject(){
  let archived = Object.values(projects).filter(p => closedTabs.includes(p.id));
  if(archived.length > 0){
    let menu = "請輸入數字重開舊 Project，或輸入 0 建立全新 Project：\\n\\n0. ✨ 建立全新 Project\\n";
    archived.forEach((p, idx) => { menu += (idx + 1) + ". 📂 " + p.name + "（" + (p.msgs || []).length + " 則紀錄）\\n"; });
    let choice = prompt(menu, "0");
    if(choice === null) return;
    let num = parseInt(choice.trim(), 10);
    if(num >= 1 && archived.length >= num){
      let target = archived.at(num - 1);
      closedTabs = closedTabs.filter(id => id !== target.id);
      localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
      curId = target.id;
      localStorage.setItem("butler_cur_tab", curId);
      renderTabs(); renderChat();
      return;
    }
  }
  let name = prompt("請輸入新 Project 名稱（例如：🇯🇵 日本旅行規劃）：");
  if(!name || !name.trim()) return;
  let persona = prompt("（可選）設定這個 Project 的目標或角色指令（例如：幫我規劃行程同預算）：") || "";
  let pid = "proj_" + Date.now();
  let newP = {id: pid, name: name.trim(), mode: "chat", persona: persona.trim(), msgs: []};
  Reflect.set(projects, pid, newP);
  curId = pid; localStorage.setItem("butler_cur_tab", curId);
  renderTabs(); renderChat();
  await fetch("/api/new_proj", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({pin:pin,proj:newP})});
}

function appendFormattedText(el, raw){
  let normalized = String(raw || "").split("\\\\n").join("\\n");
  let lines = normalized.split("\\n");
  lines.forEach((line, idx) => {
    if(idx > 0) el.appendChild(document.createElement("br"));
    let cleanLine = line.replace(/^[-*]\\s+/, "• ");
    let parts = cleanLine.split("**");
    parts.forEach((part, pIdx) => {
      if(pIdx % 2 === 1){
        let st = document.createElement("strong");
        st.style.color = "#93c5fd";
        st.textContent = part;
        el.appendChild(st);
      } else {
        el.appendChild(document.createTextNode(part));
      }
    });
  });
}

function addMsg(t, cls){let d=document.createElement("div");d.className="msg "+cls;appendFormattedText(d, t);let c=document.getElementById("chat");c.appendChild(d);c.scrollTop=c.scrollHeight;return d;}
function quick(t){document.getElementById("txt").value=t;sendMsg();}

async function sendMsg(){
  let inp=document.getElementById("txt"), fileList=Array.from(document.getElementById("imgs").files).slice(0,3), val=inp.value.trim();
  if(!val && fileList.length === 0) return;
  let disp = val || "[傳送 " + fileList.length + " 張相片]";
  addMsg(disp, "u"); inp.value="";
  let p = getProj(curId);
  if(p && p.msgs) p.msgs.push({role:"u", text:disp});
  let imgs=[];
  for(const f of fileList){
    let b64 = await new Promise(res=>{let fr=new FileReader();fr.onload=()=>res(fr.result.split(",").pop());fr.readAsDataURL(f);});
    imgs.push({mime: f.type || "image/jpeg", data: b64});
  }
  document.getElementById("imgs").value="";
  let waitMsg = addMsg("⏳ 處理中...", "b");
  try {
    let r = await fetch("/api/chat", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({pin:pin,text:val,imgs:imgs,proj:p})});
    let d = await r.json();
    waitMsg.remove();
    let rep = d.reply || d.error || "無回應";
    addMsg(rep, "b");
    if(p && p.msgs) p.msgs.push({role:"b", text:rep});
  } catch(e) {
    waitMsg.textContent = "⚠️ 連線錯誤：" + e.message;
  }
}

loadAll();
</script></body></html>"""

HTML_APP = HTML_HEAD + HTML_JS_1 + HTML_JS_2
# === [PART 5C/5] END ===


# === [PART 5D/5] START ===
def build_genie_png():
    import zlib, struct, math
    w, h = 192, 192
    cx, cy = 96.0, 96.0
    pts = []
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = 54.0 if i % 2 == 0 else 25.0
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))

    segs = []
    for i in range(10):
        p1, p2 = pts[i], pts[(i + 1) % 10]
        segs.append((p1[0], p1[1], p2[0], p2[1]))

    rays = []
    for k in range(5):
        ang = math.radians(-54 + k * 72)
        rays.append((cx + 46.0 * math.cos(ang), cy + 46.0 * math.sin(ang), cx + 72.0 * math.cos(ang), cy + 72.0 * math.sin(ang)))

    def seg_dist(px, py, x1, y1, x2, y2):
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2)) if l2 > 0 else 0.0
        return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))

    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            r_acc, g_acc, b_acc = 0, 0, 0
            for sy in (0.25, 0.75):
                for sx in (0.25, 0.75):
                    px, py = x + sx, y + sy
                    min_star = min(seg_dist(px, py, x1, y1, x2, y2) for x1, y1, x2, y2 in segs)
                    min_ray = min(seg_dist(px, py, r1, r2, r3, r4) for r1, r2, r3, r4 in rays)
                    if min_star <= 5.2 or min_ray <= 4.6:
                        r_acc += 217
                        g_acc += 119
                        b_acc += 6
                    else:
                        r_acc += 255
                        g_acc += 251
                        b_acc += 235
            raw.extend((r_acc // 4, g_acc // 4, b_acc // 4, 255))

    def chunk(tag, data):
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xffffffff)
    ihdr = struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")

def check_pin(req_pin):
    expected = os.environ.get("APP_PIN", "").strip()
    return (not expected) or (str(req_pin or "").strip() == expected)

@app.route("/icon.png")
def genie_icon():
    from flask import Response
    return Response(build_genie_png(), mimetype="image/png")

@app.route("/manifest.json")
def genie_manifest():
    return jsonify({
        "name": "Genie",
        "short_name": "Genie",
        "start_url": "/app",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#1e293b",
        "icons": [{"src": "/icon.png", "sizes": "192x192", "type": "image/png"}]
    })

@app.route("/")
@app.route("/app")
def index():
    return HTML_APP

@app.route("/api/dash")
def api_dash():
    if not check_pin(request.args.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    projects = load_cloud_projects()
    return jsonify({"projects": projects})

@app.route("/api/new_proj", methods=["POST"])
def api_new_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    proj = data.get("proj") or {}
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    ts_str = hk_now.strftime("%Y-%m-%d %H:%M")
    save_chat_turn(proj.get("id", ""), proj.get("name", ""), proj.get("persona", ""), "b", "已建立專案", ts_str)
    return jsonify({"ok": True})

@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        rep = process_message("default_user", data.get("text", ""), data.get("imgs", []), data.get("proj"))
        return jsonify({"reply": rep})
    except Exception as e:
        return jsonify({"reply": f"⚠️ 系統錯誤：{str(e)}"})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
# === [PART 5D/5] END ===
