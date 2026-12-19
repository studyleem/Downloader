# -*- coding: utf-8 -*-
"""
Studyleem Super Downloader  (Python 3.8+, Windows, ZERO pip install)

Homepage ya kisi bhi section ka link do:
  1. Poori site crawl hoti hai (multi-thread, gzip, retry) - akhri link tak.
  2. Har page se har qism ka Google Drive link nikalta hai
     (file, Docs/Slides/Sheets, folder, direct PDF/ZIP links).
  3. Har book ka alag folder banta hai.
  4. Parallel + resumable download: slow internet par bhi tootne par wahin se
     dobara shuru. Speed, progress bar, har file ka status live dikhta hai.

Run:  python studyleem_super_downloader.py
"""
import collections
import ctypes
import gzip  # noqa: F401  (zlib handles gzip below)
import html as htmllib
import http.cookiejar
import os
import queue
import random
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
except ImportError:          # GitHub Actions has no GUI
    tk = ttk = messagebox = filedialog = None

PLACEHOLDER = "Yahan Homepage ya Book ka Link Paste Karo"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
SKIP_EXT = (".css", ".js", ".mjs", ".map", ".png", ".jpg", ".jpeg", ".gif", ".svg",
            ".ico", ".webp", ".avif", ".woff", ".woff2", ".ttf", ".json", ".xml",
            ".txt", ".mp4", ".mp3", ".webmanifest")
DOC_EXT = (".pdf", ".zip", ".rar", ".7z", ".doc", ".docx", ".ppt", ".pptx",
           ".xls", ".xlsx", ".epub")
SKIP_PREFIX = ("/_next", "/api", "/static", "/images")
MAXTRY = 6


class Stopped(Exception):
    pass


class QuotaError(Exception):
    pass


class PrivateError(Exception):
    pass


class NotFoundError(Exception):
    pass


class TransientError(Exception):
    pass


# ------------------------------------------------------------ network layer
SSL_VERIFY = True


def _ctx():
    c = ssl.create_default_context()
    if not SSL_VERIFY:
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
    return c


def is_cert_error(e):
    if isinstance(e, ssl.SSLError):
        return True
    return isinstance(e, urllib.error.URLError) and isinstance(getattr(e, "reason", None), ssl.SSLError)


def request(url, headers=None, cj=None, timeout=30, gz=False):
    """Opens a URL. Cert error aaye to automatically unverified mode (public notes ke liye)."""
    global SSL_VERIFY
    h = {"User-Agent": UA, "Accept": "*/*"}
    if gz:
        h["Accept-Encoding"] = "gzip"
    if headers:
        h.update(headers)
    last = None
    for _ in range(2):
        handlers = [urllib.request.HTTPSHandler(context=_ctx())]
        if cj is not None:
            handlers.append(urllib.request.HTTPCookieProcessor(cj))
        op = urllib.request.build_opener(*handlers)
        try:
            return op.open(urllib.request.Request(url, headers=h), timeout=timeout)
        except Exception as e:  # noqa
            last = e
            if SSL_VERIFY and is_cert_error(e):
                SSL_VERIFY = False
                continue
            raise
    raise last


def read_text(url, cj=None, timeout=25, limit=4000000):
    r = request(url, cj=cj, timeout=timeout, gz=True)
    try:
        ctype = r.headers.get("Content-Type", "").lower()
        data = r.read(limit)
        if r.headers.get("Content-Encoding", "").lower() == "gzip":
            data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(data)
        final = r.geturl()
    finally:
        r.close()
    return final, ctype, data.decode("utf-8", "replace")


def retry(fn, tries=3, stop=None, base=1.5):
    last = None
    for i in range(tries):
        if stop is not None and stop.is_set():
            raise Stopped()
        try:
            return fn()
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404, 410):
                raise
            last = e
        except Exception as e:  # noqa
            last = e
        time.sleep(base * (2 ** i) + random.random() * 0.4)
    raise last


# ------------------------------------------------------------------ helpers
def normalize(s):
    return (s.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
             .replace("\\u0026", "&").replace("&amp;", "&").replace("&#x2F;", "/")
             .replace("&#47;", "/"))


def safe(name, limit=80):
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:limit].rstrip(" .") or "file"


def natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return ("%.0f %s" if u == "B" else "%.1f %s") % (n, u)
        n /= 1024.0


def slug_title(seg):
    seg = urllib.parse.unquote(seg)
    words = re.sub(r"[-_]+", " ", seg).split()
    return " ".join(w if w.isupper() else w.capitalize() for w in words) or "Page"


def desktop_dir():
    home = os.path.expanduser("~")
    for p in (os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop")):
        if os.path.isdir(p):
            return p
    return home


# ------------------------------------------------------- Drive link detection
_REF = [
    ("file", r"drive\.google\.com/file/(?:u/\d+/)?d/([\w-]{20,})"),
    ("file", r"drive\.google\.com/(?:u/\d+/)?(?:uc|open|viewerng/viewer|thumbnail)\?[^\"'\s<>\\]*?\bid=([\w-]{20,})"),
    ("file", r"drive\.usercontent\.google\.com/[^\"'\s<>\\]*?\bid=([\w-]{20,})"),
    ("file", r"googleusercontent\.com/d/([\w-]{20,})"),
    ("file", r"docs\.google\.com/(?:uc|open)\?[^\"'\s<>\\]*?\bid=([\w-]{20,})"),
    ("doc", r"docs\.google\.com/document/(?:u/\d+/)?d/([\w-]{20,})"),
    ("slide", r"docs\.google\.com/presentation/(?:u/\d+/)?d/([\w-]{20,})"),
    ("sheet", r"docs\.google\.com/spreadsheets/(?:u/\d+/)?d/([\w-]{20,})"),
    ("folder", r"drive\.google\.com/(?:drive/(?:u/\d+/)?folders/|folderview\?[^\"'\s<>\\]*?\bid=|"
               r"embeddedfolderview\?[^\"'\s<>\\]*?\bid=)([\w-]{20,})"),
]
_KEYS = (r"[\"'\\]+(?:drive_?id|file_?id|gdrive_?id|google_?drive_?id|driveFileId)"
         r"[\"'\\]+\s*:\s*[\"'\\]+([\w-]{20,})")
_GEN = r"/d/([\w-]{25,})(?=[/\"'\s?&<\\])"


def extract_refs(text):
    """Page text se saari Drive refs: [(kind, id)] - kind: file/doc/slide/sheet/folder."""
    hits = []
    for kind, pat in _REF:
        for m in re.finditer(pat, text, re.I):
            hits.append((m.start(), kind, m.group(1)))
    for m in re.finditer(_KEYS, text, re.I):
        hits.append((m.start(), "file", m.group(1)))
    if not hits:
        for m in re.finditer(_GEN, text):
            hits.append((m.start(), "file", m.group(1)))
    hits.sort()
    out, seen = [], set()
    for _, k, i in hits:
        if i not in seen:
            seen.add(i)
            out.append((k, i))
    return out


def expand_folder(fid, log, depth=0, seen=None):
    """Public Drive folder ki files ki list (best effort). Returns [(kind, id, name)]."""
    seen = seen if seen is not None else set()
    if fid in seen or depth > 3:
        return []
    seen.add(fid)
    out = []
    try:
        _, _, page = retry(lambda: read_text("https://drive.google.com/embeddedfolderview?id=" + fid), 3)
    except Exception as e:  # noqa
        log("Folder nahi khula (%s...): %s" % (fid[:8], e))
        return out
    page = normalize(page)
    ents = re.findall(r'id="entry-([\w-]{20,})".*?href="([^"]+)".*?flip-entry-title">(.*?)</div>', page, re.S)
    for eid, href, name in ents:
        name = htmllib.unescape(re.sub(r"<[^>]+>", "", name)).strip()
        if "/folders/" in href:
            out.extend(expand_folder(eid, log, depth + 1, seen))
        else:
            out.append(("file", eid, name))
    if not ents:
        for k, i in extract_refs(page):
            if k == "file":
                out.append((k, i, ""))
    return out


# ------------------------------------------------------------------ crawler
def extract_links(text, base):
    links = []
    for m in re.finditer(r"""href\s*=\s*["']([^"'#][^"']*)["']""", text, re.I):
        links.append(m.group(1))
    # Next.js / React: links JSON ke andar bhi hote hain
    for m in re.finditer(r"""[\"'\\]+(?:href|url|path|link|to)[\"'\\]+\s*:\s*[\"'\\]+(/[^"'\\\s<>]*)""", text):
        links.append(m.group(1))
    out = []
    for h in links:
        h = htmllib.unescape(h).strip()
        if not h or h.lower().startswith(("mailto:", "tel:", "javascript:", "data:")):
            continue
        out.append(urllib.parse.urldefrag(urllib.parse.urljoin(base, h))[0])
    return out


def page_titles(text):
    m = re.search(r"<h1[^>]*>(.*?)</h1>", text, re.I | re.S)
    h1 = ""
    if m:
        h1 = htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1)))).strip()
    return h1[:120]


class Crawler:
    def __init__(self, start, workers, stop, log, stat, max_pages=8000):
        u = urllib.parse.urlparse(start)
        self.scheme = u.scheme
        self.host = self.nh(u.netloc)
        self.prefix = u.path.rstrip("/").lower()          # '' = poori site
        self.start = self.canon(start)
        self.workers, self.stop, self.log, self.stat = workers, stop, log, stat
        self.max_pages = max_pages
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.visited = set()
        self.pages = {}
        self.failed = set()
        self.checked = 0
        self.errors = 0
        self.idcount = 0
        self.dbg = 0

    @staticmethod
    def nh(netloc):
        n = netloc.lower()
        return n[4:] if n.startswith("www.") else n

    def canon(self, url):
        p = urllib.parse.urlparse(url)
        return "%s://%s%s" % (p.scheme or self.scheme, p.netloc.lower(), p.path.rstrip("/"))

    def in_scope(self, c):
        p = urllib.parse.urlparse(c)
        if self.nh(p.netloc) != self.host:
            return False
        path = p.path.lower()
        if self.prefix and not (path == self.prefix or path.startswith(self.prefix + "/")):
            return False
        return True

    def allowed(self, c):
        path = urllib.parse.urlparse(c).path.lower()
        if path.startswith(SKIP_PREFIX) or path.endswith(SKIP_EXT):
            return False
        return self.in_scope(c)

    def process(self, url):
        final, ctype, text = retry(lambda: read_text(url), 3, self.stop)
        if ctype and "html" not in ctype and "text" not in ctype:
            return
        if self.nh(urllib.parse.urlparse(final).netloc) != self.host:
            return
        text = normalize(text)
        refs = extract_refs(text)
        h1 = page_titles(text)
        new, direct = [], []
        with self.lock:
            for l in extract_links(text, final):
                c = self.canon(l)
                lp = urllib.parse.urlparse(l).path.lower()
                if lp.endswith(DOC_EXT):
                    if self.in_scope(l) and l not in self.visited:
                        self.visited.add(l)
                        direct.append(l)
                    continue
                if c in self.visited or not self.allowed(c) or len(self.visited) >= self.max_pages:
                    continue
                self.visited.add(c)
                new.append(c)
            allrefs = refs + [("url", d) for d in direct]
            self.pages[url] = {"h1": h1, "refs": allrefs}
            self.idcount += len(allrefs)
            self.checked += 1
            if not allrefs and not new and self.dbg < 3:       # diagnosis ke liye
                self.dbg += 1
                try:
                    with open("debug_page_%d.html" % self.dbg, "w", encoding="utf-8") as f:
                        f.write("<!-- %s -->\n%s" % (url, text))
                except OSError:
                    pass
        for c in new:
            self.q.put(c)

    def worker(self):
        while True:
            u = self.q.get()
            if u is None:
                self.q.task_done()
                return
            try:
                if not self.stop.is_set():
                    self.process(u)
            except Stopped:
                pass
            except Exception as e:  # noqa
                with self.lock:
                    self.errors += 1
                    self.failed.add(u)
                self.log("Page fail: %s (%s)" % (u, e))
            finally:
                self.q.task_done()

    def _wait(self):
        while self.q.unfinished_tasks:
            if self.stop.is_set():
                try:
                    while True:
                        self.q.get_nowait()
                        self.q.task_done()
                except queue.Empty:
                    pass
            self.stat("Pages check: %d | Queue: %d | Drive links: %d | Errors: %d"
                      % (self.checked, self.q.qsize(), self.idcount, self.errors))
            time.sleep(0.25)

    def run(self):
        self.visited.add(self.start)
        self.q.put(self.start)
        ts = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.workers)]
        for t in ts:
            t.start()
        self._wait()
        if self.failed and not self.stop.is_set():          # fail pages ek baar dobara
            again = list(self.failed)
            self.failed.clear()
            self.errors = 0
            self.log("%d fail pages dobara try ho rahe hain..." % len(again))
            for u in again:
                self.q.put(u)
            self._wait()
        for _ in ts:
            self.q.put(None)
        self.stat("Crawl complete: %d pages | %d Drive links | %d errors"
                  % (self.checked, self.idcount, self.errors))
        return self.pages


def book_key(url):
    segs = [s for s in urllib.parse.urlparse(url).path.split("/") if s]
    if not segs:
        return "Home"
    if len(segs) == 1:
        return "Books"
    return safe(" - ".join(slug_title(s) for s in segs[:-1]), 90)


def build_items(pages, log):
    """pages -> OrderedDict(book -> [dict(title, kind, ref, page)])"""
    urls = sorted(pages, key=lambda u: natural(urllib.parse.urlparse(u).path))
    generic = {t for t, c in collections.Counter(p["h1"] for p in pages.values() if p["h1"]).items() if c > 2}
    cnt, bk = collections.Counter(), collections.defaultdict(set)
    for u in urls:
        for r in set(pages[u]["refs"]):
            cnt[r] += 1
            bk[r].add(book_key(u))
    sitewide = {r for r, c in cnt.items() if c > 5 and len(bk[r]) >= 3}   # footer/header ke link
    if sitewide:
        log("%d site-wide link(s) chor diye (har page par same link)." % len(sitewide))
    books, seen, folder_seen = collections.OrderedDict(), set(), set()
    for u in urls:
        refs = [r for r in pages[u]["refs"] if r not in sitewide and r not in seen]
        if not refs:
            continue
        slug = slug_title(urllib.parse.urlparse(u).path.rstrip("/").split("/")[-1] or "home")
        h1 = pages[u]["h1"]
        title = slug
        if h1 and h1 not in generic:
            ns, nh = re.sub(r"\W", "", slug.lower()), re.sub(r"\W", "", h1.lower())
            title = h1 if (nh.startswith(ns) or ns in nh) else slug + " - " + h1
        title = safe(title, 70)
        lst = books.setdefault(book_key(u), [])
        for n, (kind, ref) in enumerate(refs, 1):
            seen.add((kind, ref))
            t = title if len(refs) == 1 else "%s (%d)" % (title, n)
            if kind == "folder":
                if ref in folder_seen:
                    continue
                folder_seen.add(ref)
                for k2, i2, name in expand_folder(ref, log):
                    nm = re.sub(r"\.\w{1,5}$", "", name) if name else t
                    lst.append({"title": safe(nm, 70), "kind": k2, "ref": i2, "page": u})
            else:
                lst.append({"title": t, "kind": kind, "ref": ref, "page": u})
    # same ref dobara na aaye
    used = set()
    for name in list(books):
        keep = []
        for d in books[name]:
            k = (d["kind"], d["ref"])
            if k not in used:
                used.add(k)
                keep.append(d)
        if keep:
            books[name] = keep
        else:
            del books[name]
    return books


# ------------------------------------------------------------ download engine
class Item:
    def __init__(self, book, idx, title, kind, ref, page):
        self.book, self.idx, self.title, self.kind, self.ref, self.page = book, idx, title, kind, ref, page
        self.status, self.msg = "wait", ""
        self.done, self.total, self.speed = 0, 0, 0.0
        self.requeues, self.not_before, self.iid = 0, 0.0, None

    def candidates(self):
        i = self.ref
        if self.kind == "url":
            return [i]
        if self.kind == "doc":
            return ["https://docs.google.com/document/d/%s/export?format=pdf" % i]
        if self.kind == "slide":
            return ["https://docs.google.com/presentation/d/%s/export/pdf" % i]
        if self.kind == "sheet":
            return ["https://docs.google.com/spreadsheets/d/%s/export?format=pdf" % i]
        return ["https://drive.google.com/uc?export=download&id=" + i,
                "https://drive.usercontent.google.com/download?id=%s&export=download&confirm=t" % i,
                "https://docs.google.com/document/d/%s/export?format=pdf" % i,
                "https://docs.google.com/presentation/d/%s/export/pdf" % i]

    def link(self):
        return self.candidates()[0]


def parse_confirm(page, base):
    """Drive ke 'virus scan' / confirm page se asli download URL."""
    for m in re.finditer(r"<form[^>]*action=[\"']([^\"']+)[\"'][^>]*>(.*?)</form>", page, re.S | re.I):
        action = htmllib.unescape(m.group(1))
        if "download" in action or "/uc" in action or 'name="confirm"' in m.group(2):
            params = {}
            for tag in re.findall(r"<input[^>]*>", m.group(2), re.I):
                n = re.search(r"name=[\"']([^\"']+)[\"']", tag)
                v = re.search(r"value=[\"']([^\"']*)[\"']", tag)
                if n and v:
                    params[n.group(1)] = htmllib.unescape(v.group(1))
            return action + ("&" if "?" in action else "?") + urllib.parse.urlencode(params)
    m = re.search(r"href=[\"'](/uc\?export=download[^\"']+)[\"']", page)
    if m:
        return urllib.parse.urljoin("https://drive.google.com", htmllib.unescape(m.group(1)))
    m = re.search(r"confirm=([0-9A-Za-z_-]+)", page)
    if m:
        return base + ("&" if "?" in base else "?") + "confirm=" + m.group(1)
    return None


def classify_html(page):
    low = page.lower()
    if "too many users" in low or ("quota" in low and "download" in low):
        raise QuotaError("Drive download limit (quota) - baad me retry")
    if "request access" in low or "you need access" in low or "need permission" in low:
        raise PrivateError("File private hai (access chahiye)")
    if "404" in low and "not found" in low or "couldn't find" in low or "sorry, the file" in low:
        raise NotFoundError("File nahi mili (404)")
    raise TransientError("Drive ne file ki jagah HTML page diya")


def download_to(url, part, cj, stop, progress):
    """Resume-capable download. Returns (filename, content_type)."""
    for _ in range(6):
        start = os.path.getsize(part) if os.path.exists(part) else 0
        hdr = {"Range": "bytes=%d-" % start} if start else {}
        try:
            r = request(url, hdr, cj, timeout=30)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                try:
                    os.remove(part)
                except OSError:
                    pass
                continue
            if e.code in (404, 410):
                raise NotFoundError("HTTP %d" % e.code)
            if e.code in (401, 403, 429):
                raise QuotaError("HTTP %d (private ya download limit)" % e.code)
            raise
        final = r.geturl()
        if "accounts.google.com" in final:
            r.close()
            raise PrivateError("File private hai (login chahiye)")
        ctype = r.headers.get("Content-Type", "").lower()
        if "text/html" in ctype:
            page = normalize(r.read(1500000).decode("utf-8", "replace"))
            r.close()
            nxt = parse_confirm(page, final)
            if not nxt:
                classify_html(page)
            url = nxt
            continue
        status = getattr(r, "status", 200)
        if status == 206 and start:
            m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range", ""))
            total = int(m.group(1)) if m else 0
            mode, done = "ab", start
        else:
            cl = r.headers.get("Content-Length", "")
            total = int(cl) if cl.isdigit() else 0
            mode, done = "wb", 0
        last = time.time()
        win = collections.deque([(last, done)])
        progress(done, total, 0.0)
        with open(part, mode) as f:
            while True:
                if stop.is_set():
                    r.close()
                    raise Stopped()
                chunk = r.read(131072)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last >= 0.3:
                    win.append((now, done))
                    while len(win) > 2 and now - win[0][0] > 4:
                        win.popleft()
                    progress(done, total, (done - win[0][1]) / max(now - win[0][0], 0.001))
                    last = now
        r.close()
        if total and done < total:
            raise TransientError("File adhoori (%s / %s)" % (human(done), human(total)))
        progress(done, total or done, 0.0)
        cd = r.headers.get("Content-Disposition", "")
        m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
        fname = urllib.parse.unquote(m.group(1)) if m else ""
        return fname, ctype
    raise TransientError("Bohat zyada confirm/redirect pages")


_CT_EXT = {"application/pdf": ".pdf", "application/zip": ".zip",
           "application/x-zip-compressed": ".zip", "application/msword": ".doc",
           "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
           "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
           "application/vnd.ms-powerpoint": ".ppt", "application/epub+zip": ".epub"}


def pick_ext(fname, ctype, url):
    m = re.search(r"(\.[A-Za-z0-9]{1,5})$", fname or "")
    if m:
        return m.group(1).lower()
    ext = _CT_EXT.get(ctype.split(";")[0].strip())
    if ext:
        return ext
    m = re.search(r"(\.[A-Za-z0-9]{2,5})(?:$|\?)", urllib.parse.urlparse(url).path)
    return m.group(1).lower() if m else ".pdf"


# ---------------------------------------------------------------------- GUI
class App:
    TXT = {"wait": "Intezar", "run": "Download ho rahi hai", "done": "DONE", "skip": "Pehle se maujood",
           "fail": "FAIL", "retry": "Baad me retry"}

    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.stop = threading.Event()
        self.items, self.books, self.book_iid = [], collections.OrderedDict(), {}
        self.mode = "idle"
        self.dq, self.remaining, self.rlock = None, 0, threading.Lock()
        self.build_ui()
        self.set_mode("idle")
        self.poll()
        self.tick()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------ UI build
    def build_ui(self):
        r = self.root
        r.title("Studyleem Super Downloader")
        r.geometry("1020x720")
        r.minsize(860, 560)
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("Accent.TButton", font=("Segoe UI", 11, "bold"), padding=8,
                     background="#2b59c3", foreground="white")
        st.map("Accent.TButton", background=[("active", "#1f43a0"), ("disabled", "#a9b4cf")],
               foreground=[("disabled", "#f3f5fa")])
        st.configure("Go.TButton", font=("Segoe UI", 11, "bold"), padding=8,
                     background="#1b7f52", foreground="white")
        st.map("Go.TButton", background=[("active", "#146340"), ("disabled", "#a9c9ba")],
               foreground=[("disabled", "#f3f5fa")])
        st.configure("Treeview", rowheight=24, font=("Segoe UI", 9))
        st.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        st.configure("Horizontal.TProgressbar", thickness=20, background="#2b59c3")
        # Tk 8.6.9 tag-colour bug ka fix
        def fixed(opt):
            return [e for e in st.map("Treeview", query_opt=opt) if e[:2] != ("!disabled", "!selected")]
        st.map("Treeview", foreground=fixed("foreground"), background=fixed("background"))

        top = ttk.Frame(r, padding=(12, 10, 12, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Studyleem Super Downloader", font=("Segoe UI", 16, "bold")).pack(anchor="w")
        ttk.Label(top, text="Homepage ka link do. Tool poori site khud scan karke har book ka alag folder banayega.",
                  foreground="#5b6b82").pack(anchor="w", pady=(0, 6))
        self.entry = tk.Entry(top, fg="gray", font=("Segoe UI", 11), relief="solid", bd=1)
        self.entry.pack(fill="x", ipady=6)
        self.entry.insert(0, PLACEHOLDER)
        self.ph = True
        self.entry.bind("<FocusIn>", self.on_in)
        self.entry.bind("<FocusOut>", self.on_out)
        self.entry.bind("<Return>", lambda e: self.start_scan())

        opt = ttk.Frame(top)
        opt.pack(fill="x", pady=(8, 0))
        ttk.Label(opt, text="Crawl threads:").pack(side="left")
        self.crawl_n = tk.Spinbox(opt, from_=1, to=16, width=4)
        self.crawl_n.delete(0, "end")
        self.crawl_n.insert(0, "8")
        self.crawl_n.pack(side="left", padx=(4, 14))
        ttk.Label(opt, text="Download threads:").pack(side="left")
        self.dl_n = tk.Spinbox(opt, from_=1, to=8, width=4)
        self.dl_n.delete(0, "end")
        self.dl_n.insert(0, "3")
        self.dl_n.pack(side="left", padx=(4, 14))
        self.auto = tk.BooleanVar(value=True)
        ttk.Checkbutton(opt, text="Scan ke baad khud download shuru karo", variable=self.auto).pack(side="left")

        fo = ttk.Frame(top)
        fo.pack(fill="x", pady=(6, 0))
        ttk.Label(fo, text="Save folder:").pack(side="left")
        self.out_var = tk.StringVar(value=os.path.join(desktop_dir(), "Studyleem_Books"))
        ttk.Entry(fo, textvariable=self.out_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(fo, text="Badlo...", command=self.pick_folder).pack(side="left")

        row = ttk.Frame(top)
        row.pack(fill="x", pady=(10, 0))
        self.scan_btn = ttk.Button(row, text="SCAN + DOWNLOAD SHURU KARO", style="Accent.TButton", command=self.start_scan)
        self.scan_btn.pack(side="left", fill="x", expand=True)
        self.stop_btn = ttk.Button(row, text="ROKO", command=self.do_stop)
        self.stop_btn.pack(side="left", padx=(8, 0), ipady=8)

        self.crawl_lbl = ttk.Label(top, text="Ready", font=("Segoe UI", 10))
        self.crawl_lbl.pack(anchor="w", pady=(10, 0))
        self.bar = ttk.Progressbar(top, mode="determinate", maximum=100)
        self.bar.pack(fill="x", pady=(4, 0))
        self.stat_lbl = ttk.Label(top, text="", font=("Segoe UI", 10, "bold"))
        self.stat_lbl.pack(anchor="w", pady=(4, 0))

        mid = ttk.Frame(r, padding=(12, 6))
        mid.pack(fill="both", expand=True)
        cols = ("status", "progress", "size", "speed")
        self.tree = ttk.Treeview(mid, columns=cols, show="tree headings")
        self.tree.heading("#0", text="Book / File")
        self.tree.heading("status", text="Status")
        self.tree.heading("progress", text="Progress")
        self.tree.heading("size", text="Size")
        self.tree.heading("speed", text="Speed")
        self.tree.column("#0", width=360)
        self.tree.column("status", width=190)
        self.tree.column("progress", width=170)
        self.tree.column("size", width=90, anchor="e")
        self.tree.column("speed", width=90, anchor="e")
        for tag, col in (("done", "#1b7f52"), ("fail", "#b3261e"), ("run", "#2b59c3"),
                         ("retry", "#a14a07"), ("skip", "#5b6b82")):
            self.tree.tag_configure(tag, foreground=col)
        sb = ttk.Scrollbar(mid, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)

        bot = ttk.Frame(r, padding=(12, 0, 12, 4))
        bot.pack(fill="x")
        self.dl_btn = ttk.Button(bot, text="SARI BOOKS DOWNLOAD KARO", style="Go.TButton", command=self.dl_all)
        self.dl_btn.pack(side="left", fill="x", expand=True)
        self.retry_btn = ttk.Button(bot, text="Fail dobara try karo", command=self.dl_failed)
        self.retry_btn.pack(side="left", padx=6, ipady=8)
        self.copy_btn = ttk.Button(bot, text="Sab links copy karo", command=self.copy_links)
        self.copy_btn.pack(side="left", ipady=8)
        self.open_btn = ttk.Button(bot, text="Folder kholo", command=self.open_folder)
        self.open_btn.pack(side="left", padx=(6, 0), ipady=8)

        self.logbox = tk.Text(r, height=5, font=("Consolas", 9), state="disabled", bg="#f5f8fc", relief="flat")
        self.logbox.pack(fill="x", padx=12, pady=(4, 10))

    def on_in(self, _):
        if self.ph:
            self.entry.delete(0, "end")
            self.entry.config(fg="black")
            self.ph = False

    def on_out(self, _):
        if not self.entry.get().strip():
            self.entry.delete(0, "end")
            self.entry.insert(0, PLACEHOLDER)
            self.entry.config(fg="gray")
            self.ph = True

    def get_url(self):
        return "" if self.ph else self.entry.get().strip()

    def pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or desktop_dir())
        if d:
            self.out_var.set(d)

    def num(self, widget, lo, hi, default):
        try:
            return max(lo, min(hi, int(widget.get())))
        except ValueError:
            return default

    def log(self, msg):
        self.q.put(("log", msg))

    def set_mode(self, mode):
        self.mode = mode
        idle = mode == "idle"
        has = bool(self.items)
        self.scan_btn.config(state="normal" if idle else "disabled")
        self.stop_btn.config(state="disabled" if idle else "normal")
        self.dl_btn.config(state="normal" if idle and has else "disabled")
        self.retry_btn.config(state="normal" if idle and any(i.status == "fail" for i in self.items) else "disabled")
        self.copy_btn.config(state="normal" if has else "disabled")

    def do_stop(self):
        self.stop.set()
        self.crawl_lbl.config(text="Ruk raha hai... (adhoori files resume ho sakengi)")

    def on_close(self):
        self.stop.set()
        self.root.destroy()

    # ----------------------------------------------------------- UI refresh
    def poll(self):
        dirty = set()
        try:
            while True:
                m = self.q.get_nowait()
                k = m[0]
                if k == "log":
                    self.logbox.config(state="normal")
                    self.logbox.insert("end", time.strftime("[%H:%M:%S] ") + m[1] + "\n")
                    self.logbox.see("end")
                    self.logbox.config(state="disabled")
                elif k == "crawl":
                    self.crawl_lbl.config(text=m[1])
                elif k == "item":
                    dirty.add(m[1])
                elif k == "built":
                    self.build_tree()
                elif k == "scan_done":
                    self.crawl_lbl.config(text=m[1])
                    self.set_mode("idle")
                    if self.auto.get() and self.items and not self.stop.is_set():
                        self.start_download([i for i in self.items if i.status in ("wait", "fail")])
                elif k == "dl_done":
                    self.crawl_lbl.config(text=m[1])
                    self.set_mode("idle")
                    messagebox.showinfo("Download complete", m[1])
                elif k == "error":
                    self.set_mode("idle")
                    self.crawl_lbl.config(text="Error")
                    messagebox.showerror("Error", m[1])
        except queue.Empty:
            pass
        if dirty:
            books = set()
            for it in dirty:
                self.refresh_item(it)
                books.add(it.book)
            for b in books:
                self.refresh_book(b)
        self.root.after(100, self.poll)

    def refresh_item(self, it):
        if it.iid is None or not self.tree.exists(it.iid):
            return
        status = self.TXT.get(it.status, it.status)
        if it.msg and it.status in ("fail", "retry", "wait"):
            status += ": " + it.msg
        pct = (it.done / float(it.total)) if it.total else (1.0 if it.status == "done" else 0.0)
        n = int(pct * 12)
        bar = "\u2588" * n + "\u2591" * (12 - n) + " %3d%%" % int(pct * 100) if it.status in ("run", "done", "retry") or it.done else ""
        size = human(it.total) if it.total else (human(it.done) if it.done else "")
        spd = human(it.speed) + "/s" if it.status == "run" and it.speed else ""
        self.tree.item(it.iid, values=(status, bar, size, spd), tags=(it.status,))

    def refresh_book(self, book):
        lst = self.books.get(book, [])
        done = sum(1 for i in lst if i.status in ("done", "skip"))
        fail = sum(1 for i in lst if i.status == "fail")
        txt = "%s   (%d/%d done%s)" % (book, done, len(lst), ", %d fail" % fail if fail else "")
        iid = self.book_iid.get(book)
        if iid and self.tree.exists(iid):
            self.tree.item(iid, text=txt)

    def build_tree(self):
        self.tree.delete(*self.tree.get_children())
        self.book_iid = {}
        for bi, (book, lst) in enumerate(self.books.items()):
            biid = "b%d" % bi
            self.book_iid[book] = biid
            self.tree.insert("", "end", iid=biid, text=book, open=True)
            for ii, it in enumerate(lst):
                it.iid = "i%d_%d" % (bi, ii)
                self.tree.insert(biid, "end", iid=it.iid, text="%02d - %s" % (it.idx, it.title),
                                 values=(self.TXT["wait"], "", "", ""))
            self.refresh_book(book)
        self.set_mode(self.mode)

    def tick(self):
        its = self.items
        if its:
            total = len(its)
            fin = fail = 0
            part = spd = got = 0.0
            for it in its:
                got += it.done
                if it.status in ("done", "skip"):
                    fin += 1
                elif it.status == "fail":
                    fail += 1
                elif it.status == "run":
                    spd += it.speed
                    if it.total:
                        part += min(it.done / float(it.total), 1.0)
            frac = (fin + fail + part) / total
            self.bar["value"] = frac * 100
            self.stat_lbl.config(text="Files: %d / %d done  |  %d fail  |  Speed: %s/s  |  Downloaded: %s  |  %d%%"
                                 % (fin, total, fail, human(spd), human(got), int(frac * 100)))
        self.root.after(500, self.tick)

    # ------------------------------------------------------------- scanning
    def start_scan(self):
        if self.mode != "idle":
            return
        url = self.get_url()
        if not url:
            messagebox.showwarning("Link", "Pehle link paste karo.")
            return
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url.lstrip("/")
        self.stop.clear()
        self.items, self.books = [], collections.OrderedDict()
        self.tree.delete(*self.tree.get_children())
        self.bar["value"] = 0
        self.stat_lbl.config(text="")
        self.set_mode("scan")
        threading.Thread(target=self.scan_worker, args=(url, self.num(self.crawl_n, 1, 16, 8)), daemon=True).start()

    def scan_worker(self, url, n):
        try:
            self.log("Crawl shuru: " + url)
            cr = Crawler(url, n, self.stop, self.log, lambda s: self.q.put(("crawl", s)))
            pages = cr.run()
            if not pages:
                self.q.put(("error", "Link khula nahi ya koi page nahi mila. Internet/link check karo."))
                return
            self.q.put(("crawl", "Links se books ban rahi hain (folders bhi khol rahe hain)..."))
            books = build_items(pages, self.log)
            items = []
            self.books = collections.OrderedDict()
            for name, lst in books.items():
                self.books[name] = []
                for i, d in enumerate(lst, 1):
                    it = Item(name, i, d["title"], d["kind"], d["ref"], d["page"])
                    self.books[name].append(it)
                    items.append(it)
            self.items = items
            self.q.put(("built",))
            os.makedirs(self.out_var.get(), exist_ok=True)
            self.write_links("all_links.txt", items)
            noid = sum(1 for p in pages.values() if not p["refs"])
            msg = "Scan complete: %d books, %d files mili, %d pages check hue (%d pages par Drive link nahi)." % (
                len(self.books), len(items), len(pages), noid)
            if not items:
                msg += " Koi ID nahi mili - debug_page_1.html bhej do."
            self.log(msg)
            self.q.put(("scan_done", msg))
        except Exception as e:  # noqa
            self.q.put(("error", "Scan fail: %s" % e))

    def write_links(self, name, items, with_msg=False):
        try:
            with open(os.path.join(self.out_var.get(), name), "w", encoding="utf-8") as f:
                cur = None
                for it in items:
                    if it.book != cur:
                        cur = it.book
                        f.write("\n=== %s ===\n" % cur)
                    f.write("%02d | %s | %s%s\n" % (it.idx, it.title, it.link(),
                                                   (" | " + it.msg) if with_msg and it.msg else ""))
        except OSError as e:
            self.log("Links file nahi bani: %s" % e)

    # ------------------------------------------------------------- download
    def dl_all(self):
        self.start_download([i for i in self.items if i.status in ("wait", "fail")])

    def dl_failed(self):
        self.start_download([i for i in self.items if i.status == "fail"])

    def start_download(self, items):
        if self.mode != "idle" or not items:
            return
        self.stop.clear()
        self.set_mode("dl")
        self.dq = queue.Queue()
        self.remaining = len(items)
        for it in items:
            it.status, it.msg, it.requeues, it.not_before = "wait", "", 0, 0.0
            self.q.put(("item", it))
            self.dq.put(it)
        n = self.num(self.dl_n, 1, 8, 3)
        ws = [threading.Thread(target=self.dl_worker, args=(k,), daemon=True) for k in range(n)]
        for w in ws:
            w.start()
        threading.Thread(target=self.dl_supervisor, args=(ws, len(items)), daemon=True).start()

    def dl_supervisor(self, ws, total):
        for w in ws:
            w.join()
        done = sum(1 for i in self.items if i.status in ("done", "skip"))
        fail = [i for i in self.items if i.status == "fail"]
        if fail:
            self.write_links("failed_links.txt", fail, with_msg=True)
        left = sum(1 for i in self.items if i.status in ("wait", "retry"))
        msg = "%d / %d files download hui, %d fail%s.\nFolder: %s" % (
            done, len(self.items), len(fail), (", %d baqi (roka gaya)" % left) if left else "", self.out_var.get())
        if fail:
            msg += "\nFail list: failed_links.txt  (\"Fail dobara try karo\" dabao)"
        self.q.put(("dl_done", msg))

    def finish_item(self, it):
        with self.rlock:
            self.remaining -= 1
        self.q.put(("item", it))

    def dl_worker(self, k):
        time.sleep(k * 0.7)                     # ek sath burst na ho
        while True:
            try:
                it = self.dq.get(timeout=0.5)
            except queue.Empty:
                if self.remaining <= 0 or self.stop.is_set():
                    return
                continue
            if self.stop.is_set():
                it.status, it.msg = "wait", "Roka gaya"
                self.finish_item(it)
                continue
            if it.not_before > time.time():
                self.dq.put(it)
                time.sleep(0.4)
                continue
            it.status, it.msg = "run", ""
            self.q.put(("item", it))
            try:
                res = self.run_item(it)
            except Stopped:
                it.status, it.msg = "wait", "Roka gaya (resume ho sakta hai)"
                self.finish_item(it)
                continue
            except Exception as e:  # noqa
                res = ("fail", str(e))
            if res[0] == "quota" and it.requeues < 3:
                it.requeues += 1
                it.not_before = time.time() + 45 * it.requeues
                it.status, it.msg = "retry", "%s (%d/3)" % (res[1], it.requeues)
                self.log("%s - %s: %ds baad dobara" % (it.title, res[1], 45 * it.requeues))
                self.q.put(("item", it))
                self.dq.put(it)
                continue
            if res[0] in ("fail", "quota"):
                it.status, it.msg = "fail", res[1]
                self.log("FAIL %s / %s: %s" % (it.book, it.title, res[1]))
            else:
                it.status = res[0]
            it.speed = 0.0
            self.finish_item(it)

    def run_item(self, it):
        folder = os.path.join(self.out_var.get(), safe(it.book, 90))
        os.makedirs(folder, exist_ok=True)
        base = safe("%02d - %s" % (it.idx, it.title), 90)
        for n in os.listdir(folder):
            fp = os.path.join(folder, n)
            if n.startswith(base + ".") and not n.endswith(".part") and os.path.getsize(fp) > 0:
                it.done = it.total = os.path.getsize(fp)
                return ("skip",)
        part = os.path.join(folder, base + ".part")
        cj = http.cookiejar.CookieJar()
        last_err = "Unknown error"

        def prog(done, total, speed):
            it.done, it.total, it.speed = done, total, speed
            self.q.put(("item", it))

        for attempt in range(1, MAXTRY + 1):
            if self.stop.is_set():
                raise Stopped()
            exhausted = True
            for cand in it.candidates():
                try:
                    fname, ctype = download_to(cand, part, cj, self.stop, prog)
                    final = os.path.join(folder, base + pick_ext(fname, ctype, cand))
                    k = 1
                    while os.path.exists(final):
                        root_, ext_ = os.path.splitext(final)
                        final = "%s (%d)%s" % (re.sub(r" \(\d+\)$", "", root_), k, ext_)
                        k += 1
                    os.replace(part, final)
                    it.done = it.total = os.path.getsize(final)
                    return ("done",)
                except Stopped:
                    raise
                except PrivateError as e:
                    return ("fail", str(e))
                except QuotaError as e:
                    return ("quota", str(e))
                except NotFoundError as e:
                    last_err = str(e)
                    continue
                except Exception as e:  # noqa  (network timeout / reset / adhoori file)
                    last_err = str(e) or e.__class__.__name__
                    exhausted = False
                    break
            if exhausted:
                return ("fail", last_err)
            it.msg = "Net error, dobara (%d/%d)" % (attempt, MAXTRY)
            self.q.put(("item", it))
            time.sleep(min(2 ** attempt, 20) + random.random())
        return ("fail", last_err)

    # --------------------------------------------------------------- extras
    def copy_links(self):
        lines, cur = [], None
        for it in self.items:
            if it.book != cur:
                cur = it.book
                lines.append("\n=== %s ===" % cur)
            lines.append("%02d | %s | %s" % (it.idx, it.title, it.link()))
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.crawl_lbl.config(text="Sab links copy ho gaye (all_links.txt bhi save hai).")

    def open_folder(self):
        p = self.out_var.get()
        os.makedirs(p, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(p)                      # noqa  (Windows)
        else:
            messagebox.showinfo("Folder", p)


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)      # Windows par saaf text
    except Exception:  # noqa
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
