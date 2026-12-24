#!/usr/bin/env python3
"""rmsesh: live reading sessions on the reMarkable (reuses rmk.py from the remarkable skill).

During a session the in-scope documents are checked every minute. New pen strokes are grouped by
UNIT (one slide: a cell of a 4-up page, or a whole slide page; one section of a portrait document,
from the PDF's bookmarks; otherwise one page) and held until the unit is finished:
  - halmos:    a roughly filled small square near the unit's bottom right (sections: right side)
  - moved on:  the latest check shows fresh ink on a different unit
  - quiet:     no fresh ink on the unit for --quiet minutes (default 5)
Claude answers each finished unit on a local dashboard (http://127.0.0.1:8765/<name>/, this laptop
only). No READY FOR REVIEW is needed. The session ends after --idle minutes without new ink
(default 60). Each dashboard is a folder with a self-contained index.html that also opens from disk.

  start [DOC ...] [--name N] [--new] [--idle MIN] [--quiet MIN] [--include-existing]
        start or resume a session; continues the last dashboard (and its scope) unless --new or
        --name says otherwise
  scope add|rm DOC ... [--name N]   change a dashboard's documents (a running session follows)
  describe TEXT [--name N]          the dashboard's one-line description (shown by `list`)
  approve DOC                       record the user's approval of a document over the size limit

Safeties: at most max_docs documents per dashboard (default 5, never more than 10); only single
documents under the remote root (/Claude), no folders or wildcards; documents over max_pages pages
(200) or max_mb MB (100) need the user's approval (`approve`); the document last written on is
checked every minute, the others every slow_check_s seconds (300); a session ends after max_hours
hours (4) even with steady ink (`/rmsesh` resumes).
  wait  [--interval S]           poll until a unit is finished (exit 0, prints EVENT lines),
                                 idle (2) or stopped (3)
  add   --said TEXT --title TEXT --body FILE [--eid E] [--replace ID]
        put an answer on the dashboard (body is Markdown with $...$ / $$...$$ LaTeX and images)
  pending | stop | status | list | serve
DOC: a registry key such as myproject/my_deck (latest version), a remote
path (/Claude/...), or a unique substring of either.
"""
import argparse, datetime as dt, hashlib, html, importlib.util, json, os, re, shutil, socket, subprocess, sys, \
    tempfile, time, zipfile
from pathlib import Path

RMK_PATH = Path(__file__).resolve().parent.parent.parent / "remarkable" / "scripts" / "rmk.py"
if not RMK_PATH.exists():
    RMK_PATH = Path.home() / ".claude/skills/remarkable/scripts/rmk.py"
_spec = importlib.util.spec_from_file_location("rmk", RMK_PATH)
rmk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rmk)

DASH = rmk.RMK_HOME / "dashboards"
ACTIVE = rmk.RMK_HOME / "read_session.json"
PORT = int(rmk.CFG.get("read_session_port", 8765))
DPI = 150

# Safeties. Settable under "rmsesh" in ~/.config/rmk/config.json; HARD_MAX_DOCS is not.
LIM = {"max_docs": 5, "max_pages": 200, "max_mb": 100, "max_hours": 4, "slow_check_s": 300, "idle_min": 60, "refetch_s": 300,
       **rmk.CFG.get("rmsesh", {})}
HARD_MAX_DOCS = 10
SETTLE_S = 600   # re-download a document every check for this long after its cloud timestamp changes,
                 # and for this long after any download that brought new ink
MAX_DOCS = min(int(LIM["max_docs"]), HARD_MAX_DOCS)
APPROVED = rmk.CONFIG_DIR / "rmsesh_approved.json"   # large documents the user approved, by remote path


def now():
    return dt.datetime.now().astimezone()


def iso(t):
    return t.isoformat(timespec="seconds")


def ago_min(s, t):
    return (t - dt.datetime.fromisoformat(s)).total_seconds() / 60 if s else 1e9


def load(p, default):
    p = Path(p)
    return json.loads(p.read_text()) if p.exists() else default


def save(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str))
    tmp.replace(p)


def ddir(name):
    return DASH / name


def slug(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


# ───────────────────────── documents and strokes ─────────────────────────
def resolve_doc(spec):
    reg = rmk.load_registry()
    if spec.startswith("/"):
        for k, d in reg.items():
            for v in d["versions"]:
                if v["remote_path"] == spec:
                    return k, spec
        return spec.strip("/").replace("/", "__"), spec
    if spec in reg:
        return spec, reg[spec]["versions"][-1]["remote_path"]
    hits = sorted({(k, d["versions"][-1]["remote_path"]) for k, d in reg.items()
                   if spec.lower() in k.lower() or any(spec.lower() in v["remote_path"].lower() for v in d["versions"])})
    if len(hits) == 1:
        return hits[0]
    if not hits:
        sys.exit(f"no tracked document matches '{spec}' (see `rmk status`, or give the remote path)")
    sys.exit(f"'{spec}' matches several documents: " + ", ".join(k for k, _ in hits))


def checked_doc(spec):
    """resolve_doc plus the scope safeties: no wildcards, only under the remote root, documents only."""
    if any(ch in spec for ch in "*?[]"):
        sys.exit(f"'{spec}': wildcards are not allowed; name each document")
    key, remote = resolve_doc(spec)
    root = rmk.REMOTE_ROOT.rstrip("/") + "/"
    if not remote.startswith(root):
        sys.exit(f"'{remote}' is outside {root}: reading sessions only watch documents in that folder. "
                 f"Move it there on the tablet if Claude may read it.")
    r = rmk.rmapi("stat", remote, check=False)
    try:
        typ = json.loads(r.stdout).get("Type")
    except ValueError:
        sys.exit(f"cannot stat {remote}: {(r.stdout + r.stderr).strip()[:200]}")
    if typ != "DocumentType":
        sys.exit(f"'{remote}' is a folder, not a document: name the documents in it one by one")
    return key, remote


def size_check(remote, bdir, zip_bytes):
    """Refuse a document over the page or size limit unless the user approved it."""
    n = len(rmk._device_pages(bdir) or [])
    mb = zip_bytes / 1e6
    if n <= LIM["max_pages"] and mb <= LIM["max_mb"]:
        return
    ok = load(APPROVED, {}).get(remote)
    if ok:
        print(f"{remote}: {n} pages, {mb:.0f} MB, over the limit but approved on {ok['approved']}")
        return
    sys.exit(f"NEEDS_APPROVAL: {remote} has {n} pages ({mb:.0f} MB), over the limit of {LIM['max_pages']:g} "
             f"pages / {LIM['max_mb']:g} MB. Each change means downloading and comparing all of it every "
             f"check. Ask the user; only with their explicit yes, run `approve {remote}` and add it again.")


def cmd_approve(a):
    key, remote = checked_doc(a.doc)
    ap = load(APPROVED, {})
    ap[remote] = {"approved": iso(now()), "key": key}
    save(APPROVED, ap)
    print(f"approved {remote} for reading sessions despite its size")


def fetch_bundle(remote_path, into):
    """Download the raw bundle (.content, .pdf, .rm files) with `rmapi get`; return the extract dir."""
    into = Path(into)
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    r = rmk.rmapi("get", remote_path, cwd=into, check=False)
    zips = list(into.glob("*.zip")) + list(into.glob("*.rmdoc"))
    if r.returncode != 0 or not zips:
        raise rmk.PullError(f"get failed for {remote_path}: {(r.stdout + r.stderr).strip()[:300]}")
    bdir = into / "bundle"
    with zipfile.ZipFile(zips[0]) as z:
        z.extractall(bdir)
    (bdir / ".zip_bytes").write_text(str(zips[0].stat().st_size))
    return bdir


def stroke_sig(s):
    rgb, wid, op, pts = s
    h = hashlib.sha1(f"{rgb}|{wid:.2f}|{op:.2f}|".encode())
    h.update(";".join(f"{x:.1f},{y:.1f}" for x, y in pts).encode())
    return h.hexdigest()[:16]


def page_strokes(bdir):
    """{page_id: {"index": device page (1-based), "redir": original PDF page index or None,
                  "strokes": [(sig, stroke)]}}"""
    order = rmk._device_pages(bdir) or []
    out = {}
    for i, (pid, redir) in enumerate(order):
        rm = next(Path(bdir).glob(f"*/{pid}.rm"), None)
        got = rmk._rm_strokes(rm) if rm else None
        out[pid] = {"index": i + 1, "redir": redir,
                    "strokes": [(stroke_sig(s), s) for s in (got[1] if got else [])]}
    return out


_LAYOUT = r'''
import sys, json, re
from pypdf import PdfReader
r = PdfReader(sys.argv[1])
pages = [[float(p.mediabox.width), float(p.mediabox.height)] for p in r.pages]
cells = None
md = r.metadata or {}
if "/RmkCells" in md:
    cells = json.loads(md["/RmkCells"])
else:   # 4-up copies made before the metadata existed: read the cell frames nup4.py draws
    try:
        c = r.pages[0].get_contents().get_data().decode("latin-1")
        i = c.rfind("q 0.6 G 0.5 w")
        m = re.findall(r"([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) re S", c[i:]) if i >= 0 else []
        if len(m) >= 2:
            cells = [[float(v) for v in t] for t in m]
    except Exception:
        pass
outline = []
def walk(items):
    for it in items:
        if isinstance(it, list):
            walk(it); continue
        try:
            top = it.get("/Top")
            outline.append([r.get_destination_page_number(it), None if top is None else float(top), str(it.title)])
        except Exception:
            pass
try:
    walk(r.outline)
except Exception:
    pass
outline.sort(key=lambda o: (o[0], -(o[1] if o[1] is not None else 1e9)))
print(json.dumps({"pages": pages, "cells": cells, "outline": outline}))
'''


def pdf_layout(bdir):
    pdf = next(Path(bdir).glob("*.pdf"), None)
    if pdf is None:
        return {"pages": [], "cells": None, "outline": []}
    r = subprocess.run([rmk.PDF_PY, "-c", _LAYOUT, str(pdf)], capture_output=True, text=True)
    if r.returncode != 0:
        return {"pages": [], "cells": None, "outline": []}
    lay = json.loads(r.stdout)
    W, H = lay["pages"][0] if lay["pages"] else (0, 0)
    lay["mode"] = "cells" if lay["cells"] else ("page" if W >= H else ("sections" if lay["outline"] else "page"))
    return lay


def bbox(strokes):
    xs = [x for s in strokes for x, _ in s[3]]
    ys = [y for s in strokes for _, y in s[3]]
    w = max(s[1] for s in strokes) / 2
    return [min(xs) - w, min(ys) - w, max(xs) + w, max(ys) + w]


def unit_of(stroke, p, lay):
    """(uid, label, order, rect or None, halmos_zone) for a stroke. Coordinates are rmc units: a PDF
    page of W x H pt at x in [-W/2, W/2], y in [0, H] downwards."""
    b = bbox([stroke])
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    dev = p["index"]
    if p["redir"] is None or not lay["pages"]:
        return f"p{dev}", f"page {dev} (inserted)" if lay["pages"] else f"page {dev}", (dev, 0), None, "page"
    W, H = lay["pages"][min(p["redir"], len(lay["pages"]) - 1)]
    xp, yp = cx + W / 2, H - cy                       # PDF coordinates (y up)
    if lay["mode"] == "cells":
        cells = lay["cells"]

        def dist(c):
            x, y, w, h = c
            return max(x - xp, 0, xp - x - w) + max(y - yp, 0, yp - y - h)
        i = min(range(len(cells)), key=lambda k: dist(cells[k]))
        x, y, w, h = cells[i]
        slide = p["redir"] * len(cells) + i + 1
        rect = [x - W / 2, H - y - h, x + w - W / 2, H - y]
        pos = (["top left", "top right", "bottom left", "bottom right"][i] if len(cells) == 4 else f"cell {i + 1}")
        return f"p{dev}c{i + 1}", f"page {dev}, {pos} (PDF page {slide})", (dev, i), rect, "corner"
    if lay["mode"] == "sections":
        pg = p["redir"]
        k = -1
        for j, (opg, top, _) in enumerate(lay["outline"]):
            if opg < pg or (opg == pg and (top is None or top >= yp - 4)):
                k = j
        title = lay["outline"][k][2] if k >= 0 else "before the first section"
        return f"s{k + 1}", f"§ {title}", (k, 0), None, "right"
    return f"p{dev}", f"page {dev}", (dev, 0), [-W / 2, 0, W / 2, H], "corner"


def merged_label(labels):
    """'page 5, top left (PDF page 9)' + 'page 5, top right (PDF page 10)'
    -> 'page 5, top left + top right (PDF pages 9, 10)'."""
    ms = [re.match(r"(page \d+), (.+) \(PDF page (\d+)\)$", x) for x in labels]
    if all(ms) and len({m[1] for m in ms}) == 1:
        return f"{ms[0][1]}, {' + '.join(m[2] for m in ms)} (PDF pages {', '.join(m[3] for m in ms)})"
    return " + ".join(labels)


def clusters(strokes, gap):
    boxes = [bbox([s]) for s in strokes]
    parent = list(range(len(strokes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            if a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(strokes)):
        groups.setdefault(find(i), []).append(strokes[i])
    return list(groups.values())


def find_halmos(strokes, rect, zone, page_rect):
    """A small, roughly filled, roughly square blob near the unit's bottom right (or, for a section,
    on the right of the page). Returns its bbox or None."""
    import numpy as np
    from PIL import Image, ImageDraw
    for g in clusters(strokes, gap=1.5):
        x0, y0, x1, y1 = bbox(g)
        w, h = x1 - x0, y1 - y0
        if not (4 <= w <= 32 and 4 <= h <= 32 and 0.5 <= w / h <= 2):
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        R = rect or page_rect
        if R:
            rx0, ry0, rx1, ry1 = R
            if cx < rx0 + 0.6 * (rx1 - rx0):
                continue
            if zone == "corner" and cy < ry0 + 0.55 * (ry1 - ry0):
                continue
        sc = 6
        im = Image.new("L", (int(w * sc) + 2, int(h * sc) + 2), 0)
        dr = ImageDraw.Draw(im)
        for _, wid, _, pts in g:
            # draw at least 1.4 pt wide: a rough fill with a thin pen (median 0.67 pt) then reads as
            # filled, while an outline-only square or a letter keeps an empty middle
            dr.line([((a - x0) * sc, (b - y0) * sc) for a, b in pts], fill=255,
                    width=max(1, int(max(wid, 1.4) * sc)), joint="curve")
        m = np.asarray(im) > 0
        H_, W_ = m.shape
        inner = m[H_ // 4: 3 * H_ // 4, W_ // 4: 3 * W_ // 4]
        if m.mean() >= 0.45 and inner.mean() >= 0.55:
            return [round(v, 1) for v in (x0, y0, x1, y1)]
    return None


def render(bdir, p, new, old, out_page, out_crop, rect=None, margin=70.0):
    """Faded page (if it comes from the PDF) + older ink in pale grey + the new strokes in their
    colours. Writes the whole page, and a crop of the unit (or of the new strokes, with margin)."""
    from PIL import Image
    import numpy as np
    bg, W, H = None, None, None
    pdf = next(Path(bdir).glob("*.pdf"), None)
    if pdf is not None and p["redir"] is not None:
        with tempfile.TemporaryDirectory() as td:
            n = p["redir"] + 1
            subprocess.run(["pdftoppm", "-r", str(DPI), "-f", str(n), "-l", str(n), "-png", str(pdf),
                            f"{td}/p"], check=True, capture_output=True)
            bg = Image.open(sorted(Path(td).glob("p*.png"))[0]).convert("RGB")
            bg.load()
        W, H = bg.width * 72 / DPI, bg.height * 72 / DPI
    allb = [bbox(new)] + ([bbox(old)] if old else []) + ([[-W / 2, 0, W / 2, H]] if W else [])
    x0, y0 = min(b[0] for b in allb) - 10, min(b[1] for b in allb) - 10
    x1, y1 = max(b[2] for b in allb) + 10, max(b[3] for b in allb) + 10
    s = DPI / 72
    img = Image.new("RGB", (int((x1 - x0) * s) + 1, int((y1 - y0) * s) + 1), (236, 236, 236))
    if bg is not None:
        img.paste(Image.fromarray((np.asarray(bg) * 0.55 + 255 * 0.45).astype("uint8")),
                  (int((-W / 2 - x0) * s), int((0 - y0) * s)))
    img = rmk._draw_strokes(img, [((185, 185, 185), w, min(op, 0.5), pts) for _, w, op, pts in old], x0, y0, s)
    img = rmk._draw_strokes(img, new, x0, y0, s)
    img.save(out_page)
    b = bbox(new)
    if rect:
        m = 12
        b = [min(b[0], rect[0]) - m, min(b[1], rect[1]) - m, max(b[2], rect[2]) + m, max(b[3], rect[3]) + m]
    else:
        b = [b[0] - margin, b[1] - margin, b[2] + margin, b[3] + margin]
    img.crop((max(0, int((b[0] - x0) * s)), max(0, int((b[1] - y0) * s)),
              min(img.width, int((b[2] - x0) * s)), min(img.height, int((b[3] - y0) * s)))).save(out_crop)


# ───────────────────────────── dashboard ─────────────────────────────
_MATH = re.compile(r"(\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|(?<![\\$])\$(?!\s)[^$\n]+?(?<!\s)\$)", re.S)


def md_to_html(text, d):
    """Markdown -> HTML with LaTeX kept intact for MathJax; local images copied into the dashboard."""
    import markdown
    keep = []

    def stash(m):
        keep.append(m.group(0))
        return f"MATHTOKEN{len(keep) - 1}X"

    def img(m):
        alt, src = m.group(1), m.group(2)
        p = Path(os.path.expanduser(src))
        if p.exists():
            dst = d / "img" / f"{hashlib.sha1(p.read_bytes()).hexdigest()[:10]}{p.suffix}"
            dst.parent.mkdir(exist_ok=True)
            shutil.copy2(p, dst)
            src = f"img/{dst.name}"
        return f"![{alt}]({src})"

    text = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", img, text)
    # Python-Markdown needs a blank line before a list that follows a paragraph line
    text = re.sub(r"(?m)^((?![ \t]*(?:[-*+]|\d+\.)[ \t]).*\S.*)\n(?=[ \t]*(?:[-*+]|\d+\.)[ \t])", r"\1\n\n", text)
    body = markdown.markdown(_MATH.sub(stash, text), extensions=["tables", "fenced_code", "sane_lists"])
    return re.sub(r"MATHTOKEN(\d+)X", lambda m: html.escape(keep[int(m.group(1))], quote=False), body)


def write_status(name, **kw):
    d = ddir(name)
    st = load(d / "status.json", {})
    st.update(kw)
    st["updated"] = iso(now())
    save(d / "status.json", st)


def cloud_times(name, s):
    """{document: last time the reMarkable cloud's copy changed}, for the dashboard."""
    docs = load(ddir(name) / "meta.json", {}).get("docs", {})
    return {k.split("/")[-1]: docs.get(k, {}).get("cloud_mod") for k in s.get("docs", [])}


def build_html(name):
    d = ddir(name)
    meta = load(d / "meta.json", {})
    data = json.dumps({"name": name, "title": meta.get("title", name), "entries": load(d / "entries.json", []),
                       "changes": load(d / "changes.json", []),
                       "status": load(d / "status.json", {}), "sessions": meta.get("sessions", [])}
                      ).replace("</", "<\\/")
    page = (Path(__file__).parent / "dashboard.html").read_text()
    (d / "index.html").write_text(page.replace("__DATA__", data).replace("__TITLE__", html.escape(meta.get("title", name))))


# ───────────────────────────── server ─────────────────────────────
def port_open():
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def serve():
    if port_open():
        return
    DASH.mkdir(parents=True, exist_ok=True)
    log = open(rmk.RMK_HOME / "dashboard_server.log", "a")
    subprocess.Popen([sys.executable, "-m", "http.server", str(PORT), "--bind", "127.0.0.1",
                      "--directory", str(DASH)], stdout=log, stderr=log, start_new_session=True)
    for _ in range(20):
        if port_open():
            return
        time.sleep(0.2)


def url(name):
    return f"http://127.0.0.1:{PORT}/{name}/"


# ───────────────────────────── commands ─────────────────────────────
def scope_of(meta):
    return meta.get("scope", list(meta.get("docs", {})))


def add_doc(meta, key, remote, include_existing=False):
    """Add a document's state to a dashboard: what is already on its pages is the baseline."""
    st = meta["docs"].get(key)
    if st and st["remote_path"] == remote:
        print(f"{key}: continuing from the last check ({st.get('checked')}); ink added since then counts as new")
        return
    with tempfile.TemporaryDirectory() as td:
        bdir = fetch_bundle(remote, Path(td) / "b")
        size_check(remote, bdir, int((bdir / ".zip_bytes").read_text()))
        ps, lay = page_strokes(bdir), pdf_layout(bdir)
    base = {} if include_existing else {pid: [s for s, _ in p["strokes"]] for pid, p in ps.items()}
    meta["docs"][key] = {"remote_path": remote, "modified": None, "pages": base, "seen": dict(base),
                         "last_fresh": {}, "checked": iso(now()), "mode": lay["mode"]}
    n = sum(len(p["strokes"]) for p in ps.values())
    print(f"{key}: watching {remote}; units = {lay['mode']}"
          f"{' (' + str(len(lay['cells'])) + ' slides per page)' if lay['cells'] else ''}; {n} existing strokes"
          + (" will be answered too" if include_existing else " ignored"))


def pick_name(a_name):
    if a_name:
        return re.sub(r"[^A-Za-z0-9._-]+", "-", a_name).strip("-")
    s = load(ACTIVE, {})
    return s.get("dashboard") or load(DASH / "_last.json", {}).get("name")


def cmd_scope(a):
    name = pick_name(a.name)
    if not name or not (ddir(name) / "meta.json").exists():
        sys.exit("no such dashboard; see `list`")
    meta = load(ddir(name) / "meta.json", {})
    scope = scope_of(meta)
    for sp in a.docs:
        if a.op == "add":
            key, remote = checked_doc(sp)
            if key not in scope and len(scope) >= MAX_DOCS:
                sys.exit(f"the scope already has {len(scope)} document{'s' if len(scope) != 1 else ''}, the limit (max_docs {MAX_DOCS}, never "
                         f"more than {HARD_MAX_DOCS}): {', '.join(scope)}. Remove one with -rm first.")
            add_doc(meta, key, remote)
            if key not in scope:
                scope.append(key)
        else:
            hits = [k for k in scope if sp == k or sp.lower() in k.lower()
                    or sp.lower() in meta["docs"].get(k, {}).get("remote_path", "").lower()]
            if len(hits) != 1:
                sys.exit(f"'{sp}' matches {len(hits)} documents in the scope: {', '.join(hits) or '-'}")
            scope.remove(hits[0])
            print(f"{hits[0]}: removed from the scope (its state is kept, so re-adding continues where it was)")
    meta["scope"] = scope
    save(ddir(name) / "meta.json", meta)
    s = load(ACTIVE, {})
    if s.get("dashboard") == name and s.get("state") == "active":
        s["docs"] = scope
        save(ACTIVE, s)
        write_status(name, docs=scope)
        build_html(name)
        print("the running session follows the new scope from its next check")
    print(f"{name} scope: {', '.join(scope) or '(empty)'}")


def cmd_change(a):
    """Keep the session's running list of edits to make to the documents afterwards."""
    s = load(ACTIVE, {})
    name = pick_name(a.name)
    d = ddir(name)
    ch = load(d / "changes.json", [])
    if a.done or a.undo:
        for c in ch:
            if c["id"] in (a.done or []) + (a.undo or []):
                c["done"] = c["id"] in (a.done or [])
    elif a.rm:
        ch = [c for c in ch if c["id"] not in a.rm]
    elif a.text:
        ev = load(d / "pending" / f"{a.eid}.json", {}) or load(d / "done" / f"{a.eid}.json", {}) if a.eid else {}
        n = 1 + max([int(c["id"][1:]) for c in ch] or [0])
        for t in a.text:
            ch.append({"id": f"c{n}", "at": iso(now()), "doc": a.doc or ev.get("doc") or (s.get("docs") or [""])[0],
                       "where": a.where or ev.get("where"), "eid": a.eid, "text": t, "done": False})
            n += 1
    save(d / "changes.json", ch)
    build_html(name)
    for c in ch:
        print(f"{c['id']} [{'x' if c['done'] else ' '}] {(c['doc'] or '').split('/')[-1]} · {c['where'] or '-'}: {c['text']}")


def cmd_describe(a):
    name = pick_name(a.name)
    meta = load(ddir(name) / "meta.json", {})
    meta["description"] = " ".join(a.text)
    save(ddir(name) / "meta.json", meta)
    print(f"{name}: {meta['description']}")


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def kill_checker(pid):
    """End a running `wait` checker, checking first that the pid really is one (pids get reused)."""
    if not pid or int(pid) == os.getpid() or not pid_alive(pid):
        return False
    cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    if "rmsesh" not in cmd or " wait" not in cmd:
        return False
    try:
        os.kill(int(pid), 15)
        return True
    except OSError:
        return False


def cmd_start(a):
    last = load(DASH / "_last.json", {}).get("name")
    if a.name:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", a.name).strip("-")
    elif a.new or not last:
        name = f"read-{now():%Y%m%d-%H%M}"
    else:
        name = last
    d = ddir(name)
    fresh = not (d / "meta.json").exists()
    meta = load(d / "meta.json", {"title": a.name or name, "created": iso(now()), "docs": {}, "sessions": []})
    specs = a.docs or scope_of(meta)
    if not specs:
        sys.exit(f"dashboard '{name}' is new: name the documents to watch")
    if len(set(specs)) > MAX_DOCS:
        sys.exit(f"{len(set(specs))} documents is over the limit of {MAX_DOCS} per dashboard "
                 f"(max_docs, never more than {HARD_MAX_DOCS}); pick the ones you will read now")
    docs, newer = {}, set()
    reg = rmk.load_registry()
    for sp in specs:
        key, remote = (sp, meta["docs"][sp]["remote_path"]) if sp in meta["docs"] else checked_doc(sp)
        latest = reg.get(key, {}).get("versions", [{}])[-1].get("remote_path")
        if latest and latest != remote:
            # a newer version was sent since this dashboard last watched the document: follow it, and
            # answer the ink already on it (it was written while reading the new version)
            print(f"{key}: a newer version was sent; switching from {remote} to {latest}")
            remote = latest
            newer.add(key)
        docs[key] = remote
    for key, remote in docs.items():
        add_doc(meta, key, remote, a.include_existing or key in newer)
    meta["scope"] = list(docs)
    prev = load(ACTIVE, {})
    if prev.get("state") == "active" and prev.get("dashboard") == name and pid_alive(prev.get("wait_pid")):
        print(f"already running (checker pid {prev['wait_pid']}); dashboard: {url(name)}")
        save(d / "meta.json", meta)
        return
    kill_checker(prev.get("wait_pid"))   # a checker left over from a stopped or ended session
    t = now()
    if prev.get("state") == "active" and prev.get("dashboard") and prev["dashboard"] != name:
        _end(prev["dashboard"], f"replaced by a session on {name}")
    resumed = (prev.get("state") == "active" and prev.get("dashboard") == name
               and ago_min(prev.get("last_ink"), t) < prev.get("idle_min", a.idle))
    if meta["sessions"] and not meta["sessions"][-1].get("end") and not resumed:
        meta["sessions"][-1]["end"] = prev.get("last_ink") or iso(t)
        meta["sessions"][-1]["ended_because"] = "checker stopped (laptop restart or chat closed)"
    if not resumed:
        meta["sessions"].append({"start": iso(t), "end": None, "docs": list(docs), "idle_min": a.idle,
                                 "quiet_min": a.quiet})
    save(d / "meta.json", meta)
    last_ink = prev["last_ink"] if resumed else iso(t)
    save(ACTIVE, {"dashboard": name, "state": "active", "docs": list(docs), "idle_min": a.idle,
                  "quiet_min": a.quiet, "max_hours": a.max_hours,
                  "started": prev.get("started") if resumed else iso(t), "last_ink": last_ink,
                  "active_doc": prev.get("active_doc") if resumed else None})
    if resumed:
        print(f"resuming the open session (last ink {last_ink}; ends after {a.idle:g} idle min)")
    save(DASH / "_last.json", {"name": name})
    if fresh:
        save(d / "entries.json", [])
    write_status(name, state="active", docs=list(docs), idle_min=a.idle, last_ink=last_ink,
                 open_units=[], working=False, message="session resumed" if resumed else "session started")
    build_html(name)
    serve()
    print(f"dashboard: {url(name)}   (file: {d / 'index.html'})")


def _end(name, why):
    s = load(ACTIVE, {})
    if s.get("dashboard") == name:
        s["state"] = "ended"
        save(ACTIVE, s)
    meta = load(ddir(name) / "meta.json", {})
    if meta.get("sessions") and not meta["sessions"][-1].get("end"):
        meta["sessions"][-1]["end"] = iso(now())
        meta["sessions"][-1]["ended_because"] = why
        save(ddir(name) / "meta.json", meta)
    write_status(name, state="ended", message=why, open_units=[])
    build_html(name)


def poll_once(s, cache, force=False):
    """One check of the in-scope documents: the one last written on (or all, before any ink) every time,
    the others every slow_check_s. Returns (events, notes, open unit labels, fresh ink?)."""
    name = s["dashboard"]
    d = ddir(name)
    meta = load(d / "meta.json", {})
    t = now()
    notes, units, fresh = [], {}, set()
    for di, key in enumerate(s["docs"]):
        st = meta["docs"][key]
        for k in ("seen", "last_fresh"):
            st.setdefault(k, {})
        active = s.get("active_doc")
        due = (active is None or key == active or key not in cache
               or (t - cache[key].get("stat_at", t)).total_seconds() >= LIM["slow_check_s"] - 5)
        try:
            if not due:
                raise StopIteration
            mod = iso(rmk.remote_modified(st["remote_path"]))
            st["cloud_mod"] = mod
            # the tablet uploads in stages: the new ModifiedClient can appear before the new .rm files, so
            # keep re-downloading for SETTLE_S after a change instead of trusting the first download.
            # Ink can also arrive later with ModifiedClient unchanged, so new ink restarts the window.
            # And the ink files can arrive with no timestamp change at all, long after it: so also
            # re-download whenever the last download is older than refetch_s.
            if (key not in cache or cache[key]["mod"] != mod or ago_min(mod, t) * 60 < SETTLE_S
                    or ago_min(st.get("ink_at"), t) * 60 < SETTLE_S
                    or (t - cache[key]["fetched_at"]).total_seconds() >= LIM["refetch_s"] - 5):
                bdir = fetch_bundle(st["remote_path"], d / "work" / slug(key))
                cache[key] = {"mod": mod, "bdir": bdir, "ps": page_strokes(bdir), "lay": pdf_layout(bdir),
                              "fetched_at": t}
            cache[key]["stat_at"] = t
        except StopIteration:
            pass
        except rmk.PullError as e:
            notes.append(f"{key}: {'rate limited (429), backing off' if '429' in str(e) else str(e)[:140]}")
            if key not in cache:
                continue
        c = cache[key]
        for pid, p in c["ps"].items():
            processed = set(st["pages"].get(pid, []))
            seen = set(st["seen"].get(pid, list(processed)))
            pend = [(sig, stroke) for sig, stroke in p["strokes"] if sig not in processed]
            # a piece of writing can spill over a slide's edge: group nearby strokes first, then give
            # each group to the unit that holds most of its strokes
            groups = clusters([s_ for _, s_ in pend], gap=12) if pend else []
            sig_of = {id(s_): sig for sig, s_ in pend}
            for g in groups:
                votes = {}
                for s_ in g:
                    u = unit_of(s_, p, c["lay"])
                    votes.setdefault(u[0], [u, 0])[1] += 1
                uid, label, order, rect, zone = max(votes.values(), key=lambda v: v[1])[0]
                U = units.setdefault((key, uid), {"key": key, "uid": uid, "label": label, "order": (di,) + order,
                                                  "rect": rect, "zone": zone, "items": []})
                for s_ in g:
                    U["items"].append((pid, sig_of[id(s_)], s_))
                    if sig_of[id(s_)] not in seen:
                        fresh.add((key, uid))
                        st["ink_at"] = iso(t)
            st["seen"][pid] = [sig for sig, _ in p["strokes"]]
        st["checked"] = iso(t)
    for key, uid in fresh:
        meta["docs"][key]["last_fresh"][uid] = iso(t)
    latest = max(fresh, key=lambda k: units[k]["order"]) if fresh else None
    if latest:
        s["active_doc"] = latest[0]
    hal_of = {}
    for k, U in units.items():
        c = cache[k[0]]
        for pid in {pid for pid, _, _ in U["items"]}:
            p = c["ps"][pid]
            W, H = (c["lay"]["pages"][min(p["redir"], len(c["lay"]["pages"]) - 1)]
                    if p["redir"] is not None and c["lay"]["pages"] else (None, None))
            h = find_halmos([s_ for q, _, s_ in U["items"] if q == pid], U["rect"], U["zone"],
                            [-W / 2, 0, W / 2, H] if W else None)
            if h:
                hal_of[k] = h
                break
    # a ∎ closes everything written on its tablet page since the last answer, as one entry, so a note
    # that runs over several slides is answered once
    for hk in sorted(hal_of, key=lambda k: units[k]["order"]):
        if hk not in units:
            continue
        pages = {pid for pid, _, _ in units[hk]["items"]}
        group = sorted([k for k, U in units.items()
                        if k[0] == hk[0] and (k == hk or pages & {pid for pid, _, _ in U["items"]})],
                       key=lambda k: units[k]["order"])
        if len(group) < 2:
            continue
        Us = [units.pop(k) for k in group]
        rects = [U["rect"] for U in Us]
        merged = dict(Us[0], label=merged_label([U["label"] for U in Us]),
                      rect=None if None in rects else [min(r[0] for r in rects), min(r[1] for r in rects),
                                                       max(r[2] for r in rects), max(r[3] for r in rects)],
                      items=[it for U in Us for it in U["items"]], uids=[k[1] for k in group])
        units[group[0]] = merged
        hal_of[group[0]] = hal_of[hk]
    events, still_open = [], []
    for k, U in sorted(units.items(), key=lambda kv: kv[1]["order"]):
        key, uid = k
        st, c = meta["docs"][key], cache[key]
        why, hal = None, hal_of.get(k)
        if hal:
            why = "halmos"
        elif fresh and k not in fresh:
            why = "moved on"
        elif len(fresh) > 1 and k != latest:
            why = "moved on"
        elif ago_min(st["last_fresh"].get(uid), t) >= s.get("quiet_min", 5):
            why = "quiet"
        elif force:
            why = "session ending"
        if not why:
            still_open.append(U["label"])
            continue
        eid = f"e{t:%Y%m%d%H%M%S}_{len(events):02d}"
        (d / "img").mkdir(exist_ok=True)
        crops, pages = [], []
        sigs_unit = {sig for _, sig, _ in U["items"]}
        for n_, pid in enumerate(sorted({pid for pid, _, _ in U["items"]}, key=lambda q: c["ps"][q]["index"])):
            p = c["ps"][pid]
            new = [s_ for q, _, s_ in U["items"] if q == pid]
            old = [s_ for sig, s_ in p["strokes"] if sig not in sigs_unit]
            pg, cr = d / "img" / f"{eid}_p{n_}_page.png", d / "img" / f"{eid}_p{n_}_crop.png"
            render(c["bdir"], p, new, old, pg, cr, U["rect"])
            crops.append(str(cr))
            pages.append(str(pg))
        first = c["ps"][U["items"][0][0]]
        ev = {"eid": eid, "at": iso(t), "doc": key, "remote_path": st["remote_path"], "unit": uid,
              "where": U["label"], "device_page": first["index"],
              "pdf_page": None if first["redir"] is None else first["redir"] + 1, "closed_by": why,
              "halmos_bbox": hal, "strokes": len(U["items"]), "crops": crops, "page_pngs": pages}
        save(d / "pending" / f"{eid}.json", ev)
        events.append(ev)
        for pid, sig, _ in U["items"]:
            st["pages"].setdefault(pid, []).append(sig)
        for u_ in U.get("uids", [uid]):
            st["last_fresh"].pop(u_, None)
    save(d / "meta.json", meta)
    return events, notes, still_open, bool(fresh)


def cmd_wait(a):
    backoff, cache = 0, {}
    s = load(ACTIVE, {})
    if s.get("wait_pid") and s["wait_pid"] != os.getpid() and pid_alive(s["wait_pid"]):
        print(f"ALREADY_WAITING: checker pid {s['wait_pid']} is running for this session")
        sys.exit(4)
    s["wait_pid"] = os.getpid()
    save(ACTIVE, s)
    while True:
        s = load(ACTIVE, {})
        if s.get("state") != "active":
            print("STOPPED: no active session")
            sys.exit(3)
        if s.get("wait_pid") and s["wait_pid"] != os.getpid():
            print(f"STOPPED: another checker (pid {s['wait_pid']}) took over this session")
            sys.exit(3)
        name = s["dashboard"]
        t = now()
        too_long = ago_min(s.get("started") or iso(t), t) >= 60 * s.get("max_hours", LIM["max_hours"])
        idle_now = ago_min(s["last_ink"], t) >= s["idle_min"]
        events, notes, open_units, had_fresh = poll_once(s, cache, force=idle_now or too_long)
        if too_long:
            why = f"reached the {s.get('max_hours', LIM['max_hours']):g} h session limit; /rmsesh resumes"
            _end(name, why)
            for ev in events:
                print("EVENT " + json.dumps(ev))
            print(f"SESSION_ENDED: {why}")
            sys.exit(0 if events else 2)
        active_doc = s.get("active_doc")
        s = load(ACTIVE, {})
        if had_fresh:
            s["last_ink"] = iso(t)
            s["active_doc"] = active_doc
            save(ACTIVE, s)
        if events:
            write_status(name, last_check=iso(t), last_ink=s["last_ink"], state="active", open_units=open_units,
                         cloud=cloud_times(name, s),
                         working=True, message=f"answering {', '.join(e['where'] for e in events)}")
            build_html(name)
            for ev in events:
                print("EVENT " + json.dumps(ev))
            if idle_now and not had_fresh:
                _end(name, f"no new ink for {s['idle_min']:g} min")
                print("SESSION_ENDED after these events (idle)")
            sys.exit(0)
        if idle_now and not had_fresh:
            _end(name, f"no new ink for {s['idle_min']:g} min")
            print(f"IDLE: no new ink for {s['idle_min']:g} min; session ended")
            sys.exit(2)
        backoff = min(backoff + 120, 600) if any("429" in n for n in notes) else 0
        write_status(name, last_check=iso(t), last_ink=s["last_ink"], state="active", working=False,
                     cloud=cloud_times(name, s),
                     open_units=open_units, message="; ".join(notes) if notes else "watching",
                     next_check=iso(t + dt.timedelta(seconds=a.interval + backoff)),
                     active_doc=s.get("active_doc"))
        build_html(name)
        time.sleep(a.interval + backoff)


def cmd_add(a):
    s = load(ACTIVE, {})
    name = a.dashboard or s.get("dashboard") or load(DASH / "_last.json", {}).get("name")
    d = ddir(name)
    entries = load(d / "entries.json", [])
    ev = load(d / "pending" / f"{a.eid}.json", {}) if a.eid else {}
    if not ev and a.eid:
        ev = load(d / "done" / f"{a.eid}.json", {})
    crops = [f"img/{Path(c).name}" for c in ev.get("crops", [])]
    pages = [f"img/{Path(c).name}" for c in ev.get("page_pngs", [])]
    e = {"id": a.replace or ev.get("eid") or f"n{now():%Y%m%d%H%M%S}", "at": iso(now()), "ink_at": ev.get("at"),
         "doc": ev.get("doc"), "where": ev.get("where"), "closed_by": ev.get("closed_by"),
         "said": a.said, "title": a.title, "body": md_to_html(Path(a.body).read_text() if a.body else "", d),
         "crop": crops[0] if crops else None, "page_png": pages[0] if pages else None,
         "more_crops": crops[1:]}
    if a.replace:
        old = next((x for x in entries if x["id"] == a.replace), None)
        if old:
            for k in ("crop", "page_png", "ink_at", "doc", "where", "closed_by"):
                e[k] = e[k] or old.get(k)
            e["more_crops"] = (old.get("more_crops") or []) + ([old["crop"]] if crops and old.get("crop") else []) \
                + e["more_crops"]
        entries = [x for x in entries if x["id"] != a.replace]
    entries.insert(0, e)
    save(d / "entries.json", entries)
    if a.eid and (d / "pending" / f"{a.eid}.json").exists():
        (d / "done").mkdir(exist_ok=True)
        (d / "pending" / f"{a.eid}.json").replace(d / "done" / f"{a.eid}.json")
    left = len(list((d / "pending").glob("*.json"))) if (d / "pending").exists() else 0
    active = load(ACTIVE, {}).get("state") == "active" and load(ACTIVE, {}).get("dashboard") == name
    write_status(name, working=left > 0, message=f"{left} still being answered" if left else
                 ("watching" if active else "session ended"))
    build_html(name)
    print(f"added {e['id']} to {url(name)}")


def cmd_pending(a):
    name = load(ACTIVE, {}).get("dashboard") or load(DASH / "_last.json", {}).get("name")
    for f in sorted((ddir(name) / "pending").glob("*.json")):
        print("EVENT " + f.read_text().replace("\n", ""))


def cmd_stop(a):
    s = load(ACTIVE, {})
    if s.get("state") == "active":
        _end(s["dashboard"], "stopped by the user")
        killed = kill_checker(s.get("wait_pid"))
        print(f"stopped{' (checker ended)' if killed else ''}; dashboard kept at {url(s['dashboard'])}")
    else:
        print("no active session")


def cmd_status(a):
    s = load(ACTIVE, {})
    print(json.dumps(s, indent=1))
    if s.get("dashboard"):
        print(json.dumps(load(ddir(s["dashboard"]) / "status.json", {}), indent=1))
        print(url(s["dashboard"]))


def cmd_list(a):
    s = load(ACTIVE, {})
    for d in sorted(DASH.glob("*/meta.json"), key=os.path.getmtime, reverse=True):
        m, en = json.loads(d.read_text()), load(d.parent / "entries.json", [])
        ss = m.get("sessions", [])
        live = " [ACTIVE]" if s.get("dashboard") == d.parent.name and s.get("state") == "active" else ""
        last = ss[-1]["start"][:16].replace("T", " ") if ss else "-"
        desc = m.get("description") or ("; ".join(e["title"] for e in en[:2]) if en else "(no entries yet)")
        print(f"{d.parent.name}{live}  ·  {len(en)} entries, {len(ss)} sessions, last {last}")
        print(f"    docs: {', '.join(r.split('/')[-1] for r in scope_of(m)) or '(none)'}")
        print(f"    {desc}")


def cmd_serve(a):
    serve()
    print(f"serving {DASH} at http://127.0.0.1:{PORT}/ (this laptop only)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(required=True)
    c = sp.add_parser("start"); c.add_argument("docs", nargs="*"); c.add_argument("--name")
    c.add_argument("--new", action="store_true"); c.add_argument("--idle", type=float, default=float(LIM["idle_min"]))
    c.add_argument("--quiet", type=float, default=5); c.add_argument("--include-existing", action="store_true")
    c.add_argument("--max-hours", type=float, default=float(LIM["max_hours"]))
    c.set_defaults(f=cmd_start)
    c = sp.add_parser("wait"); c.add_argument("--interval", type=int, default=60); c.set_defaults(f=cmd_wait)
    c = sp.add_parser("scope"); c.add_argument("op", choices=["add", "rm"]); c.add_argument("docs", nargs="+")
    c.add_argument("--name"); c.set_defaults(f=cmd_scope)
    c = sp.add_parser("approve"); c.add_argument("doc"); c.set_defaults(f=cmd_approve)
    c = sp.add_parser("describe"); c.add_argument("text", nargs="+"); c.add_argument("--name")
    c.set_defaults(f=cmd_describe)
    c = sp.add_parser("change", help="add to / show the list of edits to make after the session")
    c.add_argument("text", nargs="*", help="one edit per argument; none = just list")
    c.add_argument("--where"); c.add_argument("--doc"); c.add_argument("--eid"); c.add_argument("--name")
    c.add_argument("--done", nargs="+"); c.add_argument("--undo", nargs="+"); c.add_argument("--rm", nargs="+")
    c.set_defaults(f=cmd_change)
    c = sp.add_parser("add"); c.add_argument("--said", required=True); c.add_argument("--title", required=True)
    c.add_argument("--body"); c.add_argument("--eid"); c.add_argument("--replace"); c.add_argument("--dashboard")
    c.set_defaults(f=cmd_add)
    for n, f in (("pending", cmd_pending), ("stop", cmd_stop), ("status", cmd_status), ("list", cmd_list),
                 ("serve", cmd_serve)):
        sp.add_parser(n).set_defaults(f=f)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
