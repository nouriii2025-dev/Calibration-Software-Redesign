"""Fetch a manufacturer page from a QR code URL and extract instrument details."""
import ipaddress
import json
import os
import re
import queue
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

# Find Chromium even when the server is not started from start_calibration.bat
if os.path.isdir(r"C:\Projects\ms-playwright"):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", r"C:\Projects\ms-playwright")

UA = "Mozilla/5.0 (compatible; Calibration-Scanner/1.0)"
NOISE_KEYS = re.compile(r"build.?id|runtime|asset.?prefix|css|script|nonce|csrf|token|favicon", re.I)


class ExtractError(Exception):
    pass


# ---------- safety ----------
_DNS_OK = {}
_DNS_TTL = 600


def check_url(url: str) -> str:
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ExtractError("That scan is not a web address. Scan the QR code again.")
    if time.time() - _DNS_OK.get(p.hostname, 0) < _DNS_TTL:
        return url
    try:
        for info in socket.getaddrinfo(p.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise ExtractError("Addresses on private networks are blocked.")
    except socket.gaierror:
        raise ExtractError("Could not find that website. Check the connection.")
    _DNS_OK[p.hostname] = time.time()
    return url


# ---------- helpers ----------
def _clean(s):
    return re.sub(r"\s+", " ", str(s)).strip()


def _nice(key):
    key = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(key)).replace("_", " ").replace("-", " ")
    return key.strip().title()


def _add(out, key, val):
    key, val = _clean(key).rstrip(":"), _clean(val)
    if not key or not val or len(key) > 80 or len(val) > 500 or NOISE_KEYS.search(key):
        return
    if key not in out:
        out[key] = val


def _flatten(obj, out, prefix="", depth=0):
    if depth > 5:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.startswith("@"):
                continue
            _flatten(v, out, f"{prefix} › {_nice(k)}" if prefix else _nice(k), depth + 1)
    elif isinstance(obj, list):
        if all(not isinstance(i, (dict, list)) for i in obj):
            _add(out, prefix, ", ".join(str(i) for i in obj if i not in (None, "")))
        else:
            for i, v in enumerate(obj[:30], 1):
                _flatten(v, out, f"{prefix} {i}", depth + 1)
    elif obj not in (None, ""):
        _add(out, prefix, obj)


# ---------- parsers ----------
def _from_scripts(soup, out):
    for s in soup.find_all("script"):
        t = (s.get("type") or "").lower()
        if t in ("application/ld+json", "application/json") or s.get("id") == "__NEXT_DATA__":
            try:
                _flatten(json.loads(s.string or ""), out)
            except (ValueError, TypeError):
                pass


def _from_tables(soup, out):
    for table in soup.find_all("table"):
        rows = [[_clean(c.get_text(" ")) for c in tr.find_all(["th", "td"])] for tr in table.find_all("tr")]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        if all(len(r) == 2 for r in rows):
            for k, v in rows:
                _add(out, k, v)
        elif len(rows) > 1 and len(rows[0]) > 1:
            head = rows[0]
            for n, row in enumerate(rows[1:], 1):
                for h, v in zip(head, row):
                    _add(out, h if n == 1 else f"{h} (row {n})", v)


def _from_definition_lists(soup, out):
    for dl in soup.find_all("dl"):
        for dt in dl.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd:
                _add(out, dt.get_text(" "), dd.get_text(" "))


def _from_label_value_blocks(soup, out):
    for el in soup.find_all(class_=re.compile(r"label|key", re.I)):
        sib = el.find_next_sibling()
        if sib and len(sib.get_text(strip=True)) < 300:
            _add(out, el.get_text(" "), sib.get_text(" "))


def _from_meta(soup, out):
    for m in soup.find_all("meta"):
        name = m.get("property") or m.get("name") or ""
        if name.startswith(("og:", "product:")) or name in ("description", "author", "keywords"):
            if name not in ("og:image", "og:url"):
                _add(out, _nice(name.replace(":", " ")), m.get("content", ""))


def _from_text_lines(soup, out):
    for line in soup.get_text("\n").splitlines():
        m = re.match(r"^\s*([A-Za-z][\w /().-]{1,40}?)\s*:\s*(\S.{0,200})$", line)
        if m:
            _add(out, m.group(1), m.group(2))


# ---------- fetching ----------
_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA})
NEEDS_JS = set()
_BLOCKED = {"image", "media", "font", "stylesheet"}

_JS_SERIAL = r"""() => { const t = document.body ? document.body.innerText : '';
    return /serial\s*(number|no)/i.test(t) && !/loading product data/i.test(t); }"""
_JS_ACCURACY = r"""() => /\b(accuracy|class)\b[\s:=\u00b1]*\d/i.test(document.body.innerText)"""


def _log(label, error):
    # Windows log files can't print Playwright's box characters
    print(f"{label}: {error}".encode("ascii", "replace").decode(), flush=True)


class _Renderer:
    """One headless Chromium that stays open."""

    def __init__(self):
        self.q = queue.Queue()
        self.ready = threading.Event()
        self.available = False
        self._lock = threading.Lock()
        self._thread = None

    def start(self):
        with self._lock:
            # Try again if an earlier browser start failed
            if self._thread is None or not self._thread.is_alive():
                self.ready.clear()
                self._thread = threading.Thread(target=self._loop, daemon=True, name="chromium")
                self._thread.start()

    def _loop(self):
        try:
            from playwright.sync_api import sync_playwright
            pw = sync_playwright().start()
            browser = pw.chromium.launch(args=["--disable-gpu", "--disable-dev-shm-usage"])
            # One context for all scans, so the site's scripts stay cached
            ctx = browser.new_context(user_agent=UA)
            ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in _BLOCKED else r.continue_())
            self.available = True
        except Exception as e:
            _log("Playwright start failed", e)
            return
        finally:
            self.ready.set()
        while True:
            url, box = self.q.get()
            try:
                box["result"] = self._render(ctx, url)
            except Exception as e:
                _log("Render error", e)
                box["error"] = e
            finally:
                box["done"].set()

    @staticmethod
    def _render(ctx, url):
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            # Return as soon as the data is on screen (checked every 200 ms)
            for script, limit in ((_JS_SERIAL, 15000), (_JS_ACCURACY, 12000)):
                try:
                    page.wait_for_function(script, polling=200, timeout=limit)
                except Exception:
                    break
            return page.content(), page.url
        finally:
            page.close()

    def render(self, url):
        self.start()
        self.ready.wait(60)
        if not self.available:
            return None
        box = {"done": threading.Event()}
        self.q.put((url, box))
        box["done"].wait(90)          # allow longer total time
        if "result" not in box:
            return None
        return box["result"]


_renderer = _Renderer()


def warm_up():
    _renderer.start()


try:
    import lxml  # noqa: F401
    _PARSER = "lxml"
except ImportError:
    _PARSER = "html.parser"


def _parse(html):
    soup = BeautifulSoup(html, _PARSER)
    out = {}
    _from_scripts(soup, out)
    for s in soup(["script", "style", "noscript"]):
        s.decompose()
    for fn in (_from_tables, _from_definition_lists, _from_label_value_blocks, _from_meta, _from_text_lines):
        fn(soup, out)
    lines = [_clean(l) for l in soup.get_text("\n").splitlines()]
    lines = [l for l in lines if l]
    title = ""
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        title = og["content"]
    elif soup.title and soup.title.string:
        title = soup.title.string
    elif soup.h1:
        title = soup.h1.get_text(" ")
    return _clean(title), out, lines


_CACHE = {}
_CACHE_TTL = 600


def extract(url: str) -> dict:
    key = (url or "").strip()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    item = _extract(url)
    if pick_serial(item["details"], item["url"], item["lines"]) and pick_accuracy(item["details"], item["lines"]):
        _CACHE[key] = (time.time(), item)
    return item


def _extract(url: str) -> dict:
    url = check_url(url)
    host = urlparse(url).hostname
    title = final = ""
    details, lines, rendered = {}, [], False

    if host in NEEDS_JS:
        res = _renderer.render(url)
        if res:
            html, final = res
            check_url(final)
            title, details, lines = _parse(html)
            rendered = True

    if not rendered:
        try:
            r = _SESSION.get(url, timeout=(4, 12))
            r.raise_for_status()
        except requests.RequestException as e:
            raise ExtractError(f"The website did not respond ({e.__class__.__name__}).")
        check_url(r.url)
        final = r.url
        title, details, lines = _parse(r.text)

        # If data looks incomplete, try headless browser
        if not (pick_serial(details, final, lines) and pick_range(details, lines)
            and pick_accuracy(details, lines)):
            res = _renderer.render(r.url)
            if res:
                title2, details2, lines2 = _parse(res[0])
                check_url(res[1])
                if (len(details2) + len(lines2) > len(details) + len(lines)
                    or (pick_accuracy(details2, lines2) and not pick_accuracy(details, lines))):
                    title, details, lines, rendered = title2 or title, details2, lines2, True
                    if pick_serial(details2, res[1], lines2) and pick_range(details2, lines2):
                        NEEDS_JS.add(host)

    if not pick_accuracy(details, lines):
        _log("Accuracy missing", f"url={final} rendered={rendered} "
             f"browser={_renderer.available} lines={len(lines)}")

    if not details and not lines:
        raise ExtractError(
            "No product details found on this page. "
            "If the page loads with JavaScript, install Playwright (playwright install chromium)."
        )
    return {
        "url": final,
        "title": title,
        "details": details,
        "lines": lines,
        "count": len(details),
        "rendered": rendered,
    }


# ---------- Field pickers (tuned for WIKA + general) ----------

def pick_serial(details: dict, url: str = "", lines=()) -> str:
    keys = [k for k in details if re.search(r"serial\s*(number|no\.?|#)?", k, re.I)]
    if keys:
        val = str(details[min(keys, key=len)])
        return re.sub(r"^\s*S\s*#?\s*", "", val).strip()

    for i, line in enumerate(lines):
        m = re.match(r"^serial\s*(number|no\.?)?\s*:?\s*(.+)$", line, re.I)
        if m:
            val = m.group(2).strip()
            if val and len(val) <= 40:
                return val
        if re.match(r"^serial\s*(number|no\.?)?\s*:?\s*$", line, re.I) and i + 1 < len(lines):
            val = lines[i + 1].strip()
            if val and len(val) <= 40:
                return val

    q = parse_qs(urlparse(url).query).get("s")
    return q[0].strip() if q and q[0].strip() else ""


def pick_manufacturer(details: dict, lines=(), url: str = "") -> str:
    host = (urlparse(url).hostname or "").lower()
    if "wika" in host:
        return "WIKA"

    keys = [k for k in details if re.search(r"manufacturer|brand|make|company|vendor", k, re.I)]
    if keys:
        return str(details[min(keys, key=len)]).strip()

    for line in lines[:30]:
        m = re.match(r"^(manufacturer|brand|make)\s*:?\s*(.+)$", line, re.I)
        if m:
            return m.group(2).strip()

    for line in lines[:15]:
        if re.search(r"\bWIKA\b", line, re.I):
            return "WIKA"

    return ""


def pick_range(details: dict, lines=()) -> str:
    range_patterns = [
        r"([-+]?\d+(?:[.,]\d+)?)\s*/\s*([-+]?\d+(?:[.,]\d+)?)\s*(bar\s*\(?g\)?|barg|bar)",
        r"([-+]?\d+(?:[.,]\d+)?)\s*(?:to|–|—|\.\.\.|…)\s*([-+]?\d+(?:[.,]\d+)?)\s*(bar\s*\(?g\)?|barg|bar)",
        r"([-+]?\d+(?:[.,]\d+)?)\s*-\s*([-+]?\d+(?:[.,]\d+)?)\s*(bar\s*\(?g\)?|barg|bar)",
    ]
    single_pattern = r"(?<![/\d.-])([-+]?\d+(?:[.,]\d+)?)\s*(bar\s*\(?g\)?|barg|bar)(?![a-zA-Z])"

    candidates = []
    all_texts = [f"{k} {v}" for k, v in details.items()] + list(lines)

    for text in all_texts:
        for pat in range_patterns:
            m = re.search(pat, text, re.I)
            if m:
                candidates.append(("range", m.group(1), m.group(2), m.group(3)))
        m = re.search(single_pattern, text, re.I)
        if m:
            candidates.append(("single", m.group(1), None, m.group(2)))

    if not candidates:
        return ""

    full = [c for c in candidates if c[0] == "range"]
    if full:
        _, lo, hi, unit = full[0]
    else:
        _, lo, _, unit = candidates[0]
        hi = lo
        lo = "0"

    lo = lo.replace(",", ".")
    hi = hi.replace(",", ".")
    unit = re.sub(r"\s+", "", unit.lower())
    if unit in ("bar(g)", "barg", "bar g"):
        unit = "barg"

    return f"{lo} to {hi} {unit}"


_ACC_LABEL = r"\b(?:accuracy(?:\s*class)?|class)\b"
_ACC_NUM = r"(?:\u00b1\s*)?(\d+(?:[.,]\d+)?)(?![\d.,])"
_ACC_INLINE = re.compile(_ACC_LABEL + r"\s*[:=]?\s*" + _ACC_NUM, re.I)
_ACC_ONLY_LABEL = re.compile(r"^\W*(?:accuracy(?:\s*class)?|class)\s*[:=]?$", re.I)
_ACC_VALUE = re.compile(r"^(?:class\s*)?" + _ACC_NUM, re.I)
_NOT_ACCURACY = re.compile(r"(protection|safety|leakage|flange|pressure|insulation|temperature)\s*class", re.I)


def _valid_acc(m):
    if not m:
        return ""
    val = m.group(1).replace(",", ".")
    return val if 0 < float(val) <= 6 else ""


def pick_accuracy(details: dict, lines=()) -> str:
    """Return only the number, e.g. 'Class 0.1' -> '0.1'."""
    # 1. A field labelled accuracy / class
    for key, val in details.items():
        name = key.split("\u203a")[-1].strip()
        if _NOT_ACCURACY.search(name) or not re.search(r"\b(accuracy|class)\b", name, re.I):
            continue
        found = _valid_acc(_ACC_VALUE.search(str(val).strip()))
        if found:
            return found

    # 2. Text such as "class 1.0" in the product features
    lines = list(lines)
    for i, text in enumerate(lines + [str(v) for v in details.values()]):
        text = _NOT_ACCURACY.sub("", text)
        found = _valid_acc(_ACC_INLINE.search(text))
        if not found and _ACC_ONLY_LABEL.match(text) and i + 1 < len(lines):
            found = _valid_acc(_ACC_VALUE.search(lines[i + 1]))
        if found:
            return found
    return ""