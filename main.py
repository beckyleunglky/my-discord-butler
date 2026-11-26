# === [PART 1/5] START ===
import os, re, json, base64, threading, itertools
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import pytz, requests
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
_FARE_CACHE = {"mtr": None, "bus": None}

PAYMENT_METHODS = ["八達通", "現金", "Earn more", "BOC 0012", "Easy", "Red", "Clear", "TB"]
SIMP_TO_TRAD = {
    "体脂率": "體脂率", "体脂": "體脂率", "内脏脂肪等级": "內臟脂肪等級", "内脏脂肪": "內臟脂肪等級",
    "基础代谢率": "基礎代謝率", "基础代谢": "基礎代謝率", "心脏指数": "心臟指數", "体水分": "體水分",
    "体年龄": "體年齡", "去脂体重": "去脂體重", "皮下脂肪率": "皮下脂肪率", "骨骼肌率": "骨骼肌率",
    "蛋白质": "蛋白質", "体重": "體重", "肌肉量": "肌肉量", "脂肪量": "脂肪量", "骨量": "骨量", "心率": "心率"
}
MTR_ZH_EN = {
    "葵興": "Kwai Hing", "葵芳": "Kwai Fong", "荔景": "Lai King", "美孚": "Mei Foo",
    "荔枝角": "Lai Chi Kok", "長沙灣": "Cheung Sha Wan", "深水埗": "Sham Shui Po",
    "太子": "Prince Edward", "旺角": "Mong Kok", "油麻地": "Yau Ma Tei", "佐敦": "Jordan",
    "尖沙咀": "Tsim Sha Tsui", "金鐘": "Admiralty", "中環": "Central", "荃灣": "Tsuen Wan",
    "大窩口": "Tai Wo Hau", "石硤尾": "Shek Kip Mei", "九龍塘": "Kowloon Tong",
    "樂富": "Lok Fu", "黃大仙": "Wong Tai Sin", "鑽石山": "Diamond Hill", "彩虹": "Choi Hung",
    "九龍灣": "Kowloon Bay", "牛頭角": "Ngau Tau Kok", "觀塘": "Kwun Tong", "藍田": "Lam Tin",
    "油塘": "Yau Tong", "調景嶺": "Tiu Keng Leng", "將軍澳": "Tseung Kwan O",
    "灣仔": "Wan Chai", "銅鑼灣": "Causeway Bay", "天后": "Tin Hau", "炮台山": "Fortress Hill",
    "北角": "North Point", "鰂魚涌": "Quarry Bay", "太古": "Tai Koo", "西灣河": "Sai Wan Ho",
    "筲箕灣": "Shau Kei Wan", "杏花邨": "Heng Fa Chuen", "柴灣": "Chai Wan",
    "紅磡": "Hung Hom", "沙田": "Sha Tin", "大圍": "Tai Wai", "大埔墟": "Tai Po Market",
    "粉嶺": "Fanling", "上水": "Sheung Shui", "元朗": "Yuen Long", "屯門": "Tuen Mun",
    "南昌": "Nam Cheong", "奧運": "Olympic", "九龍": "Kowloon", "香港": "Hong Kong", "東涌": "Tung Chung"
}
# === [PART 1/5] END ===

# === [PART 2/5] START ===
import urllib.parse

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

def lookup_hk_transit_fare(text):
    try:
        if any(k in text for k in ["地鐵", "港鐵", "MTR", "mtr", "站"]):
            matched = [(zh, en) for zh, en in MTR_ZH_EN.items() if zh in text]
            if len(matched) >= 2:
                if _FARE_CACHE["mtr"] is None:
                    mtr_host = "".join(["opendata", ".mtr", ".com", ".hk"])
                    mtr_url = urllib.parse.urlunparse(("https", mtr_host, "/data/mtr_lines_fares.csv", "", "", ""))
                    r = requests.get(mtr_url, timeout=10)
                    _FARE_CACHE["mtr"] = r.content.decode("utf-8-sig").splitlines()
                p1, p2 = itertools.islice(matched, 0, 2)
                zh1, en1 = p1
                zh2, en2 = p2
                e1, e2 = en1.lower().replace(" ", ""), en2.lower().replace(" ", "")
                for line in itertools.islice(_FARE_CACHE["mtr"], 1, None):
                    c = [x.strip().strip('"') for x in line.split(",")]
                    s1 = col(c, 0).lower().replace(" ", "")
                    s2 = col(c, 2).lower().replace(" ", "")
                    fare = col(c, 4)
                    if {s1, s2} == {e1, e2} and fare:
                        return f"港鐵官方成人八達通車費（{zh1}↔{zh2}）：${fare}"
        m = re.search(r"\b([A-Za-z]?\d{1,3}[A-Za-z]?)\b", text)
        if m and any(k in text for k in ["巴士", "九巴", "城巴", "隧巴", "bus", "BUS"]):
            route = m.group(1).upper()
            if _FARE_CACHE["bus"] is None:
                bus_host = "".join(["static", ".data", ".gov", ".hk"])
                bus_url = urllib.parse.urlunparse(("https", bus_host, "/td/routes-fares-geojson/JSON_BUS.json", "", "", ""))
                r = requests.get(bus_url, timeout=10)
                _FARE_CACHE["bus"] = r.json().get("features", [])
            fares = sorted({
                str(f.get("properties", {}).get("FULL_FARE", ""))
                for f in _FARE_CACHE["bus"]
                if str(f.get("properties", {}).get("ROUTE_NAMEE", "")).upper() == route
            })
            fares = [x for x in fares if x]
            if fares:
                return f"運輸署官方 {route} 號巴士成人正價（視乎方向/分段）：${' / $'.join(fares)}"
    except Exception:
        pass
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
    sheets = ["intake", "medical record", "accounting", "skincare"]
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
    p_sum, kcal_sum = 0.0, 0.0
    for r in history.get("intake", []):
        if isinstance(r, list) and len(r) >= 7 and norm_date(col(r, 0)) == cur_date:
            p_sum += parse_num(col(r, 4))
            kcal_sum += parse_num(col(r, 6))

    weight = None
    for r in reversed(history.get("medical record", [])):
        if isinstance(r, list) and len(r) >= 4 and to_trad(col(r, 2)) == "體重":
            w = parse_num(col(r, 3))
            if w > 0:
                weight = w
                break
    target_p = round(weight * 1.6, 1) if weight else 100.0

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
        "protein_today": round(p_sum, 1),
        "protein_target": target_p,
        "protein_left": round(max(0.0, target_p - p_sum), 1),
        "kcal_today": round(kcal_sum, 1),
        "weight_kg": weight,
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



# === [PART 4/5] START ===
RECORD_PROMPT = """你係私人生活總管。嚴格輸出純 JSON（不加任何多餘解釋文字）：
{"intent": "record 或 query", "missing": ["漏填必填欄名"], "writes": [{"sheet": "分頁名", "rows": [["欄1", "欄2"]]}], "preview": "極簡預覽摘要", "reply": ""}
規則：
1. intake(7欄): 日期(YYYY-MM-DD)|時間(HH:MM)|進食物|份量|蛋白質(如25g)|鐵質(如2.5mg)|熱量(如450kcal)。只要有食物名必須自動估算份量與營養並出預覽，絕不列入 missing。
2. medical record(4欄): 日期|類別(磅重/驗血)|項目(全繁體)|數值(連單位)。同日同項目去重。
3. accounting(8欄): 日期|消費類別(食/衣/住/行/娛樂/教育/醫療與保健/個人護理)|項目|數量|單價|總金額|付款方式|出/入庫(+數量/-數量/0)。
   - 若系統已提供官方港鐵/巴士車費（如 $9.2），直接採用該銀碼出預覽；若巴士有多個分段收費或無寫銀碼且無官方車費，將「總金額」列入 missing。
   - 若消費無寫付款方式（非純出庫），將「付款方式」列入 missing；若有寫則標準化為可用付款方式。
   - 開新產品或用完產品同步寫一筆出庫（單價0,總金額0,付款方式-,出/入庫-1）。
4. skincare(5欄): 日期|早/晚|使用產品|使用儀器mode(無則無)|皮膚狀況(無則-)。
5. 若用戶同時輸入飲食與銀碼（如晚餐滑蛋豬扒丼$67八達通），必須同時生成 intake 與 accounting 兩筆 writes 預覽。
6. 若用戶在修改剛才預覽內容，結合上文待確認預覽輸出更新後的完整 writes 與 preview，missing 設為 []。
7. 若 intent 為 query（詢問建議/閒聊/統計），writes 與 missing 設為 []，reply 用自然地道廣東話精簡回答。"""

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

def call_ai(prompt_text, img_b64_list=None):
    import time, urllib.parse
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
                    "messages": [{"role": "system", "content": RECORD_PROMPT}, {"role": "user", "content": content if img_b64_list else prompt_text}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.1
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
        parts = [{"text": RECORD_PROMPT + "\n\n" + prompt_text}]
        for item in (img_b64_list or []):
            parts.append({"inline_data": {"mime_type": item.get("mime", "image/jpeg"), "data": item.get("data", "")}})
        for model in itertools.islice(get_live_gemini_models(m_host, m_key), 0, 3):
            try:
                url = urllib.parse.urlunparse(("https", m_host, f"/v1beta/models/{model}:generateContent", "", f"key={m_key}", ""))
                body = {"contents": [{"parts": parts}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}}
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

def process_message(user_id, text, img_b64_list=None):
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    cur_date, cur_time = hk_now.strftime("%Y-%m-%d"), hk_now.strftime("%H:%M")
    clean_cmd = text.strip().lower()

    if clean_cmd in ["ok", "確認", "好", "入表", "yes"]:
        pending = PENDING_ACTIONS.pop(user_id, None)
        if not pending:
            return "目前沒有待確認的紀錄。"
        ok_all = all(write_rows(w.get("sheet"), w.get("rows", [])) for w in pending if w.get("sheet") and w.get("rows"))
        return "✅ 已正式寫入 Google Sheets！" if ok_all else "⚠️ 寫入失敗，請檢查連線。"

    if clean_cmd in ["取消", "cancel", "唔要", "放棄"]:
        PENDING_ACTIONS.pop(user_id, None)
        return "🗑️ 已取消該筆待確認紀錄。"

    history = read_all_sheets()
    if not img_b64_list:
        spend_ans = check_date_spend_query(text, history, cur_date)
        if spend_ans:
            return spend_ans

    stats = compute_stats(history, cur_date)
    recent_3d = filter_recent_3_days(history, cur_date)
    fare_hint = lookup_hk_transit_fare(text)
    if fare_hint and "$" in fare_hint and "港鐵" in fare_hint:
        f_val = fare_hint.split("$").pop().strip()
        pay_m = "八達通" if "八達通" in text else ("現金" if "現金" in text else "")
        if not pay_m:
            return "⚠️ 請先補充以下資料再入表：**付款方式**"
        PENDING_ACTIONS[user_id] = [{"sheet": "accounting", "rows": [[cur_date, "行", text, 1, f_val, f_val, pay_m, 0]]}]
        return f"📋 **預覽確認（回覆 `ok` 入表 / `取消`）：**\n• [記帳] {cur_date} | 行 | {text} x1 | 總額 ${f_val} | {pay_m} | 庫存 0"

    prev_pending = PENDING_ACTIONS.get(user_id)
    prompt = f"香港時間：{cur_date} {cur_time}\n可用付款方式：{stats.get('payment_methods')}\n官方車費提示：{fare_hint}\n全表背景統計：{json.dumps(stats, ensure_ascii=False)}\n最近3日明細：{json.dumps(recent_3d, ensure_ascii=False)}\n待確認上文：{json.dumps(prev_pending, ensure_ascii=False)}\n用戶輸入：{text}"
    res = call_ai(prompt, img_b64_list)

    if res.get("intent") == "query":
        return res.get("reply") or "收到。"

    missing = res.get("missing") or []
    if missing:
        return f"⚠️ 請先補充以下資料再入表：**{ '、'.join(missing) }**"

    writes = res.get("writes") or []
    if writes:
        PENDING_ACTIONS[user_id] = writes
        pretty = []
        for w in writes:
            sh = w.get("sheet", "")
            for r in w.get("rows", []):
                pretty.append(f"• [{sh}] " + " | ".join(str(x) for x in r))
        prev_txt = "\n".join(pretty)
        return f"📋 **預覽確認（回覆 `ok` 入表 / `取消`）：**\n{prev_txt}"


    return res.get("reply") or "⚠️ 無法識別內容，請補充銀碼或項目細節。"
# === [PART 4/5] END ===


# === [PART 5/5] START ===
HTML_APP = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>私人生活總管</title><style>
body{font-family:-apple-system,sans-serif;background:#0f172a;color:#f8fafc;margin:0;display:flex;flex-direction:column;height:100vh}
.top{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:12px;background:#1e293b;text-align:center}
.card{background:#0f172a;padding:8px;border-radius:10px}.val{font-size:16px;font-weight:700;color:#38bdf8}.lbl{font-size:11px;color:#94a3b8}
#chat{flex:1;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:10px}
.msg{max-width:85%;padding:10px 14px;border-radius:14px;white-space:pre-wrap;line-height:1.45;font-size:15px}
.u{align-self:flex-end;background:#2563eb}.b{align-self:flex-start;background:#1e293b;border:1px solid #334155}
.bar{display:flex;gap:6px;padding:8px 12px;overflow-x:auto;background:#1e293b}.chip{background:#334155;color:#fff;border:none;padding:6px 12px;border-radius:16px;font-size:13px;white-space:nowrap}
.inp{display:flex;gap:8px;padding:10px;background:#1e293b}input[type=text]{flex:1;padding:10px;border-radius:20px;border:none;background:#0f172a;color:#fff;font-size:15px}
button.send{background:#2563eb;color:#fff;border:none;padding:0 16px;border-radius:20px;font-weight:600}
</style></head><body>
<div class="top"><div class="card"><div class="val" id="p_left">--</div><div class="lbl">尚差蛋白質(g)</div></div>
<div class="card"><div class="val" id="t_sp">--</div><div class="lbl">今日開支($)</div></div>
<div class="card"><div class="val" id="m_sp">--</div><div class="lbl">本月開支($)</div></div></div>
<div id="chat"><div class="msg b">👋 私人總管已就緒，直接打字記帳、查消費或按 📷 上傳最多 3 張相片。</div></div>
<div class="bar"><button class="chip" onclick="quick('ok')">✅ ok 入表</button><button class="chip" onclick="quick('取消')">🗑️ 取消</button>
<button class="chip" onclick="quick('今日欠幾多蛋白質？')">🥩 蛋白質缺口</button><button class="chip" onclick="quick('仲有幾多存貨？')">📦 查庫存</button></div>
<div class="inp"><label style="font-size:22px;cursor:pointer;padding:4px">📷<input type="file" id="imgs" accept="image/*" multiple hidden></label>
<input type="text" id="txt" placeholder="輸入紀錄或問題..." onkeydown="if(event.key==='Enter')sendMsg()">
<button class="send" onclick="sendMsg()">發送</button></div>
<script>
let pin = localStorage.getItem("butler_pin") || prompt("請輸入專屬 PIN 密碼：");
if(pin) localStorage.setItem("butler_pin", pin);
async function loadDash(){
  let r = await fetch("/api/dash?pin="+encodeURIComponent(pin));
  if(r.status===401){localStorage.removeItem("butler_pin");alert("PIN 錯誤");location.reload();return;}
  let d = await r.json();
  document.getElementById("p_left").innerText = d.protein_left + "g";
  document.getElementById("t_sp").innerText = "$" + d.today_spend;
  document.getElementById("m_sp").innerText = "$" + d.month_spend;
}
function addMsg(t, cls){let d=document.createElement("div");d.className="msg "+cls;d.innerText=t;let c=document.getElementById("chat");c.appendChild(d);c.scrollTop=c.scrollHeight;}
function quick(t){document.getElementById("txt").value=t;sendMsg();}
async function sendMsg(){
  let inp=document.getElementById("txt"), files=document.getElementById("imgs").files, val=inp.value.trim();
  if(!val && !files.length) return;
  addMsg(val || "[傳送 "+files.length+" 張相片]", "u"); inp.value="";
  let imgs=[];
  for(let i=0;i<Math.min(files.length,3);i++){
    let b64 = await new Promise(res=>{let fr=new FileReader();fr.onload=()=>res(fr.result.split(",").pop());fr.readAsDataURL(files.item(i));});
    imgs.push({mime: files.item(i).type || "image/jpeg", data: b64});
  }
  document.getElementById("imgs").value="";
  let r = await fetch("/api/chat", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({pin:pin,text:val,images:imgs})});
  let d = await r.json(); addMsg(d.reply || d.error, "b"); loadDash();
}
loadDash();
</script></body></html>"""

@app.route("/")
def home():
    return "Personal Butler API Online", 200

@app.route("/app")
def web_app():
    return render_template_string(HTML_APP)

@app.route("/api/dash")
def api_dash():
    if request.args.get("pin") != APP_PIN:
        return jsonify({"error": "Unauthorized"}), 401
    cur_date = datetime.now(pytz.timezone("Asia/Hong_Kong")).strftime("%Y-%m-%d")
    return jsonify(compute_stats(read_all_sheets(), cur_date))

@app.route("/api/chat", methods=["POST"])
def api_chat():
    body = request.json or {}
    if body.get("pin") != APP_PIN:
        return jsonify({"error": "PIN 錯誤"}), 401
    try:
        rep = process_message("webapp_user", body.get("text", ""), body.get("images", []))
        return jsonify({"reply": rep})
    except Exception as e:
        return jsonify({"reply": f"⚠️ {str(e)}"})

def bg_discord(data):
    app_id, token = data.get("application_id"), data.get("token")
    url = f"https://discord.com{app_id}/{token}"
    opts = data.get("data", {}).get("options", [])
    resolved = data.get("data", {}).get("resolved", {}).get("attachments", {})
    txt, imgs = "", []
    for o in opts:
        if o.get("name") == "text":
            txt = str(o.get("value", "")).strip()
        elif str(o.get("name", "")).startswith("image"):
            info = resolved.get(o.get("value"), {})
            if info.get("url"):
                r = requests.get(info.get("url"), timeout=15)
                imgs.append({"mime": r.headers.get("Content-Type", "image/jpeg").split(";").pop(0), "data": base64.b64encode(r.content).decode()})
    try:
        rep = process_message("discord_user", txt, imgs)
    except Exception as e:
        rep = f"⚠️ {str(e)}"
    full_msg = f"> {txt}\n{rep}" if txt else rep
    safe_msg = "".join(itertools.islice(full_msg, 0, 1950))
    requests.post(url, json={"content": safe_msg})

@app.route("/setup")
def setup_commands():
    app_id, bot_token = os.environ.get("DISCORD_APP_ID"), os.environ.get("DISCORD_TOKEN")
    if not app_id or not bot_token:
        return "Missing credentials", 400
    cmds = [
        {"name": "t", "description": "文字記錄或查詢", "integration_types": list(range(2)), "contexts": list(range(3)), "options": [{"name": "text", "description": "直接打字", "type": 3, "required": True}]},
        {"name": "p", "description": "上傳相片(最多3張)", "integration_types": list(range(2)), "contexts": list(range(3)), "options": [
            {"name": "image", "description": "第1張相", "type": 11, "required": True},
            {"name": "image2", "description": "第2張相(可選)", "type": 11, "required": False},
            {"name": "image3", "description": "第3張相(可選)", "type": 11, "required": False},
            {"name": "text", "description": "補充說明(可選)", "type": 3, "required": False}
        ]}
    ]
    r = requests.put(f"https://discord.com{app_id}/commands", headers={"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"}, json=cmds)
    return jsonify({"status": r.status_code, "resp": r.json()})

@app.route("/interactions", methods=["POST"])
def interactions():
    sig, ts, body = request.headers.get("X-Signature-Ed25519"), request.headers.get("X-Signature-Timestamp"), request.data.decode("utf-8")
    if not sig or not ts or not DISCORD_PUBLIC_KEY:
        return "Invalid", 401
    try:
        VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY)).verify(f"{ts}{body}".encode(), bytes.fromhex(sig))
    except BadSignatureError:
        return "Bad sig", 401
    data = request.json
    if data.get("type") == 1:
        return jsonify({"type": 1})
    if data.get("type") == 2:
        threading.Thread(target=bg_discord, args=(data,), daemon=True).start()
        return jsonify({"type": 5})
    return jsonify({"type": 1})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
# === [PART 5/5] END ===
