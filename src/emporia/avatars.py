"""Emporia agent pictures. One pure function from the agent's stable id (64 hex chars) to an SVG string:

  token_avatar(agent_id)   Rooms (5 agents in 16), Strata (5 in 16) or Seal (2 in 16), flat shapes: the profile picture and
                           the ERC-8004 registration image. The other 4 in 16 are the Cube family's place: until Cube ships
                           they draw Rooms or Strata, alternating by the id.

Twelve ground-and-lead modes, seven tint families (cream is the seventh), and an edge rule: no color holds much more than half
of a picture's edge. Integer math and literal tables only; avatars.ts produces the same bytes (see
tests/fixtures/avatar_vectors.json). Every random draw is the one the full design (with Cube) makes, so turning Cube on changes
only the Cube ids' pictures.
"""

# ---- palette: the dashboard's palette (dashboard/src/palette.ts), with exactly the colors its themes show ---------------------
# ink = the dark theme's page background, paper = the light theme's page background, deep = the light theme's accent (the
# tint's deep companion), bright = the dark theme's accent (its light companion; green is pinned to the video's green as players show it, #2ae13f).
# avatars.test.ts holds the first six rows to the theme code, so they cannot drift.
#         tint       ink        paper      deep       bright    light tint?  spare (a color used twice gives its second place to it)
TINT7 = [
    ["#2ae13f", "#001b00", "#ebfaea", "#006c00", "#2ae13f", 1, "#72e072"],  # green
    ["#0047ff", "#051232", "#ecf6ff", "#005e8b", "#69cdff", 0, ""],  # blue
    ["#b00331", "#250a0c", "#fff0f0", "#7d0022", "#ffbeff", 0, ""],  # crimson
    ["#ff7a12", "#240d02", "#fff2ea", "#5f3a22", "#ffad33", 1, ""],  # orange
    ["#7d3c98", "#1a0f20", "#f9f2fc", "#431655", "#dc97fb", 0, ""],  # purple
    ["#888888", "#141414", "#ececec", "#555555", "#b7b7b7", 1, ""],  # charcoal
]
# Cream, the seventh tint family: its five colors and nothing else. The same table as CREAM in dashboard/src/theme/tokens.ts
# (the theme's seventh tint; avatars.test.ts holds the two to each other). The pictures give cream no deep shade: its ink
# stands in for it.
CREAM = {"gold": "#f5c518", "ink": "#241b00", "page": "#feffef", "pastel": "#f2e49a", "panel": "#e2d48a"}
TINT7.append([CREAM["gold"], CREAM["ink"], CREAM["page"], CREAM["ink"], CREAM["pastel"], 1, CREAM["panel"]])
# The companions per tint, [light, deep], in the same order: the accents come from these.
FAMILY7 = [["#72e072", "#006c00"], ["#69cdff", "#005e8b"], ["#ffbeff", "#7d0022"], ["#ffad33", "#5f3a22"], ["#dc97fb", "#431655"],
           ["#b7b7b7", "#555555"], [CREAM["gold"], CREAM["ink"]]]
SPLITS = ["M0 16h32v16H0z", "M0 20h32v12H0z", "M16 0h16v32H16z", "M0 0h32v13H0z", "M32 0V32H0z", "M0 0L32 32H0z"]
ROOM_SIZE = [[6, 6], [8, 8], [10, 10], [4, 4], [10, 6], [6, 10], [12, 8], [8, 12]]
ROOM_WALLS3 = [[1, 1, 0, 0], [1, 0, 1, 0], [1, 2, 0, 0], [1, 0, 2, 0], [1, 2, 1, 2], [1, 1, 2, 2], [1, 2, 3, 0], [1, 3, 0, 0], [1, 0, 3, 0], [3, 1, 3, 1], [1, 2, 3, 2], [1, 2, 2, 0], [1, 3, 2, 0], [2, 1, 3, 0], [2, 3, 1, 3], [1, 2, 3, 1]]
STRATA_Y3 = [[7, 15, 23], [6, 13, 22], [10, 17, 24], [8, 18, 25]]
STRATA_Y2 = [[10, 21], [8, 18], [13, 23], [11, 19]]
STRATA_ORDER3 = [[1, 2, 3], [2, 1, 3], [1, 3, 2], [1, 2, 1], [3, 2, 1], [2, 3, 1], [3, 1, 2], [2, 3, 2]]
AMP3 = [[], [5, 4, 3, 2], [7, 5, 4, 2], [5, 4, 3, 2], [10, 8, 6, 4], [4, 3, 2, 1], [3, 2, 1], [8, 6, 4, 2], [9, 7, 5, 3], [8, 6, 4, 3], [10, 8, 6, 4], [4, 3, 2]]
PLATES = ["M3 16a13 13 0 1 0 26 0a13 13 0 1 0-26 0z", "M4 4h24v24H4z", "M16 1L31 16L16 31L1 16z", "M10 3h12l7 7v12l-7 7H10l-7-7V10z", "M4 29V15a12 12 0 0 1 24 0V29z", "M4 4h24v13L16 29L4 17z", "M16 2l12 7v14l-12 7L4 23V9z", "M4 4h17l7 7v17H4z", "M4 28V15L16 3L28 15V28z", "M4 3h24v14a12 12 0 0 1-24 0z", "M4 4h24v24H11l-7-7z", "M0 6h32v20H0z", "M6 0h20v32H6z", "M-2 16a18 18 0 1 0 36 0a18 18 0 1 0-36 0z", "M8 4h16a4 4 0 0 0 4 4v16a4 4 0 0 0-4 4H8a4 4 0 0 0-4-4V8a4 4 0 0 0 4-4z", "M11 4h17v24H4V11z", "M4 4h24v17l-7 7H4z", "M4 4h13l12 12l-12 12H4z", "M28 4H15L3 16l12 12h13z", "M9 4h14a5 5 0 0 1 5 5v14a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V9a5 5 0 0 1 5-5z", "M10 7h12a9 9 0 0 1 0 18H10a9 9 0 0 1 0-18z", "M16 2L29 12L24 28H8L3 12z", "M4 4h12a12 12 0 0 1 0 24H4z", "M9 4h14l7 12l-7 12H9L2 16z"]
PARTS = ["M16 0h16v32H16z", "M0 16h32v16H0z", "M0 0L32 32H0z", "M32 0V32H0z", "M0 0h32v13H0z", "M0 19h32v13H0z", "M0 0h13v32H0z", "M19 0h13v32H19z", "M0 0h16v16H0zM16 16h16v16H16z", "M16 0h16v16H16zM0 16h16v16H0z", "M0 0h28L0 28z", "M32 32H4L32 4z", "M16 2L46 32H-14z", "M-14 0H46L16 30z", "M0 0h16L32 16v16H16L0 16z", "M32 0H16L0 16v16h16L32 16z"]
SVG_OPEN = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
CHARCOAL = 5
GUEST_GAP, GUEST_GAP2, MID, SPLIT_GAP = 765000, 382500, 1275000, 255000


def id_bytes(i):
    return [int(i[k * 2:k * 2 + 2], 16) for k in range(32)]


def fill(color, d):
    return '<path fill="' + color + '" d="' + d + '"/>' if d else ""


def ground(color):
    return fill(color, "M0 0h32v32H0z")


def luma(h):
    return 2126 * int(h[1:3], 16) + 7152 * int(h[3:5], 16) + 722 * int(h[5:7], 16)


def gap(c, r):
    return abs(luma(c) - luma(r))


def isqrt(v):
    r = 0
    while (r + 1) * (r + 1) <= v:
        r += 1
    return r


def n(v):
    return str(v)


def mode_row(f, mode):
    if mode == 0: return [f[1], f[4], -1, f[2], 0]
    if mode == 1: return [f[1], -1, f[4], f[2], 0]
    if mode == 2: return [f[2], f[3], -1, f[1], 1]
    if mode == 3: return [f[2], f[1], f[3], -1, 1]
    if mode == 4: return [f[0], f[1], f[2], -1, 0] if f[5] else [f[0], f[2], f[1], -1, 0]
    if mode == 5: return [-1, f[1], f[2], f[4], 0]
    if mode == 6: return [f[3], f[4], -1, f[1], 0]
    if mode == 7: return [f[4], f[3], -1, f[1], 0]
    if mode == 8: return [f[3], f[2], f[4], -1, 0]
    if mode == 9: return [f[0], -1, f[1], f[2], 0] if f[5] else [f[0], -1, f[2], f[1], 0]
    if mode == 10: return [-1, f[2], f[4], f[1], 0]
    return [f[2], -1, f[3], f[1], 1]


def guest7(t, f, others, pick):
    tone = 1 if luma(others[0]) >= MID else 0

    def clear(c):
        return gap(c, others[0]) >= GUEST_GAP and all(gap(c, r) >= GUEST_GAP2 for r in others[1:])
    hues = [FAMILY7[i][tone] for i in range(7) if i != t and i != CHARCOAL]
    ok = [c for c in hues if clear(c)]
    if ok: return ok[pick % len(ok)]
    gray = FAMILY7[CHARCOAL][tone]
    if t != CHARCOAL and clear(gray): return gray
    ok = [c for c in hues if gap(c, others[0]) >= GUEST_GAP]
    if ok: return ok[pick % len(ok)]
    ok = [c for c in (f[3], f[4]) if gap(c, others[0]) >= GUEST_GAP]
    if ok: return ok[pick % len(ok)]
    best, best_gap = "", -1
    for c in hues + [gray, f[3], f[4]]:
        m = min([2550000] + [gap(c, r) for r in others])
        if m > best_gap: best, best_gap = c, m
    return best


def palette7(b):
    t = b[0] % 7
    f = TINT7[t]
    row = mode_row(f, b[1] % 12)
    spare = [f[0], f[6], f[4], f[2], f[3]]
    for i in range(1, 4):
        if row[i] == -1: continue
        if row[i] in row[:i]:
            for c in spare:
                if c and c not in row:
                    row[i] = c
                    break
    others = [c for c in row[:4] if c != -1]
    g = guest7(t, f, others, b[2])
    col = [g if c == -1 else c for c in row]
    partner, best = "", 2550001
    for c in (f[3], f[4], f[0], f[1], f[2], f[6]):
        if not c or c in col: continue
        d = gap(c, col[0])
        if SPLIT_GAP <= d < best: partner, best = c, d
    if not partner:
        for i in range(7):
            for c in FAMILY7[i]:
                d = gap(c, col[0])
                if c not in col and SPLIT_GAP <= d < best: partner, best = c, d
    col.append(partner)
    return col


def close(col):
    return ('<path fill="none" stroke="' + col[3] + '" stroke-opacity=".5" stroke-width=".5" d="M.25 .25h31.5v31.5h-31.5z"/>' if col[4] else "") + "</svg>"


def walls(x0, y0, x1, y1, X0, Y0, X1, Y1):
    return [
        "M%d %dL%d %dL%d %dL%d %dz" % (X0, Y0, X1, Y0, x1, y0, x0, y0),
        "M%d %dL%d %dL%d %dL%d %dz" % (X1, Y0, X1, Y1, x1, y1, x1, y0),
        "M%d %dL%d %dL%d %dL%d %dz" % (X1, Y1, X0, Y1, x0, y1, x1, y1),
        "M%d %dL%d %dL%d %dL%d %dz" % (X0, Y1, X0, Y0, x0, y0, x0, y1),
    ]


def rooms(i):
    b = id_bytes(i)
    col = palette7(b)
    hx, hy = ROOM_SIZE[b[3] % 8]
    h = min(hx, hy)
    cx, cy = [8, 12, 16, 20, 24][b[4] % 5], [8, 12, 16, 20, 24][b[5] % 5]
    cx = max(hx + 2, min(30 - hx, cx))
    cy = max(hy + 2, min(30 - hy, cy))
    x0, y0, x1, y1 = cx - hx, cy - hy, cx + hx, cy + hy
    pat, turn = ROOM_WALLS3[b[6] % 16], b[7] % 4
    d = ["", "", "", ""]
    wall = walls(x0, y0, x1, y1, 0, 0, 32, 32)
    for k in range(4): d[pat[(k + turn) % 4]] += wall[k]
    far = ["", "", "", ""]
    if b[10] % 4 == 0 and h >= 6:
        inner = walls(x0, y0, x1, y1, x0 // 2, y0 // 2, (32 + x1) // 2, (32 + y1) // 2)
        for k in range(4): far[pat[(k + turn + 3) % 4]] += inner[k]
    floor = [2, 1, 3][b[8] % 3]
    far[floor] += "M%d %dH%dV%dH%dz" % (x0, y0, x1, y1, x0)
    m, r, t = b[9] % 12, h // 2, h >> 2
    q = r >> 1

    def box(x, y, w, hh): return "M%d %dh%dv%dh-%dz" % (x, y, w, hh, w)
    def disc(x, y, rr, c): return '<circle cx="%d" cy="%d" r="%d" fill="%s"/>' % (x, y, rr, c)
    mark = ""
    if m == 1: mark = disc(cx, cy, r, col[0])
    if m == 2: mark = fill(col[0], "M%d %dL%d %dL%d %dL%d %dz" % (cx, cy - r, cx + r, cy, cx, cy + r, cx - r, cy))
    if m == 3: mark = fill(col[0], box(cx - r, cy - r, h, h))
    if m == 4: mark = disc(cx, cy, r, col[0]) + disc(cx, cy, q, col[floor])
    if m == 5: mark = fill(col[0], box(cx - t, y0, 2 * t, 2 * hy) + box(x0, cy - t, 2 * hx, 2 * t))
    if m == 6: mark = fill(col[0], box(cx - r, cy, h, hy))
    if m == 7: mark = fill(col[0], box(x0, y0, hx, hy) + box(cx, cy, hx, hy))
    if m == 8: mark = fill(col[0], "M%d %dL%d %dL%d %dz" % (x0, y1, x1, y0, x1, y1))
    if m == 9: mark = fill(col[0], box(x0, y0 + (hy >> 1), 2 * hx, hy >> 1) + box(x0, cy + (hy >> 1), 2 * hx, hy >> 1))
    if m == 10: mark = '<path fill="' + col[0] + '" fill-rule="evenodd" d="' + box(cx - r, cy - r, h, h) + box(cx - q, cy - q, 2 * q, 2 * q) + '"/>'
    if m == 11: mark = disc(cx + hx - r, cy - hy + r, r, col[0])
    out = SVG_OPEN + ground(col[0])
    for k in range(1, 4): out += fill(col[k], d[k])
    out += fill(col[0], far[0])
    for k in range(1, 4): out += fill(col[k], far[k])
    return out + mark + close(col)


def strata_at(c, X2):
    y, kind, s, v, a = c["y"], c["kind"], c["s"], c["v"], c["a"]
    if kind == 1: return 4096 * (y if 2 * [10, 16, 22][(v >> 1) % 3] > X2 else y + a * s)
    if kind == 2: return 4096 * y + 64 * a * s * X2
    if kind == 3: return 4096 * (y + a * s if 22 < X2 < 42 else y)
    if kind == 4: return 4096 * y + 2 * a * s * X2 * (64 - X2)
    if kind == 5: return 4096 * (y - a * s) + 256 * a * s * (X2 & 15) if (X2 >> 4) % 2 else 4096 * y - 256 * a * s * (X2 & 15)
    if kind == 6: return 4096 * (y + a * s * (X2 >> 4))
    if kind == 7: return 4096 * y - s * 2048 * isqrt(4 * a * a - (X2 - 32) * (X2 - 32)) if 32 - 2 * a < X2 < 32 + 2 * a else 4096 * y
    if kind == 8: return 4096 * y - 128 * a * s * (X2 if X2 < 32 else 64 - X2)
    if kind == 9:
        X = 64 - X2 if (v >> 1) % 2 else X2
        return 4096 * y - s * (256 * a * X if X < 16 else (4096 * a * (64 - X)) // 48)
    if kind == 10: return 4096 * y - 8 * a * s * X2 * (32 - X2) if X2 < 32 else 4096 * y + 8 * a * s * (X2 - 32) * (64 - X2)
    if kind == 11: return 4096 * (y - a * s) if X2 > 8 and ((X2 - 8) >> 4) % 2 == 0 and X2 < 56 else 4096 * y
    return 4096 * y


def strata_fits(c, above):
    for X2 in range(1, 64, 2):
        p = strata_at(c, X2)
        if p < 12288 or p > 118784: return False
        if above and p - strata_at(above, X2) < 12288: return False
    return True


def strata_edge(c):
    y, kind, s, v, a = c["y"], c["kind"], c["s"], c["v"], c["a"]
    A = a * s
    if kind == 1: return "H%dV%dH32" % ([10, 16, 22][(v >> 1) % 3], y + A)
    if kind == 2: return "L32 %d" % (y + A)
    if kind == 3: return "H11v%dh10v%dH32" % (A, -A)
    if kind == 4: return "Q16 %d 32 %d" % (y + A, y)
    if kind == 5: return "l8 %dl8 %dl8 %dl8 %d" % (-A, A, -A, A)
    if kind == 6: return "h8v%dh8v%dh8v%dh8" % (A, A, A)
    if kind == 7: return "H%da%d %d 0 0 %d %d 0H32" % (16 - a, a, a, 1 if s > 0 else 0, 2 * a)
    if kind == 8: return "L16 %dL32 %d" % (y - A, y)
    if kind == 9: return "L%d %dL32 %d" % (24 if (v >> 1) % 2 else 8, y - A, y)
    if kind == 10: return "q8 %d 16 0t16 0" % (-A)
    if kind == 11: return "h4v%dh8v%dh8v%dh8v%dh4" % (-A, A, -A, A)
    return "H32"


def strata_plan(kinds, ys, vs):
    cnt = len(ys)

    def options(i):
        kind, y, v = kinds[i], ys[i], vs[i]
        s = -1 if v % 2 else 1
        if not kind: return [{"y": y, "kind": 0, "s": 1, "v": 0, "a": 0}]
        return [{"y": y, "kind": kind, "s": s, "v": v, "a": a} for a in AMP3[kind]]

    def solve(i, above):
        if i == cnt: return []
        for c in options(i):
            if not strata_fits(c, above): continue
            rest = solve(i + 1, c)
            if rest is not None: return [c] + rest
        return None
    sol = solve(0, None)
    if sol is not None: return sol
    out, above = [], None
    for i in range(cnt):
        c = {"y": ys[i], "kind": 0, "s": 1, "v": 0, "a": 0}
        if kinds[i]:
            for t in options(i):
                if strata_fits(t, above):
                    c = t
                    break
        out.append(c)
        above = c
    return out


def strata(i):
    b = id_bytes(i)
    col = palette7(b)
    cnt = 2 + (b[4] % 2)
    ys = (STRATA_Y3 if cnt == 3 else STRATA_Y2)[b[5] % 4][:cnt]
    order = STRATA_ORDER3[b[6] % 8]
    kinds = [b[7 + k] % 12 for k in range(cnt)]
    vs = [b[10 + k] for k in range(cnt)]
    plan = strata_plan(kinds, ys, vs)
    turn = (b[3] % 8) * 45
    wide = turn % 90
    out = ""
    for k in range(cnt):
        out += fill(col[order[k]], ("M-8 %dH0" % ys[k]) + strata_edge(plan[k]) + "H40V40H-8z" if wide else ("M0 %d" % ys[k]) + strata_edge(plan[k]) + "V32H0z")
    if b[13] % 3 == 0:
        out += '<circle cx="%d" cy="%d" r="%d" fill="%s"/>' % ([8, 16, 24][b[14] % 3], ys[0] - 5, 2 + (b[15] % 2), col[order[1]])
    return SVG_OPEN + ground(col[0]) + ('<g transform="rotate(%d 16 16)">' % turn + out + "</g>" if turn else out) + close(col)


def seal(i):
    b = id_bytes(i)
    col = palette7(b)
    node = b[14] % 9
    nx, ny, r, shape = 10 + 6 * (node % 3), 10 + 6 * (node // 3), 3 + (b[16] % 2), b[6] % 4
    stud_color = col[3 if b[15] % 2 else 2]
    stud = '<circle cx="%d" cy="%d" r="%d" fill="%s"/>' % (nx, ny, r, stud_color)
    if shape == 2: stud = fill(stud_color, "M%d %dl%d %dl%d %dl%d %dz" % (nx, ny - r, r, r, -r, r, -r, -r))
    if shape == 3: stud = fill(stud_color, "M%d %dh%dv%dh%dz" % (nx - r, ny - r, 2 * r, 2 * r, -2 * r))
    plate, part = b[3] % 24, b[5] % 16
    if part in (12, 13) and plate in (4, 5, 8, 9): part -= 10
    return (SVG_OPEN + ground(col[0]) + '<path fill="' + col[1] + '" fill-rule="evenodd" d="' + PARTS[part] + PLATES[plate] + '"/>'
            + stud + close(col))


# Of 16 agents (the id's last byte mod 16): Rooms 5, Strata 5, Seal 2, and 4 for the Cube family, which is not drawn yet.
# A Cube place draws Rooms or Strata, alternating by the last byte's high nibble (a draw nothing else uses), so a Cube id's
# own bytes feed the picture and every other id draws what the full design draws. Cube turns on by replacing cube_fallback.
def cube_fallback(agent_id):
    return strata(agent_id) if (id_bytes(agent_id)[31] >> 4) % 2 else rooms(agent_id)


DRAWERS = [rooms, strata, cube_fallback, rooms, strata, seal, cube_fallback, rooms, strata, cube_fallback, rooms, strata, seal,
           cube_fallback, rooms, strata]


def token_avatar(agent_id):
    return DRAWERS[id_bytes(agent_id)[31] % 16](agent_id)
