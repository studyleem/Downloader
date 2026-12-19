/**
 * FBISE project - Bound to your Google Sheet "Downloaded List (FBISE)"
 * (open the Sheet -> Extensions -> Apps Script -> paste this).
 *
 * One-time setup:
 *  1. Project Settings -> Script Properties -> add  TOKEN = (a long random secret)
 *  2. Run authorize() once from the editor and accept the permissions.
 *  3. Deploy -> New deployment -> Web app
 *       Execute as: Me      Who has access: Anyone
 *     Copy the Web App URL (this is APPS_SCRIPT_URL for GitHub).
 *  After editing this code later: Deploy -> Manage deployments -> edit -> New version.
 *
 * Files are copied (PDFs stay PDFs) into sub-folders of "Auto Downloads", e.g.
 *   Auto Downloads / FBISE 9th Class Computer Science Notes
 *   Auto Downloads / FBISE 9th Class Computer Science MCQs
 *   Auto Downloads / FBISE 9th Class Computer Science Book
 * The sender (GitHub) tells this script which sub-folder each file belongs in.
 * Files already copied are never copied twice.
 */
const FOLDER_NAME = 'Auto Downloads';   // root folder in the FBISE Google Drive
// Sub-folders inside it are named like: FBISE 9th Class Computer Science Notes
const MAX_IDS_PER_CALL = 25;
const TIME_BUDGET_MS = 4.5 * 60 * 1000;   // Apps Script stops at 6 min
// Leave '' to use the Sheet this script is bound to (Extensions -> Apps Script from that Sheet).
const SHEET_ID = '';
function sheet_() {
  return (SHEET_ID ? SpreadsheetApp.openById(SHEET_ID) : SpreadsheetApp.getActiveSpreadsheet()).getSheets()[0];
}

function authorize() {                      // run once manually
  DriveApp.getRootFolder();
  sheet_();
}

function doPost(e) {
  const started = Date.now();
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return json_({ error: 'busy' });
  try {
    const data = JSON.parse(e.postData.contents);
    const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
    if (!token || data.token !== token) return json_({ error: 'unauthorized' });

    // new format: items = [{id, folder}]; old format (ids = [...]) still works
    let items = data.items || (data.ids || []).map(function (id) { return { id: id, folder: '' }; });
    items = items.slice(0, MAX_IDS_PER_CALL).filter(function (it) {
      return it && /^[\w-]{20,}$/.test(it.id);
    });

    const sheet = sheet_();
    if (sheet.getLastRow() === 0) {
      sheet.appendRow(['File ID', 'Name', 'Status', 'Date', 'Copy link', 'Folder']);
    } else if (!sheet.getRange(1, 6).getValue()) {
      sheet.getRange(1, 6).setValue('Folder');
    }

    // known[id] = { row, copyId, folder }
    const known = {};
    const last = sheet.getLastRow();
    if (last > 1) {
      sheet.getRange(2, 1, last - 1, 6).getValues().forEach(function (r, i) {
        const m = /[-\w]{25,}/.exec(String(r[4] || ''));
        known[String(r[0])] = { row: i + 2, copyId: m ? m[0] : '', folder: String(r[5] || '') };
      });
    }

    const root = getRoot_();
    const subCache = {};
    const results = [];

    items.forEach(function (it) {
      const id = it.id;
      const sub = cleanName_(it.folder);
      const k = known[id];

      // ---- already copied: just make sure it sits in the right sub-folder
      if (k) {
        if (!sub || k.folder === sub || !k.copyId) {
          results.push({ id: id, status: 'duplicate', folder: k.folder, filed: !!k.folder });
          return;
        }
        try {
          const target = getSub_(root, sub, subCache);
          DriveApp.getFileById(k.copyId).moveTo(target);
          sheet.getRange(k.row, 6).setValue(sub);
          k.folder = sub;
          results.push({ id: id, status: 'moved', folder: sub });
        } catch (err) {
          results.push({ id: id, status: 'duplicate', message: 'could not move: ' + String(err).slice(0, 100) });
        }
        return;
      }

      if (Date.now() - started > TIME_BUDGET_MS) {
        results.push({ id: id, status: 'deferred', message: 'out of time, next run' });
        return;
      }
      let file;
      try {
        file = DriveApp.getFileById(id);
        const access = file.getSharingAccess();
        if (access !== DriveApp.Access.ANYONE && access !== DriveApp.Access.ANYONE_WITH_LINK) {
          results.push({ id: id, status: 'private', message: 'not public - skipped' });
          return;
        }
      } catch (err) {
        if (/Access denied: DriveApp|authorization/i.test(String(err))) {   // script not authorized: NOT a private file
          results.push({ id: id, status: 'error', message: 'Script not authorized: run authorize() and redeploy as a New version' });
        } else {
          results.push({ id: id, status: 'private', message: 'no access - skipped' });
        }
        return;
      }
      try {
        const target = sub ? getSub_(root, sub, subCache) : root;
        const copy = file.makeCopy(file.getName(), target);
        sheet.appendRow([id, file.getName(), 'copied', new Date(), copy.getUrl(), sub]);
        known[id] = { row: sheet.getLastRow(), copyId: copy.getId(), folder: sub };
        results.push({ id: id, status: 'copied', folder: sub });
      } catch (err) {
        results.push({ id: id, status: 'error', message: String(err).slice(0, 150) });
      }
    });

    return json_({ results: results });
  } catch (err) {
    return json_({ error: String(err).slice(0, 200) });
  } finally {
    lock.releaseLock();
  }
}

function getRoot_() {
  const it = DriveApp.getFoldersByName(FOLDER_NAME);
  return it.hasNext() ? it.next() : DriveApp.createFolder(FOLDER_NAME);
}

function getSub_(root, name, cache) {
  if (cache[name]) return cache[name];
  const it = root.getFoldersByName(name);
  cache[name] = it.hasNext() ? it.next() : root.createFolder(name);
  return cache[name];
}

function cleanName_(s) {
  return String(s || '').replace(/[\\\/:*?"<>|\r\n\t]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 100);
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
