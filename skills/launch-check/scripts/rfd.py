#!/usr/bin/env python3
"""rfd, free edition: the read-only App Store launch check from Ready for Distribution.
A Three Marks product.

This edition only reads. It has two commands, `setup` and `check`, and no code that can change
your App Store Connect account: every request it sends to Apple is a GET.

Standard library only (no pip installs). The login token Apple needs is signed with the
`openssl` tool that ships with every Mac.

Settings live in ~/.appstoreconnect/rfd.json (run `setup` once). Your private key file must be
at ~/.appstoreconnect/private_keys/AuthKey_<KEY_ID>.p8, the folder Apple's upload tool reads.

The full Ready for Distribution kit (24 traps, six skills, and the commands that fix what
`check` finds) is at threemarksllc.com/ready-for-distribution

Run `python3 rfd.py --help`.
"""
import argparse, base64, json, os, re, shlex, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

VERSION = "1.0.0"
API = "https://api.appstoreconnect.apple.com"
KEY_DIR = Path.home() / ".appstoreconnect" / "private_keys"
def _self_cmd():
    """How to run this script again, relative to the current folder when possible."""
    me = Path(__file__).resolve()
    try:
        me = me.relative_to(Path.cwd())
    except ValueError:
        pass
    return "python3 " + shlex.quote(str(me))

SETUP_HINT = _self_cmd() + " setup"

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 1. Trap numbers. These point to the matching trap in the Ready for Distribution guide.
#    Kept in one place so a renumbered guide needs one edit here.
# ─────────────────────────────────────────────────────────────────────────────────────────────
TRAP = {
    "availability": "02",    # approved, then "Removed from sale"
    "pending_release": "03", # never cancel Pending Developer Release
    "xcode_cloud": "04",     # Xcode Cloud and hand uploads collide on build numbers
    "api_access": "05",      # no API key option, only "Request Access"
    "key_file": "06",        # the upload tool can't find your key file
    "privacy_link": "10",    # privacy link must be inside the app too
    "submit_items": "11",    # submit refused: content rights, review contact, price
    "agreement": "12",       # "License Agreement Updated" blocks every build
    "internal_tester": "13", # internal testers must be team members first
    "external_review": "14", # outside testers wait for beta review
    "scheme": "18",          # Xcode Cloud can't see your scheme
    "team": "19",            # signing team keeps resetting
    "store_link": "20",      # store link takes a while to work
    "eu_trader": "23",       # EU trader status has to be declared
}

def trap(name):
    return f"(trap {TRAP[name]})" if name in TRAP else ""

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 2. Output helpers and run-wide options
# ─────────────────────────────────────────────────────────────────────────────────────────────
OPTS = {"yes": False}

class Stop(Exception):
    """A clean, already-explained stop (missing settings, a 'no' at the prompt, bad input)."""

def say(msg=""):
    print(msg, flush=True)

def die(msg, hint=None):
    say(f"✗ {msg}")
    if hint:
        say(f"  → {hint}")
    raise Stop()

def plural(n, word, many=None):
    return f"{n} {word if n == 1 else (many or word + 's')}"

def ask(prompt, default=None, required=True, given=None, flag=None):
    """A value from its command-line flag if given, else asked in the terminal."""
    if given is not None:
        return given
    if not sys.stdin.isatty():
        if default is not None:
            return default
        die(f"Need an answer for: {prompt}.", f"Pass it as {flag}" if flag else "Run this in a terminal so it can ask you.")
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            value = input(f"{prompt}{suffix}: ").strip()
        except EOFError:
            die("No answer given.", "Run this in a terminal so it can ask you.")
        if not value and default is not None:
            return default
        if value or not required:
            return value
        say("  (needed)")

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 3. Settings: ~/.appstoreconnect/rfd.json, with environment overrides
#    RFD_CONFIG (path to the file), RFD_KEY_ID, RFD_ISSUER_ID, RFD_BUNDLE_ID, RFD_APP_ID
# ─────────────────────────────────────────────────────────────────────────────────────────────
def config_path():
    return Path(os.environ.get("RFD_CONFIG") or Path.home() / ".appstoreconnect" / "rfd.json")

def load_config(required=True):
    cfg = {}
    p = config_path()
    if p.exists():
        try:
            cfg = json.loads(p.read_text())
        except ValueError:
            die(f"Your settings file {p} isn't valid JSON.", f"Run setup again: {SETUP_HINT}")
    for key, env in (("key_id", "RFD_KEY_ID"), ("issuer_id", "RFD_ISSUER_ID"),
                     ("bundle_id", "RFD_BUNDLE_ID"), ("app_id", "RFD_APP_ID")):
        if os.environ.get(env):
            cfg[key] = os.environ[env].strip()
    if required:
        missing = [k for k in ("key_id", "issuer_id") if not cfg.get(k)]
        if not (cfg.get("bundle_id") or cfg.get("app_id")):
            missing.append("bundle_id")
        if missing:
            die(f"No App Store Connect settings yet (missing: {', '.join(missing)}).",
                f"Run setup first: {SETUP_HINT}")
    return cfg

def key_path(cfg):
    return KEY_DIR / f"AuthKey_{cfg['key_id']}.p8"

def check_key_file(cfg, quiet=False):
    """The .p8 must sit where Apple's upload tool looks. Returns True if it's fine."""
    p = key_path(cfg)
    if not p.exists():
        die("Your private key file isn't where Apple's tools look for it.",
            "Put the AuthKey_<your key ID>.p8 file you downloaded from App Store Connect into "
            "~/.appstoreconnect/private_keys/ and keep its original name. Apple's upload tool "
            f"only finds it there {trap('key_file')}")
    mode = p.stat().st_mode & 0o777
    if mode & 0o077 and not quiet:
        say(f"! Your key file can be read by other users on this Mac. Fix: chmod 600 {p}")
    return True

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 4. Login token (ES256 JWT, signed by openssl; DER signature converted to raw r||s)
# ─────────────────────────────────────────────────────────────────────────────────────────────
CFG = {}
_TOKEN = {"jwt": None, "exp": 0}

def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

def token():
    if _TOKEN["jwt"] and time.time() < _TOKEN["exp"] - 60:
        return _TOKEN["jwt"]
    check_key_file(CFG, quiet=True)
    now = int(time.time())
    exp = now + 1100  # Apple allows 20 minutes at most
    head = _b64(json.dumps({"alg": "ES256", "kid": CFG["key_id"], "typ": "JWT"}).encode())
    body = _b64(json.dumps({"iss": CFG["issuer_id"], "iat": now, "exp": exp,
                            "aud": "appstoreconnect-v1"}).encode())
    try:
        der = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key_path(CFG))],
                             input=f"{head}.{body}".encode(), capture_output=True, check=True).stdout
        asn = subprocess.run(["openssl", "asn1parse", "-inform", "DER"], input=der,
                             capture_output=True, check=True).stdout.decode()
    except FileNotFoundError:
        die("The `openssl` tool wasn't found.", "It ships with macOS; check /usr/bin/openssl exists.")
    except subprocess.CalledProcessError:
        die("openssl couldn't sign with your key file.",
            "Make sure the .p8 is the file Apple gave you, unedited, and matches the key ID in "
            f"your settings {trap('key_file')}")
    ints = [line.split(":")[-1].strip() for line in asn.splitlines() if "INTEGER" in line]
    raw = bytes.fromhex(ints[0].rjust(64, "0")) + bytes.fromhex(ints[1].rjust(64, "0"))
    _TOKEN["jwt"], _TOKEN["exp"] = f"{head}.{body}.{_b64(raw)}", exp
    return _TOKEN["jwt"]

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 5. HTTP: GET only. This edition has no way to send a change to Apple
# ─────────────────────────────────────────────────────────────────────────────────────────────
class AppleError(Exception):
    def __init__(self, status, method, path, raw):
        self.status, self.method, self.path = status, method, path
        self.messages, self.associated = [], []
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = {}
        for e in doc.get("errors", []):
            self.messages.append(" ".join(x for x in (e.get("title"), e.get("detail")) if x))
            assoc = (e.get("meta") or {}).get("associatedErrors") or {}
            for errs in assoc.values():
                for a in errs:
                    self.associated.append(a.get("detail") or a.get("title") or a.get("code"))
        if not self.messages:
            self.messages.append(raw[:300] or f"HTTP {status}")
        super().__init__(f"{method} {path} -> {status}")

def _http(path):
    """GET only. This edition has no code that sends a change to App Store Connect."""
    url = path if path.startswith("http") else API + path
    if not url.startswith(API + "/"):
        die(f"Refusing to send your login token anywhere but {API}.")
    req = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {token()}"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                text = resp.read()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise AppleError(e.code, "GET", path, e.read().decode(errors="replace"))
        except urllib.error.URLError as e:
            die(f"Couldn't reach App Store Connect ({e.reason}).", "Check your internet connection.")

def get(path, ok404=False):
    try:
        return _http(path)
    except AppleError as e:
        if ok404 and e.status == 404:
            return None
        raise

def get_all(path, cap=3000):
    """Follow Apple's paging links. Returns (data, included)."""
    data, included, nxt = [], [], path
    while nxt and len(data) < cap:
        page = get(nxt)
        data += page.get("data", [])
        included += page.get("included", [])
        nxt = (page.get("links") or {}).get("next")
    return data, included

def hint_for(e):
    if e.status == 401:
        return ("Apple didn't accept the login. Check the key ID and issuer ID in your settings "
                "match the key file, and that the key wasn't revoked " + trap("api_access"))
    if e.status == 403:
        return ("Your API key's role isn't allowed to read this, or a new agreement is waiting for the "
                f"Account Holder to accept {trap('agreement')}")
    return "Run `check` again in a minute. If it keeps failing, Apple's message above says why."

def report_error(e):
    say(f"✗ App Store Connect refused {e.method} {e.path} (HTTP {e.status}).")
    for m in e.messages:
        say(f"  Apple says: {m}")
    for a in e.associated:
        say(f"    - {a}")
    say(f"  → {hint_for(e)}")

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 6. Lookups shared by the commands
# ─────────────────────────────────────────────────────────────────────────────────────────────
STATE_WORDS = {
    "PREPARE_FOR_SUBMISSION": "being prepared (not submitted)",
    "READY_FOR_REVIEW": "ready for review (not submitted yet)",
    "WAITING_FOR_REVIEW": "waiting for review",
    "IN_REVIEW": "in review",
    "PENDING_DEVELOPER_RELEASE": "approved, waiting for you to release",
    "PENDING_APPLE_RELEASE": "approved, Apple is releasing it",
    "PROCESSING_FOR_DISTRIBUTION": "approved, being processed",
    "READY_FOR_DISTRIBUTION": "live on the App Store",
    "READY_FOR_SALE": "live on the App Store",
    "REJECTED": "rejected", "METADATA_REJECTED": "rejected (listing)",
    "DEVELOPER_REJECTED": "pulled back from review by you", "INVALID_BINARY": "build was invalid",
    "WAITING_FOR_EXPORT_COMPLIANCE": "waiting for the encryption question",
}
LIVE = {"READY_FOR_DISTRIBUTION", "READY_FOR_SALE", "REPLACED_WITH_NEW_VERSION"}

def vstate(v):
    a = v["attributes"]
    return a.get("appVersionState") or a.get("appStoreState") or "UNKNOWN"

def find_app():
    fields = "fields[apps]=name,bundleId,primaryLocale,contentRightsDeclaration"
    if CFG.get("app_id"):
        doc = get(f"/v1/apps/{CFG['app_id']}?{fields}", ok404=True)
        return doc["data"] if doc else None
    bid = CFG["bundle_id"]
    apps = get(f"/v1/apps?filter[bundleId]={urllib.parse.quote(bid)}&{fields}")["data"]
    exact = [a for a in apps if a["attributes"].get("bundleId") == bid]
    return exact[0] if exact else None

def latest_version(app_id):
    vs = get(f"/v1/apps/{app_id}/appStoreVersions?filter[platform]=IOS&limit=25"
             "&fields[appStoreVersions]=versionString,appStoreState,appVersionState,releaseType,createdDate")["data"]
    vs.sort(key=lambda v: v["attributes"].get("createdDate") or "", reverse=True)
    return vs[0] if vs else None

def availability(app_id):
    """(availability id or None, number of territories where the app is on sale)."""
    doc = get(f"/v1/apps/{app_id}/appAvailabilityV2", ok404=True)
    if not doc or not doc.get("data"):
        return None, 0
    aid = doc["data"]["id"]
    tas, _ = get_all(f"/v2/appAvailabilities/{aid}/territoryAvailabilities"
                     "?limit=200&fields[territoryAvailabilities]=available")
    return aid, sum(1 for t in tas if t["attributes"].get("available"))

def price_summary(app_id):
    """Describe the current manual base price, or None if no price has been set."""
    sched = get(f"/v1/apps/{app_id}/appPriceSchedule", ok404=True)
    if not sched or not sched.get("data"):
        return None
    sid = sched["data"]["id"]
    doc = get(f"/v1/appPriceSchedules/{sid}/manualPrices?include=appPricePoint,territory"
              "&fields[appPricePoints]=customerPrice&limit=50", ok404=True)
    if not doc or not doc.get("data"):
        return None
    base = get(f"/v1/appPriceSchedules/{sid}/baseTerritory", ok404=True)
    base_id = (base or {}).get("data", {}).get("id", "?")
    points = {i["id"]: i["attributes"].get("customerPrice") for i in doc.get("included", [])
              if i["type"] == "appPricePoints"}
    prices = [points.get(((p.get("relationships") or {}).get("appPricePoint") or {}).get("data", {}).get("id"))
              for p in doc["data"]]
    price = next((x for x in prices if x is not None), None)
    if price is None:
        return f"set (base country {base_id})"
    word = "Free" if float(price) == 0 else f"{price} in the base currency"
    return f"{word} (base country {base_id})"

def current_appinfo(app_id):
    infos = get(f"/v1/apps/{app_id}/appInfos?fields[appInfos]=state,appStoreState")["data"]
    if not infos:
        return None
    def live(i):
        a = i["attributes"]
        return (a.get("state") or a.get("appStoreState") or "") in LIVE | {"READY_FOR_DISTRIBUTION"}
    editable = [i for i in infos if not live(i)]
    return (editable or infos)[0]

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 7. check: the launch-check (read-only)
# ─────────────────────────────────────────────────────────────────────────────────────────────
SKIP_DIRS = {"build", "DerivedData", "Pods", ".build", "node_modules", ".git", "Carthage", "dist"}

def _walk(root, suffix, limit=4000):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        found += [Path(dirpath) / f for f in filenames if f.endswith(suffix)]
        if len(found) > limit:
            break
    return found

def local_checks(root):
    """Checks on the Xcode project in this folder. Returns a list of result tuples."""
    root = Path(root)
    projects = list(root.glob("*.xcodeproj")) + list(root.glob("*/*.xcodeproj"))
    yml = [p for p in (root / "project.yml", *root.glob("*/project.yml")) if p.exists()]
    if not projects and not yml:
        return []
    out = []
    team = False
    for y in yml:
        if re.search(r"DEVELOPMENT_TEAM\s*:\s*['\"]?[A-Z0-9]{10}", y.read_text(errors="ignore")):
            team = True
    for p in projects:
        pbx = p / "project.pbxproj"
        if pbx.exists() and re.search(r"DEVELOPMENT_TEAM = \"?[A-Z0-9]{10}\"?;", pbx.read_text(errors="ignore")):
            team = True
    out.append(("ok" if team else "fail", "Signing team in the project",
                "set" if team else "DEVELOPMENT_TEAM is empty → Xcode drops back to a personal team and "
                f"archives fail to sign {trap('team')}", None))
    schemes = [s for p in projects + list(root.glob("*.xcworkspace")) + list(root.glob("*/*.xcworkspace"))
               for s in (p / "xcshareddata" / "xcschemes").glob("*.xcscheme")]
    if schemes:
        out.append(("ok", "Shared scheme", ", ".join(sorted({s.stem for s in schemes})), None))
    elif projects:
        out.append(("fail", "Shared scheme", "none in xcshareddata/xcschemes → Xcode Cloud can't see your "
                    f"scheme. In Xcode: Product → Scheme → Manage Schemes → tick Shared {trap('scheme')}", None))
    else:
        out.append(("warn", "Shared scheme", "only project.yml here; generate the .xcodeproj, then run check again", None))
    url = None
    for f in _walk(root, ".swift"):
        m = re.search(r"https?://[^\s\"'<>)]*privacy[^\s\"'<>)]*", f.read_text(errors="ignore"), re.I)
        if m:
            url = m.group(0)
            break
    out.append(("ok" if url else "fail", "Privacy link inside the app",
                url or "no privacy-policy URL found in your Swift files → reviewers look for it inside the "
                f"app, not just on the listing {trap('privacy_link')}", None))
    return out

def run_check(project_dir=None):
    """Returns (results, ctx). Each result: (status, label, detail, trap_or_None)."""
    R = []
    add = lambda st, label, detail, tr=None: R.append((st, label, detail, tr))
    ctx = {}
    app = find_app()
    if not app:
        add("fail", "App", f"no app with bundle ID {CFG.get('bundle_id') or CFG.get('app_id')} in this account → "
            "check your settings or create the app record in App Store Connect")
        return R, ctx
    ctx["app"] = app
    a, app_id = app["attributes"], app["id"]
    add("ok", "App", f"{a.get('name')} ({a.get('bundleId')})")

    v = latest_version(app_id)
    if not v:
        add("fail", "App Store version", "none yet → add an iOS version in App Store Connect")
    else:
        ctx["version"] = v
        va, st = v["attributes"], vstate(v)
        note = " (for your next update, add a new version in App Store Connect, then check again)" if st in LIVE else ""
        add("ok", "Version", f"{va.get('versionString')} · {STATE_WORDS.get(st, st)}{note}")
        b = get(f"/v1/appStoreVersions/{v['id']}/build?fields[builds]=version,processingState,usesNonExemptEncryption,expired",
                ok404=True)
        bd = (b or {}).get("data")
        if not bd:
            add("fail", "Build", f"no build attached to {va.get('versionString')} → the Add for Review button stays "
                "dead. Pick a build in the version's Build section in App Store Connect")
        else:
            ba = bd["attributes"]
            add("ok", "Build", f"{ba.get('version')} ({ba.get('processingState', '').lower() or 'state unknown'})")
            if ba.get("usesNonExemptEncryption") is None:
                add("warn", "Encryption question", "not answered on this build → it shows Missing Compliance. "
                    "Add ITSAppUsesNonExemptEncryption = NO to Info.plist if you only use standard HTTPS")
        if va.get("releaseType") == "MANUAL":
            add("ok", "Release", "manual (you press Release after approval)")
        else:
            add("warn", "Release", f"{(va.get('releaseType') or 'unset').replace('_', ' ').lower()} → it goes live "
                "the moment Apple approves. Manual lets you check availability and pick the day")

    aid, count = availability(app_id)
    if not aid or count == 0:
        add("fail", "Availability", "no territories set → would show 'Removed from sale' after approval",
            "availability")
    else:
        add("ok", "Availability", f"on sale in {plural(count, 'country or region', 'countries or regions')}")

    price = price_summary(app_id)
    add("ok" if price else "fail", "Price", price or "no price schedule → Apple refuses the submission",
        None if price else "submit_items")

    crd = a.get("contentRightsDeclaration")
    add("ok" if crd else "fail", "Content rights",
        crd.replace("_", " ").lower() if crd else "not declared → Apple refuses the submission",
        None if crd else "submit_items")

    if v:
        rd = get(f"/v1/appStoreVersions/{v['id']}/appStoreReviewDetail?fields[appStoreReviewDetails]="
                 "contactFirstName,contactLastName,contactPhone,contactEmail,demoAccountRequired", ok404=True)
        rdd = (rd or {}).get("data")
        ctx["review_detail"] = rdd
        if not rdd:
            add("fail", "Review contact", "missing → Apple refuses the submission", "submit_items")
        else:
            gaps = [k.replace("contact", "").lower() for k in ("contactFirstName", "contactLastName", "contactPhone", "contactEmail")
                    if not rdd["attributes"].get(k)]
            add("fail" if gaps else "ok", "Review contact",
                f"missing {', '.join(gaps)} → Apple refuses the submission" if gaps else "name, phone and email filled in",
                "submit_items" if gaps else None)

    info = current_appinfo(app_id)
    if info:
        locs, _ = get_all(f"/v1/appInfos/{info['id']}/appInfoLocalizations?fields[appInfoLocalizations]=locale,privacyPolicyUrl")
        no_url = [l["attributes"]["locale"] for l in locs if not l["attributes"].get("privacyPolicyUrl")]
        add("fail" if no_url or not locs else "ok", "Privacy policy URL on the listing",
            f"missing for {', '.join(no_url)}" if no_url else ", ".join(sorted({l['attributes']['privacyPolicyUrl'] for l in locs})),
            "privacy_link" if no_url else None)
        age = get(f"/v1/appInfos/{info['id']}/ageRatingDeclaration", ok404=True)
        aa = ((age or {}).get("data") or {}).get("attributes") or {}
        answered = sum(1 for k, x in aa.items() if x is not None and k != "kidsAgeBand")
        add("ok" if answered >= 5 else "fail", "Age rating",
            "questionnaire answered" if answered >= 5 else "questionnaire not filled in → App Information → Age Rating")
        cat = get(f"/v1/appInfos/{info['id']}/primaryCategory", ok404=True)
        cid = ((cat or {}).get("data") or {}).get("id")
        add("ok" if cid else "fail", "Primary category", cid.replace("_", " ").title() if cid else "not set → App Information → Category")

    if v:
        vlocs, _ = get_all(f"/v1/appStoreVersions/{v['id']}/appStoreVersionLocalizations?fields[appStoreVersionLocalizations]=locale")
        lines, missing = [], []
        for loc in vlocs:
            sets = get(f"/v1/appStoreVersionLocalizations/{loc['id']}/appScreenshotSets?include=appScreenshots"
                       "&fields[appScreenshotSets]=screenshotDisplayType,appScreenshots&limit=50")["data"]
            counts = {s["attributes"]["screenshotDisplayType"]: len(((s.get("relationships") or {}).get("appScreenshots") or {}).get("data") or [])
                      for s in sets}
            counts = {k: n for k, n in counts.items() if n}
            iphone = counts.get("APP_IPHONE_67", 0) + counts.get("APP_IPHONE_65", 0)
            locale = loc["attributes"]["locale"]
            if not iphone:
                missing.append(locale)
            lines.append(f"{locale} " + (", ".join(f"{k.replace('APP_', '')} ×{n}" for k, n in sorted(counts.items())) or "none"))
        add("fail" if missing or not vlocs else "ok", "Screenshots",
            ("; ".join(lines) + (f" → {', '.join(missing)} has no 6.9\"/6.5\" iPhone set (add one in App Store Connect on the version page)" if missing else ""))
            or "no localizations")

    if project_dir:
        R += local_checks(project_dir)

    add("hand", "Agreements", "App Store Connect → Business: no agreement waiting for the Account Holder", "agreement")
    add("hand", "EU trader status", "App Store Connect → Business: trader or non-trader declared (Account Holder only)", "eu_trader")
    add("hand", "App Privacy", "the data-collection answers are published (App Store Connect → App Privacy)")
    return R, ctx

def print_results(R):
    marks = {"ok": "✓", "fail": "✗", "warn": "!", "hand": "?"}
    for st, label, detail, tr in R:
        line = f"{marks[st]} {label}: {detail}"
        if st == "hand":
            line = f"? Check by hand · {label}: {detail}"
        if tr:
            line += f" {trap(tr)}"
        say(line)
    n = sum(1 for r in R if r[0] == "fail")
    say("")
    say(f"{n} to fix before you submit." if n else "Nothing to fix from here. Do the '?' lines by hand, then submit.")
    return n

def cmd_check(args):
    root = args.project or (os.getcwd() if not args.no_local else None)
    say("App Store launch check")
    R, _ = run_check(root)
    n = print_results(R)
    say("")
    say("Each trap number is explained at threemarksllc.com/ready-for-distribution/traps")
    say("Fix these faster: the full Ready for Distribution kit (24 traps, six skills) → threemarksllc.com/ready-for-distribution")
    return 1 if n else 0

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 8. setup: write the settings file, check the key, test the connection
# ─────────────────────────────────────────────────────────────────────────────────────────────
def cmd_setup(args):
    global CFG
    p = config_path()
    old = load_config(required=False)
    say("rfd setup. You need three things from App Store Connect → Users and Access → Integrations:")
    say("  the Issuer ID (top of the Team Keys page), the Key ID, and the AuthKey_….p8 file you downloaded.")
    say(f"  No + button there, only 'Request Access'? The Account Holder clicks it once {trap('api_access')}.\n")
    key_id = ask("Key ID (10 characters)", default=old.get("key_id"), given=args.key_id, flag="--key-id").strip().upper()
    issuer = ask("Issuer ID (looks like 12345678-abcd-…)", default=old.get("issuer_id"), given=args.issuer_id,
                 flag="--issuer-id").strip().lower()
    bundle = ask("Your app's bundle ID (e.g. com.yourcompany.yourapp)", default=old.get("bundle_id"),
                 given=args.bundle_id, flag="--bundle-id").strip()
    if not re.fullmatch(r"[A-Z0-9]{10}", key_id):
        die("A Key ID is 10 letters and digits.")
    if not re.fullmatch(r"[0-9a-f-]{36}", issuer):
        die("An Issuer ID looks like 12345678-abcd-1234-abcd-1234567890ab.")
    cfg = {"key_id": key_id, "issuer_id": issuer, "bundle_id": bundle}
    kp = KEY_DIR / f"AuthKey_{key_id}.p8"
    if not kp.exists():
        strays = [d / kp.name for d in (Path.home() / "Downloads", Path.home() / "Desktop") if (d / kp.name).exists()]
        if strays:
            say(f"\nFound your key file in {strays[0].parent}. It must live in ~/.appstoreconnect/private_keys/.")
            move = OPTS["yes"] or (sys.stdin.isatty() and ask("Move it there now? (y/n)", default="y").lower().startswith("y"))
            if not move:
                say(f"  To move it yourself: mkdir -p ~/.appstoreconnect/private_keys && mv {shlex.quote(str(strays[0]))} ~/.appstoreconnect/private_keys/"
                    "\n  (or run setup again with --yes and rfd moves it)")
            if move:
                KEY_DIR.mkdir(parents=True, exist_ok=True)
                strays[0].replace(kp)
                say("✓ Moved.")
        if not kp.exists():
            say("\n✗ Your key file isn't in ~/.appstoreconnect/private_keys/ yet.")
            say("  Move the AuthKey_….p8 you downloaded there, keeping its name. Apple's upload tool")
            say(f"  only looks there {trap('key_file')}. Apple lets you download it once; if it's lost, revoke and make a new key.")
    if kp.exists() and kp.stat().st_mode & 0o077:
        os.chmod(kp, 0o600)
        say("✓ Key file locked to your user only (chmod 600).")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2) + "\n")
    os.chmod(p, 0o600)
    say(f"✓ Settings saved to {p}")
    if not kp.exists():
        return 1
    CFG = cfg
    say("Testing the connection…")
    app = find_app()
    if not app:
        die(f"Connected, but there's no app with bundle ID {bundle} in this account.",
            "Create the app record in App Store Connect → Apps → +, or fix the bundle ID and run setup again.")
    say(f"✓ Connected. Found {app['attributes']['name']} ({bundle}).")
    say(f"Next: {_self_cmd()} check")
    return 0

# ─────────────────────────────────────────────────────────────────────────────────────────────
# 9. Command line
# ─────────────────────────────────────────────────────────────────────────────────────────────
def build_parser():
    ap = argparse.ArgumentParser(prog="rfd", description="Ready for Distribution, free edition: the read-only "
                                 "App Store launch check. It never changes your App Store Connect account.",
                                 epilog="The full kit (24 traps, six skills, and the commands that fix what check "
                                 "finds): threemarksllc.com/ready-for-distribution")
    ap.add_argument("--yes", action="store_true", help="setup: move a key file found in Downloads or Desktop without asking")
    ap.add_argument("--version", action="version", version=f"rfd {VERSION} (free edition)")
    sub = ap.add_subparsers(dest="cmd", metavar="command")

    st = sub.add_parser("setup", help="save your API key settings and test them (asks, or takes the flags)")
    st.add_argument("--key-id", help="the 10-character Key ID from Users and Access → Integrations")
    st.add_argument("--issuer-id", help="the Issuer ID shown above the keys table")
    st.add_argument("--bundle-id", help="your app's bundle ID, e.g. com.yourcompany.yourapp")

    c = sub.add_parser("check", help="the launch-check: what's missing before you submit (read-only)")
    c.add_argument("--project", help="Xcode project folder for the local checks (default: this folder)")
    c.add_argument("--no-local", action="store_true", help="skip the checks on the Xcode project")
    return ap

def main(argv=None):
    global CFG
    argv = list(sys.argv[1:] if argv is None else argv)
    # --yes works anywhere on the line, before or after the command.
    while "--yes" in argv:
        argv.remove("--yes")
        OPTS["yes"] = True
    args = build_parser().parse_args(argv)
    if not args.cmd:
        build_parser().print_help()
        return 0
    try:
        if args.cmd == "setup":
            return cmd_setup(args)
        CFG = load_config()
        return cmd_check(args)
    except Stop:
        return 1
    except AppleError as e:
        report_error(e)
        return 2
    except KeyboardInterrupt:
        say("\nStopped.")
        return 130

if __name__ == "__main__":
    sys.exit(main())
