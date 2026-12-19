# -*- coding: utf-8 -*-
"""
Slow, resumable FBISE sender. Uses the crawler in studyleem_super_downloader.py.

Every run (short, to save GitHub minutes):
  1. crawls https://studyplusplus.com/fbise for at most CRAWL_SECONDS and saves where it stopped
  2. sends at most IDS_PER_RUN Drive IDs to your Apps Script (copied into "Auto Downloads")
  3. writes report.md : copied / waiting / private (skipped, never bypassed) / errors
When the whole section is crawled and nothing is left to send, the run ends in seconds.
"""
import collections
import datetime
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

import studyleem_super_downloader as sd

SITE = "https://studyplusplus.com"
# slug on the website -> label used in Drive folder names, classes to seed the crawl with
BOARDS = {
    "fbise": {"label": "FBISE", "classes": range(5, 13), "prefix": ""},
}
ACTIVE = list(BOARDS)          # this project handles ONE board only
WEB_APP_URL = os.environ.get("APPS_SCRIPT_URL", "")
TOKEN = os.environ.get("APPS_SCRIPT_TOKEN", "")

IDS_PER_RUN = int(os.environ.get("IDS_PER_RUN") or 15)         # IDs sent to Drive per run
CRAWL_SECONDS = int(os.environ.get("CRAWL_SECONDS") or 120)    # crawl time per run
WORKERS = 3                                                    # gentle on your website
RECHECK_PRIVATE_DAYS = 7      # private files are checked again after this many days
RECRAWL_DAYS = 7              # after a full crawl, start again after this many days (new pages)
MAX_PAGE_FAILS = 3
DRIVE_KINDS = {"file", "doc", "slide", "sheet"}


def files_for(board):
    p = BOARDS[board]["prefix"]          
    return p + "crawl_state.json", p + "ids.json", p + "report.md"


def log(m):
    print(m, flush=True)


def now():
    return datetime.datetime.utcnow()


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"), sort_keys=True)


def new_state():
    return {"visited": [], "frontier": [], "pages": {}, "fails": {}, "dead": [],
            "folder_cache": {}, "complete": False, "completed_at": None, "pages_crawled": 0}


def seeds(board):
    root = "%s/%s" % (SITE, board)
    s = [root, root + "/books"]
    for n in BOARDS[board]["classes"]:
        s.append("%s/%d" % (root, n))
        s.append("%s/books?class=%d" % (root, n))
    return s


# ------------------------------------------------------------- folder naming
def ordinal(n):
    n = int(n)
    if 10 <= n % 100 <= 20:
        return "%dth" % n
    return "%d%s" % (n, {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def folder_for(page, board):
    """Drive sub-folder for a file, from the page it was found on, e.g.
       .../fbise/9/computer-science/chapter-1       -> 'FBISE 9th Class Computer Science Notes'
       .../fbise/books/9/computer-science           -> 'FBISE 9th Class Computer Science Book'
       .../fbise/9/computer-science/chapter-1-mcqs  -> 'FBISE 9th Class Computer Science MCQs'"""
    label = BOARDS[board]["label"]
    parts = [p for p in urllib.parse.urlparse(page or "").path.lower().split("/") if p]
    if parts and parts[0] == board:
        parts = parts[1:]
    kind = None
    if parts and parts[0] == "books":
        kind, parts = "Book", parts[1:]
    cls = parts[0] if parts and parts[0].isdigit() else ""
    subj = sd.slug_title(parts[1]) if len(parts) > 1 else ""
    rest = parts[2] if len(parts) > 2 else ""
    if kind is None:
        if "scenario" in rest:
            kind = "Scenario MCQs"
        elif "mcq" in rest:
            kind = "MCQs"
        elif "paper" in rest:
            kind = "Papers"
        elif "syllabus" in rest or "slo" in rest.split("-"):
            kind = "Syllabus"
        else:
            kind = "Notes"          # chapter-N, exercise-N, review-N, ghazal-N, subject page ...
    cls_txt = "%s Class" % ordinal(cls) if cls else ""
    if cls and subj:
        return sd.safe(" ".join((label, cls_txt, subj, kind)), 100)
    return sd.safe(" ".join(x for x in (label, cls_txt, "Other") if x), 100)


# ------------------------------------------------------------------ crawler
class BudgetCrawler(sd.Crawler):
    """Your Crawler, but it stops after a time budget and hands back the unfinished queue."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.halt = threading.Event()
        self.leftover, self.fail_now = [], []

    def worker(self):
        while True:
            u = self.q.get()
            if u is None:
                self.q.task_done()
                return
            try:
                if self.halt.is_set():
                    with self.lock:
                        self.leftover.append(u)
                else:
                    self.process(u)
                    time.sleep(0.3)
            except Exception as e:  # noqa
                with self.lock:
                    self.errors += 1
                    self.fail_now.append(u)
                log("Page fail: %s (%s)" % (u, e))
            finally:
                self.q.task_done()

    def crawl(self, frontier, seconds):
        ts = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.workers)]
        for t in ts:
            t.start()
        for u in frontier:
            self.q.put(u)
        deadline = time.time() + seconds
        while self.q.unfinished_tasks and time.time() < deadline:
            time.sleep(0.25)
        self.halt.set()
        self.q.join()
        for _ in ts:
            self.q.put(None)


def crawl_step(state, board):
    if state["complete"]:
        age = (now() - parse_iso(state["completed_at"])).days if state["completed_at"] else 999
        if age < RECRAWL_DAYS:
            return
        log("Weekly re-crawl: looking for new pages.")
        state.update(visited=[], frontier=[], fails={}, complete=False)
    frontier = list(state["frontier"])
    if not state["visited"] and not frontier:
        frontier = seeds(board)
    cr = BudgetCrawler("%s/%s" % (SITE, board), WORKERS, threading.Event(), log, lambda s: None, max_pages=20000)
    cr.visited = set(state["visited"])
    for u in frontier:
        cr.visited.add(u)
        cr.visited.add(cr.canon(u))
    cr.crawl(frontier, CRAWL_SECONDS)

    state["visited"] = sorted(cr.visited)
    state["pages_crawled"] += cr.checked
    for u, p in cr.pages.items():                      # keep only pages that have refs
        if p["refs"]:
            state["pages"][u] = {"h1": p["h1"], "refs": [list(r) for r in p["refs"]]}
    nxt = list(cr.leftover)
    for u in cr.fail_now:
        state["fails"][u] = state["fails"].get(u, 0) + 1
        if state["fails"][u] < MAX_PAGE_FAILS:
            nxt.append(u)
        else:
            state["dead"].append(u)
    state["frontier"] = nxt
    if not nxt:
        state["complete"], state["completed_at"] = True, iso(now())
        log("Crawl COMPLETE: reached the last page of the section.")
    else:
        log("Crawl paused: %d pages done this run, %d still waiting for next run." % (cr.checked, len(nxt)))


# --------------------------------------------------------------- IDs
def collect_ids(state, ids):
    pages = {u: {"h1": p["h1"], "refs": [tuple(r) for r in p["refs"]]} for u, p in state["pages"].items()}
    expanded = 0
    for u in sorted(pages, key=lambda x: sd.natural(urllib.parse.urlparse(x).path)):
        for kind, ref in pages[u]["refs"]:
            found = []
            if kind in DRIVE_KINDS:
                found = [ref]
            elif kind == "folder":
                if ref not in state["folder_cache"] and expanded < 10:
                    expanded += 1
                    items = sd.expand_folder(ref, log)
                    state["folder_cache"][ref] = [i for k, i, n in items if k in DRIVE_KINDS]
                found = state["folder_cache"].get(ref, [])
            for fid in found:
                if fid not in ids:
                    ids[fid] = {"status": "pending", "page": u, "title": pages[u]["h1"], "tries": 0}


def pick_batch(ids):
    """Every public file is retried until it is copied. Nothing is ever abandoned:
    a file that fails stays queued, first a few times quickly, then once a week."""
    batch = []
    for i, v in ids.items():
        s = v["status"]
        if s == "copied" and not v.get("filed"):
            batch.append(i)                                            # copied earlier: move into its sub-folder
        elif s == "pending":
            batch.append(i)
        elif s == "error" and v.get("tries", 0) < 3:
            batch.append(i)                                            # retry soon
        elif s in ("error", "private") and v.get("checked") and \
                (now() - parse_iso(v["checked"])).days >= RECHECK_PRIVATE_DAYS:
            batch.append(i)                                            # retry weekly, forever
    return batch[:IDS_PER_RUN]


def post(batch):
    body = json.dumps({"token": TOKEN, "items": batch}).encode("utf-8")
    req = urllib.request.Request(WEB_APP_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=330) as r:      # Apps Script redirects; urllib follows
        return json.loads(r.read().decode("utf-8"))


def send_step(ids, board):
    batch = pick_batch(ids)
    if not batch:
        log("Nothing to send this run.")
        return True
    log("Sending %d IDs to Apps Script..." % len(batch))
    try:
        res = post([{"id": i, "folder": folder_for(ids[i].get("page"), board)} for i in batch])
    except Exception as e:  # noqa
        log("Apps Script call failed: %s" % e)
        return True
    if res.get("error"):
        log("Apps Script error: %s" % res["error"])
        return False
    for r in res.get("results", []):
        v = ids.get(r["id"])
        if not v:
            continue
        log("%s -> %s %s" % (r["id"], r["status"], r.get("message", "")))
        s = r["status"]
        if s in ("copied", "duplicate", "moved"):
            v["status"] = "copied"
            if s != "duplicate" or r.get("filed"):
                v["filed"] = True
            v["folder"] = r.get("folder", "")
        elif s == "private":
            v["status"], v["checked"] = "private", iso(now())
        elif s == "error":
            v["status"], v["checked"] = "error", iso(now())
            v["tries"], v["msg"] = v.get("tries", 0) + 1, r.get("message", "")
        # "deferred" stays pending
    return True


# --------------------------------------------------------------- report
def write_report(state, ids, board):
    c = collections.Counter(v["status"] for v in ids.values())
    L = ["# Drive ID report - %s" % BOARDS[board]["label"], "", "Updated: %s UTC" % iso(now()), "",
         "- Crawl: %s (%d pages crawled, %d waiting in queue)" % (
             "COMPLETE" if state["complete"] else "in progress", state["pages_crawled"], len(state["frontier"])),
         "- IDs found: **%d**" % len(ids),
         "- Copied to Drive: **%d**" % c["copied"],
         "- Waiting to be copied: **%d**" % (c["pending"] + c["error"]),
         "- Private / not downloadable (skipped): **%d**" % c["private"], ""]
    priv = [(v.get("page", ""), i, v.get("title", "")) for i, v in ids.items() if v["status"] == "private"]
    if priv:
        L += ["## Private - skipped (not copied)", "", "| Page | Title | Drive link |", "|---|---|---|"]
        for page, i, t in sorted(priv):
            L.append("| %s | %s | https://drive.google.com/file/d/%s/view |" % (page, t.replace("|", " "), i))
        L.append("")
    err = [(i, v.get("msg", "")) for i, v in ids.items() if v["status"] == "error"]
    if err:
        L += ["## Errors (retried up to 3 times)", ""] + ["- %s : %s" % e for e in err] + [""]
    if state["dead"]:
        L += ["## Pages that kept failing", ""] + ["- " + u for u in state["dead"]] + [""]
    with open(files_for(board)[2], "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    log("SUMMARY [" + board + "]: found=%d copied=%d waiting=%d private=%d crawl=%s" % (
        len(ids), c["copied"], c["pending"] + c["error"], c["private"],
        "complete" if state["complete"] else "in progress"))


def run_board(board):
    state_f, ids_f, _ = files_for(board)
    log("=== %s ===" % board)
    state = load_json(state_f, None) or new_state()
    ids = load_json(ids_f, None)
    if ids is None:
        ids = {}

    crawl_step(state, board)
    collect_ids(state, ids)
    save_json(state_f, state)
    save_json(ids_f, ids)

    ok = send_step(ids, board)
    save_json(ids_f, ids)
    write_report(state, ids, board)
    if not ok:
        return 1
    if state["complete"] and not ids:
        log("Crawl finished but no Drive IDs were found anywhere - check the site.")
        return 1
    return 0


def main():
    rc = 0
    for b in ACTIVE:                 # one board after the other; a problem in one never blocks the other
        try:
            rc |= run_board(b)
        except Exception as e:  # noqa
            log("Board %s failed: %s" % (b, e))
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
