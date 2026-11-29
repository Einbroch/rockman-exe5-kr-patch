"""Title logo -> the user's HD Korean logo (art/logo_hd/exe5_<version>.png).

Replaces logo_subtitle.py (which only redrew the subtitle) in the build.

The logo is BG1 of the title screen, 8bpp: tiles LZ (4-byte size head + 64-byte
tiles, Blues 482 / Colonel 500 tiles from VRAM tile 0), map 32x20 raw u16 in
ROM (literal at tiles_ref + 0x48).  The same layer carries the background --
a blue field with darker circuit lines -- so the logo is composited:

  1. decode the layer into a 256x160 index image (stock tiles + map);
  2. background indices = those in the bottom rows (y >= 150) and the far
     right (x >= 236), which the stock logo never reaches;
  3. erase the old logo: every non-background pixel takes the nearest
     background pixel in its own row (keeps the circuit lines continuous);
  4. scale the art into the old logo's box (same aspect, centred) and quantise
     each opaque pixel to the closest colour among the indices the old logo
     used -- the palette is the one the game loads (title_palette_<v>.bin,
     a Mesen dump), so nothing in the palette changes;
  5. re-cut 32x20 cells into tiles, de-duplicated; VRAM holds 512 tiles
     (482..511 are empty on the title screen), so the new set must fit 512;
     tiles go LZ77 (no distance-1 references: VRAM-safe) to the ROM end and
     the map is written in place.
"""
from __future__ import annotations

import struct
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
COLS, ROWS = 32, 20
MAX_TILES = 512
ALPHA = 128
BG_ROWS, BG_COLS = 150, 236     # background-only strips (the stock logo's spikes reach y 141)
LOGO = {"blues": {"tiles_ref": 0x307E0, "map_lit": 0x30828},
        "colonel": {"tiles_ref": 0x307E4, "map_lit": 0x3082C}}


def compose(D: bytes, M: list, rgb: list, art_path: Path):
    n = (len(D) - 4) // 64
    idx = [[D[4 + M[(y // 8) * COLS + x // 8] * 64 + (y % 8) * 8 + x % 8] for x in range(256)] for y in range(160)]
    bgset = {idx[y][x] for y in range(BG_ROWS, 160) for x in range(240)} | \
            {idx[y][x] for y in range(160) for x in range(BG_COLS, 240)}
    logo = [(x, y) for y in range(160) for x in range(240) if idx[y][x] not in bgset]
    xs, ys = [p[0] for p in logo], [p[1] for p in logo]
    box = (min(xs), min(ys), max(xs) + 1, max(ys) + 1)
    allowed = sorted({idx[y][x] for x, y in logo} - {0})
    new = [row[:] for row in idx]
    for y in range(160):
        bgx = [x for x in range(240) if idx[y][x] in bgset]
        for x in range(box[0], box[2]):
            if idx[y][x] not in bgset and bgx:
                new[y][x] = idx[y][min(bgx, key=lambda b: abs(b - x))]
    art = Image.open(art_path).convert("RGBA")
    art = art.crop(art.getbbox())
    bw, bh = box[2] - box[0], box[3] - box[1]
    s = min(bw / art.width, bh / art.height)
    aw, ah = max(1, round(art.width * s)), max(1, round(art.height * s))
    ox, oy = box[0] + (bw - aw) // 2, box[1] + (bh - ah) // 2
    small = art.resize((aw, ah), Image.LANCZOS)
    px = small.load()
    cache = {}
    for y in range(ah):
        for x in range(aw):
            r, g, b, a = px[x, y]
            if a < ALPHA:
                continue
            key = (r, g, b)
            if key not in cache:
                cache[key] = min(allowed, key=lambda i: (rgb[i][0] - r) ** 2 * 3
                                 + (rgb[i][1] - g) ** 2 * 4 + (rgb[i][2] - b) ** 2 * 2)
            new[oy + y][ox + x] = cache[key]
    return new, {"box": box, "scaled": (aw, ah), "colours": len(allowed), "tiles_before": n}


def retile(new: list):
    store, order, out_map = {}, [], []
    for cy in range(ROWS):
        for cx in range(COLS):
            data = bytes(new[cy * 8 + y][cx * 8 + x] for y in range(8) for x in range(8))
            if data not in store:
                store[data] = len(order)
                order.append(data)
            out_map.append(store[data])
    return order, out_map


def build(rom: bytearray, append, write, version: str, rgb: list) -> dict:
    from lz77 import compress, lz77_decompress
    cfg = LOGO[version]
    tref = struct.unpack_from("<I", rom, cfg["tiles_ref"])[0]
    if tref >> 24 != 0x88:
        raise ValueError("logo tiles reference is not a compressed entry")
    D = lz77_decompress(bytes(rom), tref & 0xFFFFFF)[0]
    if struct.unpack_from("<I", D, 0)[0] >> 8 != len(D):
        raise ValueError("logo tile blob head differs")
    m_at = struct.unpack_from("<I", rom, cfg["map_lit"])[0] - 0x08000000
    M = list(struct.unpack_from("<640H", rom, m_at))
    if any(e & 0xFC00 for e in M):
        raise ValueError("logo map uses flips/palette bits")
    art = ROOT / "art" / "logo_hd" / ("exe5_%s.png" % version)
    new, info = compose(D, M, rgb, art)
    order, out_map = retile(new)
    if len(order) > MAX_TILES:
        raise ValueError("the new logo needs %d tiles; VRAM holds %d" % (len(order), MAX_TILES))
    raw = b"".join(order)
    blob = bytearray(struct.pack("<I", (len(raw) + 4) << 8)) + raw
    comp = compress(bytes(blob))
    if lz77_decompress(comp, 0)[0] != bytes(blob):
        raise ValueError("logo LZ77 round trip failed")
    at = append(comp, "title logo tiles: user's HD Korean logo (LZ)")
    write(cfg["tiles_ref"], struct.pack("<I", 0x88000000 | at), "title logo tiles reference",
          struct.pack("<I", tref))
    write(m_at, struct.pack("<640H", *out_map), "title logo map (HD Korean logo)", bytes(rom[m_at:m_at + 1280]))
    info.update({"tiles_after": len(order), "blob": "0x%X" % at, "blob_bytes": len(comp), "art": art.name})
    return info


def preview(version: str, rom_path: Path, out: Path) -> dict:
    from lz77 import lz77_decompress
    rom = rom_path.read_bytes()
    cfg = LOGO[version]
    D = lz77_decompress(rom, struct.unpack_from("<I", rom, cfg["tiles_ref"])[0] & 0xFFFFFF)[0]
    m_at = struct.unpack_from("<I", rom, cfg["map_lit"])[0] - 0x08000000
    M = list(struct.unpack_from("<640H", rom, m_at))
    pal = struct.unpack_from("<256H", (ROOT / ("translations/menu_sources/title_palette_%s.bin" % version)).read_bytes())
    rgb = [((c & 31) << 3, (c >> 5 & 31) << 3, (c >> 10 & 31) << 3) for c in pal]
    new, info = compose(D, M, rgb, ROOT / "art" / "logo_hd" / ("exe5_%s.png" % version))
    order, _ = retile(new)
    im = Image.new("RGB", (240, 160))
    for y in range(160):
        for x in range(240):
            im.putpixel((x, y), rgb[new[y][x]])
    im.resize((720, 480), Image.NEAREST).save(out)
    info["tiles_after"] = len(order)
    return info


if __name__ == "__main__":
    import sys
    print(preview(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])))
