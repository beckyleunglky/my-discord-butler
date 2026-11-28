# === [PART 1/6] START: 核心設定、防過期模型、雲端專案讀寫/改名/刪除 ===
import os
import json
import re
import base64
from datetime import datetime
import pytz
from flask import Flask, request, jsonify, Response
import gspread
from google.oauth2.service_account import Credentials
from google import genai
from google.genai import types

app = Flask(__name__)

# 1. 永久防過期模型清單（支援 Render 環境變數 GEMINI_MODEL 隨時手動覆蓋，否則自動使用最新動態別名與後備清單）
def get_model_candidates():
    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    base_list = [
        "gemini-flash-latest",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-2.0-flash"
    ]
    if env_model and env_model not in base_list:
        return [env_model] + base_list
    return base_list

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

SHEET_ID = os.environ.get("GOOGLE_SHEET_ID", "").strip()
CREDS_JSON = os.environ.get("GOOGLE_CREDENTIALS_JSON", "").strip()

def get_gspread_client():
    if not CREDS_JSON:
        raise ValueError("缺少 GOOGLE_CREDENTIALS_JSON 環境變數")
    info = json.loads(CREDS_JSON)
    scopes = [
        "https://googleapis.com",
        "https://googleapis.com"
    ]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    return gspread.authorize(creds)

def get_spreadsheet():
    gc = get_gspread_client()
    return gc.open_by_key(SHEET_ID)

def get_or_create_ws(ss, title, headers):
    try:
        ws = ss.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = ss.add_worksheet(title=title, rows=1000, cols=len(headers) + 2)
        ws.append_row(headers)
    return ws

def load_cloud_projects():
    projects = {
        "record": {
            "id": "record",
            "name": "📝 Record",
            "mode": "record",
            "persona": "精準生活與健康數據記錄管家",
            "msgs": []
        },
        "advisor": {
            "id": "advisor",
            "name": "💬 Consultant",
            "mode": "advisor",
            "persona": "全能生活、營養、理財與最新資訊顧問",
            "msgs": []
        },
        "ocr": {
            "id": "ocr",
            "name": "🖼️ Image to Txt",
            "mode": "ocr",
            "persona": "高精度純文字光學辨識引擎",
            "msgs": []
        }
    }
    try:
        ss = get_spreadsheet()
        ws = get_or_create_ws(ss, "chat_logs", ["timestamp", "proj_id", "proj_name", "persona", "role", "text"])
        rows = ws.get_all_values()
        for r in rows[1:]:
            if len(r) < 6:
                continue
            ts, pid, pname, persona, role, text = r[0], r[1].strip(), r[2].strip(), r[3].strip(), r[4].strip(), r[5]
            if not pid:
                continue
            if pid not in projects:
                projects[pid] = {
                    "id": pid,
                    "name": pname or pid,
                    "mode": "advisor",
                    "persona": persona,
                    "msgs": []
                }
            else:
                if pid not in ("record", "advisor", "ocr") and pname:
                    projects[pid]["name"] = pname
                if persona:
                    projects[pid]["persona"] = persona
            if text != "__SYS_INIT__":
                projects[pid]["msgs"].append({"role": role, "text": text, "ts": ts})
        for pid in projects:
            projects[pid]["msgs"] = projects[pid]["msgs"][-40:]
    except Exception as e:
        print("load_cloud_projects error:", e)
    return projects

def save_chat_turn(pid, pname, persona, role, text, ts_str):
    try:
        ss = get_spreadsheet()
        ws = get_or_create_ws(ss, "chat_logs", ["timestamp", "proj_id", "proj_name", "persona", "role", "text"])
        ws.append_row([ts_str, pid, pname, persona or "", role, text])
    except Exception as e:
        print("save_chat_turn error:", e)

def rename_cloud_project(pid, new_name):
    ss = get_spreadsheet()
    ws = get_or_create_ws(ss, "chat_logs", ["timestamp", "proj_id", "proj_name", "persona", "role", "text"])
    rows = ws.get_all_values()
    if len(rows) <= 1:
        return
    updated = False
    for idx in range(1, len(rows)):
        if len(rows[idx]) >= 3 and rows[idx][1].strip() == pid:
            rows[idx][2] = new_name
            updated = True
    if updated:
        ws.update(f"A1:F{len(rows)}", rows)

def delete_cloud_project(pid):
    ss = get_spreadsheet()
    ws = get_or_create_ws(ss, "chat_logs", ["timestamp", "proj_id", "proj_name", "persona", "role", "text"])
    rows = ws.get_all_values()
    if len(rows) <= 1:
        return
    kept = [rows[0]] + [r for r in rows[1:] if len(r) < 2 or r[1].strip() != pid]
    ws.clear()
    if kept:
        ws.update(f"A1:F{len(kept)}", kept)
# === [PART 1/6] END ===


# === [PART 2/6] START: Sheets 數據讀取、Inventory 流水結餘、四行 Daily Analysis ===
def get_hk_now():
    return datetime.now(pytz.timezone("Asia/Hong_Kong"))

def safe_float(val):
    try:
        s = re.sub(r"[^\d.\-]", "", str(val or ""))
        return float(s) if s else 0.0
    except Exception:
        return 0.0

def get_inventory_summary():
    try:
        ss = get_spreadsheet()
        ws = get_or_create_ws(ss, "Inventory", ["日期", "項目", "出入庫數量", "剩餘"])
        rows = ws.get_all_values()
        if len(rows) <= 1:
            return "📦 目前 Inventory 尚無任何出入庫紀錄。"
        totals = {}
        for r in rows[1:]:
            if len(r) < 3:
                continue
            item = r[1].strip()
            qty = safe_float(r[2])
            if item:
                totals[item] = totals.get(item, 0.0) + qty
        if not totals:
            return "📦 目前 Inventory 尚無有效項目。"
        lines = ["📦 **目前庫存餘額清單**："]
        for k, v in totals.items():
            v_str = f"{int(v)}" if v.is_integer() else f"{v:.1f}"
            lines.append(f"• {k}：{v_str}")
        return "\n".join(lines)
    except Exception as e:
        return f"⚠️ 讀取 Inventory 失敗：{e}"

def append_inventory_records(records, date_str):
    if not records:
        return []
    ss = get_spreadsheet()
    ws = get_or_create_ws(ss, "Inventory", ["日期", "項目", "出入庫數量", "剩餘"])
    rows = ws.get_all_values()
    next_row = len(rows) + 1
    added_msgs = []
    for rec in records:
        item = str(rec.get("item", "")).strip()
        delta = safe_float(rec.get("delta", 0))
        if not item or delta == 0:
            continue
        formula = f'=SUMIF($B$2:B{next_row}, B{next_row}, $C$2:C{next_row})'
        ws.append_row([date_str, item, delta, formula], value_input_option="USER_ENTERED")
        sign = "+" if delta > 0 else ""
        d_str = f"{int(delta)}" if delta.is_integer() else f"{delta:.1f}"
        added_msgs.append(f"{item} ({sign}{d_str})")
        next_row += 1
    return added_msgs

def get_daily_analysis_text(target_date=None):
    hk_now = get_hk_now()
    date_str = target_date or hk_now.strftime("%Y-%m-%d")
    # 預設每日目標（可於 Sheets 設立 goals 分頁覆蓋：蛋白質 / 鐵質 / 水量 / 熱量）
    goals = {"protein": 110.0, "iron": 15.0, "water": 2000.0, "kcal": 1800.0}
    try:
        ss = get_spreadsheet()
        try:
            g_ws = ss.worksheet("goals")
            g_rows = g_ws.get_all_values()
            for r in g_rows[1:]:
                if len(r) >= 2:
                    k, v = r[0].strip().lower(), safe_float(r[1])
                    if v > 0:
                        if "蛋白" in k or "protein" in k:
                            goals["protein"] = v
                        elif "鐵" in k or "iron" in k:
                            goals["iron"] = v
                        elif "水" in k or "water" in k:
                            goals["water"] = v
                        elif "熱量" in k or "卡" in k or "kcal" in k or "cal" in k:
                            goals["kcal"] = v
        except Exception:
            pass

        ws = ss.worksheet("intake")
        rows = ws.get_all_values()
        headers = [h.strip().lower() for h in rows[0]] if rows else []

        def find_col(keywords, default_idx):
            for i, h in enumerate(headers):
                if any(kw in h for kw in keywords):
                    return i
            return default_idx

        c_date = find_col(["日期", "date", "time"], 0)
        c_kcal = find_col(["熱量", "卡", "kcal", "cal"], 2)
        c_pro = find_col(["蛋白", "protein"], 3)
        c_iron = find_col(["鐵", "iron"], 4)
        c_water = find_col(["水", "water"], 5)

        tot_pro = tot_iron = tot_water = tot_kcal = 0.0
        for r in rows[1:]:
            if len(r) <= c_date:
                continue
            if date_str in r[c_date]:
                if len(r) > c_kcal:
                    tot_kcal += safe_float(r[c_kcal])
                if len(r) > c_pro:
                    tot_pro += safe_float(r[c_pro])
                if len(r) > c_iron:
                    tot_iron += safe_float(r[c_iron])
                if len(r) > c_water:
                    tot_water += safe_float(r[c_water])

        def fmt_line(label, cur, target, unit):
            rem = max(0.0, target - cur)
            c_s = f"{int(cur)}" if cur.is_integer() else f"{cur:.1f}"
            t_s = f"{int(target)}" if target.is_integer() else f"{target:.1f}"
            r_s = f"{int(rem)}" if rem.is_integer() else f"{rem:.1f}"
            return f"{label}: {c_s}/{t_s}{unit}, 欠({r_s}{unit})"

        return "\n".join([
            f"📊 今日攝取進度（{date_str}）：",
            fmt_line("蛋白質", tot_pro, goals["protein"], "g"),
            fmt_line("鐵質", tot_iron, goals["iron"], "mg"),
            fmt_line("水量", tot_water, goals["water"], "ml"),
            fmt_line("熱量", tot_kcal, goals["kcal"], "kcal")
        ])
    except Exception as e:
        return f"⚠️ 讀取今日數據失敗：{e}"

def build_sheets_context_for_advisor():
    try:
        ss = get_spreadsheet()
        daily_txt = get_daily_analysis_text()
        inv_txt = get_inventory_summary()
        acc_lines = []
        try:
            ws_acc = ss.worksheet("accounting")
            rows = ws_acc.get_all_values()
            for r in rows[-15:]:
                acc_lines.append(" | ".join(r))
        except Exception:
            pass
        return (
            f"【用戶今日營養進度】\n{daily_txt}\n\n"
            f"【用戶目前庫存】\n{inv_txt}\n\n"
            f"【最近記帳紀錄】\n" + ("\n".join(acc_lines) if acc_lines else "暫無")
        )
    except Exception as e:
        return f"（讀取 Sheets 摘要失敗：{e}）"
# === [PART 2/6] END ===


# === [PART 3/6] START ===
def handle_daily_analysis(sh):
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    today_str = hk_now.strftime("%Y-%m-%d")
    ws = get_ws_ci(sh, "intake")
    p_tot = fe_tot = w_tot = kcal_tot = 0.0
    if ws:
        rows = ws.get_all_values()
        for r in rows[1:]:
            if not r or today_str not in str(r[0]):
                continue
            p_tot += safe_float(r[3]) if len(r) > 3 else 0.0
            fe_tot += safe_float(r[4]) if len(r) > 4 else 0.0
            w_tot += safe_float(r[5]) if len(r) > 5 else 0.0
            kcal_tot += safe_float(r[6]) if len(r) > 6 else 0.0

    t_p, t_fe, t_w, t_kcal = get_daily_targets(sh)

    def fmt_line(name, cur, tgt, unit):
        cur_s = f"{cur:g}"
        tgt_s = f"{tgt:g}"
        diff = round(tgt - cur, 1)
        diff_s = f"{diff:g}" if diff > 0 else "0（已達標 ✅）"
        return f"{name}: {cur_s}/{tgt_s}{unit}, 欠{diff_s}"

    return (
        f"📊 今日攝取進度（{today_str}）：\n"
        + fmt_line("蛋白質", round(p_tot, 1), t_p, "g") + "\n"
        + fmt_line("鐵質", round(fe_tot, 1), t_fe, "mg") + "\n"
        + fmt_line("水量", round(w_tot, 0), t_w, "ml") + "\n"
        + fmt_line("熱量", round(kcal_tot, 0), t_kcal, "kcal")
    )

def handle_ocr_mode(text, imgs, ts_str):
    save_chat_turn("ocr", "🖼️ Image to Txt", "", "u", text or "📷 [圖片轉文字]", ts_str)
    if not imgs:
        rep = "請先拍攝或選擇包含文字的圖片，我會立即為你準確提取文字。"
        save_chat_turn("ocr", "🖼️ Image to Txt", "", "b", rep, ts_str)
        return rep

    prompt = (
        "你是一個高精度 OCR 文字提取引擎。請極速、100% 準確地提取圖片中的所有文字（保留原本的繁體中文/英文/數字、換行與段落結構）。"
        "絕對不要加任何開場白、解釋、總結或 Markdown 框線，直接輸出純文字結果即可。"
    )
    if text and text.strip() and text.strip() != "提取文字":
        prompt += f"\n補充要求：{text.strip()}"

    parts = [prompt]
    for img_b64 in imgs:
        raw_b64 = img_b64.split(",", 1)[1] if "," in img_b64 else img_b64
        parts.append({"mime_type": "image/jpeg", "data": base64.b64decode(raw_b64)})

    rep = call_gemini_smart(parts, use_search=False, json_mode=False).strip()
    save_chat_turn("ocr", "🖼️ Image to Txt", "", "b", rep, ts_str)
    return rep

def handle_consultant_mode(sh, text, imgs, proj, ts_str):
    pid = proj.get("id", "advisor")
    pname = proj.get("name", "💬 Consultant")
    persona = proj.get("persona", "")
    save_chat_turn(pid, pname, persona, "u", text or "📷 [圖片]", ts_str)

    all_projs = load_cloud_projects()
    hist = all_projs.get(pid, {}).get("msgs", [])[-12:]
    hist_txt = "\n".join([f"{'User' if m['role']=='u' else 'Assistant'}: {m['text']}" for m in hist])

    ctx = build_sheets_context(sh) if pid == "advisor" else ""
    sys_msg = (
        f"你現在是用戶的專屬 AI 顧問（專案：{pname}）。"
        + (f"你的專業角色設定：{persona}。" if persona else "你精通香港本地生活、營養飲食、個人理財與各類消費分析。")
        + "請用自然、精準、簡潔的繁體中文（香港廣東話口吻或書面語視乎用戶提問）回答。"
        + "遇到產品型號、規格、最新資訊或專業知識時，請善用 Google 搜尋核實真確資料，切勿憑空捏造型號或數據。"
    )
    if ctx:
        sys_msg += f"\n\n【用戶最新 Google Sheets 數據（僅供唯讀參考）】\n{ctx}"
    if hist_txt:
        sys_msg += f"\n\n【近期對話紀錄】\n{hist_txt}"

    parts = [f"{sys_msg}\n\n用戶最新訊息：{text}"]
    for img_b64 in imgs:
        raw_b64 = img_b64.split(",", 1)[1] if "," in img_b64 else img_b64
        parts.append({"mime_type": "image/jpeg", "data": base64.b64decode(raw_b64)})

    rep = call_gemini_smart(parts, use_search=True, json_mode=False).strip()
    save_chat_turn(pid, pname, persona, "b", rep, ts_str)
    return rep
# === [PART 3/6] END ===

# === [PART 4/6] START ===
PENDING_RECORDS = {}

def get_inventory_balances(sh):
    ws = get_ws_ci(sh, "Inventory")
    if not ws:
        return {}
    rows = ws.get_all_values()
    balances = {}
    for r in rows[1:]:
        if len(r) < 3:
            continue
        item = str(r[1]).strip()
        if not item:
            continue
        qty = safe_float(r[2])
        balances[item] = round(balances.get(item, 0.0) + qty, 2)
    return balances

def handle_inventory_query(sh):
    balances = get_inventory_balances(sh)
    if not balances:
        return "📦 目前 Inventory 尚無任何出入庫紀錄。"
    lines = ["📦 目前最新存貨餘數："]
    for item, rem in balances.items():
        rem_s = f"{rem:g}"
        lines.append(f"• {item}：{rem_s}")
    return "\n".join(lines)

def commit_pending_to_sheets(sh, data, hk_now):
    date_str = hk_now.strftime("%Y-%m-%d")
    time_str = hk_now.strftime("%H:%M")
    saved_notes = []

    intakes = data.get("intake") or []
    if intakes:
        ws = get_ws_ci(sh, "intake") or sh.add_worksheet(title="intake", rows=1000, cols=8)
        for it in intakes:
            ws.append_row([
                date_str,
                time_str,
                it.get("item", ""),
                safe_float(it.get("protein", 0)),
                safe_float(it.get("iron", 0)),
                safe_float(it.get("water", 0)),
                safe_float(it.get("kcal", 0)),
                it.get("note", "")
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"飲食/飲水 {len(intakes)} 筆")

    expenses = data.get("accounting") or []
    if expenses:
        ws = get_ws_ci(sh, "accounting") or sh.add_worksheet(title="accounting", rows=1000, cols=6)
        for ex in expenses:
            ws.append_row([
                date_str,
                ex.get("category", "日常消費"),
                ex.get("item", ""),
                safe_float(ex.get("amount", 0)),
                ex.get("note", "")
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"消費 {len(expenses)} 筆")

    weights = data.get("weight") or []
    if weights:
        ws = get_ws_ci(sh, "weight") or sh.add_worksheet(title="weight", rows=1000, cols=4)
        for w in weights:
            ws.append_row([
                date_str,
                safe_float(w.get("kg", 0)),
                w.get("note", "")
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"體重 {len(weights)} 筆")

    inv_moves = data.get("inventory") or []
    if inv_moves:
        ws = get_ws_ci(sh, "Inventory")
        if not ws:
            ws = sh.add_worksheet(title="Inventory", rows=1000, cols=4)
            ws.append_row(["日期", "項目", "出入庫數量", "剩餘"], value_input_option="USER_ENTERED")
        elif not ws.get_all_values():
            ws.append_row(["日期", "項目", "出入庫數量", "剩餘"], value_input_option="USER_ENTERED")

        cur_bal = get_inventory_balances(sh)
        for mv in inv_moves:
            item_name = str(mv.get("item", "")).strip()
            delta = safe_float(mv.get("delta", 0))
            if not item_name or delta == 0:
                continue
            new_rem = round(cur_bal.get(item_name, 0.0) + delta, 2)
            cur_bal[item_name] = new_rem
            ws.append_row([
                date_str,
                item_name,
                delta,
                new_rem
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"出入庫 {len(inv_moves)} 筆")

    return "、".join(saved_notes) if saved_notes else "0 筆有效資料"

def process_message(user_id, text, imgs, proj):
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    ts_str = hk_now.strftime("%Y-%m-%d %H:%M")
    clean_txt = (text or "").strip()
    proj = proj or {"id": "record", "name": "📝 Record", "mode": "record", "persona": ""}
    mode = proj.get("mode", "record")
    pid = proj.get("id", "record")

    if pid == "ocr" or mode == "ocr":
        return handle_ocr_mode(clean_txt, imgs or [], ts_str)

    sh = get_sheet()

    if mode != "record":
        return handle_consultant_mode(sh, clean_txt, imgs or [], proj, ts_str)

    save_chat_turn("record", "📝 Record", "", "u", clean_txt or "📷 [圖片紀錄]", ts_str)

    if clean_txt.lower() in ("ok", "confirm", "確認", "好", "係", "入表"):
        pending = PENDING_RECORDS.pop(user_id, None)
        if not pending:
            rep = "⚠️ 目前沒有待確認的預覽紀錄。"
        else:
            summary = commit_pending_to_sheets(sh, pending, hk_now)
            rep = f"✅ 已成功寫入 Google Sheets（{summary}）！"
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    if clean_txt in ("取消", "cancel", "Cancel", "唔要", "算"):
        PENDING_RECORDS.pop(user_id, None)
        rep = "🗑️ 已取消剛才的預覽紀錄。"
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    if "蛋白質" in clean_txt and ("缺口" in clean_txt or "進度" in clean_txt or "analysis" in clean_txt.lower()):
        rep = handle_daily_analysis(sh)
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    if "存貨" in clean_txt or "inventory" in clean_txt.lower():
        rep = handle_inventory_query(sh)
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    prompt = (
        "你是專屬個人生活與財務記帳解析引擎。請從用戶的文字或收據/食物圖片中提取結構化紀錄，並嚴格輸出純 JSON（不要任何 markdown 標記或解釋）：\n"
        "{\n"
        '  "intake": [{"item": "食物/飲品名", "protein": 蛋白質克數數字, "iron": 鐵質毫克數字, "water": 水量毫升數字, "kcal": 卡路里數字, "note": ""}],\n'
        '  "accounting": [{"category": "餐飲/交通/購物/日用品/其他", "item": "消費項目", "amount": 港幣金額數字, "note": ""}],\n'
        '  "weight": [{"kg": 體重公斤數字, "note": ""}],\n'
        '  "inventory": [{"item": "物品名稱", "delta": 變動數量數字}]\n'
        "}\n"
        "【嚴格規則】\n"
        "1. inventory 規則：只有當用戶明確提及「入庫」時才填入正數 delta（例如 +5 或 5）；只有當用戶明確提及「出庫」時才填入負數 delta（例如 -1）。若用戶只說買了東西或吃了東西而沒有明確說「入庫」或「出庫」，inventory 必須為空陣列 []！\n"
        "2. 喝水（如「飲水 500ml」）只記在 intake 的 water 欄位，其餘欄位為 0。\n"
        "3. 若無該類別紀錄，回傳空陣列 []。"
    )

    parts = [f"{prompt}\n\n用戶輸入：{clean_txt}"]
    for img_b64 in (imgs or []):
        raw_b64 = img_b64.split(",", 1)[1] if "," in img_b64 else img_b64
        parts.append({"mime_type": "image/jpeg", "data": base64.b64decode(raw_b64)})

    raw_json = call_gemini_smart(parts, use_search=False, json_mode=True).strip()
    if raw_json.startswith("```"):
        raw_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_json, flags=re.S).strip()

    try:
        parsed = json.loads(raw_json)
    except Exception:
        rep = "⚠️ 無法解析紀錄內容，請嘗試用更簡潔的文字再輸入一次。"
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    has_any = any(parsed.get(k) for k in ("intake", "accounting", "weight", "inventory"))
    if not has_any:
        rep = "🤔 未偵測到可入表的飲食、消費、體重或明確的「入庫/出庫」項目。如需傾計或查詢，請切換至「💬 Consultant」分頁。"
        save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
        return rep

    PENDING_RECORDS[user_id] = parsed
    preview = ["📋 預覽確認（按「✅ Confirm」正式入表）："]
    for it in parsed.get("intake") or []:
        preview.append(f"• 🍽️ 飲食：{it.get('item')}（蛋白 {safe_float(it.get('protein')):g}g / 鐵 {safe_float(it.get('iron')):g}mg / 水 {safe_float(it.get('water')):g}ml / {safe_float(it.get('kcal')):g}kcal）")
    for ex in parsed.get("accounting") or []:
        preview.append(f"• 💸 消費：[{ex.get('category')}] {ex.get('item')} — ${safe_float(ex.get('amount')):g}")
    for w in parsed.get("weight") or []:
        preview.append(f"• ⚖️ 體重：{safe_float(w.get('kg')):g} kg")
    if parsed.get("inventory"):
        cur_bal = get_inventory_balances(sh)
        for mv in parsed.get("inventory"):
            iname = str(mv.get("item", "")).strip()
            d = safe_float(mv.get("delta", 0))
            if iname and d != 0:
                after = round(cur_bal.get(iname, 0.0) + d, 2)
                sign = "+" if d > 0 else ""
                preview.append(f"• 📦 出入庫：{iname}（{sign}{d:g} → 預計剩餘 {after:g}）")

    rep = "\n".join(preview)
    save_chat_turn("record", "📝 Record", "", "b", rep, ts_str)
    return rep
# === [PART 4/6] END ===

# === [PART 5/8] START ===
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
.msg{max-width:86%;padding:10px 14px;border-radius:14px;white-space:pre-wrap;line-height:1.45;font-size:15px;word-break:break-word}
.u{align-self:flex-end;background:#2563eb}.b{align-self:flex-start;background:#1e293b;border:1px solid #334155}
.bar{flex-shrink:0;display:flex;gap:6px;padding:8px 12px 4px;overflow-x:auto;background:#1e293b;border-top:1px solid #334155}
.chip{background:#334155;color:#fff;border:none;padding:6px 12px;border-radius:16px;font-size:13px;white-space:nowrap;cursor:pointer}
.chip.danger{background:#991b1b;color:#fff}
.chip.ok{background:#047857;color:#fff}
.inp{flex-shrink:0;display:flex;gap:6px;padding:6px 10px calc(8px + env(safe-area-inset-bottom));background:#1e293b;align-items:center}
.ico-btn{font-size:21px;cursor:pointer;padding:4px 6px;flex-shrink:0;position:relative;display:inline-flex;align-items:center;justify-content:center;background:#0f172a;border:1px solid #334155;border-radius:12px}
.badge{position:absolute;top:-5px;right:-5px;background:#ef4444;color:#fff;font-size:10px;font-weight:700;padding:1px 5px;border-radius:10px;display:none}
input[type=text]{flex:1;min-width:0;padding:10px 12px;border-radius:20px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:15px}
button.send{flex-shrink:0;background:#2563eb;color:#fff;border:none;padding:10px 15px;border-radius:20px;font-weight:600;cursor:pointer}
.modal-bg{position:fixed;inset:0;background:rgba(2,6,23,.82);z-index:50;display:none;align-items:center;justify-content:center;padding:16px}
.modal{width:100%;max-width:440px;max-height:82dvh;background:#1e293b;border:1px solid #334155;border-radius:18px;display:flex;flex-direction:column;overflow:hidden}
.modal-hd{padding:14px 16px;border-bottom:1px solid #334155;display:flex;justify-content:space-between;align-items:center;font-weight:700;font-size:16px}
.modal-bd{padding:12px 16px;overflow-y:auto;display:flex;flex-direction:column;gap:8px}
.p-item{background:#0f172a;border:1px solid #334155;border-radius:12px;padding:10px 12px;display:flex;align-items:center;justify-content:space-between;gap:8px}
.p-info{flex:1;min-width:0;cursor:pointer}
.p-title{font-weight:600;font-size:14px;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p-sub{font-size:12px;color:#94a3b8;margin-top:2px}
.p-acts{display:flex;gap:6px;flex-shrink:0}
.p-btn{background:#334155;color:#fff;border:none;border-radius:8px;padding:6px 9px;font-size:12px;cursor:pointer}
.p-btn.del{background:#991b1b}
.new-btn{background:#059669;color:#fff;border:none;border-radius:12px;padding:11px;font-weight:700;font-size:14px;cursor:pointer;text-align:center}
</style></head><body>
<div class="tabs" id="tabs"></div>
<div id="chat"><div class="msg b">⏳ 正在連線並同步雲端數據...</div></div>
<div class="bar" id="chips"></div>
<div class="inp">
  <label class="ico-btn" title="直接影相">📸<input type="file" id="cam" accept="image/*" capture="environment" hidden onchange="handleCam(this)"></label>
  <label class="ico-btn" title="從相冊選擇">🖼️<span class="badge" id="imgBadge">0</span><input type="file" id="imgs" accept="image/*" multiple hidden onchange="updateImgBadge()"></label>
  <input type="text" id="txt" placeholder="輸入訊息或紀錄..." onkeydown="if(event.key==='Enter')sendMsg()">
  <button class="send" id="sendBtn" onclick="sendMsg()">發送</button>
</div>
<div class="modal-bg" id="projModal" onclick="if(event.target===this)closeModal()">
  <div class="modal">
    <div class="modal-hd"><span>📂 所有專案管理</span><button class="p-btn" onclick="closeModal()">✕</button></div>
    <div class="modal-bd" id="projList"></div>
  </div>
</div>
"""
# === [PART 5/8] END ===

# === [PART 6/8] START ===
HTML_JS_1 = """<script>
let pin = localStorage.getItem("butler_pin") || prompt("請輸入專屬 PIN 密碼：");
if(pin) localStorage.setItem("butler_pin", pin);
let projects = {}, curId = "record", isSending = false;
let closedTabs = JSON.parse(localStorage.getItem("butler_closed_tabs") || "[]");

function getProj(id){ return Object.prototype.hasOwnProperty.call(projects, id) ? Reflect.get(projects, id) : null; }

function updateImgBadge(){
  let n = document.getElementById("imgs").files.length;
  let b = document.getElementById("imgBadge");
  b.innerText = n;
  b.style.display = n > 0 ? "inline-block" : "none";
}

function compressImage(file, maxDim = 1280, quality = 0.82){
  return new Promise((resolve) => {
    let reader = new FileReader();
    reader.onload = (e) => {
      let img = new Image();
      img.onload = () => {
        let w = img.width, h = img.height;
        if(w > maxDim || h > maxDim){
          if(w > h){ h = Math.round(h * maxDim / w); w = maxDim; }
          else { w = Math.round(w * maxDim / h); h = maxDim; }
        }
        let canvas = document.createElement("canvas");
        canvas.width = w; canvas.height = h;
        let ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);
        resolve(canvas.toDataURL("image/jpeg", quality));
      };
      img.onerror = () => resolve(e.target.result);
      img.src = e.target.result;
    };
    reader.readAsDataURL(file);
  });
}

async function handleCam(inp){
  if(!inp.files || !inp.files.length) return;
  let b64 = await compressImage(inp.files);
  inp.value = "";
  await sendPayload(document.getElementById("txt").value.trim(), [b64]);
}

async function loadAll(keepCur = false){
  try {
    let r = await fetch("/api/dash?pin=" + encodeURIComponent(pin || ""));
    if(r.status === 401){ localStorage.removeItem("butler_pin"); alert("PIN 錯誤"); location.reload(); return; }
    if(!r.ok) throw new Error("HTTP " + r.status);
    let d = await r.json();
    projects = d.projects || {};
    if(!keepCur || !getProj(curId)) curId = "record";
    renderTabs(); renderChat();
  } catch(e) {
    document.getElementById("chat").innerHTML = "";
    addMsg("⚠️ 載入失敗（" + e.message + "），請重新整理頁面再試。", "b");
  }
}

function renderTabs(){
  let box = document.getElementById("tabs"); box.innerHTML = "";
  let ordered = [];
  ["record", "advisor", "ocr"].forEach(fid => {
    let fp = getProj(fid);
    if(fp) ordered.push(fp);
  });
  Object.values(projects).forEach(p => {
    if(!["record", "advisor", "ocr"].includes(p.id) && !closedTabs.includes(p.id)){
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
  add.onclick = openProjectManager;
  box.appendChild(add);
}

function makeChip(label, onclickFn, extraClass){
  let btn = document.createElement("button");
  btn.className = "chip" + (extraClass ? " " + extraClass : "");
  btn.innerText = label;
  btn.onclick = onclickFn;
  return btn;
}

function renderChat(){
  let p = getProj(curId) || getProj("record"), c = document.getElementById("chat"), bar = document.getElementById("chips");
  if(!p) return;
  c.innerHTML = ""; bar.innerHTML = "";
  let welcome = "";
  if(p.id === "record") welcome = "👋 Record 模式：輸入飲食、消費、體重或「入庫 / 出庫」，支援預覽確認入表。";
  else if(p.id === "ocr") welcome = "🖼️ Image to Txt 極速模式：按 📸 即影或 🖼️ 選圖，自動高清提取純文字並可一鍵複製。";
  else if(p.id === "advisor") welcome = "💬 Consultant 主顧問（已啟用 Google 聯網搜尋 + 唯讀 Sheets 數據）：隨時發問！";
  else welcome = "💬 專案「" + p.name + "」" + (p.persona ? "（" + p.persona + "）" : "") + "（已啟用 Google 聯網搜尋）：隨時開始對話！";

  addMsg(welcome, "b");
  (p.msgs || []).forEach(m => addMsg(m.text, m.role));

  if(p.id === "record"){
    bar.appendChild(makeChip("✅ Confirm", () => quick("ok"), "ok"));
    bar.appendChild(makeChip("🗑️ Cancel", () => quick("取消"), ""));
    bar.appendChild(makeChip("📊 Daily Analysis", () => quick("蛋白質進度分析"), ""));
    bar.appendChild(makeChip("📦 Inventory", () => quick("仲有幾多存貨？"), ""));
  } else if(p.id === "ocr"){
    bar.appendChild(makeChip("📋 複製最新結果", copyLastBotMsg, "ok"));
    bar.appendChild(makeChip("🧹 清空畫面", () => { p.msgs = []; renderChat(); }, ""));
  } else if(p.id === "advisor"){
    bar.appendChild(makeChip("🥗 晚餐建議", () => quick("按我今日數據，晚餐食咩好？"), ""));
    bar.appendChild(makeChip("💰 理財分析", () => quick("幫我分析下今個月洗費狀況"), ""));
    bar.appendChild(makeChip("📝 總結重點", () => quick("總結我哋剛才傾嘅重點"), ""));
  } else {
    bar.appendChild(makeChip("📁 Close Project", closeCurrentProject, "danger"));
    bar.appendChild(makeChip("📝 總結重點", () => quick("總結我哋剛才傾嘅重點"), ""));
  }
}

function copyLastBotMsg(){
  let p = getProj(curId);
  if(!p || !p.msgs) return;
  let bots = p.msgs.filter(m => m.role === "b");
  if(!bots.length){ alert("目前沒有可複製的結果"); return; }
  let lastTxt = bots[bots.length - 1].text;
  navigator.clipboard.writeText(lastTxt).then(() => alert("✅ 已複製最新文字結果！")).catch(() => prompt("請手動複製：", lastTxt));
}
"""
# === [PART 6/8] END ===

# === [PART 7/8] START ===
HTML_JS_2 = """
function addMsg(t, cls){
  let c = document.getElementById("chat"), d = document.createElement("div");
  d.className = "msg " + cls; d.innerText = t; c.appendChild(d); c.scrollTop = c.scrollHeight;
  return d;
}

async function quick(cmd){ await sendPayload(cmd, []); }

async function sendMsg(){
  let inp = document.getElementById("txt"), fileInp = document.getElementById("imgs");
  let t = inp.value.trim(), files = Array.from(fileInp.files || []);
  if(!t && !files.length) return;
  let b64s = [];
  for(let f of files) b64s.push(await compressImage(f));
  fileInp.value = ""; updateImgBadge();
  await sendPayload(t, b64s);
}

async function sendPayload(t, b64s){
  if(isSending) return;
  let p = getProj(curId);
  if(!p) return;
  if(!t && !b64s.length) return;

  isSending = true;
  document.getElementById("sendBtn").disabled = true;
  document.getElementById("txt").value = "";

  let uShow = t || ("📷 [已傳送 " + b64s.length + " 張圖片]");
  addMsg(uShow, "u");
  p.msgs = p.msgs || [];
  p.msgs.push({role: "u", text: uShow});
  let waitBubble = addMsg("⏳ 處理中...", "b");

  try {
    let r = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, text: t, imgs: b64s, proj: {id: p.id, name: p.name, mode: p.mode, persona: p.persona}})
    });
    let d = await r.json();
    let rep = d.reply || "⚠️ 無回應";
    waitBubble.innerText = rep;
    p.msgs.push({role: "b", text: rep});
  } catch(e) {
    waitBubble.innerText = "⚠️ 網絡錯誤：" + e.message;
  } finally {
    isSending = false;
    document.getElementById("sendBtn").disabled = false;
    let c = document.getElementById("chat");
    c.scrollTop = c.scrollHeight;
  }
}

function closeCurrentProject(){
  let p = getProj(curId);
  if(!p || !confirm("要收起「" + p.name + "」分頁嗎？（所有雲端對話仍保留，隨時可在「➕ Project」重開）")) return;
  if(!closedTabs.includes(curId)) closedTabs.push(curId);
  localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
  curId = "record";
  renderTabs(); renderChat();
}

function closeModal(){ document.getElementById("projModal").style.display = "none"; }

function openProjectManager(){
  let list = document.getElementById("projList");
  list.innerHTML = "";
  let newBtn = document.createElement("button");
  newBtn.className = "new-btn";
  newBtn.innerText = "✨ 建立全新 Project";
  newBtn.onclick = createNewProject;
  list.appendChild(newBtn);

  let customProjs = Object.values(projects).filter(p => !["record", "advisor", "ocr"].includes(p.id));
  if(!customProjs.length){
    let empty = document.createElement("div");
    empty.style.cssText = "color:#94a3b8;font-size:13px;text-align:center;padding:16px 0";
    empty.innerText = "尚無自訂 Project，按上方按鈕即可建立！";
    list.appendChild(empty);
  } else {
    customProjs.forEach(p => {
      let isClosed = closedTabs.includes(p.id);
      let row = document.createElement("div");
      row.className = "p-item";

      let info = document.createElement("div");
      info.className = "p-info";
      info.innerHTML = `<div class="p-title">${isClosed ? "📁" : "🟢"} ${p.name}</div><div class="p-sub">${isClosed ? "已收起" : "開啟中"}・${(p.msgs || []).length} 則紀錄${p.persona ? "・" + p.persona : ""}</div>`;
      info.onclick = () => {
        closedTabs = closedTabs.filter(x => x !== p.id);
        localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
        curId = p.id;
        closeModal(); renderTabs(); renderChat();
      };

      let acts = document.createElement("div");
      acts.className = "p-acts";

      let renBtn = document.createElement("button");
      renBtn.className = "p-btn";
      renBtn.innerText = "✏️";
      renBtn.title = "改名";
      renBtn.onclick = () => renameProject(p);

      let delBtn = document.createElement("button");
      delBtn.className = "p-btn del";
      delBtn.innerText = "🗑️";
      delBtn.title = "徹底刪除";
      delBtn.onclick = () => deleteProject(p);

      acts.appendChild(renBtn);
      acts.appendChild(delBtn);
      row.appendChild(info);
      row.appendChild(acts);
      list.appendChild(row);
    });
  }
  document.getElementById("projModal").style.display = "flex";
}

async function createNewProject(){
  let name = prompt("請輸入新 Project 名稱（例如：爆旋陀螺）：");
  if(!name || !name.trim()) return;
  let persona = prompt("設定 AI 專屬角色或背景（可留空，例如：專業爆旋陀螺玩家）：") || "";
  let pid = "proj_" + Date.now();
  let newP = {id: pid, name: name.trim(), mode: "consultant", persona: persona.trim(), msgs: []};
  projects[pid] = newP;
  curId = pid;
  closeModal(); renderTabs(); renderChat();
  await fetch("/api/new_proj", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({pin: pin, proj: newP})
  });
}

async function renameProject(p){
  let newName = prompt("請輸入新的 Project 名稱：", p.name);
  if(!newName || !newName.trim() || newName.trim() === p.name) return;
  p.name = newName.trim();
  renderTabs();
  if(curId === p.id) renderChat();
  openProjectManager();
  await fetch("/api/rename_proj", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({pin: pin, id: p.id, name: p.name})
  });
}

async function deleteProject(p){
  if(!confirm("⚠️ 確定要徹底刪除「" + p.name + "」嗎？\\n此操作會永久刪除該專案及所有雲端對話紀錄，無法復原！")) return;
  delete projects[p.id];
  closedTabs = closedTabs.filter(x => x !== p.id);
  localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
  if(curId === p.id) curId = "record";
  renderTabs(); renderChat(); openProjectManager();
  await fetch("/api/delete_proj", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({pin: pin, id: p.id})
  });
}

loadAll(false);
</script></body></html>"""

HTML_APP = HTML_HEAD + HTML_JS_1 + HTML_JS_2
# === [PART 7/8] END ===

# === [PART 8/8] START ===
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

@app.route("/api/rename_proj", methods=["POST"])
def api_rename_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    rename_cloud_project(data.get("id", ""), data.get("name", ""))
    return jsonify({"ok": True})

@app.route("/api/delete_proj", methods=["POST"])
def api_delete_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    delete_cloud_project(data.get("id", ""))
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
# === [PART 8/8] END ===
