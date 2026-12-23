"""QR codes for links that have to get from this computer to a phone. No dependency, nothing online.

Byte mode, error correction M, versions 1 to 10 (up to 213 characters), after ISO/IEC 18004.
"""
from __future__ import annotations

from typing import List, Tuple

# version -> (error-correction bytes per block, [(blocks, data bytes per block), ...])
_BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
           6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
           10: (26, [(4, 43), (1, 44)])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50]}
_MASKS = [lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
          lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
          lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0, lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0]

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i], _LOG[_x] = _x, _i
    _x = (_x << 1) ^ (0x11D if _x & 0x80 else 0)
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _ecc(data: List[int], n: int) -> List[int]:
    gen = [1]
    for i in range(n):
        gen = [(_mul(g, _EXP[i]) if j else 0) ^ h for j, (g, h) in enumerate(zip([0] + gen, gen + [0]))]
    rem = list(data) + [0] * n
    for i in range(len(data)):
        k = rem[i]
        if k:
            for j, g in enumerate(gen):
                rem[i + j] ^= _mul(g, k)
    return rem[len(data):]


def _codewords(data: bytes) -> Tuple[int, List[int]]:
    for v, (n_ec, groups) in _BLOCKS.items():
        room = sum(b * d for b, d in groups)
        count_bits = 8 if v < 10 else 16
        if (4 + count_bits + 8 * len(data) + 7) // 8 <= room:
            break
    else:
        raise ValueError("too long for a QR code")
    bits = "0100" + format(len(data), f"0{count_bits}b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(room - len(words))]
    blocks, at = [], 0
    for n, size in groups:
        for _ in range(n):
            blocks.append(words[at:at + size])
            at += size
    eccs = [_ecc(b, n_ec) for b in blocks]
    out = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    return v, out + [e[i] for i in range(n_ec) for e in eccs]


def _bch(value: int, gen: int, bits: int) -> int:
    v = value << bits
    while v.bit_length() > bits:
        v ^= gen << (v.bit_length() - gen.bit_length())
    return (value << bits) | v


def matrix(text: str) -> List[List[bool]]:
    """The code as rows of dark (True) and light modules, without the quiet border."""
    v, words = _codewords(text.encode())
    n = 17 + 4 * v
    grid = [[False] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(r: int, c: int, dark: bool) -> None:
        if 0 <= r < n and 0 <= c < n:
            grid[r][c], fixed[r][c] = dark, True

    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                put(r0 + r, c0 + c, 0 <= r <= 6 and 0 <= c <= 6 and (r in (0, 6) or c in (0, 6) or (2 <= r <= 4 and 2 <= c <= 4)))
    for i in range(8, n - 8):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for r0 in _ALIGN[v]:
        for c0 in _ALIGN[v]:
            if not ((r0 < 9 and c0 < 9) or (r0 < 9 and c0 > n - 10) or (r0 > n - 10 and c0 < 9)):
                for r in range(-2, 3):
                    for c in range(-2, 3):
                        put(r0 + r, c0 + c, max(abs(r), abs(c)) != 1)
    for i in range(9):          # where the format goes: kept free of data now, filled in per mask below
        fixed[8][i] = fixed[i][8] = True
        if i < 8:
            fixed[8][n - 1 - i] = fixed[n - 1 - i][8] = True
    put(n - 8, 8, True)
    if v >= 7:
        info = _bch(v, 0x1F25, 12)
        for i in range(18):
            put(i // 3, n - 11 + i % 3, bool(info >> i & 1))
            put(n - 11 + i % 3, i // 3, bool(info >> i & 1))

    stream = "".join(format(w, "08b") for w in words)
    at, up, c = 0, True, n - 1
    while c > 0:
        c -= c == 6
        for r in (range(n - 1, -1, -1) if up else range(n)):
            for cc in (c, c - 1):
                if not fixed[r][cc]:
                    grid[r][cc] = at < len(stream) and stream[at] == "1"
                    at += 1
        up, c = not up, c - 2

    def masked(m: int) -> List[List[bool]]:
        g = [[x ^ (not fixed[r][c] and _MASKS[m](r, c)) for c, x in enumerate(row)] for r, row in enumerate(grid)]
        fmt = _bch(m, 0x537, 10) ^ 0x5412          # level M is 00
        for i in range(15):
            bit = bool(fmt >> i & 1)
            a, b = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8), (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)][14 - i]
            g[a][b] = bit
            if i < 8:
                g[8][n - 1 - i] = bit
            else:
                g[n - 15 + i][8] = bit
        g[n - 8][8] = True
        return g

    return min((masked(m) for m in range(8)), key=_penalty)


def _penalty(g: List[List[bool]]) -> int:
    n, p = len(g), 0
    for rows in (g, [list(x) for x in zip(*g)]):
        for row in rows:
            run = 1
            for i in range(1, n + 1):
                if i < n and row[i] == row[i - 1]:
                    run += 1
                else:
                    p += run - 2 if run >= 5 else 0
                    run = 1
            s = "".join("1" if x else "0" for x in row)
            p += 40 * sum(s[i:i + 11] in ("10111010000", "00001011101") for i in range(n - 10))
    p += 3 * sum(g[r][c] == g[r][c + 1] == g[r + 1][c] == g[r + 1][c + 1] for r in range(n - 1) for c in range(n - 1))
    dark = sum(map(sum, g)) * 100 / (n * n)
    return p + 10 * int(abs(dark - 50) // 5)


def svg(text: str) -> str:
    """The code as an SVG with its quiet border, dark on white so any phone reads it."""
    g = matrix(text)
    n = len(g) + 8
    d = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(g) for c, x in enumerate(row) if x)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges" role="img" '
            f'aria-label="QR code"><path fill="#fff" d="M0 0h{n}v{n}H0z"/><path fill="#000" d="{d}"/></svg>')


def terminal(text: str) -> str:
    """The code for a terminal, two rows to a line, readable on light and dark backgrounds."""
    g = matrix(text)
    n = len(g)
    at = lambda r, c: 0 <= r < n and 0 <= c < n and g[r][c]  # noqa: E731
    lines = []
    for r in range(-2, n + 2, 2):
        lines.append("\033[97;40m" + "".join({(0, 0): "█", (0, 1): "▀", (1, 0): "▄", (1, 1): " "}[(int(at(r, c)), int(at(r + 1, c)))]
                                             for c in range(-2, n + 2)) + "\033[0m")
    return "\n".join(lines)
