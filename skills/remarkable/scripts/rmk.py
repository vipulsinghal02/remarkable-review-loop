#!/usr/bin/env python3
"""rmk: a review loop between Claude Code and a reMarkable tablet.

Claude sends PDFs to the tablet; the user reads and annotates them by hand and writes
READY FOR REVIEW at the top of page 1; Claude pulls the annotated copy, isolates the ink,
and answers it. Documents the user puts into a subfolder of the remote root on the tablet
are picked up too, and each new subfolder becomes a project.

Subcommands
  check  PDF [--tex T] [--allow-token TOK]... [--allow-figure NAME]... [--term-ok QUOTE] [--allow-left]
         Upload gate: configured policy plus optional local checks; renders every page for
         the visual review.
  attest PDF --note TEXT        record that every page image from `check` was looked at
  send   PDF --project P [--tex T] [--name NAME]
                                upload (needs a passing check and attest for this exact file)
  status [DOC]                  tracked documents and whether they changed on the tablet
  pull   DOC                    download with annotations, render pages, isolate the ink
  crop   DOC --page N --box x0 y0 x1 y1 --out PNG
  scan                          discover new tablet documents, pull changed ones, list candidates
  mark   DOC not_ready|reviewed|closed
  project-done PROJECT [--dir D] [--kb K]   record that a new project's scaffolding exists
  watch  on [--hours H | --always] | off | status [--quiet] | run

DOC is "<project>/<name>" as printed by `status`.
Configuration: $RMK_CONFIG (default ~/.config/rmk): config.json, policy.json, policy.md,
project_setup.md, checks_local.py, reviewer_habits.md. See config.example/ in the repo.
"""
import argparse, datetime as dt, glob, hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("RMK_CONFIG", HOME / ".config" / "rmk"))
CFG = json.loads((CONFIG_DIR / "config.json").read_text()) if (CONFIG_DIR / "config.json").exists() else {}
X = lambda p: os.path.expanduser(str(p))
RMK_HOME = Path(X(os.environ.get("RMK_HOME", CFG.get("rmk_home", HOME / ".local" / "share" / "rmk"))))
LATEX_CMD = os.environ.get("RMK_LATEX", CFG.get("latex_cmd", "tectonic"))
RMAPI = X(os.environ.get("RMAPI", CFG.get("rmapi", str(RMK_HOME / "bin" / "rmapi"))))
REMOTE_ROOT = "/" + CFG.get("remote_root", "/Claude").strip("/")
PY = X(CFG.get("python", sys.executable))
HOME_REPO = X(CFG.get("home_repo", str(HOME)))
POLICY = json.loads((CONFIG_DIR / "policy.json").read_text()) if (CONFIG_DIR / "policy.json").exists() else {}
SKILL_DIR = Path(__file__).resolve().parent.parent
REGISTRY = RMK_HOME / "registry.json"
PROJECTS = RMK_HOME / "projects.json"
CHECKS = RMK_HOME / "checks"
EPOCH = "1970-01-01T00:00:00+00:00"


# ───────────────────────────── helpers ─────────────────────────────
def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"command failed: {' '.join(map(str, cmd))}\n{r.stdout}\n{r.stderr}")
    return r


def _load(p, default):
    return json.loads(p.read_text()) if p.exists() else default


def _save(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2))
    tmp.replace(p)


def load_registry():
    return _load(REGISTRY, {})


def save_registry(reg):
    _save(REGISTRY, reg)


def split_version(stem):
    m = re.match(r"^(.*?)(?:[_-]v(\d+))$", stem)
    return (m.group(1), int(m.group(2))) if m else (stem, 1)


def rmapi(*args, cwd=None, check=True):
    if not Path(RMAPI).exists():
        sys.exit(f"rmapi not found at {RMAPI}; see the README, 'Setup'.")
    return run([RMAPI, *args], cwd=cwd, check=check)


def _plugin():
    p = CONFIG_DIR / "checks_local.py"
    if not p.exists():
        return None
    spec = importlib.util.spec_from_file_location("rmk_checks_local", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ───────────────────────────── upload gate ─────────────────────────────
def tex_closure(tex):
    """The .tex file plus everything it \\input/\\include/\\subfile-s."""
    out, todo = [], [Path(tex).resolve()]
    while todo:
        p = todo.pop()
        if p in out or not p.exists():
            continue
        out.append(p)
        for m in re.finditer(r"\\(?:input|include|subfile)\{([^}]+)\}", p.read_text(errors="ignore")):
            q = p.parent / m.group(1)
            todo.append(q if q.suffix == ".tex" else q.with_suffix(".tex"))
    return out


def cmd_check(a):
    pdf = Path(a.pdf).resolve()
    sha = sha256(pdf)
    blocking, warnings = [], []
    allow_tok, allow_fig = set(a.allow_token or []), set(a.allow_figure or [])
    plugin = _plugin()

    low = (str(pdf) + " " + (str(Path(a.tex).resolve()) if a.tex else "")).lower()
    for part in POLICY.get("blocked_path_parts", []):
        if part.lower() in low:
            blocking.append(f"blocked path part '{part}' (no override)")

    texts = {"pdf": run(["pdftotext", "-layout", str(pdf), "-"]).stdout,
             "pdf_raw": run(["pdftotext", "-raw", str(pdf), "-"]).stdout,
             "pdfinfo": run(["pdfinfo", str(pdf)]).stdout}
    tex_files = tex_closure(a.tex) if a.tex else []
    for p in tex_files:
        texts[str(p)] = p.read_text(errors="ignore").replace(r"\_", "_")

    def apply(findings):
        for f in findings or []:
            if f["level"] == "warn":
                warnings.append(f["msg"])
            elif f["level"] == "block_token":
                if f.get("token") not in allow_tok:
                    blocking.append(f["msg"] + " (override with --allow-token only if it is plainly harmless)")
            else:
                blocking.append(f["msg"] + " (no override)")

    for src, t in texts.items():
        for term in POLICY.get("blocked_terms", []):
            if re.search(term, t, re.I) and not a.term_ok:
                blocking.append(f"blocked term /{term}/ in {src} "
                                f"(override only with --term-ok \"<the user's quoted approval>\")")
        for term in POLICY.get("warn_terms", []):
            if re.search(term, t, re.I):
                warnings.append(f"/{term}/ appears in {src}: look at that page")
        for cw in POLICY.get("count_warn", []):
            n = len(set(re.findall(cw["regex"], t)))
            if n > cw["max"]:
                warnings.append(f"{n} {cw['label']} in {src} (policy: at most {cw['max']})")
        if plugin and hasattr(plugin, "check_text"):
            apply(plugin.check_text(t, src))

    fig_re = POLICY.get("blocked_figure_regex")
    for p in tex_files:
        s = p.read_text(errors="ignore")
        if plugin and hasattr(plugin, "check_tex"):
            apply(plugin.check_tex(str(p), s))
        if fig_re:
            for m in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", s):
                if re.search(fig_re, m.group(1), re.I) and m.group(1) not in allow_fig:
                    blocking.append(f"figure name matches the blocked-figure pattern: {m.group(1)} "
                                    f"(override with --allow-figure only after looking at it)")

    det = run(["pdfdetach", "-list", str(pdf)], check=False).stdout
    if re.search(r"^\d+ embedded files", det) and not det.startswith("0 embedded"):
        blocking.append(f"PDF has embedded files: {det.strip()} (no override)")

    outdir = CHECKS / sha[:16]
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir(parents=True)
    run(["pdftoppm", "-r", "45", "-png", str(pdf), str(outdir / "p")])
    raster_pages = sorted({int(l.split()[0]) for l in
                           run(["pdfimages", "-list", str(pdf)]).stdout.splitlines()[2:] if l.strip()})
    for pg in raster_pages:
        run(["pdftoppm", "-r", "110", "-png", "-f", str(pg), "-l", str(pg), str(pdf), str(outdir / "raster")])
    if not a.tex:
        warnings.append("no --tex given: source-level checks skipped")

    # structure: every stream (page content, image, font) must be an indirect object. A stream
    # written inline, e.g. inside a page's /Contents array, is invalid PDF: poppler still draws
    # it, so the page images below look fine, but the reMarkable renders the page blank.
    r = subprocess.run([PDF_PY, "-c", _STRUCT_SCRIPT, str(pdf)], capture_output=True, text=True)
    if r.returncode != 0:
        warnings.append(f"structure check could not run (needs pypdf in {PDF_PY}): {r.stderr[-300:].strip()}")
    elif r.stdout.strip():
        blocking.append("inline (direct) streams, which the reMarkable renders as blank pages: "
                        + r.stdout.strip() + " (no override; store every stream as an indirect object)")

    # toolbar: the reMarkable toolbar covers the left edge of the screen, so the left
    # `toolbar_clear` fraction of every page (default 7.5%, the `rmk pad --left` default) must be
    # empty. Pixels are read from the 45 dpi page images; anything darker than near-white counts.
    import numpy as np
    from PIL import Image
    clear = float(CFG.get("toolbar_clear", 0.075))
    covered = []
    for img in sorted(outdir.glob("p-*.png")):
        A = np.asarray(Image.open(img).convert("L"))
        strip = A[:, : max(1, int(A.shape[1] * (clear - 0.005)))]
        if (strip < 245).any():
            covered.append(int(img.stem.split("-")[-1]))
    if covered:
        msg = (f"content in the left {clear:.1%} of the page, under the tablet's toolbar, on pages "
               f"{_ranges(covered)}; leave that strip empty (`rmk pad`, or a left margin)")
        if a.allow_left:
            warnings.append(msg + " (allowed by --allow-left)")
        else:
            blocking.append(msg + " (override with --allow-left only if the user asked for it)")

    # page shape: a page not shaped like the screen shows with grey bands the user can write in but
    # that are not part of the PDF, and the toolbar covers its left edge (see `rmk pad`)
    m = re.search(r"Page size:\s+([\d.]+) x ([\d.]+) pts", run(["pdfinfo", str(pdf)]).stdout)
    if m:
        W, H = map(float, m.groups())
        scr = float(CFG.get("screen_aspect", 4 / 3))
        want = scr if W >= H else 1 / scr
        if abs((W / H) / want - 1) > 0.03:
            warnings.append(f"page {W:.0f} x {H:.0f} pt is not shaped like the screen "
                            f"({'4:3' if W >= H else '3:4'}); send a copy made with `rmk pad` instead")
    rep = {"pdf": str(pdf), "sha256": sha, "tex": a.tex and str(Path(a.tex).resolve()),
           "checked_at": now(), "blocking": blocking, "warnings": warnings,
           "raster_pages": raster_pages, "page_images": sorted(map(str, outdir.glob("*.png"))),
           "term_ok": a.term_ok, "allow_token": sorted(allow_tok), "allow_figure": sorted(allow_fig),
           "passed": not blocking, "visual_review": None}
    _save(CHECKS / f"{sha}.json", rep)
    print(f"sha256 {sha}")
    for b in blocking:
        print("BLOCK  ", b)
    for w in warnings:
        print("WARN   ", w)
    print(f"pages with raster images (look closely): {raster_pages or 'none'}")
    print(f"page images for the visual review: {outdir}/ ({len(rep['page_images'])} files)")
    print("RESULT ", "PASS (now look at every page image, then attest)" if not blocking else "BLOCKED")
    sys.exit(0 if not blocking else 1)


def check_report(pdf):
    sha = sha256(pdf)
    f = CHECKS / f"{sha}.json"
    return _load(f, None), f, sha


def cmd_attest(a):
    rep, f, _ = check_report(a.pdf)
    if not rep or not rep["passed"]:
        sys.exit("no passing check for this exact file; run `check` first")
    rep["visual_review"] = {"at": now(), "note": a.note}
    _save(f, rep)
    print("visual review recorded")


# ───────────────────────────── send, status ─────────────────────────────
def mark_project(name, **kw):
    pr = _load(PROJECTS, {})
    pr.setdefault(name, {}).update(kw)
    _save(PROJECTS, pr)


def cmd_send(a):
    pdf = Path(a.pdf).resolve()
    rep, _, sha = check_report(pdf)
    if not rep or not rep["passed"]:
        sys.exit("REFUSED: no passing `check` for this exact file (sha256 changed or never checked)")
    if not rep.get("visual_review"):
        sys.exit("REFUSED: no `attest` recorded; look at every page image first")
    stem = a.name or pdf.stem
    base, ver = split_version(stem)
    key = f"{a.project}/{base}"
    remote_dir = f"{REMOTE_ROOT}/{a.project}"
    rmapi("mkdir", REMOTE_ROOT, check=False)
    rmapi("mkdir", remote_dir, check=False)
    vdir = RMK_HOME / "docs" / a.project / base / f"v{ver}"
    vdir.mkdir(parents=True, exist_ok=True)
    local = vdir / f"{stem}.pdf"
    if local.resolve() != pdf:
        shutil.copy2(pdf, local)
    rmapi("put", str(local), remote_dir)
    reg = load_registry()
    d = reg.setdefault(key, {"project": a.project, "base": base, "remote_dir": remote_dir,
                             "origin": "claude", "versions": []})
    d["versions"].append({"v": ver, "remote_path": f"{remote_dir}/{stem}", "local_pdf": str(local),
                          "source_pdf": str(pdf), "source_tex": rep.get("tex") or a.tex,
                          "sha256": sha, "uploaded_at": now(), "pulls": []})
    save_registry(reg)
    pr = _load(PROJECTS, {})
    if a.project not in pr:  # projects started from this side need no scaffolding from the watcher
        mark_project(a.project, set_up=True, set_up_at=now(), origin="claude")
    print(f"uploaded {stem} -> {remote_dir}  (registered as {key}, v{ver})")


def remote_modified(remote_path):
    r = rmapi("stat", remote_path, check=False)
    if r.returncode != 0:
        raise PullError(f"stat failed for {remote_path}: {(r.stdout + r.stderr).strip()[:300]}")
    return dt.datetime.fromisoformat(json.loads(r.stdout)["ModifiedClient"].replace("Z", "+00:00"))


def cmd_status(a):
    reg = load_registry()
    for key, d in reg.items():
        if a.doc and key != a.doc:
            continue
        v = d["versions"][-1]
        last_pull = v["pulls"][-1]["at"] if v["pulls"] else None
        try:
            mod = remote_modified(v["remote_path"])
        except PullError as e:
            print(f"{key}  v{v['v']}  {e}")
            continue
        ref = dt.datetime.fromisoformat(last_pull or v["uploaded_at"])
        changed = ("CHANGED since " + ("last pull" if last_pull else "upload")) if mod > ref else "unchanged"
        state = (v["pulls"][-1].get("state") if v["pulls"] else None) or "-"
        print(f"{key}  v{v['v']}  [{d.get('origin', 'claude')}]  remote modified {mod.astimezone():%Y-%m-%d %H:%M}  "
              f"last pull {last_pull or 'never'}  state {state}  -> {changed}{'  (closed)' if d.get('closed') else ''}")


# ───────────────────────────── pull + ink isolation ─────────────────────────────
class PullError(Exception):
    pass


def _render(pdf, outprefix, dpi):
    run(["pdftoppm", "-r", str(dpi), "-png", str(pdf), str(outprefix)])
    return sorted(glob.glob(f"{outprefix}-*.png"), key=lambda s: int(re.findall(r"-(\d+)\.png$", s)[0]))


def _ink_img(o, an, tol=45):
    """Pixels of `an` (PIL RGB) that are not explained by `o` (PIL RGB) within a 5 px neighbourhood."""
    import numpy as np
    from PIL import ImageFilter
    if an.size != o.size:
        an = an.resize(o.size)
    lo = np.asarray(o.filter(ImageFilter.MinFilter(5)), dtype=int)
    hi = np.asarray(o.filter(ImageFilter.MaxFilter(5)), dtype=int)
    A = np.asarray(an, dtype=int)
    mask = ((A < lo - tol) | (A > hi + tol)).any(axis=2)
    return mask, A, np.asarray(o, dtype=int)


def _boxes(mask, pad=12):
    from scipy import ndimage
    lab, _ = ndimage.label(ndimage.binary_dilation(mask, iterations=15))
    out = []
    for sl in ndimage.find_objects(lab):
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        if mask[y0:y1, x0:x1].sum() >= 25:
            out.append([max(0, x0 - pad), max(0, y0 - pad), x1 + pad, y1 + pad])
    return out


def _content_kept(orig_png, ann_png):
    """Fraction of the original page's printed content still present on the device page.
    Ink only adds to a page, so the matching original keeps ~1; a blank inserted page ~0."""
    import numpy as np
    from PIL import Image
    o = Image.open(orig_png).convert("RGB")
    an = Image.open(ann_png).convert("RGB")
    if an.size != o.size:
        an = an.resize(o.size)
    O = np.asarray(o, dtype=int)
    bg = np.median(O.reshape(-1, 3), axis=0)
    content = (np.abs(O - bg) > 40).any(axis=2)
    if content.sum() == 0:
        return 1.0
    A = np.asarray(an, dtype=int)
    best = None
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            d = np.abs(np.roll(A, (dy, dx), axis=(0, 1)) - O).max(axis=2)
            best = d if best is None else np.minimum(best, d)
    return float((best[content] <= 45).mean())


RMC = X(os.environ.get("RMC", CFG.get("rmc", str(RMK_HOME / "rmc_venv" / "bin" / "rmc"))))


def _device_pages(bundle_dir):
    """[(page_id, original_page_index or None)] in device order, from the bundle's .content."""
    content = next(Path(bundle_dir).glob("*.content"), None)
    if not content:
        return None
    c = json.loads(content.read_text())
    pages = [p for p in c.get("cPages", {}).get("pages", []) if not p.get("deleted")]
    pages.sort(key=lambda p: p.get("idx", {}).get("value", ""))
    return [(p["id"], p.get("redir", {}).get("value")) for p in pages]


def _rm_strokes(rm_file):
    """Strokes of a v6 .rm page, read through rmc's SVG output, as (viewBox, [(rgb, width, opacity, pts)]).
    rmc's units are PDF points: a PDF page of W x H pt sits at x in [-W/2, W/2], y in [0, H]
    (checked 2026-12-14 against geta's rendering of a 4:3 Beamer page, to within a pixel).
    Returns None if rmc is missing or the page cannot be read."""
    if not Path(RMC).exists():
        return None
    r = subprocess.run([RMC, "-t", "svg", str(rm_file)], capture_output=True, text=True)
    m = re.search(r'viewBox="([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)"', r.stdout)
    if r.returncode != 0 or not m:
        return None
    strokes = []
    for st, pts in re.findall(r'<polyline style="([^"]*)"[^>]*points="([^"]*)"', r.stdout):
        col = re.search(r"stroke:rgb\((\d+), ?(\d+), ?(\d+)\)", st)
        wid = re.search(r"stroke-width:([\d.]+)", st)
        op = re.search(r"opacity:([\d.]+)", st)
        xy = [(float(a), float(b)) for a, b in (q.split(",") for q in pts.split())]
        if len(xy) < 2:
            continue
        strokes.append((tuple(int(v) for v in col.groups()) if col else (0, 0, 0),
                        float(wid.group(1)) if wid else 1.0,
                        float(op.group(1)) if op else 1.0, xy))
    return tuple(map(float, m.groups())), strokes


def _draw_strokes(img, strokes, x0, y0, scale):
    """Draw strokes (rmc units) onto a PIL RGB image whose pixel (0, 0) is the point (x0, y0)."""
    import numpy as np
    from PIL import Image, ImageDraw
    for rgb, wid, op, pts in strokes:
        xy = [((a - x0) * scale, (b - y0) * scale) for a, b in pts]
        lw = max(1, int(round(wid * scale)))
        if op < 1:  # highlighter: blend onto the page
            layer = Image.new("RGB", img.size, "white")
            ImageDraw.Draw(layer).line(xy, fill=rgb, width=lw, joint="curve")
            darker = Image.fromarray(np.minimum(np.asarray(img), np.asarray(layer)))
            img = Image.blend(img, darker, op)
        else:
            ImageDraw.Draw(img).line(xy, fill=rgb, width=lw, joint="curve")
    return img


def _render_rm(rm_file, out_png, scale=2.0):
    """Draw a v6 .rm page with rmc (SVG out) + Pillow. Unlike geta, nothing outside the original
    page area is clipped. Returns False if rmc is missing or the page cannot be drawn."""
    from PIL import Image
    got = _rm_strokes(rm_file)
    if not got:
        return False
    (x0, y0, w, h), strokes = got
    img = Image.new("RGB", (max(1, int(w * scale)), max(1, int(h * scale))), "white")
    _draw_strokes(img, strokes, x0, y0, scale).save(out_png)
    return True


def _outside_ink(rm_file, ink_png, out_png, dpi=100, tol=2.0, margin=10.0):
    """For a page of the PDF: geta draws only the ink on the page, so find the strokes outside it
    (in the grey bands around the page, or beyond). If there are any, draw `ink_png` (the faded page
    with its ink, at `dpi`) on a canvas large enough to hold every stroke, with all strokes on top.
    Returns {"n_outside", "png", "offset_px", "boxes"} or None (no rmc or no strokes)."""
    import numpy as np
    from PIL import Image, ImageDraw
    got = _rm_strokes(rm_file)
    if not got or not got[1]:
        return None
    _, strokes = got
    page = Image.open(ink_png).convert("RGB")
    W, H = page.width * 72 / dpi, page.height * 72 / dpi
    out = [s for s in strokes
           if any(x < -W / 2 - tol or x > W / 2 + tol or y < -tol or y > H + tol for x, y in s[3])]
    if not out:
        return {"n_outside": 0}
    pts = np.array([q for s in strokes for q in s[3]])
    X0 = min(-W / 2, pts[:, 0].min()) - margin
    Y0 = min(0.0, pts[:, 1].min()) - margin
    X1 = max(W / 2, pts[:, 0].max()) + margin
    Y1 = max(H, pts[:, 1].max()) + margin
    sc = dpi / 72
    canvas = Image.new("RGB", (int((X1 - X0) * sc) + 1, int((Y1 - Y0) * sc) + 1), "white")
    off = (int(round((-W / 2 - X0) * sc)), int(round((0 - Y0) * sc)))
    canvas.paste(page, off)
    ImageDraw.Draw(canvas).rectangle([off[0] - 1, off[1] - 1, off[0] + page.width, off[1] + page.height],
                                     outline=(150, 150, 150))
    canvas = _draw_strokes(canvas, strokes, X0, Y0, sc)
    canvas.save(out_png)
    # boxes around the outside strokes, in the canvas's pixels (for `rmk crop`)
    mimg = _draw_strokes(Image.new("RGB", canvas.size, "white"), out, X0, Y0, sc)
    mask = (np.asarray(mimg.convert("L")) < 200)
    return {"n_outside": len(out), "png": str(out_png), "offset_px": list(off), "boxes": _boxes(mask)}


def _rmc_pages(pdir, n_ann):
    """{device page number: {"rm": path to its .rm file or None, "redir": original page index or None,
    "png": drawing of the page from the .rm file (inserted pages and notebooks only)}}."""
    zips = list((pdir / "dl").glob("*.zip")) + list((pdir / "dl").glob("*.rmdoc"))
    if not zips or not Path(RMC).exists():
        return {}
    bdir = pdir / "bundle"
    with zipfile.ZipFile(zips[0]) as z:
        z.extractall(bdir)
    order = _device_pages(bdir)
    if not order or len(order) != n_ann:
        return {}
    out = {}
    for i, (pid, redir) in enumerate(order):
        rm = next(bdir.glob(f"*/{pid}.rm"), None)
        e = {"rm": rm, "redir": redir, "png": None}
        if redir is None and rm is not None:
            png = pdir / f"rm_p{i+1:02d}.png"
            if _render_rm(rm, png):
                e["png"] = str(png)
        out[i + 1] = e
    return out


RM_PT = 72 / 226  # rmc's units are points: device pixels (226 dpi on the reMarkable 2) x 72/226


def _stroke_hash(s):
    rgb, wid, op, pts = s
    key = f"{rgb}{wid:.2f}{op:.2f}" + ";".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _pull_notebook(reg, key, v, pdir, verbose=False):
    """Pull a notebook (a document started on the tablet, with no PDF behind it).

    geta cannot draw notebooks whose bundle has no .pagedata file (newer firmware: a formatVersion 2
    .content that keeps each page's template inside cPages); it fails with "archive does not contain
    a unique pagedata file". So download the raw bundle with `get` and draw every page from its .rm
    file with rmc. Each page is drawn over its whole ink extent, the nominal page plus any ink beyond
    it: notebook pages grow downward as the user writes, and ink can sit left or right of the nominal
    page, so nothing is clipped and there is no "outside the page". Template lines are not drawn.

    READY check by strokes, not pixels (the drawn width changes when ink extends sideways): the
    strokes that reach into the top 30% of page 1's nominal height are hashed, and ready_ink is true
    when one of them is new since the last pull, or on the first pull when there are any."""
    import numpy as np
    from PIL import Image
    if not Path(RMC).exists():
        shutil.rmtree(pdir, ignore_errors=True)
        raise PullError(f"{key} is a notebook: pulling it needs rmc, not found at {RMC}; see the README, 'Setup'")
    shutil.rmtree(pdir / "dl", ignore_errors=True)  # drop anything a failed geta left behind
    (pdir / "dl").mkdir(parents=True)
    r = rmapi("get", v["remote_path"], cwd=pdir / "dl", check=False)
    zips = list((pdir / "dl").glob("*.zip")) + list((pdir / "dl").glob("*.rmdoc"))
    if r.returncode != 0 or not zips:
        shutil.rmtree(pdir, ignore_errors=True)
        raise PullError(f"get failed for {key}:\n{(r.stdout + r.stderr).strip()}")
    bdir = pdir / "bundle"
    with zipfile.ZipFile(zips[0]) as z:
        z.extractall(bdir)
    content = next(bdir.glob("*.content"), None)
    c = json.loads(content.read_text()) if content else {}
    if c.get("fileType") != "notebook":
        shutil.rmtree(pdir, ignore_errors=True)
        raise PullError(f"{key}: not a notebook (fileType {c.get('fileType')!r})")
    order = _device_pages(bdir)
    if not order:
        shutil.rmtree(pdir, ignore_errors=True)
        raise PullError(f"{key}: the notebook's .content lists no pages")
    page_w = c.get("customZoomPageWidth") or 1404
    page_h = (c.get("customZoomPageHeight") or 1872) * RM_PT
    nominal = (-page_w * RM_PT / 2, 0.0, page_w * RM_PT, page_h)

    dpi, pdf_dpi = 100, 200
    pages, hires, top = [], [], []
    for i, (pid, _) in enumerate(order):
        rm = next(bdir.glob(f"*/{pid}.rm"), None)  # a page never written on has no .rm file
        got = _rm_strokes(rm) if rm else None
        if rm and got is None:
            shutil.rmtree(pdir, ignore_errors=True)
            raise PullError(f"{key}: rmc could not read device page {i+1} ({rm.name})")
        (x0, y0, w, h), strokes = got or (nominal, [])

        def draw(px_per_pt):
            img = Image.new("RGB", (max(1, int(w * px_per_pt) + 1), max(1, int(h * px_per_pt) + 1)), "white")
            return _draw_strokes(img, strokes, x0, y0, px_per_pt)

        img = draw(dpi / 72)
        png = pdir / f"ann-{i+1}.png"
        img.save(png)
        hires.append(draw(pdf_dpi / 72))
        mask = np.asarray(img.convert("L")) < 200
        pages.append({"ann_page": i + 1, "orig_page": None, "inserted": False, "notebook": True,
                      "ink_px": int(mask.sum()), "boxes": _boxes(mask),
                      "annotated_png": str(png), "ink_png": str(png), "rm_png": str(png)})
        if i == 0:
            band = 0.3 * page_h
            top = sorted({_stroke_hash(s) for s in strokes if min(y for _, y in s[3]) < band})
            img.crop((0, 0, img.width, max(1, min(img.height, int((band - y0) * dpi / 72))))) \
               .save(pdir / "ready_check.png")
    ann_pdf = pdir / "annotated.pdf"
    hires[0].save(ann_pdf, save_all=True, append_images=hires[1:], resolution=pdf_dpi)

    prev = _load(Path(v["pulls"][-1]["dir"]) / "pull.json", {}) if v["pulls"] else {}
    ready_ink = bool(set(top) - set(prev.get("top_strokes") or []))

    inked = [p for p in pages if p["ink_px"] > 40]
    summary = {"at": now(), "dir": str(pdir), "annotated_pdf": str(ann_pdf), "notebook": True,
               "ready_check_png": str(pdir / "ready_check.png"), "ready_ink": ready_ink,
               "top_strokes": top, "n_orig_pages": 0, "n_ann_pages": len(pages), "pages": pages,
               "pages_with_ink": [p["ann_page"] for p in inked]}
    _save(pdir / "pull.json", summary)
    reg[key]["file_type"] = "notebook"
    v["pulls"].append({"at": summary["at"], "dir": str(pdir), "ready_ink": ready_ink,
                       "state": None, "attempts": 0})
    save_registry(reg)
    if verbose:
        print(f"pulled notebook into {pdir} (drawn from the .rm files with rmc)")
        print(f"READY check image: {pdir/'ready_check.png'}")
        print(f"pages on device: {len(pages)}; annotated PDF ({pdf_dpi} dpi): {ann_pdf}")
        print(f"new ink in the top of page 1 (possible READY FOR REVIEW): {'yes' if ready_ink else 'no'}")
        for p in inked:
            print(f"  device p{p['ann_page']:>2}: notebook page, {len(p['boxes'])} ink regions -> {p['ink_png']}")
    return summary


def cmd_pull(a):
    reg = load_registry()
    if a.doc not in reg:
        sys.exit(f"unknown doc {a.doc}; see `status`")
    try:
        do_pull(reg, a.doc, verbose=True)
    except PullError as e:
        sys.exit(str(e))


def do_pull(reg, key, verbose=False):
    from PIL import Image
    v = reg[key]["versions"][-1]
    vdir = Path(v["local_pdf"]).parent if v.get("local_pdf") else Path(v["local_dir"])
    pdir = vdir / f"pull_{dt.datetime.now():%Y%m%d_%H%M%S}"
    (pdir / "dl").mkdir(parents=True)
    if reg[key].get("file_type") == "notebook":
        return _pull_notebook(reg, key, v, pdir, verbose)
    r = rmapi("geta", v["remote_path"], cwd=pdir / "dl", check=False)
    if r.returncode != 0:
        msg = r.stdout + r.stderr
        if "pagedata" in msg:  # geta cannot read newer notebook bundles; maybe this is one
            try:
                return _pull_notebook(reg, key, v, pdir, verbose)
            except PullError as e:
                msg += f"\n(fallback for notebooks: {e})"
        shutil.rmtree(pdir, ignore_errors=True)
        if "no pages" in msg or "PageCount is 0" in msg:
            raise PullError(f"{key}: not opened on the tablet yet (the cloud copy has no page list until "
                            f"the device opens and syncs it)")
        raise PullError(f"geta failed for {key}:\n{msg}")
    # geta also leaves the raw bundle <name>.zip (.content, .metadata, .pdf, .rm ink files) in dl/
    pdfs = sorted((pdir / "dl").glob("*.pdf"), key=os.path.getmtime)
    if not pdfs:
        raise PullError(f"geta produced no PDF in {pdir/'dl'}")
    ann_pdf = pdir / "annotated.pdf"
    shutil.move(str(pdfs[-1]), ann_pdf)

    dpi = 100
    orig = _render(v["local_pdf"], pdir / "orig", dpi) if v.get("local_pdf") else []
    ann = _render(ann_pdf, pdir / "ann", dpi)
    # device page i maps to the next original page if it keeps that page's content,
    # otherwise it is a page the user inserted (scratch work); notebooks have no original
    j, pages = 0, []
    for i, ap in enumerate(ann):
        best = None
        for jj in range(j, min(j + 3, len(orig))):
            k = _content_kept(orig[jj], ap)
            if best is None or k > best[1]:
                best = (jj, k)
        if best and best[1] >= 0.6:
            j = best[0]
            mask, A, O = _ink_img(Image.open(orig[j]).convert("RGB"), Image.open(ap).convert("RGB"))
            ctx = (O * 0.18 + 255 * 0.82).astype("uint8")
            ctx[mask] = A[mask].astype("uint8")
            ink_png = pdir / f"ink_p{i+1:02d}.png"
            Image.fromarray(ctx).save(ink_png)
            pages.append({"ann_page": i + 1, "orig_page": j + 1, "inserted": False,
                          "ink_px": int(mask.sum()), "boxes": _boxes(mask),
                          "annotated_png": ap, "ink_png": str(ink_png)})
            j += 1
        else:
            pages.append({"ann_page": i + 1, "orig_page": None, "inserted": True,
                          "annotated_png": ap, "ink_png": ap, "boxes": [], "ink_px": None})

    # geta clips ink outside the original page area. Inserted pages and notebook pages are drawn
    # from the raw .rm files with rmc; on pages of the PDF, ink outside the page (in the grey bands
    # the tablet shows around a page of another shape) is drawn onto a larger canvas around the page.
    rmc = _rmc_pages(pdir, len(ann))
    for p in pages:
        e = rmc.get(p["ann_page"])
        if not e:
            continue
        if p["inserted"]:
            if e["png"]:
                p["ink_png"] = p["rm_png"] = e["png"]
        elif e["rm"] is not None:
            res = _outside_ink(e["rm"], p["ink_png"], pdir / f"inkfull_p{p['ann_page']:02d}.png", dpi)
            if res and res["n_outside"]:
                ox, oy = res["offset_px"]
                p["ink_outside_page"] = res["n_outside"]
                p["ink_png"] = p["crop_png"] = res["png"]
                p["page_offset_px"] = res["offset_px"]
                p["boxes"] = [[b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy] for b in p["boxes"]] + res["boxes"]

    # READY pre-check without Claude: has the top 30% of device page 1 changed since the last pull
    # (or, on the first pull, since the original page 1 / a blank page)?
    p1 = Image.open(ann[0]).convert("RGB")
    top = (0, 0, p1.width, int(p1.height * 0.3))
    p1.crop(top).save(pdir / "ready_check.png")
    prev = Path(v["pulls"][-1]["dir"]) / "ann-1.png" if v["pulls"] else None
    if prev and prev.exists():
        ref = Image.open(prev).convert("RGB")
    elif orig:
        ref = Image.open(orig[0]).convert("RGB")
    else:
        ref = Image.new("RGB", p1.size, "white")
    m, _, _ = _ink_img(ref.resize(p1.size).crop(top), p1.crop(top))
    ready_ink = bool(m.sum() > 60)

    inked = [p for p in pages if p["inserted"] or (p["ink_px"] or 0) > 40 or p.get("ink_outside_page")]
    summary = {"at": now(), "dir": str(pdir), "annotated_pdf": str(ann_pdf),
               "ready_check_png": str(pdir / "ready_check.png"), "ready_ink": ready_ink,
               "n_orig_pages": len(orig), "n_ann_pages": len(ann), "pages": pages,
               "pages_with_ink": [p["ann_page"] for p in inked]}
    _save(pdir / "pull.json", summary)
    v["pulls"].append({"at": summary["at"], "dir": str(pdir), "ready_ink": ready_ink,
                       "state": None, "attempts": 0})
    save_registry(reg)
    if not verbose:
        return summary
    print(f"pulled into {pdir}")
    print(f"READY check image: {pdir/'ready_check.png'}")
    print(f"pages: original {len(orig)}, on device {len(ann)}; "
          f"inserted pages: {[p['ann_page'] for p in pages if p['inserted']] or 'none'}")
    print(f"top of page 1 changed (possible READY FOR REVIEW): {'yes' if ready_ink else 'no'}")
    for p in inked:
        what = "inserted page" if p["inserted"] else f"orig p{p['orig_page']}, {len(p['boxes'])} ink regions"
        if p.get("ink_outside_page"):
            what += f", {p['ink_outside_page']} strokes outside the page (drawn around it)"
        print(f"  device p{p['ann_page']:>2}: {what} -> {p['ink_png']}")
    return summary


PDF_PY = X(os.environ.get("RMK_PDF_PY", CFG.get("pdf_python", str(RMK_HOME / "rmc_venv" / "bin" / "python"))))

_STRUCT_SCRIPT = r"""
import sys
from pypdf import PdfReader
from pypdf.generic import IndirectObject, DictionaryObject, ArrayObject, StreamObject
r = PdfReader(sys.argv[1])
seen, bad = set(), {}
def walk(o, pg):
    if isinstance(o, IndirectObject):
        if o.idnum in seen:
            return
        seen.add(o.idnum)
        o = o.get_object()
        if isinstance(o, StreamObject):          # indirect stream: fine; look inside its dict
            for k, v in o.items():
                walk(v, pg)
            return
    if isinstance(o, DictionaryObject):
        items = [(k, v) for k, v in o.items() if k != "/Parent"]
    elif isinstance(o, ArrayObject):
        items = list(enumerate(o))
    else:
        return
    for k, v in items:
        if isinstance(v, StreamObject):           # a stream that is not behind a reference
            bad.setdefault(pg, 0)
            bad[pg] += 1
        walk(v, pg)
for i, p in enumerate(r.pages, 1):
    walk(p, i)
if bad:
    print(f"{sum(bad.values())} on {len(bad)} pages (first: page {min(bad)})")
"""


def _ranges(nums):
    out, nums = [], sorted(nums)
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ", ".join(out)


_PAD_SCRIPT = r"""
import sys
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import ArrayObject, FloatObject, NameObject, RectangleObject
src, out, left, aspect = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
w = PdfWriter(clone_from=src)
for page in w.pages:
    x0, y0, x1, y1 = map(float, page.cropbox)
    W, H = x1 - x0, y1 - y0
    a = aspect if W >= H else 1 / aspect  # slides: landscape screen; documents: portrait screen
    L = W * left
    CW = W + L
    CH = max(H, CW / a)
    CW = max(CW, CH * a)
    tx, ty = L - x0, (CH - H) / 2 - y0
    page.add_transformation(Transformation().translate(tx, ty))
    for annot in page.get("/Annots") or []:
        o = annot.get_object()
        if "/Rect" in o:
            r = [float(v) for v in o["/Rect"]]
            o[NameObject("/Rect")] = ArrayObject([FloatObject(r[0] + tx), FloatObject(r[1] + ty),
                                                  FloatObject(r[2] + tx), FloatObject(r[3] + ty)])
    box = RectangleObject([0, 0, CW, CH])
    page.mediabox = box
    page.cropbox = box
    for k in ("/TrimBox", "/BleedBox", "/ArtBox"):
        if k in page:
            del page[k]
w.write(out)
print(f"{CW:.1f} x {CH:.1f} pt; each page {W:.1f} x {H:.1f} pt, unscaled, {L:.1f} pt in from the left, "
      f"{(CH - H) / 2:.1f} pt above and below")
"""


def cmd_pad(a):
    """Tablet copy of a PDF: each page's content unscaled on a page of the screen's shape (4:3 for a
    landscape page such as a slide, 3:4 for a portrait page such as a memo), with room on the left
    for the toolbar, so the page fills the screen and every stroke
    the user writes is on the page. The page boxes are enlarged and the content shifted (pypdf, in
    the rmc venv); nothing is re-typeset, and text and links are kept."""
    src = Path(a.pdf).resolve()
    out = Path(a.out).resolve() if a.out else src.with_name(src.stem + "_tablet.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    aspect = float(CFG.get("screen_aspect", 4 / 3))
    r = subprocess.run([PDF_PY, "-c", _PAD_SCRIPT, str(src), str(out), str(a.left), str(aspect)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"pad failed (needs pypdf in {PDF_PY}):\n{r.stderr[-2000:]}")
    print(f"{out}: {r.stdout.strip()}")


def cmd_crop(a):
    from PIL import Image
    v = load_registry()[a.doc]["versions"][-1]
    pull = _load(Path(v["pulls"][-1]["dir"]) / "pull.json", None)
    pg = next(p for p in pull["pages"] if p["ann_page"] == a.page)
    Image.open(pg.get("crop_png") or pg["annotated_png"]).crop(tuple(a.box)).save(a.out)
    print(a.out)


# ───────────────────────────── discovery of tablet documents ─────────────────────────────
def _slug(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_") or "doc"


def discover(log=print):
    """Register documents the user put into a subfolder of the remote root on the tablet."""
    r = rmapi("find", REMOTE_ROOT, check=False)
    if r.returncode != 0:
        raise PullError(f"find {REMOTE_ROOT} failed: {(r.stdout + r.stderr).strip()[:300]}")
    reg = load_registry()
    known = {ver["remote_path"] for d in reg.values() for ver in d["versions"]}
    root = REMOTE_ROOT.strip("/")
    new = []
    for line in r.stdout.splitlines():
        m = re.match(r"^\[f\]\s+(.*)$", line.strip())
        if not m:
            continue
        path = "/" + m.group(1).strip().lstrip("/")
        if path in known:
            continue
        rel = path[len(root) + 2:].split("/")
        if len(rel) < 2:
            continue  # documents directly in the root are ignored: a project needs a subfolder
        project, name = rel[0], rel[-1]
        key = f"{project}/{_slug(name)}"
        while key in reg:
            key += "_"
        vdir = RMK_HOME / "docs" / project / key.split("/", 1)[1] / "v1"
        bdir = vdir / "bundle"
        bdir.mkdir(parents=True, exist_ok=True)
        g = rmapi("get", path, cwd=bdir, check=False)
        zips = list(bdir.glob("*.zip")) + list(bdir.glob("*.rmdoc"))
        local_pdf, ftype = None, "unknown"
        if g.returncode == 0 and zips:
            with zipfile.ZipFile(zips[0]) as z:
                content = next((n for n in z.namelist() if n.endswith(".content")), None)
                if content:
                    ftype = json.loads(z.read(content)).get("fileType", "unknown")
                pdfn = next((n for n in z.namelist() if n.endswith(".pdf") and "/" not in n), None)
                if pdfn and ftype == "pdf":
                    local_pdf = vdir / f"{_slug(name)}.pdf"
                    local_pdf.write_bytes(z.read(pdfn))
        reg[key] = {"project": project, "base": key.split("/", 1)[1], "remote_dir": f"{REMOTE_ROOT}/{project}",
                    "origin": "tablet", "file_type": ftype,
                    "versions": [{"v": 1, "remote_path": path, "local_pdf": local_pdf and str(local_pdf),
                                  "local_dir": str(vdir), "source_pdf": None, "source_tex": None,
                                  "sha256": None, "uploaded_at": EPOCH, "registered_at": now(), "pulls": []}]}
        save_registry(reg)
        known.add(path)
        new.append(key)
        log(f"discovered {path} ({ftype}) -> {key}")
    return new


# ───────────────────────────── scan, mark, projects ─────────────────────────────
MAX_ATTEMPTS = 2  # headless review attempts per pull before waiting for the user


def scan(log=print):
    """Discover new tablet documents, pull every tracked document changed since its last pull or
    upload, and return those whose newest pull changed the top of page 1 and is not yet handled."""
    errors = []
    try:
        discover(log)
    except PullError as e:
        errors.append(str(e))
    reg = load_registry()
    projects = _load(PROJECTS, {})
    cands = []
    for key in list(reg):
        d = reg[key]
        if d.get("closed"):
            continue
        v = d["versions"][-1]
        last = v["pulls"][-1] if v["pulls"] else None
        try:
            mod = remote_modified(v["remote_path"])
            if mod > dt.datetime.fromisoformat(last["at"] if last else v["uploaded_at"]):
                log(f"{key} v{v['v']}: changed on the tablet, pulling")
                do_pull(reg, key)
                reg = load_registry()
                v = reg[key]["versions"][-1]
                last = v["pulls"][-1]
        except PullError as e:
            (log if "not opened" in str(e) else errors.append)(str(e))
            continue
        if last and last.get("ready_ink") and last.get("state") is None \
                and last.get("attempts", 0) < MAX_ATTEMPTS:
            cands.append({"doc": key, "project": d["project"], "origin": d.get("origin", "claude"),
                          "file_type": d.get("file_type", "pdf"), "version": v["v"],
                          "pull_dir": last["dir"], "source_tex": v.get("source_tex"),
                          "new_project": not projects.get(d["project"], {}).get("set_up", False)})
    return cands, errors


def cmd_scan(a):
    cands, errors = scan()
    for e in errors:
        print("ERROR", e)
    print(json.dumps(cands, indent=2) if cands else "no document is waiting for review")


def cmd_mark(a):
    reg = load_registry()
    d = reg[a.doc]
    if a.state == "closed":
        d["closed"] = True
    else:
        pulls = d["versions"][-1]["pulls"]
        if not pulls:
            sys.exit("no pull to mark")
        pulls[-1]["state"] = a.state
        pulls[-1]["state_at"] = now()
    save_registry(reg)
    print(f"{a.doc}: {a.state}")


def cmd_project_done(a):
    mark_project(a.project, set_up=True, set_up_at=now(), origin="tablet", dir=a.dir, kb=a.kb)
    print(f"project {a.project} recorded as set up")


# ───────────────────────────── watcher (cron) ─────────────────────────────
WATCH = RMK_HOME / "watch.json"
HEARTBEAT = RMK_HOME / "watch_heartbeat.json"
WATCH_LOG = RMK_HOME / "watch.log"
REVIEW_LOG = RMK_HOME / "watch_reviews.md"
CRON_TAG = "# remarkable watcher (remarkable-review-loop)"
HL = CFG.get("headless", {})


def _cron_line():
    env = f"RMK_CONFIG={CONFIG_DIR} " if os.environ.get("RMK_CONFIG") else ""
    # cron's PATH is only /usr/bin:/bin; poppler (pdftoppm, pdfinfo) usually lives in Homebrew's bin.
    dirs = [str(Path(shutil.which(t)).parent) for t in ("pdftoppm", "pdfinfo") if shutil.which(t)]
    dirs += [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    path = ":".join(dict.fromkeys(dirs))
    return f"*/30 * * * * PATH={path} {env}{PY} {Path(__file__).resolve()} watch run >> {WATCH_LOG} 2>&1"


def _crontab():
    r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def _set_cron(install):
    lines = [l for l in _crontab().splitlines() if "remarkable watcher" not in l and "rmk.py watch run" not in l]
    if install:
        lines += [CRON_TAG, _cron_line()]
    subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, check=True)


def cmd_watch(a):
    if a.action == "on":
        if a.always:
            cfg = {"mode": "always", "set_at": now()}
        else:
            until = dt.datetime.now().astimezone() + dt.timedelta(hours=a.hours)
            cfg = {"mode": "until", "until": until.isoformat(timespec="seconds"), "set_at": now()}
        _save(WATCH, cfg)
        _set_cron(True)
        print(f"watcher on: {cfg['mode']}" + (f" until {cfg['until']}" if cfg["mode"] == "until" else "")
              + "; checks every 30 min")
    elif a.action == "off":
        _save(WATCH, {"mode": "off", "set_at": now()})
        _set_cron(False)
        print("watcher off; cron line removed")
    elif a.action == "status":
        problems = watch_status(lambda s: None if a.quiet else print(s))
        if a.quiet and problems:
            print("reMarkable watcher problem(s) detected at session start; see the remarkable-watch "
                  "skill's health table and tell the user:")
            for p in problems:
                print("PROBLEM " + p)
    elif a.action == "run":
        watch_run()


def watch_status(out):
    cfg = _load(WATCH, {"mode": "off"})
    cron_ok = "rmk.py watch run" in _crontab()
    hb = _load(HEARTBEAT, None)
    out("mode: " + cfg["mode"] + (f" until {cfg['until']}" if cfg["mode"] == "until" else ""))
    out(f"cron line installed: {'yes' if cron_ok else 'NO'}")
    problems = []
    if cfg["mode"] != "off":
        if not cron_ok:
            problems.append("mode is on but the cron line is missing: run `watch on` again to reinstall")
        if hb:
            age = (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(hb["at"])).total_seconds() / 60
            out(f"last run: {hb['at']} ({age:.0f} min ago), outcome: {hb['outcome']}")
            if age > 65:
                problems.append(f"no run for {age:.0f} min (expected every 30): cron not running or the "
                                f"machine was off; check {WATCH_LOG}")
            if hb.get("errors"):
                problems.append("last run had errors: " + " | ".join(hb["errors"])[:500])
                if "status 429" in " ".join(hb["errors"]):
                    problems.append("the reMarkable cloud is rate-limiting requests (HTTP 429); this clears "
                                    "by itself, so wait for the next run")
                elif any(w in " ".join(hb["errors"]).lower() for w in ("auth", "token", "401", "unauthor")):
                    problems.append("the reMarkable token looks expired: the user must re-pair (run rmapi "
                                    "and enter a new one-time code)")
            if re.search(r"exit (?!0\b)-?\d+", hb.get("outcome", "")):
                problems.append(f"the last headless review failed ({hb['outcome']}); see "
                                f"{RMK_HOME / 'watch_claude_last.txt'}")
        else:
            out("last run: never")
    stuck = stuck_docs()
    if stuck:
        problems.append(f"marked READY but the unattended review gave up after {MAX_ATTEMPTS} attempts, so "
                        f"they wait for you: {', '.join(stuck)}. Run /remarkable-check, or "
                        f"`rmk mark <doc> not_ready|reviewed` to clear one")
    for p in problems:
        out("PROBLEM " + p)
    if not problems:
        out("healthy" if cfg["mode"] != "off" else "watcher is off")
    return problems


def _heartbeat(outcome, errors=(), extra=None):
    _save(HEARTBEAT, {"at": now(), "outcome": outcome, "errors": list(errors), **(extra or {})})


def watch_run():
    import fcntl
    cfg = _load(WATCH, {"mode": "off"})
    print(f"--- {now()} watch run (mode {cfg['mode']})")
    if cfg["mode"] == "off":
        _set_cron(False)
        return _heartbeat("off")
    if cfg["mode"] == "until" and dt.datetime.now().astimezone() > dt.datetime.fromisoformat(cfg["until"]):
        _save(WATCH, {"mode": "off", "set_at": now(), "expired": cfg["until"]})
        _set_cron(False)
        print("watch window ended; watcher switched off")
        return _heartbeat("window ended, switched off")
    RMK_HOME.mkdir(parents=True, exist_ok=True)
    lock = open(RMK_HOME / "watch.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("previous run still going; skipping")
        return _heartbeat("skipped: previous run still going")
    try:
        cands, errors = scan()
    except Exception as e:  # never let the cron job die silently
        return _heartbeat("scan crashed", [repr(e)])
    for e in errors:
        print("ERROR", e)
    if not cands:
        return _heartbeat("nothing ready", errors)
    reg = load_registry()
    for c in cands:  # count the attempt before launching, so a crashing review cannot loop forever
        reg[c["doc"]]["versions"][-1]["pulls"][-1]["attempts"] += 1
    save_registry(reg)
    print(f"launching a headless review for {[c['doc'] for c in cands]}")
    try:
        rc, tail = run_headless_review(cands)
    except OSError as e:
        # claude never started (missing home_repo, missing claude binary, ...): this is a setup
        # problem, not a failed review, so give the attempts back and retry on the next run.
        reg = load_registry()
        for c in cands:
            reg[c["doc"]]["versions"][-1]["pulls"][-1]["attempts"] -= 1
        save_registry(reg)
        print(f"could not start the headless review: {e!r}")
        return _heartbeat("review launch failed (attempts not counted)", [*errors, repr(e)],
                          {"waiting": [c["doc"] for c in cands]})
    except Exception as e:  # never let the cron job die without a heartbeat
        return _heartbeat("review crashed", [*errors, repr(e)], {"reviewed": [c["doc"] for c in cands]})
    _heartbeat(f"review launched for {len(cands)} document(s), exit {rc}", errors,
               {"reviewed": [c["doc"] for c in cands], "claude_tail": tail})


def stuck_docs():
    """Documents marked READY whose headless review attempts are used up: they wait for the user."""
    out = []
    for key, d in load_registry().items():
        pulls = d["versions"][-1]["pulls"] if d.get("versions") else []
        last = pulls[-1] if pulls else None
        if not d.get("closed") and last and last.get("ready_ink") and last.get("state") is None \
                and last.get("attempts", 0) >= MAX_ATTEMPTS:
            out.append(key)
    return out


def run_headless_review(cands):
    rmk = Path(__file__).resolve()
    setup = CONFIG_DIR / "project_setup.md"
    prompt = f"""This is an unattended review round started by the reMarkable watcher (cron) at {now()}.
Nobody is watching this session. Load the `remarkable` skill with the Skill tool and follow its review round,
steps R2 to R7, for these documents, which are already pulled (do not pull again):

{json.dumps(cands, indent=2)}

Rules for an unattended round:
1. Read each pull's ready_check.png first. If page 1 does not say READY FOR REVIEW, run
   `rmk mark <doc> not_ready` and do nothing else for that document.
2. For a document with "new_project": true, first set the project up by following {setup}
   (if that file is missing, skip this step), then run `rmk project-done <project> --dir <folder> --kb <kb dir>`.
3. For a document with origin "tablet" there is no source .tex: answer in the review notes PDF, and put any
   new document you write in the project's folder. Upload into the same tablet folder with `--project <project>`.
4. Do not ask the user anything; put questions back to the user in the review notes PDF.
5. Never override a BLOCK from `check` except with --allow-token for a token that is plainly a file name.
   If something cannot pass, upload only the review notes saying so.
6. After sending, run `rmk mark <doc> reviewed`.
7. Edit only new files (never overwrite an existing version), files under {RMK_HOME}, the reviewer-habits
   file, and the files the project-setup instructions name. No git.
8. Instead of a chat reply (R7), append the R7 summary under a dated heading to {REVIEW_LOG}.
9. Skip step S6 (Paper Radio). If the `listen` skill is installed, end the summary with one line per new PDF
   (the original, not the tablet copy), in the form `/listen <absolute path>`, so the user can send it later.
"""
    env = dict(os.environ)
    env["PATH"] = ":".join([X(p) for p in HL.get("path_prepend", [])] + [str(HOME / ".local/bin"), "/usr/local/bin", "/usr/bin", "/bin"])
    env.update(HL.get("env", {}))
    add_dirs = [str(RMK_HOME), str(SKILL_DIR), str(CONFIG_DIR)] + [X(d) for d in HL.get("add_dirs", [])]
    allowed = ["Read", "Write", "Edit", "Glob", "Grep", "Skill",
               "Bash(rmk:*)", f"Bash({rmk}:*)", f"Bash({PY} {rmk}:*)", "Bash(pdftoppm:*)", "Bash(pdftotext:*)",
               "Bash(pdfinfo:*)", "Bash(ls:*)", "Bash(mkdir:*)", "Bash(cp:*)", "Bash(grep:*)"] \
        + [f"Bash({c}:*)" for c in HL.get("extra_commands", ["tectonic"])]
    cmd = [X(HL.get("claude", str(HOME / ".local/bin/claude"))), "-p", prompt, "--model", HL.get("model", "opus"),
           "--permission-mode", "acceptEdits", "--allowedTools", *allowed, "--add-dir", *add_dirs]
    if os.environ.get("RMK_DRY_HEADLESS"):
        print("DRY RUN, would run:", cmd[:2], "...", cmd[3:])
        return 0, "dry run"
    timeout = int(HL.get("timeout_min", 90)) * 60
    try:
        r = subprocess.run(cmd, cwd=HOME_REPO, env=env, capture_output=True, text=True, timeout=timeout)
        out, rc = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired:
        out, rc = f"timed out after {timeout}s", -1
    (RMK_HOME / "watch_claude_last.txt").write_text(out)
    print(out[-3000:])
    return rc, out[-1500:]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("check"); c.add_argument("pdf"); c.add_argument("--tex")
    c.add_argument("--allow-token", action="append"); c.add_argument("--allow-figure", action="append")
    c.add_argument("--term-ok"); c.add_argument("--allow-left", action="store_true")
    c.set_defaults(f=cmd_check)
    c = sp.add_parser("attest"); c.add_argument("pdf"); c.add_argument("--note", required=True); c.set_defaults(f=cmd_attest)
    c = sp.add_parser("send"); c.add_argument("pdf"); c.add_argument("--project", required=True)
    c.add_argument("--tex"); c.add_argument("--name"); c.set_defaults(f=cmd_send)
    c = sp.add_parser("status"); c.add_argument("doc", nargs="?"); c.set_defaults(f=cmd_status)
    c = sp.add_parser("pull"); c.add_argument("doc"); c.set_defaults(f=cmd_pull)
    c = sp.add_parser("pad"); c.add_argument("pdf"); c.add_argument("--out")
    c.add_argument("--left", type=float, default=0.075, help="left room, as a fraction of the page width")
    c.set_defaults(f=cmd_pad)
    c = sp.add_parser("crop"); c.add_argument("doc"); c.add_argument("--page", type=int, required=True)
    c.add_argument("--box", type=int, nargs=4, required=True); c.add_argument("--out", required=True)
    c.set_defaults(f=cmd_crop)
    c = sp.add_parser("scan"); c.set_defaults(f=cmd_scan)
    c = sp.add_parser("mark"); c.add_argument("doc")
    c.add_argument("state", choices=["not_ready", "reviewed", "closed"]); c.set_defaults(f=cmd_mark)
    c = sp.add_parser("project-done"); c.add_argument("project"); c.add_argument("--dir"); c.add_argument("--kb")
    c.set_defaults(f=cmd_project_done)
    c = sp.add_parser("watch"); c.add_argument("action", choices=["on", "off", "status", "run"])
    g = c.add_mutually_exclusive_group(); g.add_argument("--hours", type=float, default=48)
    g.add_argument("--always", action="store_true")
    c.add_argument("--quiet", action="store_true", help="status: print only problems (for a session-start hook)")
    c.set_defaults(f=cmd_watch)
    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
