"""4-up imposition for the reMarkable: four slides per 4:3 page in Z order (TL, TR, BL, BR).
Vectors and text are kept (pypdf, no re-typesetting).
  python nup4.py deck.pdf out.pdf                 # landscape 4:3, slides as large as possible
  python nup4.py deck.pdf out.pdf --portrait      # portrait 3:4, writing room under each row
"""
import sys
from pypdf import PdfReader, PdfWriter, PageObject, Transformation
from pypdf.generic import DecodedStreamObject, NameObject, ArrayObject, IndirectObject

src, out = sys.argv[1], sys.argv[2]
portrait = "--portrait" in sys.argv
r = PdfReader(src)
sw, sh = float(r.pages[0].mediabox.width), float(r.pages[0].mediabox.height)
if portrait:
    PW, PH, LEFT, RIGHT, GUT = 600.0, 800.0, 45.0, 8.0, 8.0     # LEFT = 7.5% of PW: toolbar
else:
    PW, PH, LEFT, RIGHT, GUT = 800.0, 600.0, 60.0, 6.0, 5.0     # LEFT = 7.5% of PW: the toolbar covers it
cw = (PW - LEFT - RIGHT - GUT) / 2
ch = cw * sh / sw
if 2 * ch + GUT > PH - 12:                     # height-limited (slides taller than 3:4 cells)
    ch = (PH - 12 - GUT) / 2
    cw = ch * sw / sh
s = cw / sw
xs = [LEFT, LEFT + cw + GUT]
if portrait:
    tops = [PH - 10, PH / 2 - 4]               # each row at the top of its half
else:
    top = (PH + 2 * ch + GUT) / 2              # block centred vertically; the spare height goes
    tops = [top, top - ch - GUT]               # above and below (toolbar button sits top-left)
cells = [(x, t - ch) for t in tops for x in xs]
w = PdfWriter()
for i in range(0, len(r.pages), 4):
    page = PageObject.create_blank_page(width=PW, height=PH)
    frames = []
    for (x, y), p in zip(cells, r.pages[i:i + 4]):
        page.merge_transformed_page(p, Transformation().scale(s).translate(x, y))
        frames.append(f"{x:.2f} {y:.2f} {cw:.2f} {ch:.2f} re S")
    st = DecodedStreamObject()
    st.set_data(("q 0.6 G 0.5 w " + " ".join(frames) + " Q").encode())
    ref = w._add_object(st)
    page = w.add_page(page)
    # Every content stream must be an indirect object: a stream written inline in the /Contents
    # array is invalid PDF. Poppler tolerates it; the reMarkable renders such pages blank.
    c = page.raw_get("/Contents") if "/Contents" in page else None
    items = list(c.get_object()) if c is not None and isinstance(c.get_object(), ArrayObject) else ([c] if c is not None else [])
    arr = ArrayObject()
    for it in items:
        arr.append(it if isinstance(it, IndirectObject) else w._add_object(it))
    arr.append(ref)
    page[NameObject("/Contents")] = arr
# record the cell frames (PDF points, x y w h) so tools such as rsession can tell which slide ink is on
import json
w.add_metadata({"/RmkCells": json.dumps([[round(x, 2), round(y, 2), round(cw, 2), round(ch, 2)] for x, y in cells])})
w.write(out)
print(f"{len(r.pages)} slides -> {len(w.pages)} pages {PW:.0f}x{PH:.0f}; scale {s:.3f}, cell {cw:.0f}x{ch:.0f} pt")
