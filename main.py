import requests, json, re, os, sys, base64, time, getpass
from io import BytesIO
from email.utils import parsedate_to_datetime
from PIL import Image
import numpy as np
from datetime import datetime, timedelta, timezone

BASE = "https://vtop.vit.ac.in"
DIR = os.path.dirname(os.path.abspath(__file__))
CREDS_FILE = os.path.join(DIR, ".vtop_creds.json")

PRIORITY_FACILITIES = [
    "FITTY Stag A/C Gymnasium Men",
    "FITTY A/C Gymnasium Men",
    "Indoor A/C Gymnasium Men",
    "Trendset A/C Gymnasium - Men",
]
BUSY_INTERVAL = 2    # seconds between tries while a priority gym is open but not yet registered
IDLE_INTERVAL = 5    # seconds between checks while none of them are open
HOT_LEAD = 10        # scheduled mode: start checking this many seconds before the opening time
RELOGIN_LEAD = 90    # scheduled mode: log in fresh this many seconds before the opening time
WINDOW = 300         # scheduled mode: keep checking this long after the opening time
MAX_FAILS = 20       # stop retrying a gym after this many rejected attempts
MAX_BACKOFF = 15     # longest wait after errors, unless VTOP asks for longer

REG_RE = r'registerNow\(\s*(?:&quot;|")(\d+)(?:&quot;|")\s*,\s*(?:&quot;|")(\d+)(?:&quot;|")\s*\)'
CSRF_RE = r'var\s+csrfValue\s*=\s*["\']([^"\']+)'

class RateLimited(Exception):
    def __init__(self, code, wait):
        super().__init__(f"HTTP {code}")
        self.code, self.wait = code, wait

def find_weights():
    for name in ["velloreWeights.json", "chennaiWeights.json"]:
        p = os.path.join(DIR, name)
        if os.path.exists(p): return p
    return None

# ── Captcha solver ──────────────────────────────────
def softmax(a):
    e = np.exp(a); return e / np.sum(e)
def saturation(p):
    p = p[..., :3].astype(np.float64)
    mx, mn = p.max(axis=2), p.min(axis=2)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(mx == 0, 0.0, np.round((mx - mn) * 255 / mx))
def vp(b):
    return (b > np.mean(b)).astype(np.float64)
def vb(im):
    return [im[7+5*(a%2)+1:35-5*((a+1)%2), (a+1)*25+2:(a+2)*25+1] for a in range(6)]

class Solver:
    def __init__(self, wp):
        with open(wp) as f: d = json.load(f)
        self.w = np.array(d["weights"], dtype=np.float64)
        self.b = np.array(d["biases"], dtype=np.float64)
        self.l = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    def solve(self, img):
        img = img.resize((200,40), Image.LANCZOS)
        st = saturation(np.array(img))
        o = ""
        for blk in vb(st):
            lo = vp(blk).flatten() @ self.w + self.b
            o += self.l[int(np.argmax(softmax(lo)))]
        return o

def login(username, password, solver):
    for a in range(10):
        if a: time.sleep(1)
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"})
        try:
            r = s.get(f"{BASE}/vtop/open/page", timeout=15)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', r.text).group(1)
            r = s.post(f"{BASE}/vtop/prelogin/setup", data={"_csrf": csrf, "flag": "VTOP"}, timeout=15)
            if "data:image/jpeg;base64" not in r.text: continue
            csrf2 = re.search(r'name="_csrf" value="([^"]+)"', r.text).group(1)
            b64 = re.search(r'src="data:image/jpeg;base64,([^"]+)"', r.text).group(1)
            ct = solver.solve(Image.open(BytesIO(base64.b64decode(b64))).convert("RGB"))
            r2 = s.post(f"{BASE}/vtop/login", data={"_csrf": csrf2, "username": username, "password": password, "captchaStr": ct, "gResponse": ""}, timeout=15)
            if r2.url != f"{BASE}/vtop/login" and "error" not in r2.url: return s
        except Exception: continue
    return None

def looks_logged_out(r):
    return (r.status_code in (401, 403) or "/vtop/login" in r.url or "/vtop/open/page" in r.url
            or "captchaStr" in r.text)

class Vtop:
    def __init__(self, username, password, solver):
        self.username, self.password, self.solver = username, password, solver
        self.s = self.auth_id = self.csrf = None
        self.clock_offset = 0.0

    def connect(self):
        try:
            s = login(self.username, self.password, self.solver)
            if not s: return False
            r = s.get(f"{BASE}/vtop/content", timeout=15)
            self.csrf = re.search(CSRF_RE, r.text).group(1)
            self.auth_id = re.search(r'id="authorizedIDX"[^>]*value="([^"]+)"', r.text).group(1)
            self.s = s
            if r.headers.get("Date"):
                server = parsedate_to_datetime(r.headers["Date"])
                self.clock_offset = (server - datetime.now(timezone.utc)).total_seconds()
            return True
        except Exception:
            return False

    def server_now(self):
        return datetime.now(timezone.utc) + timedelta(seconds=self.clock_offset)

    def _post(self, path, data, referer, timeout):
        headers = {"X-Requested-With": "XMLHttpRequest", "Referer": referer,
                   "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"}
        r = self.s.post(f"{BASE}{path}", data=data, headers=headers, timeout=timeout)
        if r.status_code in (429, 503):
            ra = r.headers.get("Retry-After", "")
            raise RateLimited(r.status_code, int(ra) if ra.isdigit() else None)
        return r

    def facility_page(self):
        for _ in range(2):
            data = f"verifyMenu=true&authorizedID={self.auth_id}&_csrf={self.csrf}&nocache={int(time.time()*1000)}"
            r = self._post("/vtop/phyedu/facilityAvailable", data, f"{BASE}/vtop/content", 15)
            if not looks_logged_out(r):
                m = re.search(CSRF_RE, r.text)
                if m: self.csrf = m.group(1)
                return r.text
            print("\n[!] Session expired, logging in again...", end=" ", flush=True)
            if not self.connect(): raise RuntimeError("re-login failed")
            print("OK")
        raise RuntimeError("still logged out after re-login")

    def register(self, facility_id, misc_id):
        utc_now = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        data = f"_csrf={self.csrf}&authorizedID={self.auth_id}&x={utc_now}&facilityId={facility_id}&miscId={misc_id}"
        # Long timeout: during the opening rush a slow reply may still be a successful registration.
        return self._post("/vtop/phyedu/PhyFacilityProcessRegistration", data, f"{BASE}/vtop/phyedu/facilityAvailable", 25)

def strip_tags(s):
    return " ".join(re.sub(r'<[^>]+>', ' ', s).split())

def parse_available(html):
    active = re.sub(r'<!--.*?-->', '', html, flags=re.DOTALL)
    out = []
    # Pair each register button with the name in its own table row, so a stray cell can't shift names onto the wrong IDs.
    for row in re.findall(r'<tr[^>]*>(.*?)</tr>', active, re.DOTALL):
        ids = re.search(REG_RE, row)
        if not ids: continue
        cells = [strip_tags(c) for c in re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL)]
        name = next((c for c in cells if re.fullmatch(r'[A-Za-z /-]+', c)), None)
        if name: out.append((ids.groups(), name))
    if not out:
        regs = re.findall(REG_RE, active)
        names = [n.strip() for n in re.findall(r'<td>\s*([A-Za-z /-]+?)\s*</td>', active)]
        out = list(zip(regs, names))
    return out

def filter_and_order(available):
    order = {name: i for i, name in enumerate(PRIORITY_FACILITIES)}
    kept = [(ids, n) for ids, n in available if n in order]
    kept.sort(key=lambda x: order[x[1]])
    return kept

def extract_my_registrations(html):
    my_section = re.search(r'My Registration\(s\)(.*?)(?:</table>.*?</form>|$)', html, re.DOTALL)
    if not my_section: return []
    regs = re.findall(r'<td>(.*?)</td>', my_section.group(1), re.DOTALL)
    return [(strip_tags(regs[i]), strip_tags(regs[i+1]) if i+1 < len(regs) else "")
            for i in range(0, len(regs), 2)]

def try_register(vt, fid, mid, name, known):
    print(f"    >>> [{fid}/{mid}] {name}...", end=" ", flush=True)
    r = vt.register(fid, mid)
    if r.status_code != 200:
        print(f"HTTP {r.status_code}, will retry")
        return None
    mine = dict(extract_my_registrations(r.text))
    if name in mine:
        print(mine[name] or "registered")
        known.add(name)
        return True
    print(f"not confirmed ({strip_tags(r.text)[:150] or 'empty response'}), will retry")
    return False

def cycle(vt, known, fails):
    html = vt.facility_page()
    known.update(n for n, _ in extract_my_registrations(html))
    todo = [(fid, mid, n) for (fid, mid), n in filter_and_order(parse_available(html))
            if n not in known and fails.get(n, 0) < MAX_FAILS]
    for fid, mid, n in todo:
        if try_register(vt, fid, mid, n, known) is False:
            fails[n] = fails.get(n, 0) + 1
            if fails[n] >= MAX_FAILS: print(f"    [!] Giving up on {n} after {MAX_FAILS} rejected attempts")
    return len(todo)

def all_done(known, fails):
    return all(p in known or fails.get(p, 0) >= MAX_FAILS for p in PRIORITY_FACILITIES)

def run_cycles(vt, known, fails, idle_interval, until=None):
    errors = 0
    while not all_done(known, fails) and (until is None or vt.server_now() < until):
        now = datetime.now().strftime("%H:%M:%S")
        try:
            if cycle(vt, known, fails):
                wait = BUSY_INTERVAL
            else:
                wait = idle_interval
                print(f"  [{now}] none of the priority gyms open yet   ", end="\r", flush=True)
            errors = 0
        except RateLimited as e:
            errors += 1
            wait = e.wait or min(MAX_BACKOFF, BUSY_INTERVAL * 2 ** errors)
            print(f"\n  [{now}] VTOP answered {e} (busy or rate limiting); waiting {wait}s")
        except Exception as e:
            errors += 1
            wait = min(MAX_BACKOFF, BUSY_INTERVAL * 2 ** errors)
            print(f"\n  [{now}] error: {e}; retrying in {wait}s")
        time.sleep(wait)

def run_scheduled(vt, known, fails):
    target_str = input("Enter time (HH:MM, 24h): ").strip()
    try:
        t = datetime.strptime(target_str, "%H:%M").time()
    except ValueError:
        print("Invalid time format. Use HH:MM"); return
    target = datetime.combine(datetime.now().date(), t).astimezone()
    if target < vt.server_now(): target += timedelta(days=1)
    print(f"\n[*] VTOP clock is {vt.clock_offset:+.1f}s from yours; times below use VTOP's clock.")

    def wait_until(moment, label):
        while (left := (moment - vt.server_now()).total_seconds()) > 0:
            m, sec = divmod(int(left), 60)
            print(f"  {label} in {m:02d}m {sec:02d}s   ", end="\r", flush=True)
            time.sleep(min(1, left))

    wait_until(target - timedelta(seconds=RELOGIN_LEAD), "Fresh login")
    print("\n[*] Logging in fresh before opening...", end=" ", flush=True)
    print("OK" if vt.connect() else "FAILED (will retry during checks)")
    wait_until(target - timedelta(seconds=HOT_LEAD), "Start checking")
    print(f"\n[*] Checking every {BUSY_INTERVAL}s until {WINDOW // 60} min after {target_str}...")
    run_cycles(vt, known, fails, BUSY_INTERVAL, until=target + timedelta(seconds=WINDOW))
    if not all_done(known, fails):
        print(f"\n[*] The {WINDOW // 60}-minute window after {target_str} is over.")

def register_once(vt, known, fails):
    print("\n[*] One pass: registering whichever priority gyms are open right now...")
    try:
        if not cycle(vt, known, fails):
            print("    None of the priority gyms you still need are open right now.")
    except RateLimited as e:
        print(f"    VTOP answered {e} (busy or rate limiting); try again in a bit.")
    except Exception as e:
        print(f"    error: {e}")

def refresh_known(vt, known):
    try:
        known.update(n for n, _ in extract_my_registrations(vt.facility_page()))
    except Exception as e:
        print(f"[!] Couldn't read current registrations ({e})")

def save_creds(u, pw):
    try:
        fd = os.open(CREDS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f: json.dump({"username": u, "password": pw}, f)
        os.chmod(CREDS_FILE, 0o600)
    except OSError: pass

def load_creds():
    try:
        with open(CREDS_FILE) as f: return json.load(f)
    except (OSError, ValueError): return None

def ask_creds():
    saved = load_creds()
    if len(sys.argv) >= 3: return sys.argv[1], sys.argv[2]
    if saved:
        ans = input(f"Use saved credentials ({saved['username']})? [Y/n]: ").strip().lower()
        if ans in ("", "y", "yes"): return saved["username"], saved["password"]
    return input("Username: ").strip(), getpass.getpass("Password: ").strip()

def summary(known):
    print("\nPriority gyms:")
    for p in PRIORITY_FACILITIES:
        print(f"  {'REGISTERED' if p in known else '-'}  {p}")

MODES = {"1": "keep trying", "2": "scheduled", "3": "register once"}

def menu(vt, known, fails):
    """Show the menu again after every mode. Ctrl+C inside a mode comes back here; q (or Ctrl+C here) quits."""
    while True:
        summary(known)
        print(f"\n[1] Keep trying until done (every {BUSY_INTERVAL}s while a gym is open, {IDLE_INTERVAL}s while none are)")
        print(f"[2] Wait for an opening time (24h, e.g. 12:30), then check every {BUSY_INTERVAL}s for {WINDOW // 60} min")
        print("[3] Register once now: take whatever priority gym is open, then come back here")
        print("[r] Refresh my registrations    [q] Quit")
        try:
            choice = input("Select: ").strip().lower()
        except EOFError:
            choice = "q"
        if choice in ("q", "quit", "exit"): return
        if choice == "r":
            refresh_known(vt, known); continue
        if choice not in MODES:
            print("Pick 1, 2, 3, r or q."); continue
        if all_done(known, {}):
            print("\nAll priority gyms are already registered; nothing to do."); continue

        fails.clear()   # each run starts fresh, so a gym given up on last time gets tried again
        try:
            if choice == "1": run_cycles(vt, known, fails, IDLE_INTERVAL)
            elif choice == "2": run_scheduled(vt, known, fails)
            else: register_once(vt, known, fails)
        except KeyboardInterrupt:
            print("\n[*] Stopped; back to the menu.")
        refresh_known(vt, known)

if __name__ == "__main__":
    known, fails = set(), {}
    try:
        u, pw = ask_creds()
        wp = find_weights()
        if not wp:
            print("[-] No weights file found (velloreWeights.json or chennaiWeights.json)"); sys.exit(1)
        campus = "Chennai" if "chennai" in os.path.basename(wp).lower() else "Vellore"

        vt = Vtop(u, pw, Solver(wp))
        print(f"[*] Logging in ({campus} weights)...", end=" ", flush=True)
        if not vt.connect(): print("FAILED (check username/password, or VTOP may be down)"); sys.exit(1)
        print("OK")
        save_creds(u, pw)

        refresh_known(vt, known)
        menu(vt, known, fails)
    except KeyboardInterrupt:
        print()
    print("Bye.")
