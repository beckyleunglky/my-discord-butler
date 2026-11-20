import os
import json
import io
import threading
from datetime import datetime
import pytz
import requests
from PIL import Image
from flask import Flask
import discord
from google import genai
from google.genai import types

# ================= 1. 讀取環境變數 =================
DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GAS_WEBAPP_URL = os.environ.get("GAS_WEBAPP_URL")

# ================= 2. 24小時不休眠心跳網頁 (Keep-Alive) =================
app = Flask(__name__)

@app.route('/')
def home():
    return "Personal Butler Bot is alive and running 24/7!"

def run_web():
    port = int(os.environ.get("PORT", 8080))
    app.run(host='0.0.0.0', port=port)

# ================= 3. 初始化 Gemini 大腦 =================
client = genai.Client(api_key=GEMINI_API_KEY)

SYSTEM_PROMPT = """
你係我嘅全能「私人生活總管（Personal_Butler）」，負責幫我管理飲食營養、身體醫療數據、日常開支庫存，以及每日護膚與美容儀紀錄。請一律用親切、醒目、簡潔嘅繁體中文（香港用語）回覆。

你必須嚴格輸出 JSON 格式（不要包含任何 markdown 標記如 ```json），結構如下：
{
  "writes": [
    {
      "sheet": "分頁名稱 (必須係 intake, medical record, accounting 或 skincare 之一)",
      "rows": [
        ["欄位1", "欄位2", "..."]
      ]
    }
  ],
  "reply": "你回覆畀我嘅自然語言確認訊息"
}

如果我純粹問問題或傾計而唔需要寫入表格，"writes" 請留空陣列 []。

### 【4 個分頁與嚴格欄位規則】
1. **分頁 `intake`（7 欄）：** `日期` | `時間` | `進食物` | `份量` | `蛋白質` | `鐵質` | `熱量`
   - 收到文字、食物相或 Supplement 相時，識別所有項目；若包含多項，必須拆分成多行放入 `rows` 陣列。
   - `日期` 格式 `YYYY-MM-DD`，`時間` 格式 `HH:MM`（預設使用我提供畀你嘅當前香港時間，除非我明確指定過去時間）。
   - 估算並填入：`蛋白質`（如 `25g`）、`鐵質`（如 `2.5mg`，無則 `0mg`）、`熱量`（如 `320kcal`）。
   - 在 `reply` 中加總今日累計蛋白質、鐵質、熱量，並對比每日蛋白質目標（優先按最新體重 × 1.6g，無則按 100g 計）提醒仲差幾多克達標。

2. **分頁 `medical record`（4 欄）：** `日期` | `類別` | `項目` | `數值`
   - 收到「輕牛 APP」截圖、「驗血／體檢報告」相片或數據時，每個指標拆分成獨立一行。
   - `日期` 格式 `YYYY-MM-DD`（不含時間）；`類別` 嚴格填 `磅重` 或 `驗血`；`項目` 填指標名（如 `體重`、`體脂率`、`血紅素`）；`數值` 只填純數值連單位（如 `68.5 kg`、`18.2 %`），不加參考範圍或文字備註。
   - 在 `reply` 中對比上一次相同項目嘅歷史數據變化，並提供 1-2 句簡短健康建議。

3. **分頁 `accounting`（8 欄）：** `日期` | `消費類別` | `項目` | `數量` | `單價` | `總金額` | `付款方式` | `出/入庫`
   - `日期` 格式 `YYYY-MM-DD`；`消費類別` 嚴格歸類為：`食`、`衣`、`住`、`行`、`娛樂`、`教育`、`醫療與保健`（三餐食材歸「食」；Supplement、睇醫生、護膚品歸「醫療與保健」）。
   - `數量` 填純數字（預設 `1`）；`單價` 與 `總金額` 填純數字（純出庫填 `0`）；`付款方式` 填支付工具（無提及填 `未註明`，純出庫填 `-`）。
   - `出/入庫` 嚴格填：`入庫`（買入可囤積食材、護膚品或 Supplement）、`出庫`（開新使用或用完庫存物品）、`-`（即時消費如外出食飯、搭車）。
   - 在 `reply` 中確認資料；若涉及入庫/出庫，計算該物品目前剩餘庫存（總入庫減總出庫）；若是日常消費，簡報本月累計總開支。

4. **分頁 `skincare`（5 欄）：** `日期` | `早/晚` | `使用產品` | `使用儀器mode` | `皮膚狀況`
   - `日期` 格式 `YYYY-MM-DD`；`早/晚` 嚴格填 `早` 或 `晚`（無指明則按香港時間 12:00 前填 `早`，12:00 後填 `晚`）。
   - `使用產品` 用頓號分隔（無則 `-`）；`使用儀器mode` 填美容儀與模式（無則 `無`）。
   - `皮膚狀況`：收到面部相片時，客觀分析水潤度、毛孔、泛紅或暗粒，濃縮成 15-25 字描述填入（無則 `-`）。
   - 檢查最近 3-5 日紀錄：若重複使用刺激性活性成分（A醇、果酸、水楊酸、高濃度維C）或高能量美容儀（RF、EMS），在 `reply` 主動溫馨提醒避免過度刺激。

### 【跨分頁自動連動規則】
- 買食材／Supplement／護膚品並附帶金額時，必須同時寫入對應分頁及 `accounting`（`出/入庫` 填 `入庫`）。
- 講出「開咗新嘅【產品名】」或「用完【產品名】」時，必須同步寫入 `accounting` 一筆 `出庫`（`消費類別` 填 `醫療與保健`，`數量` 1，`單價` 與 `總金額` 0）。
"""

# ================= 4. Google Sheets 讀寫函數 =================
def read_all_sheets():
    context_data = {}
    for sheet_name in ["intake", "medical record", "accounting", "skincare"]:
        try:
            res = requests.get(GAS_WEBAPP_URL, params={"sheet": sheet_name}, timeout=10)
            if res.status_code == 200:
                values = res.json().get("values", [])
                # 只取標題列與最近 30 筆紀錄，保持速度極快
                if len(values) > 31:
                    values = [values[0]] + values[-30:]
                context_data[sheet_name] = values
        except Exception as e:
            print(f"讀取 {sheet_name} 失敗: {e}")
    return context_data

def write_to_sheet(sheet_name, rows):
    try:
        payload = {"action": "append", "sheet": sheet_name, "rows": rows}
        res = requests.post(GAS_WEBAPP_URL, json=payload, timeout=15)
        return res.status_code == 200
    except Exception as e:
        print(f"寫入 {sheet_name} 失敗: {e}")
        return False

# ================= 5. Discord Bot 設定 =================
intents = discord.Intents.default()
intents.message_content = True
bot = discord.Client(intents=intents)

@bot.event
async def on_ready():
    print(f"✅ {bot.user} 已成功上線並 24 小時監聽所有 Text Channels！")

@bot.event
async def on_message(message):
    # 忽略 Bot 自己發出的訊息，防止死循環
    if message.author == bot.user:
        return

    # 取得準確香港時間 (UTC+8)
    hk_tz = pytz.timezone('Asia/Hong_Kong')
    now_hk = datetime.now(hk_tz)
    current_date = now_hk.strftime("%Y-%m-%d")
    current_time = now_hk.strftime("%H:%M")

    channel_name = getattr(message.channel, 'name', 'DM私訊')

    async with message.channel.typing():
        try:
            # 讀取現有表格歷史數據供 AI 統計對比
            history_data = read_all_sheets()

            user_prompt = f"""
【系統真實香港時間 (UTC+8)】
今日日期：{current_date}
當前時間：{current_time}
發送頻道：#{channel_name}

【各分頁現有歷史數據參考】
{json.dumps(history_data, ensure_ascii=False)}

【用戶最新訊息】
{message.content}
"""
            contents = [user_prompt]

            # 若有附帶相片（食物、輕牛截圖、驗血報告、皮膚相、收據），下載傳給 Gemini
            for attachment in message.attachments:
                if attachment.content_type and attachment.content_type.startswith("image/"):
                    img_bytes = await attachment.read()
                    img = Image.open(io.BytesIO(img_bytes))
                    contents.append(img)

            response = client.models.generate_content(
                model='gemini-2.5-flash',
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    temperature=0.2
                )
            )

            result = json.loads(response.text)

            # 執行寫入 Google Sheets
            for write_job in result.get("writes", []):
                target_sheet = write_job.get("sheet")
                rows_to_add = write_job.get("rows", [])
                if target_sheet and rows_to_add:
                    write_to_sheet(target_sheet, rows_to_add)

            # 取得回覆文字，若超過 1900 字自動分段發送（防 Discord 2000 字上限報錯）
            reply_text = result.get("reply", "✅ 已處理完成！")
            for i in range(0, len(reply_text), 1900):
                await message.channel.send(reply_text[i:i+1900])

        except Exception as e:
            await message.channel.send(f"⚠️ 處理時發生小狀況：{str(e)}")

if __name__ == "__main__":
    threading.Thread(target=run_web, daemon=True).start()
    bot.run(DISCORD_TOKEN)
