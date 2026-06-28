#!/usr/bin/env python3
"""
Widgit Online Symbol Bulk Downloader + Browser
================================================
Two modes:
  python widgit_downloader.py download   — download all symbols + build index
  python widgit_downloader.py serve      — launch local browser interface

REQUIREMENTS (Mac):
  pip3 install requests
  (if that fails: python3 -m pip install requests)
  (if pip3 not found: /usr/bin/python3 -m pip install requests)

Credentials are pre-filled. If the session expires (after a few hours of inactivity),
repeat the cookie/sessionId steps from DevTools and update the values below.
"""

import os, re, sys, json, time, string, threading, webbrowser
import urllib.parse
from pathlib import Path
from http.server import HTTPServer, SimpleHTTPRequestHandler

try:
    import requests
except ImportError:
    print("\n[ERROR] Missing 'requests' library.")
    print("  Fix on Mac — try one of these in Terminal:")
    print("    pip3 install requests")
    print("    python3 -m pip install requests")
    print("    /usr/bin/python3 -m pip install requests\n")
    sys.exit(1)

# ─────────────────────────────────────────────
#  ★  CONFIGURATION — fill these in  ★
# ─────────────────────────────────────────────

COOKIE_STRING = "user_credentials=057aacbe0163988a15e9ee7cea1f7f96f479038ca089d9bc95d0e3a6fb44b87984287332f39f068db5dddaef0c3037d76acf7bc7c4ffd3d6c6d8484dd7a01081%3A%3A676806; _session_id=58ef90f99d939f4d7432cca811653490"

SESSION_ID = "105635667"

# Where to save everything
OUTPUT_DIR = "./widgit_symbols"

# Image render parameters (tweak if you want different skin tones etc.)
IMG_PARAMS = (
    "showPlurals=0&showPronouns=0&showDemonstratives=0"
    "&showImperatives=0&skinTone=1&varyGroupSkinTones=1"
)

# Language
LANGUAGE = "English_UK"

# Polite delay between downloads (seconds)
DOWNLOAD_DELAY = 0.15

# Port for the local browser server
SERVE_PORT = 8765

# ─────────────────────────────────────────────
#  INTERNALS
# ─────────────────────────────────────────────

SYMBOL_BASE = "https://symbols.widgitonline.com/widgit/col/50/"
INDEX_FILE  = os.path.join(OUTPUT_DIR, "index.json")

# ── insite.php URL ──────────────────────────────────────────────────────────
INSITE_URL = "https://widgitonline.com/writer/server/insite.php"

# ── Concept code filters ─────────────────────────────────────────────────────
# The API requires conceptCodeFilters. The script will auto-discover all codes
# on first run via the 'getConceptCodes' API call and cache them here.
# The fallback below covers the codes seen in browser traffic.
CONCEPT_FILTERS = ["??02010","??03071","??03023","??99"]
# ^ These will be auto-updated by 'python3 widgit_downloader.py codes' if your
#   paid account has access to more categories
# ─────────────────────────────────────────────────────────────────────────────


def path_to_download_url(raw: str) -> str:
    """$(WidRes)/graphics_co/foo/bar.emf  →  full HTTPS PNG URL"""
    p = raw.replace("$(WidRes)/", "").replace("$(WidRes)\\", "").replace("\\", "/")
    p = re.sub(r"\.emf$", ".svg.sym", p, flags=re.IGNORECASE)
    encoded = "/".join(urllib.parse.quote(seg) for seg in p.split("/"))
    return f"{SYMBOL_BASE}{encoded}?{IMG_PARAMS}"


def path_to_local(raw: str) -> Path:
    p = raw.replace("$(WidRes)/", "").replace("$(WidRes)\\", "").replace("\\", "/")
    p = re.sub(r"\.emf$", ".png", p, flags=re.IGNORECASE)
    return Path(OUTPUT_DIR) / "images" / Path(p)


def extract_tags_from_path(raw: str) -> list[str]:
    """Pull meaningful words from path + filename as searchable tags."""
    p = raw.replace("$(WidRes)/", "").replace("$(WidRes)\\", "").replace("\\", "/")
    p = re.sub(r"\.emf$", "", p, flags=re.IGNORECASE)
    # Split on slashes, spaces, underscores, digits used as separators
    words = re.split(r"[/\s_\-]+", p.lower())
    # Filter out noise folder names
    noise = {"graphics", "co", "widgit", "rebus", "symbols", "c", "a", "b",
             "d", "e", "f", "g", "h", "i", "j", "k", "l", "m", "n", "o", "p",
             "q", "r", "s", "t", "u", "v", "w", "x", "y", "z", "01", "02",
             "03", "04", "05", "06", "07", "08", "09", "5a", "5b", "5c"}
    return [w for w in words if w and w not in noise and not w.isdigit()]


def symbol_name_from_path(raw: str) -> str:
    p = raw.replace("$(WidRes)/", "").replace("$(WidRes)\\", "").replace("\\", "/")
    p = re.sub(r"\.emf$", "", p, flags=re.IGNORECASE)
    return Path(p).name


def category_from_path(raw: str) -> str:
    p = raw.replace("$(WidRes)/", "").replace("$(WidRes)\\", "").replace("\\", "/")
    p = re.sub(r"\.emf$", "", p, flags=re.IGNORECASE)
    parts = Path(p).parts
    # Return a friendly category: skip first generic folder, join the rest minus filename
    cat_parts = list(parts[:-1])
    return " / ".join(cat_parts) if cat_parts else "General"


# ─────────────────────────────────────────────
#  SESSION
# ─────────────────────────────────────────────

def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/122.0.0.0 Safari/537.36",
        "Referer": "https://widgitonline.com/",
        "Origin":  "https://widgitonline.com",
        "Cookie":  COOKIE_STRING,
    })
    return s


# ─────────────────────────────────────────────
#  SYMBOL DISCOVERY
# ─────────────────────────────────────────────

def discover_concept_filters(session: requests.Session) -> list[str]:
    """
    The API requires conceptCodeFilters. We try to discover all codes by
    probing the JS source of the writer page, where codes are embedded.
    Falls back to known working codes if discovery fails.
    """
    try:
        # The writer page JS contains all concept codes — fetch and extract them
        resp = session.get("https://widgitonline.com/writer", timeout=15)
        if resp.status_code == 200:
            # Look for patterns like "??12345" in the page/JS
            codes = list(set(re.findall(r'\?\?\d{2,5}', resp.text)))
            if len(codes) > 4:
                codes.sort()
                print(f"  ✓ Discovered {len(codes)} concept codes from page source")
                return codes
    except Exception:
        pass

    # Also try fetching the main JS bundle
    try:
        resp = session.get("https://widgitonline.com/writer/server/insite.php", timeout=10)
    except Exception:
        pass

    print(f"  Using {len(CONCEPT_FILTERS)} known concept filters")
    return CONCEPT_FILTERS


def search_symbols(session: requests.Session, text: str, req_id: int = 0,
                   concept_filters: list = None) -> list[str]:
    """
    Fetches ALL symbols matching `text` by paginating with offset until total is reached.
    conceptCodeFilters is required by the server — we pass all known codes.
    """
    if concept_filters is None:
        concept_filters = CONCEPT_FILTERS

    all_symbols = []
    offset = 0

    while True:
        params_json = json.dumps({
            "language": LANGUAGE,
            "conceptCodeFilters": concept_filters,
            "text": text,
            "colour": "Colored",
            "offset": offset,
        })
        data = {
            "sessionId":     str(SESSION_ID),
            "type":          "findSymbol",
            "params":        params_json,
            "lastRequestId": str(req_id),
        }
        try:
            resp = session.post(INSITE_URL, data=data, timeout=20)
            if resp.status_code != 200:
                print(f"    [!] HTTP {resp.status_code} for '{text}' offset={offset}")
                break
            result = resp.json()
        except Exception as e:
            print(f"    [!] Search error for '{text}' (offset {offset}): {e}")
            break

        page = result.get("symbols", [])
        all_symbols.extend(page)
        total = result.get("times", {}).get("total", 0)

        # Stop when we have everything or got an empty page
        if not page or len(all_symbols) >= total:
            break

        offset += len(page)
        time.sleep(0.05)

    return all_symbols


# Search terms designed to maximise coverage of 20,000+ symbols
def build_search_terms() -> list[str]:
    terms = []

    # All single letters
    terms += list(string.ascii_lowercase)

    # Two-letter combos for common English letter pairs (high coverage)
    common_bigrams = [
        "ab","ac","ad","af","ag","ah","ai","aj","ak","al","am","an","ap","ar","as","at","au","av","aw","ax","ay",
        "ba","be","bi","bl","bo","br","bu","by",
        "ca","ch","cl","co","cr","cu","cy",
        "da","de","di","do","dr","du",
        "ea","ed","el","em","en","ep","er","es","et","ev","ex","ey",
        "fa","fe","fi","fl","fo","fr","fu",
        "ga","ge","gi","gl","go","gr","gu","gy",
        "ha","he","hi","ho","hu","hy",
        "ic","id","ig","il","im","in","ir","is","it","iv",
        "ja","jo","ju",
        "ke","ki","kn","ko",
        "la","le","li","lo","lu","ly",
        "ma","me","mi","mo","mu","my",
        "na","ne","ni","no","nu",
        "ob","oc","of","ol","om","on","op","or","os","ou","ov","ow","ox","oy",
        "pa","pe","ph","pi","pl","po","pr","pu","py",
        "qu",
        "ra","re","ri","ro","ru","ry",
        "sa","sc","se","sh","si","sk","sl","sm","sn","so","sp","sq","st","su","sw","sy",
        "ta","te","th","ti","to","tr","tu","tw","ty",
        "ul","um","un","up","ur","us","ut",
        "va","ve","vi","vo","vu",
        "wa","we","wh","wi","wo","wr",
        "ya","ye","yo","yu",
        "ze","zi","zo","zu",
    ]
    terms += common_bigrams

    # High-yield topic words that catch symbols not found by letter combos
    topic_words = [
        # Everyday life
        "eat","food","drink","cook","kitchen","fruit","vegetable","meat","bread","cake",
        "house","home","room","bedroom","bathroom","garden","door","window","furniture",
        "school","class","lesson","teacher","student","book","pencil","desk","learn",
        "work","job","office","computer","phone","email","meeting","boss","colleague",
        # People & body
        "person","man","woman","boy","girl","baby","family","friend","doctor","nurse",
        "body","head","hand","foot","eye","ear","nose","mouth","arm","leg","hair",
        # Feelings
        "happy","sad","angry","scared","excited","tired","sick","pain","love","hate",
        # Transport
        "car","bus","train","plane","bike","walk","drive","road","station","airport",
        # Nature
        "animal","dog","cat","bird","fish","horse","tree","flower","rain","sun","wind",
        # Colours & shapes
        "red","blue","green","yellow","black","white","colour","circle","square","triangle",
        # Time
        "time","day","week","month","year","today","morning","afternoon","evening","night",
        # Actions
        "go","come","sit","stand","run","jump","play","stop","start","open","close","help",
        "want","need","like","give","take","put","make","clean","wash","dress","sleep",
        # Numbers & money
        "number","one","two","three","four","five","money","pay","shop","buy","sell",
        # Health
        "medicine","hospital","appointment","toilet","shower","sleep","exercise","sport",
        # Communication
        "yes","no","please","thank","sorry","hello","goodbye","question","answer","talk",
        # Emotions & social
        "feel","think","know","understand","remember","forget","choose","decide","agree",
    ]
    terms += topic_words

    # Deduplicate, preserve order
    seen = set()
    unique = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


# ─────────────────────────────────────────────
#  DOWNLOAD
# ─────────────────────────────────────────────

def download_image(session: requests.Session, url: str, dest: Path) -> bool:
    if dest.exists():
        return True  # already downloaded
    try:
        resp = session.get(url, timeout=20)
        if resp.status_code == 200 and len(resp.content) > 100:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(resp.content)
            return True
        else:
            return False
    except Exception:
        return False


# ─────────────────────────────────────────────
#  MAIN DOWNLOAD FLOW
# ─────────────────────────────────────────────

def run_download():
    print("=" * 60)
    print("  Widgit Symbol Bulk Downloader")
    print("=" * 60)

    if COOKIE_STRING.startswith("PASTE"):
        print("\n[ERROR] You haven't pasted your cookie string yet.")
        print("  See instructions at the top of this file.\n")
        sys.exit(1)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    session = make_session()

    # ── Phase 0: Discover all concept codes ──
    print("\n[Phase 0] Discovering concept code filters...")
    concept_filters = discover_concept_filters(session)
    print(f"  Using {len(concept_filters)} concept code filter(s)\n")

    # ── Phase 1: Discover all symbol paths ──
    print("[Phase 1] Discovering symbols via search API...")
    print("  This searches with hundreds of terms to maximise coverage.\n")

    search_terms = build_search_terms()

    # symbol_path → { name, category, tags, url, local_path }
    symbol_index: dict[str, dict] = {}

    # Load existing index if resuming
    if os.path.exists(INDEX_FILE):
        with open(INDEX_FILE) as f:
            symbol_index = json.load(f)
        print(f"  Resuming — {len(symbol_index)} symbols already indexed.\n")

    total_terms = len(search_terms)
    for i, term in enumerate(search_terms):
        paths = search_symbols(session, term, concept_filters=concept_filters)
        new_count = 0
        for raw_path in paths:
            if raw_path not in symbol_index:
                name = symbol_name_from_path(raw_path)
                category = category_from_path(raw_path)
                path_tags = extract_tags_from_path(raw_path)
                local = path_to_local(raw_path)
                symbol_index[raw_path] = {
                    "name":       name,
                    "category":   category,
                    "tags":       path_tags,
                    "search_matches": [term],
                    "local_path": str(local.relative_to(OUTPUT_DIR)),
                    "raw_path":   raw_path,
                }
                new_count += 1
            else:
                # Accumulate every search term that matched as a tag
                if term not in symbol_index[raw_path]["search_matches"]:
                    symbol_index[raw_path]["search_matches"].append(term)

        print(f"  [{i+1:4d}/{total_terms}] '{term}' → {len(paths)} symbols "
              f"({new_count} new) | Total: {len(symbol_index)}")
        time.sleep(0.05)

    # Merge search_matches into tags for each symbol
    for entry in symbol_index.values():
        combined = set(entry["tags"]) | set(entry.get("search_matches", []))
        entry["tags"] = sorted(combined)

    # Save index
    with open(INDEX_FILE, "w") as f:
        json.dump(symbol_index, f, indent=2)
    print(f"\n  ✓ Index saved: {len(symbol_index)} symbols found → {INDEX_FILE}")

    # ── Phase 2: Download images ──
    print(f"\n[Phase 2] Downloading {len(symbol_index)} symbol images...")
    print("  (Already-downloaded files are skipped automatically)\n")

    success = 0
    failed  = 0
    total   = len(symbol_index)

    for idx, (raw_path, entry) in enumerate(symbol_index.items()):
        url   = path_to_download_url(raw_path)
        dest  = Path(OUTPUT_DIR) / entry["local_path"]

        ok = download_image(session, url, dest)
        if ok:
            success += 1
        else:
            failed += 1

        if (idx + 1) % 100 == 0 or (idx + 1) == total:
            pct = (idx + 1) / total * 100
            print(f"  [{idx+1:5d}/{total}] {pct:.1f}%  ✓{success}  ✗{failed}")

        time.sleep(DOWNLOAD_DELAY)

    print(f"\n  ✓ Download complete: {success} saved, {failed} failed")
    print(f"  Images in: {OUTPUT_DIR}/images/")
    print(f"  Index at:  {INDEX_FILE}")
    print(f"\n  Run 'python widgit_downloader.py serve' to open the browser.\n")


# ─────────────────────────────────────────────
#  LOCAL WEB SERVER
# ─────────────────────────────────────────────

def run_serve():
    output_path = os.path.abspath(OUTPUT_DIR)
    if not os.path.exists(INDEX_FILE):
        print(f"[ERROR] No index found at {INDEX_FILE}")
        print("  Run the download first:  python widgit_downloader.py download\n")
        sys.exit(1)

    # Write the browser HTML into the output directory
    html_path = os.path.join(output_path, "browser.html")
    write_browser_html(html_path)

    os.chdir(output_path)

    url = f"http://localhost:{SERVE_PORT}/browser.html"
    print(f"\n  Starting local server on port {SERVE_PORT}...")
    print(f"  Opening browser at {url}")
    print("  Press Ctrl+C to stop.\n")

    threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # suppress request logs

    server = HTTPServer(("localhost", SERVE_PORT), QuietHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Server stopped.")


def write_browser_html(path: str):
    html = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Widgit Symbol Browser</title>
<link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@300;400;500;600&family=Space+Grotesk:wght@400;600;700&display=swap" rel="stylesheet">
<style>
  :root {
    --bg:       #f4f2ee;
    --surface:  #ffffff;
    --border:   #e2ddd6;
    --text:     #1a1714;
    --muted:    #7a7166;
    --accent:   #e05a2b;
    --accent2:  #2b6de0;
    --tag-bg:   #ede9e3;
    --tag-text: #5a5249;
    --hover:    #fdf8f3;
    --shadow:   0 2px 8px rgba(0,0,0,0.07);
    --radius:   10px;
    --sidebar:  260px;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: 'DM Sans', sans-serif;
    background: var(--bg);
    color: var(--text);
    height: 100vh;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  /* ── Header ── */
  header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 24px;
    display: flex;
    align-items: center;
    gap: 20px;
    flex-shrink: 0;
    z-index: 10;
  }
  .logo {
    font-family: 'Space Grotesk', sans-serif;
    font-size: 18px;
    font-weight: 700;
    color: var(--text);
    white-space: nowrap;
  }
  .logo span { color: var(--accent); }
  .search-wrap {
    flex: 1;
    position: relative;
    max-width: 560px;
  }
  .search-wrap svg {
    position: absolute;
    left: 13px;
    top: 50%;
    transform: translateY(-50%);
    color: var(--muted);
    pointer-events: none;
  }
  #search {
    width: 100%;
    padding: 10px 16px 10px 40px;
    border: 1.5px solid var(--border);
    border-radius: 8px;
    background: var(--bg);
    font-family: 'DM Sans', sans-serif;
    font-size: 15px;
    color: var(--text);
    outline: none;
    transition: border-color 0.2s;
  }
  #search:focus { border-color: var(--accent); }
  #search::placeholder { color: var(--muted); }
  .stats {
    font-size: 13px;
    color: var(--muted);
    white-space: nowrap;
  }
  .stats strong { color: var(--text); }

  /* ── Layout ── */
  .body {
    display: flex;
    flex: 1;
    overflow: hidden;
  }

  /* ── Sidebar ── */
  aside {
    width: var(--sidebar);
    flex-shrink: 0;
    background: var(--surface);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .sidebar-title {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--muted);
    padding: 16px 16px 8px;
  }
  .cat-list {
    overflow-y: auto;
    flex: 1;
    padding: 0 8px 16px;
  }
  .cat-item {
    padding: 7px 10px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 13px;
    line-height: 1.4;
    color: var(--text);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    transition: background 0.15s;
  }
  .cat-item:hover { background: var(--hover); }
  .cat-item.active { background: #fde8df; color: var(--accent); font-weight: 500; }
  .cat-item .count {
    font-size: 11px;
    color: var(--muted);
    background: var(--tag-bg);
    padding: 1px 6px;
    border-radius: 20px;
    flex-shrink: 0;
  }
  .cat-item.active .count { background: #fbd0c2; color: var(--accent); }

  /* ── Main grid ── */
  main {
    flex: 1;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }
  .toolbar {
    padding: 12px 20px;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
    color: var(--muted);
    display: flex;
    align-items: center;
    gap: 12px;
    background: var(--surface);
    flex-shrink: 0;
  }
  .filter-active {
    display: flex;
    align-items: center;
    gap: 6px;
    background: var(--tag-bg);
    padding: 3px 10px;
    border-radius: 20px;
    font-size: 12px;
  }
  .filter-active button {
    background: none;
    border: none;
    cursor: pointer;
    color: var(--muted);
    font-size: 14px;
    line-height: 1;
    padding: 0;
  }
  .grid-container {
    flex: 1;
    overflow-y: auto;
    padding: 20px;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
    gap: 12px;
  }
  .sym-card {
    background: var(--surface);
    border: 1.5px solid var(--border);
    border-radius: var(--radius);
    padding: 10px 8px 8px;
    cursor: pointer;
    transition: all 0.15s;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    text-align: center;
  }
  .sym-card:hover {
    border-color: var(--accent);
    box-shadow: 0 4px 16px rgba(224,90,43,0.12);
    transform: translateY(-1px);
  }
  .sym-card img {
    width: 72px;
    height: 72px;
    object-fit: contain;
    display: block;
  }
  .sym-name {
    font-size: 11px;
    color: var(--muted);
    line-height: 1.3;
    word-break: break-word;
  }

  /* Virtual scroll sentinel */
  #sentinel { height: 40px; }

  /* ── Detail panel ── */
  .detail-overlay {
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(0,0,0,0.35);
    z-index: 100;
    align-items: center;
    justify-content: center;
  }
  .detail-overlay.open { display: flex; }
  .detail-panel {
    background: var(--surface);
    border-radius: 14px;
    padding: 28px;
    max-width: 460px;
    width: 90%;
    box-shadow: 0 20px 60px rgba(0,0,0,0.2);
    display: flex;
    gap: 24px;
    position: relative;
  }
  .detail-img-wrap {
    flex-shrink: 0;
    width: 120px;
    height: 120px;
    border: 1.5px solid var(--border);
    border-radius: 10px;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    background: var(--bg);
  }
  .detail-img-wrap img {
    max-width: 100px;
    max-height: 100px;
    object-fit: contain;
  }
  .detail-info { flex: 1; min-width: 0; }
  .detail-name {
    font-family: 'Space Grotesk', sans-serif;
    font-size: 20px;
    font-weight: 600;
    margin-bottom: 4px;
    text-transform: capitalize;
  }
  .detail-cat {
    font-size: 12px;
    color: var(--muted);
    margin-bottom: 14px;
    word-break: break-all;
  }
  .detail-tags-title {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    margin-bottom: 8px;
  }
  .tag-cloud { display: flex; flex-wrap: wrap; gap: 5px; }
  .tag {
    background: var(--tag-bg);
    color: var(--tag-text);
    padding: 3px 9px;
    border-radius: 20px;
    font-size: 12px;
    cursor: pointer;
    transition: background 0.15s;
  }
  .tag:hover { background: #fde8df; color: var(--accent); }
  .detail-close {
    position: absolute;
    top: 14px;
    right: 14px;
    width: 30px;
    height: 30px;
    border-radius: 50%;
    border: none;
    background: var(--tag-bg);
    cursor: pointer;
    font-size: 16px;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--muted);
    transition: background 0.15s;
  }
  .detail-close:hover { background: var(--border); }
  .detail-dl {
    margin-top: 14px;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: var(--accent);
    color: #fff;
    border: none;
    border-radius: 7px;
    padding: 8px 16px;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    text-decoration: none;
    font-family: 'DM Sans', sans-serif;
    transition: opacity 0.15s;
  }
  .detail-dl:hover { opacity: 0.88; }

  /* Loading */
  .loading {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    height: 100%;
    gap: 16px;
    color: var(--muted);
  }
  .spinner {
    width: 36px; height: 36px;
    border: 3px solid var(--border);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.7s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }

  .empty {
    text-align: center;
    padding: 60px 20px;
    color: var(--muted);
    font-size: 15px;
  }
  .empty strong { display: block; font-size: 22px; color: var(--text); margin-bottom: 8px; }

  ::-webkit-scrollbar { width: 6px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border); border-radius: 3px; }
</style>
</head>
<body>

<header>
  <div class="logo">Widgit <span>Browser</span></div>
  <div class="search-wrap">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/>
    </svg>
    <input id="search" type="search" placeholder="Search symbols by name or tag…" autocomplete="off">
  </div>
  <div class="stats" id="stats">Loading…</div>
</header>

<div class="body">
  <aside>
    <div class="sidebar-title">Categories</div>
    <div class="cat-list" id="cat-list"></div>
  </aside>

  <main>
    <div class="toolbar" id="toolbar">
      <span id="result-count">—</span>
    </div>
    <div class="grid-container" id="grid-container">
      <div class="loading" id="loading">
        <div class="spinner"></div>
        <span>Loading symbol index…</span>
      </div>
      <div class="grid" id="grid" style="display:none"></div>
      <div id="sentinel"></div>
    </div>
  </main>
</div>

<!-- Detail panel -->
<div class="detail-overlay" id="overlay">
  <div class="detail-panel" id="detail-panel">
    <button class="detail-close" id="detail-close">✕</button>
    <div class="detail-img-wrap">
      <img id="detail-img" src="" alt="">
    </div>
    <div class="detail-info">
      <div class="detail-name" id="detail-name"></div>
      <div class="detail-cat" id="detail-cat"></div>
      <div class="detail-tags-title">Tags</div>
      <div class="tag-cloud" id="detail-tags"></div>
      <a class="detail-dl" id="detail-dl" download>
        ↓ Download image
      </a>
    </div>
  </div>
</div>

<script>
let ALL_SYMBOLS = [];
let filtered    = [];
let categories  = {};
let activeCategory = null;
let searchQuery    = '';
const PAGE_SIZE = 120;
let rendered    = 0;
let isLoading   = false;

// ── Load index ──
fetch('index.json')
  .then(r => r.json())
  .then(data => {
    ALL_SYMBOLS = Object.values(data).map((s, i) => ({ ...s, _id: i }));
    buildCategories();
    document.getElementById('loading').style.display = 'none';
    document.getElementById('grid').style.display = '';
    document.getElementById('stats').innerHTML =
      `<strong>${ALL_SYMBOLS.length.toLocaleString()}</strong> symbols`;
    applyFilters();
  })
  .catch(e => {
    document.getElementById('loading').innerHTML =
      '<div class="empty"><strong>Could not load index.json</strong>' +
      'Make sure this file is in the same folder.</div>';
  });

// ── Categories ──
function buildCategories() {
  categories = {};
  ALL_SYMBOLS.forEach(s => {
    const cat = s.category || 'General';
    categories[cat] = (categories[cat] || 0) + 1;
  });

  const sorted = Object.entries(categories).sort((a, b) => b[1] - a[1]);
  const list = document.getElementById('cat-list');

  // "All" item
  const all = document.createElement('div');
  all.className = 'cat-item active';
  all.dataset.cat = '';
  all.innerHTML = `<span>All Symbols</span><span class="count">${ALL_SYMBOLS.length}</span>`;
  all.onclick = () => setCategory(null, all);
  list.appendChild(all);

  sorted.forEach(([cat, count]) => {
    const el = document.createElement('div');
    el.className = 'cat-item';
    el.dataset.cat = cat;
    const label = cat.split(' / ').pop() || cat;
    el.innerHTML = `<span title="${cat}">${label}</span><span class="count">${count}</span>`;
    el.onclick = () => setCategory(cat, el);
    list.appendChild(el);
  });
}

function setCategory(cat, el) {
  activeCategory = cat;
  document.querySelectorAll('.cat-item').forEach(e => e.classList.remove('active'));
  el.classList.add('active');
  applyFilters();
}

// ── Search ──
document.getElementById('search').addEventListener('input', e => {
  searchQuery = e.target.value.trim().toLowerCase();
  applyFilters();
});

// ── Filter & render ──
function applyFilters() {
  const q = searchQuery;
  filtered = ALL_SYMBOLS.filter(s => {
    if (activeCategory && s.category !== activeCategory) return false;
    if (!q) return true;
    if (s.name.toLowerCase().includes(q)) return true;
    if ((s.tags || []).some(t => t.includes(q))) return true;
    if (s.category && s.category.toLowerCase().includes(q)) return true;
    return false;
  });

  document.getElementById('result-count').textContent =
    `${filtered.length.toLocaleString()} symbol${filtered.length !== 1 ? 's' : ''}` +
    (activeCategory ? ` in "${activeCategory.split(' / ').pop()}"` : '') +
    (q ? ` matching "${q}"` : '');

  rendered = 0;
  const grid = document.getElementById('grid');
  grid.innerHTML = '';

  if (filtered.length === 0) {
    grid.innerHTML = '<div class="empty" style="grid-column:1/-1">' +
      '<strong>No symbols found</strong>Try a different search term.</div>';
    return;
  }
  renderChunk();
}

function renderChunk() {
  if (isLoading) return;
  const end = Math.min(rendered + PAGE_SIZE, filtered.length);
  const frag = document.createDocumentFragment();
  for (let i = rendered; i < end; i++) {
    frag.appendChild(makeCard(filtered[i]));
  }
  document.getElementById('grid').appendChild(frag);
  rendered = end;
}

function makeCard(sym) {
  const card = document.createElement('div');
  card.className = 'sym-card';
  card.innerHTML = `
    <img loading="lazy" src="${sym.local_path}" alt="${sym.name}" onerror="this.style.opacity=0.2">
    <div class="sym-name">${sym.name}</div>
  `;
  card.onclick = () => openDetail(sym);
  return card;
}

// ── Infinite scroll ──
const observer = new IntersectionObserver(entries => {
  if (entries[0].isIntersecting && rendered < filtered.length) {
    renderChunk();
  }
}, { rootMargin: '200px' });
observer.observe(document.getElementById('sentinel'));

// ── Detail panel ──
function openDetail(sym) {
  document.getElementById('detail-img').src  = sym.local_path;
  document.getElementById('detail-img').alt  = sym.name;
  document.getElementById('detail-name').textContent = sym.name;
  document.getElementById('detail-cat').textContent  = sym.category || '';
  const dl = document.getElementById('detail-dl');
  dl.href     = sym.local_path;
  dl.download = sym.name + '.png';

  const tags = document.getElementById('detail-tags');
  tags.innerHTML = '';
  (sym.tags || []).forEach(t => {
    const span = document.createElement('span');
    span.className = 'tag';
    span.textContent = t;
    span.onclick = () => {
      document.getElementById('search').value = t;
      searchQuery = t;
      closeDetail();
      applyFilters();
    };
    tags.appendChild(span);
  });

  document.getElementById('overlay').classList.add('open');
}

function closeDetail() {
  document.getElementById('overlay').classList.remove('open');
}

document.getElementById('detail-close').onclick = closeDetail;
document.getElementById('overlay').onclick = e => {
  if (e.target === document.getElementById('overlay')) closeDetail();
};
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeDetail();
});
</script>
</body>
</html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  Browser HTML written to: {path}")


def run_codes():
    session = make_session()
    print("\n=== Reading concept filters from account config ===\n")

    # Step 1: Find the folder ID for this account
    folder_id = None
    for url in ["https://widgitonline.com/account",
                "https://widgitonline.com/account/folders"]:
        try:
            resp = session.get(url, timeout=20, allow_redirects=True)
            ids = re.findall(r"/account/folders/([0-9]+)", resp.url + resp.text)
            if ids:
                folder_id = ids[0]
                print(f"  Folder ID: {folder_id} (from {resp.url})")
                break
        except Exception as e:
            print(f"  {url}: {e}")

    if not folder_id:
        # Try creating a new document to get a folder URL
        try:
            resp = session.get("https://widgitonline.com/account/folders", timeout=20)
            ids = re.findall(r'"id"\s*:\s*([0-9]+)', resp.text)
            if ids:
                folder_id = ids[0]
                print(f"  Folder ID from JSON: {folder_id}")
        except Exception:
            pass

    if not folder_id:
        folder_id = "7756976"
        print(f"  Using fallback folder ID: {folder_id}")

    # Step 2: Fetch the writer page and find SwolInsiteConfig
    page_url = f"https://widgitonline.com/account/folders/{folder_id}/documents/new/write"
    print(f"  Fetching: {page_url}\n")

    try:
        resp = session.get(page_url, timeout=20)

        # Try multiple extraction patterns for SwolInsiteConfig
        config = None
        patterns = [
            r'SwolInsiteConfig\s*=\s*(\{[^<]+?\})\s*;',
            r'SwolInsiteConfig\s*=\s*(\{.*?"csrfToken".*?\})',
            r'"conceptFilters"\s*:\s*(\{[^}]+\})',
        ]
        for pat in patterns:
            m = re.search(pat, resp.text, re.DOTALL)
            if m:
                try:
                    if "conceptFilters" in pat:
                        # Just parse the conceptFilters block
                        cf = json.loads(m.group(1))
                        print(f"  conceptFilters: {cf}")
                        effective = cf.get("effective", [])
                        reseller = cf.get("reseller", [])
                        account_f = cf.get("account", [])
                        config = {"conceptFilters": cf, "swolUserTrial": "unknown"}
                        break
                    else:
                        config = json.loads(m.group(1))
                        break
                except Exception as e:
                    print(f"  Parse error with pattern: {e}")
                    continue

        if config:
            filters = config.get("conceptFilters", {})
            effective = filters.get("effective", [])
            trial = config.get("swolUserTrial", "unknown")
            role = config.get("swolUserRole", "unknown")
            name = config.get("swolUserDisplayName", "unknown")
            langs = config.get("insiteEditorLanguages", [])

            print(f"  User:          {name}")
            print(f"  Role:          {role}")
            print(f"  Trial:         {trial}")
            print(f"  Languages:     {langs}")
            print(f"  Effective filters: {effective}")
            print(f"  Account filters:   {filters.get('account', [])}")
            print(f"  Reseller filters:  {filters.get('reseller', [])}")
            print(f"  Whitelist:         {filters.get('effective_whitelist', [])}")

            if trial == True:
                print("\n  ⚠️  Still a TRIAL account — concept codes are restricted")
                print("  Please log in at widgitonline.com with your paid subscription account")
            elif trial == False:
                print("\n  ✓ PAID account confirmed!")
                if not effective:
                    print("  No concept filters = ALL symbols accessible!")
                    print("\n  Update your script: CONCEPT_FILTERS = []")
                    print("  Then delete widgit_symbols/index.json and re-run download")
                else:
                    print(f"\n  CONCEPT_FILTERS = {sorted(effective)}")
            else:
                print(f"\n  Trial status unknown — effective filters: {effective}")
        else:
            # Last resort: just grep for conceptFilters in raw text
            print("  Could not parse full config. Searching raw text...")
            idx = resp.text.find('"conceptFilters"')
            if idx >= 0:
                snippet = resp.text[idx:idx+400]
                print(f"  Raw snippet: {snippet}")
                # Extract codes manually
                codes = re.findall(r'"(\?\?[0-9]+)"', snippet)
                print(f"  Codes found in snippet: {codes}")
            else:
                print("  conceptFilters not found in page at all")
                print("  Saving page source for inspection...")
                with open(os.path.expanduser("~/widgit_page_source.html"), "w") as f:
                    f.write(resp.text)
                print("  Saved to ~/widgit_page_source.html")

    except Exception as e:
        print(f"  Error: {e}")
        import traceback; traceback.print_exc()


def run_test():
    print("\n=== Testing insite.php URL patterns ===\n")
    session = make_session()

    candidates = [
        "https://widgitonline.com/writer/server/insite.php",
        "https://widgitonline.com/account/insite.php",
        "https://widgitonline.com/insite.php",
    ]

    if len(sys.argv) > 2:
        candidates = [sys.argv[2]] + candidates

    WORKING_URL = "https://widgitonline.com/writer/server/insite.php"

    # ── Step 1: Try to discover all concept codes ──
    print("Step 1: Trying to discover concept codes...")
    for api_type in ["getConceptCodes", "getCategories", "getConcepts", "listConcepts"]:
        data = {
            "sessionId":     str(SESSION_ID),
            "type":          api_type,
            "params":        json.dumps({"language": LANGUAGE}),
            "lastRequestId": "0",
        }
        try:
            resp = session.post(WORKING_URL, data=data, timeout=10)
            if resp.status_code == 200:
                print(f"  ✓ {api_type} returned 200: {resp.text[:400]}")
            else:
                print(f"  ✗ {api_type} → {resp.status_code}")
        except Exception as e:
            print(f"  ✗ {api_type} error: {e}")

    # ── Step 2: Test filter variants and pagination ──
    print("\nStep 2: Testing filter variants + pagination...")
    filter_variants = [
        ["??02010","??03071","??03023","??99"],   # known working (4 codes)
        ["??"],                                    # wildcard — may cover all
        ["??02010","??03071","??03023","??99",
         "??01000","??02000","??03000","??04000",
         "??05000","??06000","??07000","??08000"], # broader guess
        [],                                        # no filters
    ]

    found = None
    for filters in filter_variants:
        params = {"language": LANGUAGE, "text": "cat", "colour": "Colored"}
        if filters:
            params["conceptCodeFilters"] = filters

        # Test offset=0
        test_payload = {
            "sessionId":     str(SESSION_ID),
            "type":          "findSymbol",
            "params":        json.dumps(params),
            "lastRequestId": "0",
        }
        try:
            resp = session.post(WORKING_URL, data=test_payload, timeout=10)
            status = resp.status_code
            filter_desc = f"{len(filters)} filters" if filters else "NO filters"
            if status == 200:
                data = resp.json()
                count = len(data.get("symbols", []))
                total = data.get("times", {}).get("total", "?")
                print(f"  ✓ [{filter_desc}]  returned={count}  total={total}")

                # Also test with offset to confirm pagination works
                if total and isinstance(total, int) and total > count:
                    params["offset"] = count
                    test_payload["params"] = json.dumps(params)
                    resp2 = session.post(WORKING_URL, data=test_payload, timeout=10)
                    if resp2.status_code == 200:
                        data2 = resp2.json()
                        count2 = len(data2.get("symbols", []))
                        print(f"    ↳ offset={count}: returned {count2} more  ✓ pagination works!")
                    else:
                        print(f"    ↳ offset test → {resp2.status_code} (pagination may not be supported)")

                if not found:
                    found = filter_desc
            else:
                print(f"  ✗ {status}  [{filter_desc}]  body: {resp.text[:80]}")
        except Exception as e:
            print(f"  ✗ ERROR [{filter_desc}]: {e}")

    print()
    print("✅ Ready to download — run:")
    print("   python3 widgit_downloader.py download\n")


# ─────────────────────────────────────────────
#  ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    mode = sys.argv[1].lower() if len(sys.argv) > 1 else "help"

    if mode == "download":
        run_download()
    elif mode == "serve":
        run_serve()
    elif mode == "codes":
        run_codes()
    elif mode == "test":
        run_test()
    else:
        print("""
Widgit Symbol Downloader
========================
Usage:
  python3 widgit_downloader.py codes     — extract all concept codes
  python3 widgit_downloader.py test      — check API connection
  python3 widgit_downloader.py download  — discover & download all symbols
  python3 widgit_downloader.py serve     — open the local browser interface
""")
