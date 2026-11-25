function doGet(e) {
  var sheetName = e.parameter.sheet;
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName(sheetName);
  if (!sheet) {
    return ContentService.createTextOutput(JSON.stringify({error: "Sheet not found"})).setMimeType(ContentService.MimeType.JSON);
  }
  var values = sheet.getDataRange().getValues();
  return ContentService.createTextOutput(JSON.stringify({values: values})).setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  var data = JSON.parse(e.postData.contents);
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = ss.getSheetByName(data.sheet);
  if (!sheet) {
    return ContentService.createTextOutput(JSON.stringify({status: "error", message: "Sheet not found"})).setMimeType(ContentService.MimeType.JSON);
  }

  var action = data.action || "append";

  if (action === "append") {
    var rows = data.rows || [];
    for (var i = 0; i < rows.length; i++) {
      sheet.appendRow(rows[i]);
    }
    return ContentService.createTextOutput(JSON.stringify({status: "success", action: "append"})).setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "update") {
    var rowIndex = parseInt(data.row_index, 10);
    var newRow = data.row;
    if (rowIndex >= 2 && newRow && newRow.length > 0) {
      sheet.getRange(rowIndex, 1, 1, newRow.length).setValues([newRow]);
      return ContentService.createTextOutput(JSON.stringify({status: "success", action: "update", row_index: rowIndex})).setMimeType(ContentService.MimeType.JSON);
    }
    return ContentService.createTextOutput(JSON.stringify({status: "error", message: "Invalid row_index"})).setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "delete") {
    var delIndex = parseInt(data.row_index, 10);
    if (delIndex >= 2 && delIndex <= sheet.getLastRow()) {
      sheet.deleteRow(delIndex);
      return ContentService.createTextOutput(JSON.stringify({status: "success", action: "delete", row_index: delIndex})).setMimeType(ContentService.MimeType.JSON);
    }
    return ContentService.createTextOutput(JSON.stringify({status: "error", message: "Invalid row_index"})).setMimeType(ContentService.MimeType.JSON);
  }

  return ContentService.createTextOutput(JSON.stringify({status: "error", message: "Unknown action"})).setMimeType(ContentService.MimeType.JSON);
}
