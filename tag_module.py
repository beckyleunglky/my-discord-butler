# === [TAG_MODULE 1/4] START ===
# 【功能備註】Genie 獨立自訂快捷 Tag 模組（第1段：Google Sheets tags 分頁雲端讀寫引擎）
import time
from datetime import datetime
import pytz
from flask import Blueprint, request, jsonify

tag_bp = Blueprint("tag_bp", __name__)

def _get_tags_ws(sh):
    from main import get_ws_ci
    ws = get_ws_ci(sh, "tags")
    if not ws:
        ws = sh.add_worksheet(title="tags", rows=500, cols=4)
        ws.append_row(["TagID", "Tag名稱", "預設欄位模板", "建立時間"], value_input_option="USER_ENTERED")
    return ws

def get_cloud_tags(sh=None):
    from main import get_sheet, col_val
    sh = sh or get_sheet()
    ws = _get_tags_ws(sh)
    rows = ws.get_all_values()
    out = list()
    for idx, r in enumerate(rows[1:], start=2):
        tid = col_val(r, 0)
        name = col_val(r, 1)
        tpl = col_val(r, 2)
        if not tid or not name or tid.startswith("TagID"):
            continue
        out.append({"row_index": idx, "id": tid, "name": name, "template": tpl})
    return out

def save_cloud_tag(tid, name, tpl):
    from main import get_sheet, col_val, invalidate_sheet_cache
    sh = get_sheet()
    ws = _get_tags_ws(sh)
    rows = ws.get_all_values()
    hk_now = datetime.now(pytz.timezone("Asia/Hong_Kong")).strftime("%Y-%m-%d %H:%M")
    for idx, r in enumerate(rows[1:], start=2):
        if col_val(r, 0) == tid:
            ws.update_cell(idx, 2, name)
            ws.update_cell(idx, 3, tpl)
            invalidate_sheet_cache("tags")
            return get_cloud_tags(sh)
    new_id = tid or f"tag_{int(time.time() * 1000)}"
    ws.append_row([new_id, name, tpl, hk_now], value_input_option="USER_ENTERED")
    invalidate_sheet_cache("tags")
    return get_cloud_tags(sh)

def delete_cloud_tag(tid):
    from main import get_sheet, col_val, invalidate_sheet_cache
    sh = get_sheet()
    ws = _get_tags_ws(sh)
    rows = ws.get_all_values()
    to_del = [idx for idx, r in enumerate(rows[1:], start=2) if col_val(r, 0) == tid]
    for idx in reversed(to_del):
        ws.delete_rows(idx)
    invalidate_sheet_cache("tags")
    return get_cloud_tags(sh)
# === [TAG_MODULE 1/4] END ===


# === [TAG_MODULE 2/4] START ===
# 【功能備註】Genie 獨立自訂快捷 Tag 模組（第2段：/api/tags 讀取、新增修改與刪除路由）
@tag_bp.route("/api/tags")
def api_tags():
    from main import check_pin
    if not check_pin(request.args.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        return jsonify({"tags": get_cloud_tags()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@tag_bp.route("/api/tag_save", methods=["POST"])
def api_tag_save():
    from main import check_pin
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    tid = str(data.get("id", "")).strip()
    name = str(data.get("name", "")).strip()
    tpl = str(data.get("template", "")).strip()
    if not name or not tpl:
        return jsonify({"error": "請填寫 Tag 名稱及預設模板"}), 400
    try:
        return jsonify({"tags": save_cloud_tag(tid, name, tpl)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@tag_bp.route("/api/tag_delete", methods=["POST"])
def api_tag_delete():
    from main import check_pin
    data = request.get_json(silent=True) or {}
    if not check_pin(data.get("pin")):
        return jsonify({"error": "Unauthorized"}), 401
    tid = str(data.get("id", "")).strip()
    if not tid:
        return jsonify({"error": "缺少 Tag ID"}), 400
    try:
        return jsonify({"tags": delete_cloud_tag(tid)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
# === [TAG_MODULE 2/4] END ===


# === [TAG_MODULE 3/4] START ===
# 【功能備註】Genie 獨立自訂快捷 Tag 模組（第3段：前端 TAG_JS 雲端同步、Tag抽屜渲染與光標定位填入）
TAG_JS = """
let customTags = new Array();
try { customTags = JSON.parse(localStorage.getItem("butler_custom_tags") || "[]"); } catch(e) { customTags = new Array(); }

async function loadCloudTags(){
  try {
    let r = await fetch("/api/tags?pin=" + encodeURIComponent(pin || ""), {cache: "no-store"});
    if(!r.ok) return;
    let d = await r.json();
    if(Array.isArray(d.tags)){
      customTags = d.tags;
      try { localStorage.setItem("butler_custom_tags", JSON.stringify(customTags)); } catch(e) {}
      if(curId === "record") renderTagDrawer();
    }
  } catch(e) {}
}

function toggleTagDrawer(){
  let td = document.getElementById("tagDrawer");
  let sd = document.getElementById("chips");
  let actBar = document.getElementById("actBar");
  if(!td) return;
  let isOpen = td.style.display === "flex";
  if(sd) sd.style.display = "none";
  td.style.display = isOpen ? "none" : "flex";
  if(actBar) actBar.classList.toggle("top-bd", isOpen);
  if(!isOpen) renderTagDrawer();
}

function applyCustomTag(tpl){
  let inp = document.getElementById("txt");
  let td = document.getElementById("tagDrawer");
  let actBar = document.getElementById("actBar");
  if(td) td.style.display = "none";
  if(actBar) actBar.classList.add("top-bd");
  if(!inp) return;
  inp.value = tpl;
  inp.focus();
  let pos = tpl.indexOf("：");
  if(pos === -1) pos = tpl.indexOf(":");
  if(pos !== -1) inp.setSelectionRange(pos + 1, pos + 1);
}

function renderTagDrawer(){
  let td = document.getElementById("tagDrawer");
  if(!td) return;
  td.innerHTML = "";
  customTags.forEach(tg => {
    td.appendChild(makeChip(tg.name, () => applyCustomTag(tg.template), ""));
  });
  td.appendChild(makeChip("⚙️ 管理", openTagManager, "ok"));
}
"""
# === [TAG_MODULE 3/4] END ===


# === [TAG_MODULE 4/4] START ===
# 【功能備註】Genie 獨立自訂快捷 Tag 模組（第4段：前端 TAG_JS 新增、修改與刪除快捷 Tag 彈窗）
TAG_JS += """
function closeTagModal(){
  let m = document.getElementById("tagModal");
  if(m) m.style.display = "none";
}

async function addOrEditTag(existing){
  let name = prompt("請輸入 Tag 按鈕名稱（例如：🍜 食飯、🛒 買嘢、🧴 護膚）：", existing ? existing.name : "");
  if(name === null || !name.trim()) return;
  let tpl = prompt("請輸入預設欄位模板（例如：項目： | 金額： | 付款：）：", existing ? existing.template : "項目： | 金額： | 付款：");
  if(tpl === null || !tpl.trim()) return;
  try {
    let r = await fetch("/api/tag_save", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, id: existing ? existing.id : "", name: name.trim(), template: tpl.trim()})
    });
    let d = await r.json();
    if(!r.ok || d.error) throw new Error(d.error || "儲存失敗");
    customTags = d.tags || new Array();
    try { localStorage.setItem("butler_custom_tags", JSON.stringify(customTags)); } catch(e) {}
    renderTagDrawer();
    openTagManager();
  } catch(e) { alert("❌ " + e.message); }
}

async function deleteCustomTag(tg){
  let ok = true;
  try { ok = confirm("⚠️ 確定要刪除快捷 Tag「" + tg.name + "」嗎？"); } catch(e) { ok = true; }
  if(!ok) return;
  try {
    let r = await fetch("/api/tag_delete", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pin: pin, id: tg.id})
    });
    let d = await r.json();
    if(!r.ok || d.error) throw new Error(d.error || "刪除失敗");
    customTags = d.tags || new Array();
    try { localStorage.setItem("butler_custom_tags", JSON.stringify(customTags)); } catch(e) {}
    renderTagDrawer();
    openTagManager();
  } catch(e) { alert("❌ " + e.message); }
}

function openTagManager(){
  let m = document.getElementById("tagModal");
  let list = document.getElementById("tagList");
  if(!m || !list) return;
  list.innerHTML = "";

  let newBtn = document.createElement("button");
  newBtn.className = "new-btn";
  newBtn.innerText = "➕ 新增自訂快捷 Tag";
  newBtn.onclick = () => addOrEditTag(null);
  list.appendChild(newBtn);

  if(!customTags.length){
    let empty = document.createElement("div");
    empty.style.cssText = "text-align:center;color:#94a3b8;font-size:13px;padding:14px 0";
    empty.innerText = "尚未設定自訂快捷 Tag，按上方按鈕即可新增";
    list.appendChild(empty);
  } else {
    customTags.forEach(tg => {
      let item = document.createElement("div");
      item.className = "p-item";
      let info = document.createElement("div");
      info.className = "p-info";
      info.onclick = () => { closeTagModal(); applyCustomTag(tg.template); };
      let title = document.createElement("div");
      title.className = "p-title";
      title.innerText = tg.name;
      let sub = document.createElement("div");
      sub.className = "p-sub";
      sub.innerText = tg.template;
      info.appendChild(title); info.appendChild(sub);

      let acts = document.createElement("div");
      acts.className = "p-acts";
      let editBtn = document.createElement("button");
      editBtn.className = "p-btn";
      editBtn.innerText = "修改";
      editBtn.onclick = () => addOrEditTag(tg);
      let delBtn = document.createElement("button");
      delBtn.className = "p-btn del";
      delBtn.innerText = "刪除";
      delBtn.onclick = () => deleteCustomTag(tg);
      acts.appendChild(editBtn); acts.appendChild(delBtn);
      item.appendChild(info); item.appendChild(acts);
      list.appendChild(item);
    });
  }
  m.style.display = "flex";
}
"""
# === [TAG_MODULE 4/4] END ===

