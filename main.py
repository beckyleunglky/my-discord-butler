# ==============================================================================
# 【Genie 個人助理系統 — 應用程式規格、雲端運維與 AI 協作總綱（貼於 main.py 頂部）】
# ==============================================================================
#
# 一、程式碼分段與防截斷規範
# ------------------------------------------------------------------------------
# 1. 長度控制：每次修改或輸出程式碼前必須檢查行數，凡超過 30-50 行必須按功能拆分為多段
#    （如 PART 4A/4B/4C/9、PART 5A/5A2/5A3/5B/5C/5D/9、PART 7A/7B/7C/7D/9），每段加上清晰起止標記
#    （# === [PART X/9] START/END ===）與一行中文功能備註。如需繼續往下拆則順排英文字母（A, B, C, D...），
#    中間插入才用數字（如 5A2、5A3）。
# 2. 完整輸出原則：每次修改任何分段，必須輸出該分段的 100% 完整獨立逐行版本供直接覆蓋，絕不省略行數。
# 3. 模組自足原則：跨分段使用的標準庫（如 timedelta）必須在該分段頂部獨立導入，避免依賴前置分段。
# 4. 全檔模組架構（無 PART 8）：
#    - PART 1/9                ：基礎設定、GAS_WEBAPP_URL 試算表轉接引擎（doGet/doPost）與 targets 目標讀取。
#    - PART 2A & 2B/9          ：零硬編碼動態模型抓取（過濾 image/preview/exp 等非文字模型）與智慧呼叫引擎。
#    - PART 3/9                ：雲端專案與 chat_logs 6 欄資料庫操作。
#    - PART 4A/4B/4C/9         ：Daily Analysis（獨立導入 timedelta、ISO UTC+8 日期轉換、體重/驗血動態目標）、
#                                新版 SDK 圖片封裝器（_b64_to_part）、To Txt 極速 OCR 與 Chat 聯網問答。
#    - PART 5A/5A2/5A3/5B/5C/5D/9：Record 庫存餘數與單位記憶計算（5欄）、零AI消耗快速查詢（Diet/Body/Expense/
#                                Skin/Inventory）、近30日五大分頁明細問答、to-do 4欄讀寫合併排序、
#                                買食材vs進食分流、不/唔/no預覽即時修改、多模態解析與預覽入表。
#    - PART 6/9                ：全平台自適應深色網頁結構（HTML_HEAD，100dvh 貼齊手機螢幕，底部三層配置：
#                                查詢列、相機/相冊/操作列、純文字輸入列，以及 To-Do 彈窗骨架與暖焦糖高亮樣式）。
#    - PART 7A/7B/7C/7D/9      ：前端單一完整閉合 <script> 引擎（HTML_JS_1，含跳秒計時、點擊氣泡靜音複製、
#                                Record 本地最後 10 條對話記憶、頂列精簡四掣及彈窗雙向 Tick/Untick 邏輯）。
#    - PART 9/9                ：Flask API 路由（/api/dash、/api/chat、/api/todos、/api/todo_add、/api/todo_toggle、
#                                /api/new_proj、/api/rename_proj、/api/delete_proj、/icon.png、/manifest.json）與啟動入口。
#
# 二、AI 模型與多模態效能紀律
# ------------------------------------------------------------------------------
# 1. 零硬編碼模型版本：必須保留 client.models.list() 動態過濾預覽、實驗、生圖及語音模型
#    （image/imagen/veo/tts/audio/live/customtools/preview/exp），優先選用最多 4 個正式版
#    Flash-Lite / Flash 對話模型，配置超時與自動降級重試，絕不寫死模型版本號。
# 2. 新版 SDK 圖片傳送規範：所有傳入 Gemini 的 Base64 圖片必須統一經由 _b64_to_part() 封裝為
#    types.Part.from_bytes(data=..., mime_type="image/jpeg")，嚴禁直接傳入原始字典。
#
# 三、四大功能模組與 Google Sheets 數據分流規則
# ------------------------------------------------------------------------------
# 1. 📝 Record 模式（每次進入預設停留在 Record 頁）：
#    - 支援文字及食物/收據/體脂磅/護膚/皮膚特寫圖片解析，先顯示預覽確認卡片（✅ Confirm / 🗑️ Cancel）再正式入表。
#    - 買食材 vs 進食嚴格區分：凡帶有價格（$）、數量、付款方式、[accounting]、超市或收據字眼的買食材紀錄，
#      只進 accounting，絕不自動塞入 intake；僅當明確提及進食（吃了/飲了/早午晚餐）或純餐點無價格時才進 intake。
#    - 預覽即時修改：在待確認預覽狀態下（PENDING_RECORDS），支援帶「不 / 唔 / no / 改 / 刪 / 除 / 走」等字眼的
#      自然語言指令（如「不用入intake」、「no intake」），直接基於上一張預覽 JSON 刪改後重新預覽確認。
#    - 預覽與寫入直接顯示五大實際分頁名稱：intake、accounting、medical record、skin care、Inventory。
#    - 零 AI 消耗五大快捷查詢（查詢列固定順序）：
#      • 🥗 Diet     ：今日四行營養攝取進度與動態目標缺口（ISO UTC+8 轉換 + 體重/血紅素動態調整）。
#      • 🩺 Body     ：medical record 最新日期的所有身體測量/驗血指標紀錄。
#      • 💸 Expense  ：accounting 當月總開支，分別按「每個分類」及「每個付款方式」加總。
#      • ✨ Skin     ：skin care 最近 7 日護膚品/美容儀使用紀錄 ＋ 最後 2 次膚況摘要紀錄。
#      • 📦 Inventory：各物品最新存貨餘數（自動帶出單位如盒/粒/支）。
#    - 近 30 日 record 自然語言查詢：凡輸入純問句且無可入表項目時，自動讀取五大分頁最近 30 日明細
#      進行精準統計問答（不寫入 chat_logs）。
#    - 營養估算：凡實際進食食物或飲品必須根據香港常見份量主動合理估算蛋白質（g）、鐵質（mg）、水量（ml）
#      與卡路里（kcal），不可全填 0；純喝水僅記 intake。
#    - 出入庫與單位規則：Inventory（嚴格 5 欄：[日期, 項目, 出入庫數量, 單位, 剩餘]）僅在明確提及
#      「入庫」（正數）或「出庫」（負數）時才觸發；支援包裝乘法自動換算（如「30粒x10」→ +300粒），
#      後續未指定單位時自動沿用該物品歷史單位。
#    - 對話紀錄絕不寫入 chat_logs，前端透過 localStorage["butler_record_recent"] 本地記憶並還原最近 10 條對話。
# 2. 📌 To-Do 隨手時間軸清單（Google Sheets `to-do` 分頁，嚴格 4 欄）：
#    - 欄位：[執行時間(YYYY-MM-DD HH:MM), 事項內容, 狀態(todo/done), 建立時間]
#    - 忠實照錄與防 503 保底：嚴格忠實記錄用戶明確寫出的事項，絕不自行腦補延伸未提及的步驟；
#      若遇 Gemini 503 高負載或超時，自動降級使用本地香港日曆補齊今日日期與星期秒存，確保零失敗彈窗。
#    - 精準日曆對照與視覺高亮：後端直接生成未來 7 日精準日曆對照表（杜絕星期算錯），統一格式化為兩位數日期
#      「XX號 星期幾 事項」（如「03號 星期四 買洗頭水」），前端以固定 96px 等寬欄位垂直對齊；
#      今日未完成事項自動套用暖焦糖深棕底（#2a1808）＋琥珀金邊框（#d97706）＋亮奶油金日期（#fde68a）高亮。
#    - 永久狀態保存（Append-Only 合併）：每次 Tick / Untick 透過 append 追加最新狀態列，讀取時以
#      同一事項（due|task）最後一筆狀態為準，免改 GAS 即可跨重整永久保存；徹底過濾標題列並設上限最多 30 條。
#    - 互動操作：頂列第四位「📌 To-Do」打開彈窗（標題動態顯示「📌 To-Do YYYY-M-D」），內建極簡「To do...」
#      輸入框與「➕ 新增」掣；每項支援雙向點擊切換 Tick（⬜ → ✅ done）與 Untick（✅ → ⬜ todo）。
# 3. 🖼️ To Txt（ocr）模式：
#    - 純過渡極速辨識通道（支援無彈窗靜音 📋 Copy 與清空畫面），對話與圖片絕不寫入 chat_logs，
#      且在讀取雲端專案與專案管理彈窗時自動過濾隱藏。
# 4. 💬 Chat 與自訂 Project：
#    - 啟用 Google 聯網搜尋（Chat 額外唯讀參考 intake 與 accounting 數據），對話紀錄按 6 欄格式存入 chat_logs。
#    - Chat 頁面不設預設主題快捷按鈕，保持純淨對話空間；自訂 Project 保留 Close / Clear / 總結按鈕。
#
# 四、前端 UI/UX 保留項目
# ------------------------------------------------------------------------------
# 1. 手機螢幕嚴格適配：採用 height: 100dvh; position: fixed; inset: 0 貼齊手機實際可視高度，上下導航列與
#    輸入列固定不隨對話捲動消失（env(safe-area-inset-bottom) 安全間距），並適配 Tablet / Desktop。
# 2. 頂部雙列導航：第一行滿版顯示精簡四掣（📝 Record、💬 Chat、🖼️ To Txt、📌 To-Do），確保手機窄屏完美適配；
#    第二行配置 ➕ Project 管理彈窗（新建、改名、刪除）＋ 自訂 Project（配 Close 暫時收起與 Clear 徹底刪除雙掣）。
# 3. 底部三層順手排版：
#    - 查詢列（僅 Record 顯示）：🥗 Diet、🩺 Body、💸 Expense、✨ Skin、📦 Inventory。
#    - 操作與媒體列（緊貼輸入框上方）：📸（直接影相）、🖼️（相冊多選）、📋 Copy（無彈窗靜音複製最新回覆，
#      按鈕短暫變「✅ 已複製！」）及分頁專屬動作按鈕（如 ✅ Confirm、🗑️ Cancel）。
#    - 純文字輸入列（最底行）：輸入框與發送掣，保留最大打字空間。
# 4. 氣泡互動與時間戳：訊息氣泡右下角顯示本地 HH:MM 時間戳，輕點任何氣泡即可無彈窗靜音複製內容（時間戳短暫變
#    「✅ 已複製」，反白選字時不誤觸）；前端圖片自動壓縮上傳；初始連線與發送請求配置即時跳秒計時（0s, 1s...）
#    及 55 秒 AbortController 超時保護。
# 5. PWA 桌面圖示（/icon.png）：奶油暖米白底（#FFFBEB）配暖琥珀焦糖金閃亮五角星（#D97706），支援全螢幕獨立視窗開啟。
#
# 五、Render 部署與 Google Apps Script（GAS）運維設定（Ops Record）
# ------------------------------------------------------------------------------
# 1. 託管平台：Render Web Service（Python 3，啟動指令 python main.py，監聽 PORT 預設 10000，綁定 0.0.0.0）。
#    依賴套件（requirements.txt）：flask, google-genai, requests, pytz。
#    免費版閒置約 15 分鐘會休眠，冷啟動喚醒需約 20-50 秒（建議搭配 UptimeRobot 每 5 分鐘 Ping 根目錄 / 保持清醒）。
# 2. 必填環境變數（Render -> Environment Variables）：
#    - GEMINI_API_KEY   ：Google Gemini API 金鑰
#    - GAS_WEBAPP_URL   ：Google Apps Script 部署為「網頁應用程式」的執行網址（權限：所有人 Anyone）
#    - APP_PIN          ：網頁登入驗證密碼（預設 1110，前端記憶於 localStorage["butler_pin"]）
#    - TARGET_PROTEIN / TARGET_IRON / TARGET_WATER / TARGET_KCAL：每日預設營養目標（100 / 18 / 2000 / 1600）
# 3. GAS 接口協議（Asia/Hong_Kong 時區）：
#    - doGet(e) ：接收 ?sheet=<分頁名>，回傳 {"values": [[...], ...]}
#    - doPost(e)：接收 JSON 執行 append（rows）、update（row_index, row）、delete（row_index）
# 4. Google Sheets 分頁欄位標準：
#    - intake         ：[日期, 時間, 項目, 份量, 蛋白質(g), 鐵質(mg), 熱量(kcal)]
#    - accounting     ：[日期, 類別(食/衣/住/行/娛樂/醫療/其他), 項目, 數量, 單價, 總計, 付款方式]
#    - medical record ：[日期, 類別(Body Measurement/Vital Signs/Lab Result), 指標名稱, 帶單位數值]
#    - skin care      ：[日期, 時段(早/晚), 護膚品/面膜, 美容儀及模式, 皮膚狀況摘要]
#    - Inventory      ：[日期, 項目, 出入庫數量(+/-), 單位, 剩餘]
#    - to-do          ：[執行時間(YYYY-MM-DD HH:MM), 事項內容, 狀態(todo/done), 建立時間]
#    - chat_logs      ：[ProjectID, Project名, 人設指令, 角色(u/b/sys), 內容, 時間]
#    - targets（選填）：[指標關鍵字(protein/iron/water/kcal), 目標數值]
# ==============================================================================







# === [PART 1/9] START ===
# 【功能備註】基礎設定與 GAS_WEBAPP_URL 試算表轉接引擎（100%對齊Apps Script的doGet與doPost接口格式）
import os
import re
import json
import base64
from datetime import datetime
import pytz
import requests
from google import genai
from google.genai import types
from flask import Flask, request, jsonify

app = Flask(__name__)

def safe_float(val, default=0.0):
    if val is None:
        return default
    s = re.sub(r"[^0-9.\-]", "", str(val).strip())
    if not s or s in ("-", ".", "-."):
        return default
    try:
        return float(s)
    except Exception:
        return default

def _gas_url():
    url = os.environ.get("GAS_WEBAPP_URL", "").strip()
    if not url:
        raise RuntimeError("Missing GAS_WEBAPP_URL")
    return url

def _gas_get(sheet_name):
    r = requests.get(_gas_url(), params={"sheet": sheet_name}, timeout=25)
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        return None
    return d.get("values") or []

def _gas_post(payload):
    r = requests.post(_gas_url(), json=payload, timeout=25)
    r.raise_for_status()
    return r.json()

class GasWorksheet:
    def __init__(self, title, rows=None):
        self.title = title
        self._rows = rows

    def get_all_values(self):
        if self._rows is not None:
            return self._rows
        vals = _gas_get(self.title)
        self._rows = vals if vals is not None else []
        return self._rows

    def append_row(self, row, value_input_option="USER_ENTERED"):
        _gas_post({"action": "append", "sheet": self.title, "rows": [row]})
        if self._rows is not None:
            self._rows.append(row)

    def update_cell(self, r_idx, c_idx, val):
        rows = self.get_all_values()
        if len(rows) >= r_idx:
            target_row = list(rows[r_idx - 1])
            while len(target_row) < c_idx:
                target_row.append("")
            target_row[c_idx - 1] = val
            _gas_post({"action": "update", "sheet": self.title, "row_index": r_idx, "row": target_row})
            rows[r_idx - 1] = target_row

    def delete_rows(self, r_idx):
        _gas_post({"action": "delete", "sheet": self.title, "row_index": r_idx})
        if self._rows is not None and len(self._rows) >= r_idx:
            self._rows.pop(r_idx - 1)

class GasSpreadsheet:
    def __init__(self):
        self._sheets = {}

    def get_or_init(self, name):
        key = name.strip().lower()
        if key not in self._sheets:
            vals = _gas_get(name)
            if vals is None:
                return None
            self._sheets[key] = GasWorksheet(name, vals)
        return self._sheets[key]

    def add_worksheet(self, title, rows=1000, cols=8):
        ws = GasWorksheet(title, [])
        self._sheets[title.strip().lower()] = ws
        return ws

def get_sheet():
    return GasSpreadsheet()

def get_ws_ci(sh, name):
    return sh.get_or_init(name)

def get_daily_targets(sh):
    p_tgt = safe_float(os.environ.get("TARGET_PROTEIN", 100), 100.0)
    fe_tgt = safe_float(os.environ.get("TARGET_IRON", 18), 18.0)
    w_tgt = safe_float(os.environ.get("TARGET_WATER", 2000), 2000.0)
    kcal_tgt = safe_float(os.environ.get("TARGET_KCAL", 1600), 1600.0)
    ws = get_ws_ci(sh, "targets")
    if ws:
        for r in ws.get_all_values():
            if len(r) < 2:
                continue
            k, v = str(r).lower(), safe_float(r, 0)
            if v <= 0:
                continue
            if "protein" in k or "蛋白" in k:
                p_tgt = v
            elif "iron" in k or "鐵" in k:
                fe_tgt = v
            elif "water" in k or "水" in k:
                w_tgt = v
            elif "kcal" in k or "cal" in k or "熱量" in k or "卡" in k:
                kcal_tgt = v
    return p_tgt, fe_tgt, w_tgt, kcal_tgt
# === [PART 1/9] END ===




# === [PART 2A/9] START ===
# 【功能備註】實時查詢可用模型清單（A段：動態過濾image/preview/exp生圖及實驗模型、優先正式版Flash對話模型）
_CACHED_MODELS = []

def _get_client():
    k = os.environ.get("_".join(["GEMINI", "API", "KEY"]), "").strip()
    if not k:
        raise RuntimeError("Missing API Key")
    return genai.Client(api_key=k, http_options={"timeout": 20000})

def get_model_candidates():
    global _CACHED_MODELS
    if _CACHED_MODELS:
        return _CACHED_MODELS
    client = _get_client()
    lite_flash, std_flash, backup = [], [], []
    bad_kw = ("embedding", "imagen", "image", "veo", "tts", "audio", "live", "customtools", "robotics", "computer", "thinking", "deep-research", "preview", "exp", "lite-001")
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if "generateContent" not in actions:
            continue
        name = (getattr(m, "name", "") or "").replace("models/", "")
        low = name.lower()
        if "gemini" not in low or any(x in low for x in bad_kw):
            continue
        if "flash-lite" in low:
            lite_flash.append(name)
        elif "flash" in low:
            std_flash.append(name)
        else:
            backup.append(name)
    lite_flash.sort(reverse=True)
    std_flash.sort(reverse=True)
    backup.sort(reverse=True)
    _CACHED_MODELS = (lite_flash + std_flash + backup)[:4]
    return _CACHED_MODELS
# === [PART 2A/9] END ===




# === [PART 2B/9] START ===
# 【功能備註】智慧模型呼叫引擎（B段：單次極速呼叫、自動降級重試、支援JSON輸出與聯網搜尋，消除重複超時疊加）
def call_gemini_smart(parts, use_search=False, json_mode=False):
    client = _get_client()
    last_err = None
    for m_name in get_model_candidates():
        try:
            kw = {}
            if json_mode:
                kw["response_mime_type"] = "application/json"
            if use_search and not json_mode:
                kw["tools"] = [{"_".join(["google", "search"]): {}}]
            cfg = types.GenerateContentConfig(**kw) if kw else None
            resp = client.models.generate_content(model=m_name, contents=parts, config=cfg)
            if resp and resp.text:
                return resp.text
        except Exception as e:
            last_err = e
            if use_search and not json_mode:
                try:
                    resp2 = client.models.generate_content(model=m_name, contents=parts)
                    if resp2 and resp2.text:
                        return resp2.text
                except Exception as e2:
                    last_err = e2
            continue
    raise RuntimeError(f"呼叫失敗：{last_err}")
# === [PART 2B/9] END ===





# === [PART 3/9] START ===
# 【功能備註】雲端專案與對話資料庫（安全欄位取值、不靜默吞錯、Record與OCR過渡模式均不寫入chat_logs）
def col_val(row, idx):
    return str(row[idx]).strip() if len(row) > idx else ""

def get_chat_ws(sh):
    ws = get_ws_ci(sh, "chat_logs")
    if not ws:
        ws = sh.add_worksheet(title="chat_logs", rows=2000, cols=6)
        ws.append_row(["ProjectID", "Project名", "人設指令", "角色", "內容", "時間"], value_input_option="USER_ENTERED")
    return ws

def save_chat_turn(pid, pname, persona, role, text, ts_str):
    if not pid or pid in ("record", "ocr") or pname == "Image to Txt":
        return True
    sh = get_sheet()
    ws = get_chat_ws(sh)
    ws.append_row([pid, pname, persona, role, text, ts_str], value_input_option="USER_ENTERED")
    return True

def load_cloud_projects():
    projs = {
        "record": {"id": "record", "name": "📝 Record", "mode": "record", "persona": "", "msgs": []},
        "advisor": {"id": "advisor", "name": "💬 Consultant", "mode": "consultant", "persona": "", "msgs": []},
        "ocr": {"id": "ocr", "name": "🖼️ Image to Txt", "mode": "ocr", "persona": "", "msgs": []}
    }
    sh = get_sheet()
    ws = get_chat_ws(sh)
    rows = ws.get_all_values()
    for r in rows[1:]:
        pid = col_val(r, 0)
        pname = col_val(r, 1) or pid
        persona = col_val(r, 2)
        role = col_val(r, 3)
        msg_txt = col_val(r, 4)
        if not pid or pid in ("record", "ocr") or pname == "Image to Txt":
            continue
        if pid not in projs:
            projs[pid] = {"id": pid, "name": pname, "mode": "consultant", "persona": persona, "msgs": []}
        else:
            if pname and pid != "advisor":
                projs[pid]["name"] = pname
            if persona:
                projs[pid]["persona"] = persona
        if msg_txt and msg_txt not in ("created", "已建立專案") and role in ("u", "b"):
            projs[pid]["msgs"].append({"role": role, "text": msg_txt})
    for pid in projs:
        projs[pid]["msgs"] = projs[pid]["msgs"][-30:]
    return projs

def rename_cloud_project(pid, new_name):
    if not pid or not new_name or pid in ("record", "advisor", "ocr"):
        return
    sh = get_sheet()
    ws = get_chat_ws(sh)
    rows = ws.get_all_values()
    for idx, r in enumerate(rows[1:], start=2):
        if col_val(r, 0) == pid:
            ws.update_cell(idx, 2, new_name)

def delete_cloud_project(pid):
    if not pid or pid in ("record", "advisor", "ocr"):
        return
    sh = get_sheet()
    ws = get_chat_ws(sh)
    rows = ws.get_all_values()
    to_del = [idx for idx, r in enumerate(rows[1:], start=2) if col_val(r, 0) == pid]
    for idx in reversed(to_del):
        ws.delete_rows(idx)

def build_sheets_context(sh):
    lines = []
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    today_str = hk_now.strftime("%Y-%m-%d")
    month_str = hk_now.strftime("%Y-%m")
    ws_in = get_ws_ci(sh, "intake")
    if ws_in:
        today_items = [f"{col_val(r, 2)}({col_val(r, 6)}kcal)" for r in ws_in.get_all_values()[1:] if today_str in col_val(r, 0)]
        if today_items:
            lines.append("今日飲食：" + "、".join(today_items))
    ws_ac = get_ws_ci(sh, "accounting")
    if ws_ac:
        m_total = sum(safe_float(col_val(r, 3)) for r in ws_ac.get_all_values()[1:] if month_str in col_val(r, 0))
        lines.append(f"本月累計消費：${m_total:g}")
    return "\n".join(lines)
# === [PART 3/9] END ===

# === [PART 4A/9] START ===
# 【功能備註】Daily Analysis 日期UTC+8標準化與體重/驗血動態目標計算
from datetime import timedelta

def _norm_d_str(val):
    s = str(val).strip()
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", s)
    if m_iso:
        dt = datetime.strptime(f"{m_iso.group(1)} {m_iso.group(2)}", "%Y-%m-%d %H:%M:%S") + timedelta(hours=8)
        return dt.strftime("%Y-%m-%d")
    m1 = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m1:
        return f"{m1.group(1)}-{int(m1.group(2)):02d}-{int(m1.group(3)):02d}"
    return s

def _calc_smart_targets(sh):
    t_p, t_fe, t_w, t_kcal = get_daily_targets(sh)
    ws_med = get_ws_ci(sh, "medical record")
    if not ws_med:
        return t_p, t_fe, t_w, t_kcal
    weight, low_hb = None, False
    for r in reversed(ws_med.get_all_values()[1:]):
        if len(r) < 4:
            continue
        item_low = col_val(r, 2).lower()
        val_num = safe_float(col_val(r, 3))
        if weight is None and item_low in ("體重", "weight", "體重(kg)", "body weight") and 30.0 <= val_num <= 250.0:
            weight = val_num
        if any(k in item_low for k in ("haemoglobin", "hemoglobin", "血紅素", "血色素", "hb")) and 0 < val_num < 11.7:
            low_hb = True
    if weight:
        t_p, t_kcal = round(weight * 1.6, 1), round(weight * 28.0, 0)
    if low_hb:
        t_fe = 20.0
    return t_p, t_fe, t_w, t_kcal
# === [PART 4A/9] END ===


# === [PART 4B/9] START ===
# 【功能備註】今日四行攝取進度統計與新版SDK圖片Part封裝器
def _b64_to_part(img_b64):
    raw_b64 = img_b64.split(",", 1)[1] if "," in img_b64 else img_b64
    return types.Part.from_bytes(data=base64.b64decode(raw_b64), mime_type="image/jpeg")

def handle_daily_analysis(sh):
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    today_str = hk_now.strftime("%Y-%m-%d")
    ws = get_ws_ci(sh, "intake")
    p_tot = fe_tot = w_tot = kcal_tot = 0.0
    if ws:
        for r in ws.get_all_values()[1:]:
            if not r or _norm_d_str(col_val(r, 0)) != today_str:
                continue
            p_tot += safe_float(col_val(r, 4))
            fe_tot += safe_float(col_val(r, 5))
            kcal_tot += safe_float(col_val(r, 6))
            portion_str = col_val(r, 3).lower()
            if "ml" in portion_str or "水" in col_val(r, 2):
                w_tot += safe_float(portion_str)

    t_p, t_fe, t_w, t_kcal = _calc_smart_targets(sh)
    def fmt_line(name, cur, tgt, unit):
        diff = round(tgt - cur, 1)
        diff_s = f"{diff:g}{unit}" if diff > 0 else f"0{unit}（已達標 ✅）"
        return f"{name}: {cur:g}/{tgt:g}{unit}, 欠{diff_s}"

    return (
        f"📊 今日攝取進度（{today_str}）：\n"
        + fmt_line("蛋白質", round(p_tot, 1), t_p, "g") + "\n"
        + fmt_line("鐵質", round(fe_tot, 1), t_fe, "mg") + "\n"
        + fmt_line("水量", round(w_tot, 0), t_w, "ml") + "\n"
        + fmt_line("熱量", round(kcal_tot, 0), t_kcal, "kcal")
    )
# === [PART 4B/9] END ===



# === [PART 4C/9] START ===
# 【功能備註】Image to Txt 極速OCR與 Consultant 聯網問答（採用_b64_to_part標準圖片封裝）
def handle_ocr_mode(text, imgs, ts_str):
    if not imgs:
        return "請先拍攝或選擇包含文字的圖片，我會立即為你準確提取文字。"

    prompt = (
        "你是一個高精度 OCR 文字提取引擎。請極速、100% 準確地提取圖片中的所有文字（保留原本的繁體中文/英文/數字、換行與段落結構）。"
        "絕對不要加任何開場白、解釋、總結或 Markdown 框線，直接輸出純文字結果即可。"
    )
    if text and text.strip() and text.strip() != "提取文字":
        prompt += f"\n補充要求：{text.strip()}"

    parts = [prompt] + [_b64_to_part(img_b64) for img_b64 in imgs]
    return call_gemini_smart(parts, use_search=False, json_mode=False).strip()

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

    parts = [f"{sys_msg}\n\n用戶最新訊息：{text}"] + [_b64_to_part(img_b64) for img_b64 in imgs]
    rep = call_gemini_smart(parts, use_search=True, json_mode=False).strip()
    save_chat_turn(pid, pname, persona, "b", rep, ts_str)
    return rep
# === [PART 4C/9] END ===


# === [PART 5A/9] START ===
# 【功能備註】Record 庫存查詢與五大分頁寫入引擎（A段：Inventory 5欄[日期,項目,出入庫數量,單位,剩餘]與正式寫入Google Sheets）
PENDING_RECORDS = {}

def get_inventory_info(sh):
    ws = get_ws_ci(sh, "Inventory")
    if not ws:
        return {}, {}
    rows = ws.get_all_values()
    balances, units = {}, {}
    for r in rows[1:]:
        if len(r) < 3:
            continue
        item = col_val(r, 1)
        if not item:
            continue
        qty = safe_float(col_val(r, 2))
        u = col_val(r, 3) if len(r) >= 5 else ""
        if u:
            units[item] = u
        balances[item] = round(balances.get(item, 0.0) + qty, 2)
    return balances, units

def get_inventory_balances(sh):
    balances, _ = get_inventory_info(sh)
    return balances

def handle_inventory_query(sh):
    balances, units = get_inventory_info(sh)
    if not balances:
        return "📦 目前 Inventory 尚無任何出入庫紀錄。"
    lines = ["📦 目前最新存貨餘數："]
    for item, rem in balances.items():
        u = units.get(item, "")
        lines.append(f"• {item}：{rem:g}{u}")
    return "\n".join(lines)

def commit_pending_to_sheets(sh, data, hk_now):
    date_str = hk_now.strftime("%Y-%m-%d")
    time_str = hk_now.strftime("%H:%M")
    default_period = "晚" if hk_now.hour >= 17 else "早"
    saved_notes = []

    intakes = data.get("intake") or []
    if intakes:
        ws = get_ws_ci(sh, "intake") or sh.add_worksheet(title="intake", rows=1000, cols=7)
        for it in intakes:
            p_val = safe_float(it.get("protein", 0))
            fe_val = safe_float(it.get("iron", 0))
            kcal_val = safe_float(it.get("kcal", 0))
            portion = str(it.get("portion", "")).strip()
            if not portion and safe_float(it.get("water", 0)) > 0:
                portion = f"{safe_float(it.get('water', 0)):g}ml"
            ws.append_row([
                date_str, time_str, it.get("item", ""), portion,
                f"{p_val:g}g", f"{fe_val:g}mg", f"{kcal_val:g}kcal"
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"intake {len(intakes)} 筆")

    expenses = data.get("accounting") or []
    if expenses:
        ws = get_ws_ci(sh, "accounting") or sh.add_worksheet(title="accounting", rows=1000, cols=7)
        for ex in expenses:
            qty = safe_float(ex.get("qty", 1), 1.0)
            if qty <= 0:
                qty = 1.0
            unit_p = safe_float(ex.get("unit_price", 0))
            tot_p = safe_float(ex.get("total", 0))
            if tot_p <= 0 and unit_p > 0:
                tot_p = round(qty * unit_p, 2)
            elif unit_p <= 0 and tot_p > 0:
                unit_p = round(tot_p / qty, 2)
            ws.append_row([
                date_str, ex.get("category", "其他"), ex.get("item", ""),
                qty, unit_p, tot_p, ex.get("payment", "")
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"accounting {len(expenses)} 筆")

    meds = data.get("medical") or []
    if meds:
        ws = get_ws_ci(sh, "medical record") or sh.add_worksheet(title="medical record", rows=1000, cols=4)
        for m in meds:
            ws.append_row([
                date_str, m.get("category", "Body Measurement"),
                m.get("item", ""), str(m.get("value", "")).strip()
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"medical record {len(meds)} 筆")

    skincares = data.get("skincare") or []
    if skincares:
        ws = get_ws_ci(sh, "skin care") or sh.add_worksheet(title="skin care", rows=1000, cols=5)
        for sc in skincares:
            period = str(sc.get("period", "")).strip() or default_period
            ws.append_row([
                date_str, period, str(sc.get("products", "")).strip(),
                str(sc.get("device_mode", "")).strip(), str(sc.get("condition", "")).strip()
            ], value_input_option="USER_ENTERED")
        saved_notes.append(f"skin care {len(skincares)} 筆")

    inv_moves = data.get("inventory") or []
    if inv_moves:
        ws = get_ws_ci(sh, "Inventory")
        if not ws:
            ws = sh.add_worksheet(title="Inventory", rows=1000, cols=5)
            ws.append_row(["日期", "項目", "出入庫數量", "單位", "剩餘"], value_input_option="USER_ENTERED")
        elif not ws.get_all_values():
            ws.append_row(["日期", "項目", "出入庫數量", "單位", "剩餘"], value_input_option="USER_ENTERED")

        cur_bal, cur_units = get_inventory_info(sh)
        for mv in inv_moves:
            item_name = str(mv.get("item", "")).strip()
            delta = safe_float(mv.get("delta", 0))
            if not item_name or delta == 0:
                continue
            u = str(mv.get("unit", "")).strip() or cur_units.get(item_name, "")
            if u:
                cur_units[item_name] = u
            new_rem = round(cur_bal.get(item_name, 0.0) + delta, 2)
            cur_bal[item_name] = new_rem
            ws.append_row([date_str, item_name, delta, u, new_rem], value_input_option="USER_ENTERED")
        saved_notes.append(f"Inventory {len(inv_moves)} 筆")

    return "、".join(saved_notes) if saved_notes else "0 筆有效資料"
# === [PART 5A/9] END ===



# === [PART 5A2/9] START ===
# 【功能備註】Record 零AI消耗三大快速查詢（Body/Expense/Skin）與近30日五大分頁明細讀取器
from datetime import timedelta

def handle_body_query(sh):
    ws = get_ws_ci(sh, "medical record")
    if not ws:
        return "🩺 目前 medical record 尚無紀錄。"
    valid = []
    for r in ws.get_all_values()[1:]:
        if len(r) < 4:
            continue
        d_s = _norm_d_str(col_val(r, 0))
        if d_s:
            valid.append((d_s, col_val(r, 1), col_val(r, 2), col_val(r, 3)))
    if not valid:
        return "🩺 目前 medical record 尚無有效紀錄。"
    latest_d = max(x[0] for x in valid)
    lines = [f"🩺 最新身體紀錄（{latest_d}）："]
    for d_s, cat, item, val in valid:
        if d_s == latest_d:
            lines.append(f"• [{cat}] {item}：{val}")
    return "\n".join(lines)

def handle_expense_query(sh, hk_now):
    ws = get_ws_ci(sh, "accounting")
    ym = hk_now.strftime("%Y-%m")
    if not ws:
        return f"💸 目前 accounting 尚無 {ym} 的消費紀錄。"
    cat_sum, pay_sum, total_all = {}, {}, 0.0
    for r in ws.get_all_values()[1:]:
        if len(r) < 6:
            continue
        d_s = _norm_d_str(col_val(r, 0))
        if not d_s.startswith(ym):
            continue
        cat = col_val(r, 1) or "其他"
        amt = safe_float(col_val(r, 5))
        pay = col_val(r, 6) or "未填寫"
        total_all = round(total_all + amt, 2)
        cat_sum[cat] = round(cat_sum.get(cat, 0.0) + amt, 2)
        pay_sum[pay] = round(pay_sum.get(pay, 0.0) + amt, 2)
    if total_all == 0 and not cat_sum:
        return f"💸 本月（{ym}）暫無消費紀錄。"
    lines = [f"💸 本月開支總結（{ym}｜合共 ${total_all:g}）：", "【按分類】"]
    for k, v in sorted(cat_sum.items(), key=lambda x: -x[1]):
        lines.append(f"• {k}：${v:g}")
    lines.append("【按付款方式】")
    for k, v in sorted(pay_sum.items(), key=lambda x: -x[1]):
        lines.append(f"• {k}：${v:g}")
    return "\n".join(lines)

def handle_skin_query(sh, hk_now):
    ws = get_ws_ci(sh, "skin care")
    if not ws:
        return "✨ 目前 skin care 尚無紀錄。"
    cutoff = (hk_now - timedelta(days=6)).strftime("%Y-%m-%d")
    recent_use, cond_list = [], []
    for r in ws.get_all_values()[1:]:
        if len(r) < 2:
            continue
        d_s = _norm_d_str(col_val(r, 0))
        per = col_val(r, 1)
        prod = col_val(r, 2)
        dev = col_val(r, 3)
        cond = col_val(r, 4)
        if d_s >= cutoff and (prod or dev):
            parts = [x for x in (prod, f"儀器:{dev}" if dev else "") if x]
            recent_use.append(f"• {d_s}（{per}）：{' | '.join(parts)}")
        if cond:
            cond_list.append(f"• {d_s}（{per}）：{cond}")
    lines = ["✨ 最近 7 日護膚使用紀錄："]
    lines.extend(recent_use if recent_use else ["• （近 7 日暫無產品或美容儀紀錄）"])
    lines.append("\n🔍 最後 2 次膚況紀錄：")
    lines.extend(cond_list[-2:] if cond_list else ["• （暫無膚況摘要紀錄）"])
    return "\n".join(lines)

def get_recent_30d_records(sh, hk_now):
    cutoff = (hk_now - timedelta(days=30)).strftime("%Y-%m-%d")
    out = []
    sheets_cfg = [
        ("intake", "飲食攝取(日期|時間|項目|份量|蛋白|鐵|熱量)"),
        ("accounting", "消費帳目(日期|類別|項目|數量|單價|總計|付款)"),
        ("medical record", "身體醫療(日期|類別|指標|數值)"),
        ("skin care", "護膚紀錄(日期|時段|產品|儀器|膚況)"),
        ("Inventory", "存貨異動(日期|項目|數量|剩餘)")
    ]
    for sname, label in sheets_cfg:
        ws = get_ws_ci(sh, sname)
        if not ws:
            continue
        rows = []
        for r in ws.get_all_values()[1:]:
            if not r:
                continue
            d_s = _norm_d_str(col_val(r, 0))
            if d_s >= cutoff:
                vals = [d_s] + [col_val(r, i) for i in range(1, len(r))]
                rows.append(" | ".join(vals))
        if rows:
            out.append(f"【{label}】\n" + "\n".join(rows[-60:]))
    return "\n\n".join(out) if out else "（最近 30 日暫無紀錄）"
# === [PART 5A2/9] END ===




# === [PART 5A3/9] START ===
# 【功能備註】Genie TO-DO 4欄讀寫、Append-Only狀態合併、標題過濾與上限30條排序引擎
def _norm_todo_dt(val):
    s = str(val or "").strip()
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})", s)
    if m_iso:
        dt = datetime.strptime(f"{m_iso.group(1)} {m_iso.group(2)}", "%Y-%m-%d %H:%M:%S") + timedelta(hours=8)
        return dt.strftime("%Y-%m-%d %H:%M")
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\s+(\d{1,2}):(\d{1,2}))?", s)
    if m:
        hh = int(m.group(4)) if m.group(4) else 23
        mm = int(m.group(5)) if m.group(5) else 59
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d} {hh:02d}:{mm:02d}"
    return s

def get_genie_todos(sh):
    ws = get_ws_ci(sh, "to-do")
    if not ws:
        return []
    latest_map = {}
    for idx, r in enumerate(ws.get_all_values(), start=1):
        if not isinstance(r, list) or len(r) < 2:
            continue
        c0, task_txt = col_val(r, 0), col_val(r, 1)
        if c0.startswith("執行時間") or task_txt.startswith("事項內容") or not task_txt:
            continue
        status = col_val(r, 2).lower() or "todo"
        dt_s = _norm_todo_dt(c0)
        created_s = col_val(r, 3)
        key = f"{dt_s}|{task_txt}"
        latest_map[key] = {"row_index": idx, "due": dt_s, "task": task_txt, "status": status, "created": created_s}
    active = [v for v in latest_map.values() if v["status"] != "done"]
    done_list = [v for v in latest_map.values() if v["status"] == "done"]
    active.sort(key=lambda x: x["due"])
    return (active + done_list[-6:])[:30]

def append_genie_todos(sh, rows):
    ws = get_ws_ci(sh, "to-do")
    if not ws:
        ws = sh.add_worksheet(title="to-do", rows=1000, cols=4)
        ws.append_row(["執行時間(YYYY-MM-DD HH:MM)", "事項內容", "狀態(todo/done)", "建立時間"], value_input_option="USER_ENTERED")
    for r in rows:
        ws.append_row(r, value_input_option="USER_ENTERED")
# === [PART 5A3/9] END ===





# === [PART 5B/9] START ===
# 【功能備註】Record 路由分流與五大分頁結構化解析引擎（B段：區分買食材與進食、不/唔/no預覽修改、五大查詢直出）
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

    low_cmd = clean_txt.lower()
    if low_cmd in ("ok", "confirm", "確認", "好", "係", "入表"):
        pending = PENDING_RECORDS.pop(user_id, None)
        if not pending:
            return "⚠️ 目前沒有待確認的預覽紀錄。"
        summary = commit_pending_to_sheets(sh, pending, hk_now)
        return f"✅ 已成功寫入 Google Sheets（{summary}）！"

    if clean_txt in ("取消", "cancel", "Cancel", "唔要", "算"):
        PENDING_RECORDS.pop(user_id, None)
        return "🗑️ 已取消剛才的預覽紀錄。"

    if low_cmd in ("diet", "進度分析") or ("蛋白質" in clean_txt and ("缺口" in clean_txt or "進度" in clean_txt or "analysis" in low_cmd)):
        return handle_daily_analysis(sh)
    if low_cmd in ("body", "查體脂", "查體重", "查身體"):
        return handle_body_query(sh)
    if low_cmd in ("expense", "查消費", "本月開支"):
        return handle_expense_query(sh, hk_now)
    if low_cmd in ("skin", "查護膚"):
        return handle_skin_query(sh, hk_now)
    if "存貨" in clean_txt or "inventory" in low_cmd:
        return handle_inventory_query(sh)

    prev_pending = PENDING_RECORDS.get(user_id)
    is_edit_pending = bool(prev_pending) and any(k in low_cmd for k in ("不", "唔", "no", "改", "刪", "除", "走"))
    prev_ctx = (
        f"\n【上一筆待確認預覽（用戶正在修改此預覽，特別是包含「不/唔/no/刪/改」等字眼時，必須直接在此 JSON 上刪改對應項目後完整輸出，絕不可清空其他未要求刪除的項目！）】：\n"
        f"{json.dumps(prev_pending, ensure_ascii=False)}\n"
    ) if prev_pending else ""
    if is_edit_pending:
        prev_ctx += "【強制指令】：用戶明確要求修改上述待確認預覽（例如「不用入intake」、「no intake」、「唔要accounting」等），請將被否決的類別設為 []，完整保留其餘項目並輸出純 JSON。\n"

    prompt = (
        "你是專屬個人生活與財務記帳解析引擎。請從用戶的文字或收據/食物/體脂磅/護膚/皮膚特寫圖片中提取結構化紀錄，並嚴格輸出純 JSON（不要任何 markdown 標記或解釋）：\n"
        "{\n"
        '  "intake": [{"item": "食物/飲品/補充品名", "portion": "份量如200g/2粒/500ml/1份", "protein": 蛋白質克數數字, "iron": 鐵質毫克數字, "water": 水量毫升數字, "kcal": 卡路里數字}],\n'
        '  "accounting": [{"category": "食/衣/住/行/娛樂/醫療/其他", "item": "消費項目", "qty": 數量數字(預設1), "unit_price": 單價數字, "total": 總金額數字, "payment": "付款方式如八達通/Red/TB/Earn more/現金(無提及則留空字串)"}],\n'
        '  "medical": [{"category": "Body Measurement/Vital Signs/Lab Result", "item": "指標名稱如體重/心率/BMI/血壓/體脂率", "value": "帶單位數值如56.3kg或90次/分或22.6"}],\n'
        '  "skincare": [{"period": "早或晚(無提及則留空字串)", "products": "使用的護膚品/面膜名稱(無則留空字串)", "device_mode": "使用的美容儀及模式(無則留空字串)", "condition": "皮膚狀況重點摘要(例如雙頰微紅、T字位略油、毛孔粗大、乾燥脫皮、暗粒等；無則留空字串)"}],\n'
        '  "inventory": [{"item": "物品名稱", "delta": 變動總數量數字, "unit": "最小使用單位如粒/片/支/包/罐/個(無提及則留空字串)"}]\n'
        "}\n"
        "【嚴格規則】\n"
        "1. 買食材 vs 進食區分規則（極重要！）：\n"
        "   - 凡用戶是「買食材/買食品/超市購物/收據記帳」（例如帶有價格 $、單價/總計、付款方式、[accounting]、或說「買了、超市、收據」），即使項目是食物或飲品，也**只記在 accounting，intake 必須為空陣列 []**！\n"
        "   - 只有當用戶明確表示「吃了、飲了、早餐/午餐/晚餐/下午茶/宵夜、進食、食咗」或純列出餐點而無價格時，才放入 intake。\n"
        "   - 若用戶回覆帶有「不/唔/no」（如「不用入intake」、「no intake」），請直接修改上一筆待確認預覽的 JSON，把該項目清空後輸出。\n"
        "2. intake 營養估算規則：凡有實際進食食物或飲品，必須根據香港常見餐飲份量主動合理估算 protein（克）、iron（毫克）、water（毫升，湯水/飲品估算水量，固體食物填0）與 kcal（卡路里），不可全填 0；純維他命補充品無熱量則可填 0。\n"
        "3. accounting 類別必須盡量歸入單字：食、衣、住、行、娛樂、醫療、其他。\n"
        "4. medical 規則：體重、心率、BMI、體脂率、血壓等身體數據全部放入 medical，體重 category 填 Body Measurement，value 保留單位（如 56.3kg）。\n"
        "5. skincare 規則：塗抹護膚品、敷面膜、使用美容儀，或上傳皮膚/面部特寫相片時，必須填入 skincare；若為皮膚特寫相片，請用簡潔客觀的繁體中文重點描述膚況（如泛紅位置、出油度、乾燥脫皮、暗粒痘印、光澤感等）填入 condition。\n"
        "6. inventory 規則：只有當用戶明確提及「入庫」時才填入正數 delta（例如 +5）；只有當用戶明確提及「出庫」時才填入負數 delta（例如 -1）。若用戶輸入帶包裝乘法（如「30粒x10」或「每盒30粒入庫10盒」），必須自動計算總數 delta（如 300）並提取最小單位 unit（如「粒」）。若用戶只說買了東西或吃了東西而沒有明確說「入庫」或「出庫」，inventory 必須為空陣列 []！\n"
        "7. 喝水（如「飲水 500ml」）只記在 intake（portion填500ml，water填500），其餘營養欄位為 0。\n"
        "8. 若無該類別紀錄，回傳空陣列 []。"
        f"{prev_ctx}"
    )
# === [PART 5B/9] END ===







# === [PART 5C/9] START ===
# 【功能備註】Record 多模態解析執行（C段：無可入表項目時自動讀取近30日五大分頁紀錄進行問答）
    parts = [f"{prompt}\n\n用戶輸入：{clean_txt}"] + [_b64_to_part(img_b64) for img_b64 in (imgs or [])]

    raw_json = call_gemini_smart(parts, use_search=False, json_mode=True).strip()
    if raw_json.startswith("```"):
        raw_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_json, flags=re.S).strip()

    try:
        parsed = json.loads(raw_json)
    except Exception:
        return "⚠️ 無法解析紀錄內容，請嘗試用更簡潔的文字再輸入一次。"

    has_any = any(parsed.get(k) for k in ("intake", "accounting", "medical", "skincare", "inventory"))
    if not has_any:
        if not clean_txt:
            return "🤔 未偵測到可入表的紀錄項目，請補充文字說明。"
        rec_30d = get_recent_30d_records(sh, hk_now)
        q_prompt = (
            f"你是專屬個人數據查詢助手。今日香港時間：{ts_str}。\n"
            "請根據以下用戶最近 30 日的 Google Sheets 真實紀錄，用簡潔準確的繁體中文直接回答用戶問題（若需要加總或比較請準確計算，無相關紀錄請如實說明）：\n\n"
            f"{rec_30d}\n\n用戶問題：{clean_txt}"
        )
        return call_gemini_smart([q_prompt], use_search=False, json_mode=False).strip()
# === [PART 5C/9] END ===

    


# === [PART 5D/9] START ===
# 【功能備註】五大分頁預覽卡片生成（生成intake、accounting、medical record、skin care、含單位Inventory預覽清單）
    PENDING_RECORDS[user_id] = parsed
    preview = ["📋 預覽確認（按「✅ Confirm」正式入表）："]
    for it in parsed.get("intake") or []:
        p_txt = f" ({it.get('portion')})" if it.get("portion") else ""
        preview.append(f"• 🍽️ [intake] {it.get('item')}{p_txt}（蛋白 {safe_float(it.get('protein')):g}g / 鐵 {safe_float(it.get('iron')):g}mg / 水 {safe_float(it.get('water')):g}ml / {safe_float(it.get('kcal')):g}kcal）")
    for ex in parsed.get("accounting") or []:
        qty = safe_float(ex.get("qty", 1), 1.0)
        up = safe_float(ex.get("unit_price", 0))
        tot = safe_float(ex.get("total", 0)) or round(qty * up, 2)
        pay = f" [{ex.get('payment')}]" if ex.get("payment") else ""
        preview.append(f"• 💸 [accounting] [{ex.get('category')}] {ex.get('item')} ×{qty:g}（單價 ${up:g} / 總計 ${tot:g}）{pay}")
    for m in parsed.get("medical") or []:
        preview.append(f"• 🩺 [medical record] [{m.get('category')}] {m.get('item')} — {m.get('value')}")
    for sc in parsed.get("skincare") or []:
        per = sc.get("period") or ("晚" if hk_now.hour >= 17 else "早")
        prod = sc.get("products") or "（純膚況紀錄）"
        dev = f" | 儀器：{sc.get('device_mode')}" if sc.get("device_mode") else ""
        cond = f" | 膚況：{sc.get('condition')}" if sc.get("condition") else ""
        preview.append(f"• ✨ [skin care]（{per}）{prod}{dev}{cond}")
    if parsed.get("inventory"):
        cur_bal, cur_units = get_inventory_info(sh)
        for mv in parsed.get("inventory"):
            iname = str(mv.get("item", "")).strip()
            d = safe_float(mv.get("delta", 0))
            if iname and d != 0:
                u = str(mv.get("unit", "")).strip() or cur_units.get(iname, "")
                after = round(cur_bal.get(iname, 0.0) + d, 2)
                sign = "+" if d > 0 else ""
                preview.append(f"• 📦 [Inventory] {iname}（{sign}{d:g}{u} → 預計剩餘 {after:g}{u}）")

    return "\n".join(preview)
# === [PART 5D/9] END ===




# === [PART 6/9] START ===
# 【功能備註】前端網頁結構與全平台自適應介面（底部三層配置 ＋ 頂列TO-DO互動打勾彈窗與今日暖焦糖高亮）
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
html,body{margin:0;padding:0;width:100vw;max-width:100%;height:100dvh;max-height:100dvh;overflow:hidden;position:fixed;inset:0;font-family:-apple-system,sans-serif;background:#090d16;color:#f8fafc;display:flex;justify-content:center}
.app-shell{width:100%;max-width:960px;height:100dvh;background:#0f172a;display:flex;flex-direction:column;border-left:1px solid #1e293b;border-right:1px solid #1e293b}
.tabs-wrap{flex-shrink:0;width:100%;background:#1e293b;border-bottom:1px solid #334155;padding:clamp(7px,1dvh,12px) clamp(8px,1.5vw,16px);display:flex;flex-direction:column;gap:clamp(6px,0.9dvh,10px);z-index:10}
.tabs-row{display:flex;gap:clamp(5px,1vw,10px);align-items:center;width:100%}
#fixedTabs .tab{flex:1;min-width:0;padding:0 4px}
#projTabs{flex-wrap:wrap}
.tab,.chip{height:clamp(30px,4.2dvh,42px);display:inline-flex;align-items:center;justify-content:center;padding:0 clamp(10px,1.6vw,18px);border-radius:999px;font-size:clamp(11.5px,1.7dvh,15px);line-height:1;white-space:nowrap;cursor:pointer;transition:filter .15s}
.tab:hover,.chip:hover,.ico-btn:hover{filter:brightness(1.12)}
.tab{background:#0f172a;color:#cbd5e1;border:1px solid #334155}
.tab.active{background:#9a5b13 !important;color:#fef3c7 !important;border:1px solid #d97706 !important;font-weight:600}
.tab.add{background:#334155;color:#f8fafc;border:1px solid #475569;font-weight:600}
#chat{flex:1;min-height:0;width:100%;overflow-y:auto;overflow-x:hidden;-webkit-overflow-scrolling:touch;padding:clamp(12px,2dvh,20px);display:flex;flex-direction:column;gap:10px}
.msg{max-width:84%;padding:10px 14px;border-radius:14px;white-space:pre-wrap;line-height:1.5;font-size:clamp(14.5px,1.9dvh,16px);word-break:break-word;overflow-wrap:anywhere}
.u{align-self:flex-end;background:#78350f;color:#fef3c7;border:1px solid #b45309}.b{align-self:flex-start;background:#1e293b;border:1px solid #334155}
.bar{flex-shrink:0;width:100%;display:flex;flex-wrap:nowrap;gap:clamp(5px,1vw,10px);padding:clamp(6px,0.9dvh,10px) clamp(8px,1.5vw,16px) 2px;background:#1e293b;border-top:1px solid #334155}
.act-bar{flex-shrink:0;width:100%;display:flex;flex-wrap:nowrap;gap:clamp(5px,1vw,10px);padding:6px clamp(8px,1.5vw,16px) 4px;background:#1e293b;align-items:center}
.act-bar.top-bd{border-top:1px solid #334155}
.act-btns{flex:1;min-width:0;display:flex;gap:clamp(5px,1vw,10px)}
.chip{flex:1;min-width:0;padding:0 4px;background:#334155;color:#fff;border:none;overflow:hidden;text-overflow:ellipsis}
.chip.danger{background:#991b1b;color:#fff}
.chip.ok{background:#9a5b13;color:#fef3c7;border:1px solid #d97706}
.inp{flex-shrink:0;width:100%;display:flex;gap:clamp(6px,1.2vw,12px);padding:4px clamp(8px,1.5vw,16px) calc(8px + env(safe-area-inset-bottom));background:#1e293b;align-items:center}
.ico-btn{height:clamp(30px,4.2dvh,42px);padding:0 clamp(10px,1.5vw,14px);font-size:clamp(15px,2dvh,18px);cursor:pointer;flex-shrink:0;position:relative;display:inline-flex;align-items:center;justify-content:center;background:#0f172a;border:1px solid #334155;border-radius:999px;color:#f8fafc}
.badge{position:absolute;top:-5px;right:-4px;background:#ef4444;color:#fff;font-size:10px;font-weight:700;padding:1px 5px;border-radius:10px;display:none}
input[type=text]{flex:1;min-width:0;height:clamp(38px,5dvh,46px);padding:0 15px;border-radius:999px;border:1px solid #334155;background:#0f172a;color:#fff;font-size:clamp(14.5px,1.9dvh,16px)}
button.send{flex-shrink:0;height:clamp(38px,5dvh,46px);background:#9a5b13;color:#fef3c7;border:1px solid #d97706;padding:0 clamp(14px,2.2vw,22px);border-radius:999px;font-size:clamp(14px,1.8dvh,15.5px);font-weight:600;cursor:pointer;transition:filter .15s}
button.send:hover{filter:brightness(1.12)}
.modal-bg{position:fixed;inset:0;background:rgba(2,6,23,.82);z-index:50;display:none;align-items:center;justify-content:center;padding:16px}
.modal{width:100%;max-width:480px;max-height:84dvh;background:#1e293b;border:1px solid #334155;border-radius:18px;display:flex;flex-direction:column;overflow:hidden}
.modal-hd{padding:12px 16px;border-bottom:1px solid #334155;display:flex;justify-content:space-between;align-items:center;font-weight:700;font-size:16px}
.td-add-box{padding:10px 14px;border-bottom:1px solid #334155;display:flex;gap:8px;background:#0f172a}
.modal-bd{padding:12px 14px;overflow-y:auto;display:flex;flex-direction:column;gap:8px}
.p-item{background:#0f172a;border:1px solid #334155;border-radius:12px;padding:10px 12px;display:flex;align-items:center;justify-content:space-between;gap:8px}
.p-info{flex:1;min-width:0;cursor:pointer}
.p-title{font-weight:600;font-size:14px;color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p-sub{font-size:12px;color:#94a3b8;margin-top:2px}
.p-acts{display:flex;gap:6px;flex-shrink:0}
.p-btn{background:#334155;color:#fff;border:none;border-radius:8px;padding:6px 9px;font-size:12px;cursor:pointer}
.p-btn.del{background:#991b1b}
.new-btn{background:#9a5b13;color:#fef3c7;border:1px solid #d97706;border-radius:12px;padding:11px;font-weight:700;font-size:14px;cursor:pointer;text-align:center}
.td-item{background:#0f172a;border:1px solid #334155;border-radius:12px;padding:11px 12px;display:flex;align-items:center;gap:10px;cursor:pointer;font-variant-numeric:tabular-nums}
.td-item.today{background:#2a1808;border-color:#d97706}
.td-chk{font-size:19px;line-height:1;flex-shrink:0}
.td-prefix{width:96px;flex-shrink:0;font-size:15px;font-weight:600;color:#fbbf24;white-space:nowrap}
.td-item.today .td-prefix{color:#fde68a}
.td-title{flex:1;min-width:0;font-size:15px;font-weight:600;color:#f8fafc;word-break:break-word}
.td-item.done{opacity:.45;text-decoration:line-through}
</style></head><body><div class="app-shell">
<div class="tabs-wrap">
  <div class="tabs-row" id="fixedTabs"></div>
  <div class="tabs-row" id="projTabs"></div>
</div>
<div id="chat"><div class="msg b">⏳ 正在連線並同步雲端數據...</div></div>
<div class="bar" id="chips"></div>
<div class="act-bar top-bd" id="actBar">
  <label class="ico-btn" title="直接影相">📸<input type="file" id="cam" accept="image/*" capture="environment" hidden onchange="handleCam(this)"></label>
  <label class="ico-btn" title="從相冊選擇">🖼️<span class="badge" id="imgBadge">0</span><input type="file" id="imgs" accept="image/*" multiple hidden onchange="updateImgBadge()"></label>
  <div class="act-btns" id="actBtns"></div>
</div>
<div class="inp">
  <input type="text" id="txt" placeholder="輸入訊息或紀錄..." onkeydown="if(event.key==='Enter')sendMsg()">
  <button class="send" id="sendBtn" onclick="sendMsg()">發送</button>
</div>
</div>
<div class="modal-bg" id="projModal" onclick="if(event.target===this)closeModal()">
  <div class="modal">
    <div class="modal-hd"><span>📂 所有專案管理</span><button class="p-btn" onclick="closeModal()">✕</button></div>
    <div class="modal-bd" id="projList"></div>
  </div>
</div>
<div class="modal-bg" id="todoModal" onclick="if(event.target===this)closeTodoModal()">
  <div class="modal">
    <div class="modal-hd"><span>📌 TO-DO</span><button class="p-btn" onclick="closeTodoModal()">✕</button></div>
    <div class="td-add-box">
      <input type="text" id="tdInp" placeholder="To do..." onkeydown="if(event.key==='Enter')addTodoInModal()">
      <button class="send" id="tdAddBtn" onclick="addTodoInModal()">➕ 新增</button>
    </div>
    <div class="modal-bd" id="todoList">⏳ 載入中...</div>
  </div>
</div>
"""
# === [PART 6/9] END ===







# === [PART 7A/9] START ===
# 【功能備註】前端核心引擎（A段：獨立完整閉合script、點擊氣泡靜音複製、Record本地最後10條對話記憶、即時跳秒計時）
HTML_JS_1A = """<script>
let pin = localStorage.getItem("butler_pin") || "";
let projects = {}, curId = "record", isSending = false;
let closedTabs = JSON.parse(localStorage.getItem("butler_closed_tabs") || "[]");

function getProj(id){ return Object.prototype.hasOwnProperty.call(projects, id) ? Reflect.get(projects, id) : null; }

function saveRecordLocal(msgs){
  try {
    localStorage.setItem("butler_record_recent", JSON.stringify((msgs || []).slice(-10)));
  } catch(e) {}
}

function copyTextSilent(txt, onDone){
  if(!txt) return;
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(txt).then(() => { if(onDone) onDone(); }).catch(() => {
      let ta = document.createElement("textarea");
      ta.value = txt; document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); document.body.removeChild(ta);
      if(onDone) onDone();
    });
  } else {
    let ta = document.createElement("textarea");
    ta.value = txt; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); document.body.removeChild(ta);
    if(onDone) onDone();
  }
}

function startTicker(el, prefix){
  let sec = 0;
  el.innerText = prefix + " (0s)";
  let iv = setInterval(() => {
    sec += 1;
    el.innerText = prefix + " (" + sec + "s)";
  }, 1000);
  return () => clearInterval(iv);
}

function addMsg(t, cls){
  let c = document.getElementById("chat"), d = document.createElement("div");
  d.className = "msg " + cls;
  d.style.cursor = "pointer";
  d.title = "輕點複製內容";
  let body = document.createElement("div");
  body.innerText = t;
  let tm = document.createElement("div");
  tm.style.cssText = "font-size:10.5px;opacity:0.65;text-align:right;margin-top:4px";
  let origTime = new Date().toTimeString().slice(0, 5);
  tm.innerText = origTime;
  d.onclick = () => {
    let sel = window.getSelection ? window.getSelection().toString() : "";
    if(sel) return;
    copyTextSilent(body.innerText, () => {
      tm.innerText = "✅ 已複製";
      tm.style.opacity = "1";
      setTimeout(() => { tm.innerText = origTime; tm.style.opacity = "0.65"; }, 1200);
    });
  };
  d.appendChild(body); d.appendChild(tm);
  c.appendChild(d); c.scrollTop = c.scrollHeight;
  return body;
}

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
  let b64 = await compressImage(inp.files[0]);
  inp.value = "";
  await sendPayload(document.getElementById("txt").value.trim(), [b64]);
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
  if(p.id === "record") saveRecordLocal(p.msgs);
  let waitBubble = addMsg("⏳ 處理中...", "b");
  let stopTick = startTicker(waitBubble, "⏳ 處理中...");
  let ctrl = new AbortController();
  let timer = setTimeout(() => ctrl.abort(), 55000);
  try {
    let r = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      signal: ctrl.signal,
      body: JSON.stringify({pin: pin, text: t, imgs: b64s, proj: {id: p.id, name: p.name, mode: p.mode, persona: p.persona}})
    });
    let d = await r.json();
    stopTick();
    let rep = d.reply || "⚠️ 無回應";
    waitBubble.innerText = rep;
    p.msgs.push({role: "b", text: rep});
    if(p.id === "record") saveRecordLocal(p.msgs);
  } catch(e) {
    stopTick();
    waitBubble.innerText = e.name === "AbortError" ? "⚠️ 回應超過 55 秒，請再試一次。" : ("⚠️ 網絡錯誤：" + e.message);
  } finally {
    clearTimeout(timer);
    isSending = false;
    document.getElementById("sendBtn").disabled = false;
    let c = document.getElementById("chat");
    c.scrollTop = c.scrollHeight;
  }
}
"""
# === [PART 7A/9] END ===








# === [PART 7B/9] START ===
# 【功能備註】前端核心引擎（B段：雲端數據同步、分頁渲染、內建專案管理彈窗與建立/改名/刪除邏輯）
HTML_JS_1B = """
function closeModal(){
  let m = document.getElementById("projModal");
  if(m) m.style.display = "none";
}

async function createNewProject(){
  let name = prompt("請輸入新專案名稱：");
  if(!name || !name.trim()) return;
  let persona = prompt("請輸入專屬角色設定或指令（可留空）：") || "";
  let newProj = {id: "proj_" + Date.now(), name: name.trim(), mode: "custom", persona: persona.trim(), msgs: []};
  try {
    let r = await fetch("/api/new_proj", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, proj: newProj})
    });
    let d = await r.json();
    if(!r.ok || !d.ok) throw new Error(d.error || "建立失敗");
    projects[newProj.id] = newProj;
    closedTabs = closedTabs.filter(x => x !== newProj.id);
    localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
    curId = newProj.id;
    closeModal(); renderTabs(); renderChat();
  } catch(e) {
    alert("❌ 建立失敗：" + e.message);
  }
}

async function renameProject(pid, oldName){
  let newName = prompt("請輸入新的專案名稱：", oldName);
  if(!newName || !newName.trim() || newName.trim() === oldName) return;
  try {
    let r = await fetch("/api/rename_proj", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, id: pid, name: newName.trim()})
    });
    let d = await r.json();
    if(!r.ok || !d.ok) throw new Error(d.error || "改名失敗");
    if(projects[pid]) projects[pid].name = newName.trim();
    renderTabs();
    if(curId === pid) renderChat();
    openProjectManager();
  } catch(e) {
    alert("❌ 改名失敗：" + e.message);
  }
}

function openProjectManager(){
  let m = document.getElementById("projModal");
  let list = document.getElementById("projList");
  if(!m || !list){ createNewProject(); return; }
  list.innerHTML = "";

  let newBtn = document.createElement("button");
  newBtn.className = "new-btn";
  newBtn.innerText = "➕ 建立新專案 (New Project)";
  newBtn.onclick = createNewProject;
  list.appendChild(newBtn);

  let customs = Object.values(projects).filter(p => !["record", "advisor", "ocr"].includes(p.id));
  if(!customs.length){
    let empty = document.createElement("div");
    empty.style.cssText = "text-align:center;color:#94a3b8;font-size:13px;padding:12px 0";
    empty.innerText = "目前尚未建立自訂專案";
    list.appendChild(empty);
  } else {
    customs.forEach(p => {
      let item = document.createElement("div");
      item.className = "p-item";
      let info = document.createElement("div");
      info.className = "p-info";
      info.onclick = () => {
        closedTabs = closedTabs.filter(x => x !== p.id);
        localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
        curId = p.id; closeModal(); renderTabs(); renderChat();
      };
      let title = document.createElement("div");
      title.className = "p-title";
      title.innerText = p.name + (closedTabs.includes(p.id) ? "（已收起）" : "");
      let sub = document.createElement("div");
      sub.className = "p-sub";
      sub.innerText = p.persona || "一般自訂對話專案";
      info.appendChild(title); info.appendChild(sub);

      let acts = document.createElement("div");
      acts.className = "p-acts";
      let renBtn = document.createElement("button");
      renBtn.className = "p-btn";
      renBtn.innerText = "改名";
      renBtn.onclick = () => renameProject(p.id, p.name);
      let delBtn = document.createElement("button");
      delBtn.className = "p-btn del";
      delBtn.innerText = "刪除";
      delBtn.onclick = async () => { curId = p.id; await clearCurrentProject(); openProjectManager(); };
      acts.appendChild(renBtn); acts.appendChild(delBtn);
      item.appendChild(info); item.appendChild(acts);
      list.appendChild(item);
    });
  }
  m.style.display = "flex";
}
"""
# === [PART 7B/9] END ===



# === [PART 7C/9] START ===
# 【功能備註】前端核心引擎（C段：專案關閉/刪除、雲端同步載入、頂列短名四掣與聊天按鈕渲染）
HTML_JS_1C = """
async function closeCurrentProject(){
  let p = getProj(curId);
  if(!p || ["record", "advisor", "ocr"].includes(p.id)) return;
  if(!closedTabs.includes(p.id)){
    closedTabs.push(p.id);
    localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
  }
  curId = "record";
  renderTabs(); renderChat();
}

async function clearCurrentProject(){
  let p = getProj(curId);
  if(!p || ["record", "advisor", "ocr"].includes(p.id)) return;
  let ok = true;
  try { ok = confirm("⚠️ 確定要徹底刪除專案「" + p.name + "」及其所有雲端對話紀錄嗎？此操作無法還原！"); } catch(e) { ok = true; }
  if(!ok) return;
  try {
    let r = await fetch("/api/delete_proj", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, id: p.id})
    });
    let d = await r.json();
    if(!r.ok || !d.ok) throw new Error(d.error || "刪除失敗");
    closedTabs = closedTabs.filter(x => x !== p.id);
    localStorage.setItem("butler_closed_tabs", JSON.stringify(closedTabs));
    delete projects[p.id];
    curId = "record";
    renderTabs(); renderChat();
  } catch(e) {
    alert("❌ 刪除失敗：" + e.message);
  }
}

async function loadAll(keepCur = false){
  let chatBox = document.getElementById("chat");
  if(chatBox) chatBox.innerHTML = "";
  let loadBubble = addMsg("⏳ 正在連線並同步雲端數據...", "b");
  let stopLoadTick = startTicker(loadBubble, "⏳ 正在連線並同步雲端數據...");
  let ctrl = new AbortController();
  let timer = setTimeout(() => ctrl.abort(), 25000);
  try {
    let r = await fetch("/api/dash?pin=" + encodeURIComponent(pin), {signal: ctrl.signal, cache: "no-store"});
    clearTimeout(timer);
    stopLoadTick();
    if(r.status === 401){
      localStorage.removeItem("butler_pin");
      let inputPin = prompt("請輸入專屬 PIN 密碼：");
      if(inputPin){ pin = inputPin.trim(); localStorage.setItem("butler_pin", pin); return loadAll(keepCur); }
      loadBubble.innerText = "🔒 需要輸入正確 PIN 密碼才能存取，請重新整理頁面。";
      return;
    }
    let d = await r.json();
    if(!r.ok) throw new Error(d.error || ("HTTP " + r.status));
    projects = d.projects || {};
    if(projects.record){
      try {
        let savedRec = JSON.parse(localStorage.getItem("butler_record_recent") || "[]");
        if(Array.isArray(savedRec) && savedRec.length) projects.record.msgs = savedRec.slice(-10);
      } catch(e) {}
    }
    if(!keepCur || !getProj(curId)) curId = "record";
    renderTabs(); renderChat();
  } catch(e) {
    clearTimeout(timer);
    stopLoadTick();
    let reason = e.name === "AbortError" ? "連線超過 25 秒（後端或 Google Sheets 喚醒中）" : e.message;
    loadBubble.innerText = "⚠️ 載入失敗：" + reason;
    let bar = document.getElementById("chips"), actBar = document.getElementById("actBar");
    if(bar){ bar.style.display = "flex"; bar.innerHTML = ""; bar.appendChild(makeChip("🔄 重新連線", () => loadAll(false), "ok")); }
    if(actBar) actBar.classList.remove("top-bd");
  }
}

function renderTabs(){
  let fixedBox = document.getElementById("fixedTabs");
  let projBox = document.getElementById("projTabs");
  fixedBox.innerHTML = "";
  projBox.innerHTML = "";
  const shortLabels = {record: "📝 Record", advisor: "💬 Chat", ocr: "🖼️ To Txt"};
  ["record", "advisor", "ocr"].forEach(fid => {
    let fp = getProj(fid);
    if(fp){
      let b = document.createElement("button");
      b.className = "tab" + (fp.id === curId ? " active" : "");
      b.innerText = shortLabels[fp.id] || fp.name;
      b.onclick = () => { curId = fp.id; renderTabs(); renderChat(); };
      fixedBox.appendChild(b);
    }
  });
  let tdTab = document.createElement("button");
  tdTab.className = "tab";
  tdTab.innerText = "📌 To-Do";
  tdTab.onclick = openTodoModal;
  fixedBox.appendChild(tdTab);

  let add = document.createElement("button");
  add.className = "tab add";
  add.innerText = "➕ Project";
  add.onclick = openProjectManager;
  projBox.appendChild(add);
  let customProjs = Object.values(projects).filter(p => !["record", "advisor", "ocr"].includes(p.id) && !closedTabs.includes(p.id));
  customProjs.forEach(p => {
    let b = document.createElement("button");
    b.className = "tab" + (p.id === curId ? " active" : "");
    b.innerText = p.name;
    b.onclick = () => { curId = p.id; renderTabs(); renderChat(); };
    projBox.appendChild(b);
  });
}

function makeChip(label, onclickFn, extraClass){
  let btn = document.createElement("button");
  btn.className = "chip" + (extraClass ? " " + extraClass : "");
  btn.innerText = label;
  btn.onclick = (e) => onclickFn(e.currentTarget);
  return btn;
}

function renderChat(){
  let p = getProj(curId) || getProj("record"), c = document.getElementById("chat");
  let bar = document.getElementById("chips"), actBar = document.getElementById("actBar"), actBtns = document.getElementById("actBtns");
  if(!p) return;
  c.innerHTML = ""; bar.innerHTML = ""; actBtns.innerHTML = "";
  let welcome = "";
  if(p.id === "record") welcome = "👋 Record 模式";
  else if(p.id === "ocr") welcome = "🖼️ To Txt 極速模式";
  else if(p.id === "advisor") welcome = "💬 請講！";
  else welcome = "💬 專案「" + p.name + "」" + (p.persona ? "（" + p.persona + "）" : "") + " 有咩幫到你";

  addMsg(welcome, "b");
  (p.msgs || []).forEach(m => addMsg(m.text, m.role));

  if(p.id === "record"){
    bar.style.display = "flex";
    actBar.classList.remove("top-bd");
    bar.appendChild(makeChip("🥗 Diet", () => quick("Diet"), ""));
    bar.appendChild(makeChip("🩺 Body", () => quick("Body"), ""));
    bar.appendChild(makeChip("💸 Expense", () => quick("Expense"), ""));
    bar.appendChild(makeChip("✨ Skin", () => quick("Skin"), ""));
    bar.appendChild(makeChip("📦 Inventory", () => quick("Inventory"), ""));
    actBtns.appendChild(makeChip("📋 Copy", copyLastBotMsg, ""));
    actBtns.appendChild(makeChip("✅ Confirm", () => quick("ok"), "ok"));
    actBtns.appendChild(makeChip("🗑️ Cancel", () => quick("取消"), ""));
  } else if(p.id === "ocr"){
    bar.style.display = "none";
    actBar.classList.add("top-bd");
    actBtns.appendChild(makeChip("📋 Copy", copyLastBotMsg, "ok"));
    actBtns.appendChild(makeChip("🧹 清空畫面", () => { p.msgs = []; renderChat(); }, ""));
  } else if(p.id === "advisor"){
    bar.style.display = "none";
    actBar.classList.add("top-bd");
    actBtns.appendChild(makeChip("📋 Copy", copyLastBotMsg, ""));
  } else {
    bar.style.display = "none";
    actBar.classList.add("top-bd");
    actBtns.appendChild(makeChip("📋 Copy", copyLastBotMsg, ""));
    actBtns.appendChild(makeChip("📁 Close", closeCurrentProject, ""));
    actBtns.appendChild(makeChip("🗑️ Clear", clearCurrentProject, "danger"));
    actBtns.appendChild(makeChip("📝 總結", () => quick("總結我哋剛才傾嘅重點"), ""));
  }
}

function copyLastBotMsg(btn){
  let p = getProj(curId);
  if(!p || !p.msgs) return;
  let bots = p.msgs.filter(m => m.role === "b");
  if(!bots.length) return;
  let lastTxt = bots[bots.length - 1].text;
  let origLabel = btn ? btn.innerText : "";
  copyTextSilent(lastTxt, () => {
    if(btn){ btn.innerText = "✅ 已複製！"; setTimeout(() => { btn.innerText = origLabel; }, 1500); }
  });
}
"""
# === [PART 7C/9] END ===






# === [PART 7D/9] START ===
# 【功能備註】前端核心引擎（D段：TO-DO彈窗動態日期標題、兩位數補零對齊、今日暖焦糖高亮與雙向Tick/Untick切換）
HTML_JS_1D = """
function closeTodoModal(){ document.getElementById("todoModal").style.display = "none"; }
function splitTodoDisplay(raw){
  let s = String(raw || "").trim().replace(/^(\d)號/, "0$1號");
  let m = s.match(/^(\d{2}號\s*星期[一二三四五六日天])\s*(.*)$/);
  if(m) return {prefix: m[1].replace(/\s+/g, " "), title: m[2] || ""};
  return {prefix: "", title: s};
}
function renderTodoItems(list){
  let box = document.getElementById("todoList");
  if(!list.length){ box.innerHTML = "<div style='text-align:center;padding:20px;color:#94a3b8'>目前沒有待辦事項</div>"; return; }
  box.innerHTML = "";
  let now = new Date();
  let tdPref = String(now.getDate()).padStart(2, "0") + "號";
  let tdYmd = now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" + String(now.getDate()).padStart(2, "0");
  list.forEach(it => {
    let isDone = it.status === "done";
    let parts = splitTodoDisplay(it.task);
    let isToday = (parts.prefix && parts.prefix.startsWith(tdPref)) || (String(it.due || "").startsWith(tdYmd));
    let row = document.createElement("div");
    row.className = "td-item" + (isToday && !isDone ? " today" : "") + (isDone ? " done" : "");
    row.innerHTML = "<div class='td-chk'>" + (isDone ? "✅" : "⬜") + "</div>" + (parts.prefix ? "<div class='td-prefix'></div>" : "") + "<div class='td-title'></div>";
    if(parts.prefix) row.querySelector(".td-prefix").innerText = parts.prefix;
    row.querySelector(".td-title").innerText = parts.title;
    row.onclick = async () => {
      isDone = !isDone;
      row.classList.toggle("done", isDone);
      row.classList.toggle("today", isToday && !isDone);
      row.querySelector(".td-chk").innerText = isDone ? "✅" : "⬜";
      await fetch("/api/todo_toggle", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({pin: pin, due: it.due, task: it.task, status: isDone ? "done" : "todo", created: it.created})
      });
    };
    box.appendChild(row);
  });
}
async function openTodoModal(){
  let m = document.getElementById("todoModal"), box = document.getElementById("todoList"), hd = m.querySelector(".modal-hd span");
  let now = new Date();
  if(hd) hd.innerText = "📌 To-Do " + now.getFullYear() + "-" + (now.getMonth() + 1) + "-" + now.getDate();
  m.style.display = "flex"; box.innerHTML = "⏳ 載入中...";
  try {
    let r = await fetch("/api/todos?pin=" + encodeURIComponent(pin || ""));
    let d = await r.json();
    renderTodoItems(d.todos || []);
  } catch(e) { box.innerHTML = "⚠️ 載入失敗：" + e.message; }
}
async function addTodoInModal(){
  let inp = document.getElementById("tdInp"), btn = document.getElementById("tdAddBtn"), val = inp.value.trim();
  if(!val || btn.disabled) return;
  btn.disabled = true; let sec = 0; btn.innerText = "⏳ 0s";
  let iv = setInterval(() => { sec++; btn.innerText = "⏳ " + sec + "s"; }, 1000);
  try {
    let r = await fetch("/api/todo_add", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, text: val})
    });
    let d = await r.json();
    clearInterval(iv); btn.disabled = false; btn.innerText = "➕ 新增";
    if(!r.ok || d.error) throw new Error(d.error || "新增失敗");
    inp.value = "";
    renderTodoItems(d.todos || []);
  } catch(e) { clearInterval(iv); btn.disabled = false; btn.innerText = "➕ 新增"; alert("⚠️ " + e.message); }
}

loadAll(false);
</script>
</body>
</html>
"""

HTML_JS_1 = HTML_JS_1A + HTML_JS_1B + HTML_JS_1C + HTML_JS_1D
HTML_APP = HTML_HEAD + HTML_JS_1
# === [PART 7D/9] END ===


# === [PART 9/9] START ===
# 【功能備註】Flask 伺服器 API 路由與啟動入口（含忠實不腦補TO-DO解析、防503保底、專案管理與PWA圖示）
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
    return b"\x89PNG\(\r\\)n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")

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
    try:
        projects = load_cloud_projects()
        return jsonify({"projects": projects})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/todos")
def api_todos():
    if not check_pin(request.args.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        sh = get_sheet()
        return jsonify({"todos": get_genie_todos(sh)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/todo_add", methods=["POST"])
def api_todo_add():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    txt = str(data.get("text", "")).strip()
    if not txt:
        return jsonify({"error": "請輸入待辦事項"}), 400
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    ts_full = hk_now.strftime("%Y-%m-%d %H:%M")
    wk_zh = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
    today_prefix = f"{hk_now.day:02d}號 {wk_zh[hk_now.weekday()]}"
    cal_map = []
    for i in range(8):
        d = hk_now + timedelta(days=i)
        tag = "今日" if i == 0 else ("明日" if i == 1 else ("後日" if i == 2 else ""))
        cal_map.append(f"{tag} {d.strftime('%Y-%m-%d')} = {d.day:02d}號 {wk_zh[d.weekday()]}".strip())
    sys_p = (
        '你係短期7日隨手待辦記錄員。嚴格遵守：只忠實記錄用戶明確寫出的事項，嚴禁自行腦補、延伸或拆分成未提及的步驟（例如用戶只打「冒險樂園」就只出1條「03號 星期四 冒險樂園」）。'
        '必須對照「未來7日精準日曆」換算日期與星期，輸出純 JSON：{"todos":[{"due":"YYYY-MM-DD HH:MM","task":"XX號 星期X 原文事項"}]}。'
        '規則：task 必須統一為兩位數日期「XX號 星期幾 事項」（無提及日子預設今日）；due 則為對應日期＋排序時間（朝早09:00、中午12:30、下午15:00、傍晚18:00、晚/今晚20:00、無指定時間23:59）。'
    )
    items = []
    try:
        user_p = f"{sys_p}\n\n目前香港時間：{ts_full}\n未來7日精準日曆：\n" + "\n".join(cal_map) + f"\n用戶輸入：{txt}"
        raw_j = call_gemini_smart([user_p], use_search=False, json_mode=True).strip()
        if raw_j.startswith("```"):
            raw_j = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_j, flags=re.S).strip()
        parsed = json.loads(raw_j)
        items = parsed.get("todos") or []
    except Exception:
        items = []

    if not items:
        fallback_task = txt if re.match(r"^\d{1,2}號", txt) else f"{today_prefix} {txt}"
        items = [{"due": f"{hk_now.strftime('%Y-%m-%d')} 23:59", "task": fallback_task}]

    try:
        rows = [[it.get("due", ts_full), it.get("task", txt), "todo", ts_full] for it in items if it.get("task")]
        sh = get_sheet()
        append_genie_todos(sh, rows)
        return jsonify({"todos": get_genie_todos(sh)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/todo_toggle", methods=["POST"])
def api_todo_toggle():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    new_status = "done" if str(data.get("status", "")).strip() == "done" else "todo"
    due_s = str(data.get("due", "")).strip()
    task_s = str(data.get("task", "")).strip()
    created_s = str(data.get("created", "")).strip()
    if task_s:
        sh = get_sheet()
        append_genie_todos(sh, [[due_s, task_s, new_status, created_s]])
    return jsonify({"ok": True})

@app.route("/api/new_proj", methods=["POST"])
def api_new_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    proj = data.get("proj") or {}
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong"))
    ts_str = hk_now.strftime("%Y-%m-%d %H:%M")
    try:
        save_chat_turn(proj.get("id", ""), proj.get("name", ""), proj.get("persona", ""), "sys", "created", ts_str)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/rename_proj", methods=["POST"])
def api_rename_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        rename_cloud_project(data.get("id", ""), data.get("name", ""))
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/delete_proj", methods=["POST"])
def api_delete_proj():
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        delete_cloud_project(data.get("id", ""))
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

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
# === [PART 9/9] END ===




