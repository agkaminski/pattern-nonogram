#!/usr/bin/env python3
"""Pattern - the nonogram game from Simon Tatham's Portable Puzzle Collection,
reimplemented in pure Python (standard library only, tkinter for the GUI).

    python3 pattern.py                    default 15x15 game
    python3 pattern.py 20x20              random game with the given parameters
    python3 pattern.py 15x15#12345        game from a random seed
    python3 pattern.py 4x4:2/1/2/...      game from a descriptive ID
    python3 pattern.py saved.sav          load a saved game
    python3 pattern.py --generate 5 20x20 print game IDs, no GUI
    python3 pattern.py --solve ID         solve and print, no GUI

Random seeds, game IDs and save files are interchangeable with the original:
the same seed yields the same puzzle.

Derived from pattern.c, random.c, misc.c and midend.c of
https://www.chiark.greenend.org.uk/~sgtatham/puzzles/ under this licence:

This software is copyright (c) 2004-2024 Simon Tatham.

Portions copyright Richard Boulton, James Harvey, Mike Pinna, Jonas
Kölker, Dariusz Olszewski, Michael Schierl, Lambros Lambrou, Bernd
Schmidt, Steffen Bauer, Lennard Sprong, Rogier Goossens, Michael
Quevillon, Asher Gordon, Didi Kohen, Ben Harris and Anders Höglund.

Permission is hereby granted, free of charge, to any person
obtaining a copy of this software and associated documentation files
(the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of the Software,
and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS
BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN
ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import argparse
import os
import queue
import random
import re
import sys
import threading
from array import array
from hashlib import sha1
from operator import add
from struct import unpack

EMPTY, FULL, UNKNOWN = 0, 1, 2          # white, black, undecided (grey)

DEFAULT_SIZE = (25, 20)
PRESETS = [(10, 10), (15, 15), (20, 20), (25, 20), (25, 25), (30, 30)]


class PuzzleError(ValueError):
    """Invalid parameters, game ID or save file; the text is shown to the user."""


class Cancelled(Exception):
    """Puzzle generation was abandoned."""


# ----------------------------------------------------------------------
# Random numbers (random.c). SHA-1 based; bit-exact with the original.

class RandomState:
    def __init__(self, seed):
        a = sha1(seed).digest()
        b = sha1(a).digest()
        self._counter = int.from_bytes(a, "little")
        self._tail = b
        self._buf = sha1(a + b).digest()

    def _bytes(self, n):
        buf = self._buf
        if len(buf) < n:
            parts, have = [buf], len(buf)
            while have < n:
                self._counter = (self._counter + 1) % (1 << 160)
                parts.append(sha1(self._counter.to_bytes(20, "little")
                                  + self._tail).digest())
                have += 20
            buf = b"".join(parts)
        self._buf = buf[n:]
        return buf[:n]

    def upto_many(self, limit, count):
        """Equivalent to `count` successive calls of random_upto(limit)."""
        bits = limit.bit_length() + 3
        assert bits < 32
        nbytes = (bits + 7) // 8
        mask = (1 << bits) - 1
        divisor = (1 << bits) // limit
        top = limit * divisor
        out = []
        while len(out) < count:
            need = count - len(out)
            raw = self._bytes(nbytes * need)
            if nbytes == 4:
                values = unpack(">%dI" % need, raw)
            else:
                values = [int.from_bytes(raw[i:i + nbytes], "big")
                          for i in range(0, len(raw), nbytes)]
            out += [v // divisor for v in [v & mask for v in values] if v < top]
        return out

    def upto(self, limit):
        return self.upto_many(limit, 1)[0]


# ----------------------------------------------------------------------
# Line logic. A line of n cells is held as integer bit masks, bit i = cell i.

def runs(mask):
    """Lengths of the runs of set bits, lowest bit first."""
    out = []
    while mask:
        mask >>= (mask & -mask).bit_length() - 1
        length = (~mask & (mask + 1)).bit_length() - 1
        out.append(length)
        mask >>= length
    return tuple(out)


def solve_line(clue, n, black, white):
    """Return (black, white) masks of every cell whose colour is the same in
    all layouts of `clue` consistent with the known cells, or None if there is
    no such layout."""
    slack = n + 1 - sum(clue) - len(clue)
    if slack < 0:
        return None
    # A white sentinel cell at index n means every block is followed by a gap.
    not_black = ((1 << (n + 1)) - 1) & ~black
    not_white = ((1 << n) - 1) & ~white

    # Forwards: gaps[k] = positions reachable with the first k blocks placed
    # and everything before that position settled; starts[k] = where block k
    # can go given what precedes it.
    gaps, starts, fits = [], [], {}
    at = 1
    for length in clue:
        at |= (not_black + (at & not_black)) ^ not_black    # skip white cells
        gaps.append(at)
        fit = fits.get(length)
        if fit is None:
            fit, have = not_white, 1
            while have < length:
                step = min(have, length - have)
                fit &= fit >> step
                have += step
            fits[length] = fit
        ends = ((at & fit) << length) & not_black
        if not ends:
            return None
        starts.append(ends >> length)
        at = ends << 1
    at |= (not_black + (at & not_black)) ^ not_black
    gaps.append(at)
    if not at >> (n + 1):
        return None

    # Backwards: keep only positions from which the line can be completed,
    # collecting the cells that can be black and that can be white.
    can_black = can_white = 0
    target = 1 << (n + 1)
    for k in range(len(clue), -1, -1):
        path, step = not_black, 1
        while step <= slack + 1:
            target |= path & (target >> step)
            path &= path >> step
            step *= 2
        can_white |= gaps[k] & not_black & (target >> 1)
        if k:
            length = clue[k - 1]
            target = starts[k - 1] & (target >> (length + 1))
            can_white |= target << length
            block, have = target, 1
            while have < length:
                step = min(have, length - have)
                block |= block << step
                have += step
            can_black |= block
    cells = (1 << n) - 1
    return cells & ~can_white, cells & ~can_black


def solve_puzzle(w, h, clues, givens=None):
    """Solve by repeated single-line deduction, exactly the reasoning the
    original's solver uses. `clues` lists columns, then rows. Returns the cells
    as a flat list, with UNKNOWN where the method gets stuck, or None if the
    clues contradict each other."""
    black = [0] * (w + h)
    white = [0] * (w + h)
    for i, value in enumerate(givens or ()):
        if value != UNKNOWN:
            y, x = divmod(i, w)
            masks = black if value == FULL else white
            masks[x] |= 1 << y
            masks[w + y] |= 1 << x

    dirty = [set(range(w)), set(range(w, w + h))]
    side = 0
    while dirty[0] or dirty[1]:
        lines, dirty[side] = dirty[side], set()
        cross_base, bit_base = (w, 0) if side == 0 else (0, w)
        n = h if side == 0 else w
        crossing = dirty[1 - side]
        for i in lines:
            result = solve_line(clues[i], n, black[i], white[i])
            if result is None:
                return None
            for masks, new in ((black, result[0]), (white, result[1])):
                fresh = new & ~masks[i]
                masks[i] = new
                while fresh:
                    low = fresh & -fresh
                    j = cross_base + low.bit_length() - 1
                    masks[j] |= 1 << (i - bit_base)
                    crossing.add(j)
                    fresh ^= low
        side = 1 - side

    return [FULL if black[w + y] >> x & 1 else
            EMPTY if white[w + y] >> x & 1 else UNKNOWN
            for y in range(h) for x in range(w)]


# ----------------------------------------------------------------------
# Puzzle generation

def generate_picture(rs, w, h):
    """Random black/white blobs, about half the cells black. Arithmetic is
    rounded to single precision at every step, as in the C code, because the
    outcome decides whether a seed gives the same puzzle as the original."""
    count = w * h
    noise = array("f", rs.upto_many(100000000, count))
    noise = array("f", [v / 100000000.0 for v in noise])

    # Average each cell with its neighbours. Neighbours outside the grid add
    # zero; a dimension of exactly 2 is not averaged across.
    rows = [noise[i:i + w] for i in range(0, count, w)]
    blank = array("f", bytes(4 * w))
    zero = blank[:1]
    dys = (0,) if h == 2 else (-1, 0, 1)
    dxs = (0,) if w == 2 else (-1, 0, 1)
    shifted = {-1: [zero + r[:-1] for r in rows], 0: rows,
               1: [r[1:] + zero for r in rows]}
    across = [sum(0 <= x + d < w for d in dxs) for x in range(w)]
    smooth = array("f")
    for y in range(h):
        total = blank
        for dy in dys:
            if 0 <= y + dy < h:
                for dx in dxs:
                    total = array("f", map(add, total, shifted[dx][y + dy]))
        down = sum(0 <= y + d < h for d in dys)
        smooth.extend([t / (down * a) for t, a in zip(total, across)])

    order = sorted(smooth)
    index = count // 2
    if w & h & 1:
        index += rs.upto(2)
    if index < count:
        threshold = order[index]
    else:
        threshold = array("f", [order[-1] + 1])[0]
    return [v >= threshold for v in smooth]


def picture_masks(picture, w, h):
    """Black-cell mask of every column, then every row."""
    text = "".join("1" if c == FULL else "0" for c in reversed(picture))
    size = w * h
    # `text` is reversed so that cell 0 of each line ends up as bit 0.
    cols = [int(text[w - 1 - x:size:w], 2) for x in range(w)]
    rows = [int(text[size - (y + 1) * w:size - y * w], 2) for y in range(h)]
    return cols + rows


def generate_puzzle(rs, w, h, cancelled=lambda: False):
    """Return (clues, solution) of a puzzle solvable by line logic alone, which
    also guarantees that the solution is unique."""
    lengths = [h] * w + [w] * h
    while True:
        if cancelled():
            raise Cancelled
        picture = generate_picture(rs, w, h)
        masks = picture_masks(picture, w, h)
        # Rows and columns of a single colour would be too easy.
        if any(n > 2 and (m == 0 or m == (1 << n) - 1)
               for m, n in zip(masks, lengths)):
            continue
        clues = [runs(m) for m in masks]
        if UNKNOWN not in solve_puzzle(w, h, clues):
            return clues, [int(c) for c in picture]


# ----------------------------------------------------------------------
# Parameters and game descriptions

def check_size(w, h):
    if w <= 0 or h <= 0:
        raise PuzzleError("Width and height must both be greater than zero")
    if w * h < 2:
        raise PuzzleError("Grid must contain at least two squares")
    if w * h > 1000000:
        raise PuzzleError("Puzzle must not be unreasonably large")
    return w, h


def parse_params(text):
    m = re.fullmatch(r"([0-9]{1,9})(?:x([0-9]{1,9}))?", text)
    if not m:
        raise PuzzleError("'%s' is not a valid size; expected something like "
                          "15x15" % text)
    return check_size(int(m.group(1)), int(m.group(2) or m.group(1)))


def format_params(size):
    return "%dx%d" % size


def format_desc(clues):
    return "/".join(".".join(map(str, c)) for c in clues)


def parse_desc(w, h, desc):
    """Parse a descriptive game ID (without its size) to (clues, givens)."""
    body, comma, extra = desc.partition(",")
    if re.search(r"[^0-9./]", body):
        raise PuzzleError("Unrecognised character in game specification")
    parts = body.split("/")
    if len(parts) < w + h:
        raise PuzzleError("Too few row/column specifications")
    if len(parts) > w + h:
        raise PuzzleError("Too many row/column specifications")
    clues = []
    for i, part in enumerate(parts):
        numbers = part.split(".") if part else []
        if "" in numbers:
            raise PuzzleError("Unrecognised character in game specification")
        # Anything this long cannot fit anyway; avoid parsing giant integers.
        clue = tuple(int(n[-9:]) if len(n.lstrip("0")) < 9 else 10 ** 9
                     for n in numbers)
        if 0 in clue:
            raise PuzzleError("All clues must be positive")
        if sum(clue) + len(clue) > (h if i < w else w) + 1:
            raise PuzzleError("At least one %s contains more numbers than "
                              "will fit" % ("column" if i < w else "row"))
        clues.append(clue)

    # Optional suffix: some squares given in advance. Each letter is a gap
    # length (a=0) and then a white (lower case) or black (upper case) square;
    # z is a gap of 25 with no square after it.
    givens = [UNKNOWN] * (w * h)
    if comma:
        i = 0
        for pos, c in enumerate(extra):
            if not re.match("[A-Za-z]", c):
                raise PuzzleError(
                    "Unrecognised character in clue-squares section")
            if i >= w * h:
                raise PuzzleError("Too much data in clue-squares section")
            gap = ord(c.lower()) - ord("a")
            i += gap
            if i > w * h:
                raise PuzzleError("Too much data in clue-squares section")
            if gap < 25 and i < w * h:
                givens[i] = FULL if c.isupper() else EMPTY
                i += 1
        if i < w * h:
            raise PuzzleError("Too little data in clue-squares section")
    return clues, givens


# ----------------------------------------------------------------------
# A puzzle and the state of play

class Puzzle:
    """The fixed part of a game: size, clues and squares given in advance."""

    def __init__(self, w, h, desc):
        self.w, self.h, self.desc = w, h, desc
        self.clues, self.givens = parse_desc(w, h, desc)

    def line(self, cells, i):
        if i < self.w:
            return cells[i::self.w]
        start = (i - self.w) * self.w
        return cells[start:start + self.w]

    def is_complete(self, cells):
        """Every square decided, and all clues satisfied."""
        return (UNKNOWN not in cells and
                [runs(m) for m in picture_masks(cells, self.w, self.h)]
                == self.clues)

    def has_error(self, cells, i):
        """Whether line i visibly contradicts its clue.

        Deliberately weak, so as not to give away deductions: only finished
        runs (black cells bounded by white cells or the edge) are compared with
        the clue. Runs separated by solid white must match consecutive numbers;
        an undecided cell between two runs allows numbers to be missing there.
        The clue and the line are treated as having a zero run at both ends.
        """
        clue = (0,) + self.clues[i] + (0,)
        pos, contiguous = 1, 1          # next usable index; runs since a gap
        length = 0                      # None: current run began after a gap
        for value in list(self.line(cells, i)) + [EMPTY, None]:
            if value == UNKNOWN:
                length, contiguous = None, 0
                continue
            if value == FULL:
                if length is not None:
                    length += 1
                continue
            if value == EMPTY:
                found, length = length, 0
                if not found:
                    continue
            else:
                found = 0               # the terminating zero run
            recent = clue[pos - contiguous:pos]
            for new in range(pos, len(clue)):
                if clue[new] == found and clue[new - contiguous:new] == recent:
                    pos, contiguous = new + 1, contiguous + 1
                    break
            else:
                return True
        return False

    def solve(self):
        cells = solve_puzzle(self.w, self.h, self.clues, self.givens)
        if cells is None or UNKNOWN in cells:
            raise PuzzleError("Solving algorithm cannot complete this puzzle")
        return cells

    def as_text(self, cells):
        w, h = self.w, self.h
        cols, rows = self.clues[:w], self.clues[w:]
        cw = max([3] + [len(str(n)) + 1 for c in cols for n in c])
        top = max(map(len, cols))
        labels = [" ".join(map(str, c)) for c in rows]
        left = max(map(len, labels))
        symbols = {FULL: "#", EMPTY: ".", UNKNOWN: " "}
        lines = []
        for k in range(top):
            text = " " * left
            for c in cols:
                j = k - (top - len(c))
                text += " " + (str(c[j]) if j >= 0 else "").rjust(cw - 1)
            lines.append(text + " ")
        rule = " " * left + ("+" + "-" * (cw - 1)) * w + "+"
        for y in range(h):
            row = "".join("|" + symbols[v] * (cw - 1)
                          for v in cells[y * w:(y + 1) * w])
            lines += [rule, labels[y].rjust(left) + row + "|"]
        return "\n".join(lines + [rule]) + "\n"


class State:
    """One position in the undo chain. `kind` and `move` say how it arose."""

    def __init__(self, cells, completed=False, cheated=False,
                 kind=None, move=None):
        self.cells = cells
        self.completed, self.cheated = completed, cheated
        self.kind, self.move = kind, move


def execute_move(puzzle, state, kind, move):
    """Apply a move string ('F0,0,3,1' = fill a rectangle at x,y of size w,h;
    E = white, U = undecided; 'S0110...' = the whole solution)."""
    w, h = puzzle.w, puzzle.h
    if move[:1] == "S" and len(move) == w * h + 1:
        return State([FULL if c == "1" else EMPTY for c in move[1:]],
                     True, True, kind, move)
    m = re.match(r"([FEU])([0-9]+),([0-9]+),([0-9]+),([0-9]+)", move)
    if m:
        x, y, dx, dy = (int(g) for g in m.groups()[1:])
        if x + dx <= w and y + dy <= h:
            value = {"F": FULL, "E": EMPTY, "U": UNKNOWN}[m.group(1)]
            cells = list(state.cells)
            for i in range(y, y + dy):
                for j in range(i * w + x, i * w + x + dx):
                    if puzzle.givens[j] == UNKNOWN:
                        cells[j] = value
            return State(cells, state.completed or puzzle.is_complete(cells),
                         state.cheated, kind, move)
    raise PuzzleError("Save file contained an invalid move")


def obfuscate(data, decode):
    """misc.c's obfuscate_bitmap(): hides the solution inside save files."""
    def mask(seed, target):
        stream = b"".join(sha1(seed + str(i).encode()).digest()
                          for i in range(len(target) // 20 + 1))
        return bytes(a ^ b for a, b in zip(target, stream))
    half = len(data) // 2
    first, second = data[:half], data[half:]
    if decode:
        second = mask(first, second)
        first = mask(second, first)
    else:
        first = mask(second, first)
        second = mask(first, second)
    return first + second


SAVE_MAGIC = "Simon Tatham's Portable Puzzle Collection"


class Game:
    """A puzzle being played: undo history, plus where the puzzle came from."""

    def __init__(self, w, h, desc, seed=None, solution=None):
        self.puzzle = Puzzle(w, h, desc)
        self.seed, self.solution = seed, solution
        self.states = [State(list(self.puzzle.givens))]
        self.pos = 0

    @property
    def size(self):
        return self.puzzle.w, self.puzzle.h

    @property
    def state(self):
        return self.states[self.pos]

    @property
    def game_id(self):
        return format_params(self.size) + ":" + self.puzzle.desc

    @property
    def seed_id(self):
        return self.seed and format_params(self.size) + "#" + self.seed

    @classmethod
    def generate(cls, w, h, seed=None, cancelled=lambda: False):
        if seed is None:
            seed = str(random.SystemRandom().randrange(10 ** 14, 10 ** 15))
        rs = RandomState(seed.encode("utf-8", "surrogateescape"))
        clues, solution = generate_puzzle(rs, w, h, cancelled)
        return cls(w, h, format_desc(clues), seed, solution)

    def _push(self, state):
        del self.states[self.pos + 1:]
        self.states.append(state)
        self.pos += 1

    def play(self, move):
        self._push(execute_move(self.puzzle, self.state, "MOVE", move))

    def solve(self):
        cells = self.solution or self.puzzle.solve()
        self._push(execute_move(self.puzzle, self.state, "SOLVE",
                                "S" + "".join(map(str, cells))))

    def restart(self):
        if self.pos:
            self._push(State(list(self.puzzle.givens), kind="RESTART",
                             move=self.puzzle.desc))

    def undo(self):
        moved = self.pos > 0
        self.pos -= moved
        return moved

    def redo(self):
        moved = self.pos < len(self.states) - 1
        self.pos += moved
        return moved

    # Save files: lines of "KEYWORD :length:value".

    def serialise(self):
        fields = [("SAVEFILE", SAVE_MAGIC), ("VERSION", "1"),
                  ("GAME", "Pattern"),
                  ("PARAMS", format_params(self.size)),
                  ("CPARAMS", format_params(self.size))]
        if self.seed:
            if re.search(r"[^ -~]", self.seed):
                fields.append(("HEXSEED", self.seed.encode(
                    "utf-8", "surrogateescape").hex()))
            else:
                fields.append(("SEED", self.seed))
        fields.append(("DESC", self.puzzle.desc))
        if self.solution:
            text = "S" + "".join(map(str, self.solution))
            fields.append(("AUXINFO", obfuscate(text.encode(), False).hex()))
        fields += [("NSTATES", str(len(self.states))),
                   ("STATEPOS", str(self.pos + 1))]
        fields += [(s.kind, s.move) for s in self.states[1:]]
        return "".join("%-8s:%d:%s\n" % (k, len(v), v)
                       for k, v in fields).encode("ascii")

    @classmethod
    def deserialise(cls, data):
        fields, moves, pos = {}, [], 0
        while True:
            while data[pos:pos + 1] in (b"\r", b"\n"):
                pos += 1
            m = re.compile(rb"([A-Z ]{8}):([0-9]{1,9}):").match(data, pos)
            if not m:
                break
            key = m.group(1).decode().rstrip()
            pos = m.end() + int(m.group(2))
            if pos > len(data):
                raise PuzzleError("Saved data ended unexpectedly")
            value = data[m.end():pos].decode("utf-8", "surrogateescape")
            if key != "SEED" and re.search(r"[^ -~]", value):
                raise PuzzleError("Forbidden characters in saved game file")
            if key in ("MOVE", "SOLVE", "RESTART"):
                moves.append((key, value))
            else:
                fields[key] = value
            if fields.get("SAVEFILE") != SAVE_MAGIC:
                break
        if fields.get("SAVEFILE") != SAVE_MAGIC:
            raise PuzzleError("Data does not appear to be a saved game file")
        if pos < len(data):
            raise PuzzleError(
                "Data was incorrectly formatted for a saved game file")
        if fields.get("VERSION", "1") != "1":
            raise PuzzleError("Cannot handle this version of the saved game "
                              "file format")
        if fields.get("GAME", "Pattern") != "Pattern":
            raise PuzzleError("Save file is from a different game")
        try:
            w, h = parse_params(fields["CPARAMS"])
            seed = fields.get("SEED")
            if "HEXSEED" in fields:
                seed = bytes.fromhex(fields["HEXSEED"]).decode(
                    "utf-8", "surrogateescape")
            game = cls(w, h, fields["DESC"], seed)
            if "AUXINFO" in fields:
                text = obfuscate(bytes.fromhex(fields["AUXINFO"]), True)
                if re.fullmatch(b"S[01]{%d}" % (w * h), text):
                    game.solution = [c - ord("0") for c in text[1:]]
            count, where = int(fields["NSTATES"]), int(fields["STATEPOS"])
        except KeyError as e:
            raise PuzzleError("Save file has no %s field" % e.args[0])
        except PuzzleError:
            raise
        except ValueError:
            raise PuzzleError("Save file contains an invalid value")
        if len(moves) != count - 1:
            raise PuzzleError("Saved data ended unexpectedly")
        if not 1 <= where <= count:
            raise PuzzleError("Game position in save file is out of range")
        for kind, move in moves:
            if kind == "RESTART":
                start = Puzzle(w, h, move).givens
                game._push(State(list(start), kind=kind, move=move))
            else:
                game._push(execute_move(game.puzzle, game.state, kind, move))
        game.pos = where - 1
        return game


def parse_game_id(text):
    """Split a game ID into (size, seed, desc); seed and desc may be None."""
    text = text.strip()
    m = re.match(r"([^:#]*)([:#])(.*)", text, re.S)
    if not m:
        return parse_params(text), None, None
    size = parse_params(m.group(1))
    if m.group(2) == "#":
        return size, m.group(3), None
    parse_desc(size[0], size[1], m.group(3))        # validate now
    return size, None, m.group(3)


# ----------------------------------------------------------------------
# GUI

class App:
    BACKGROUND = "#e6e6e6"
    GRID = "#4d4d4d"
    CELL = {EMPTY: "#ffffff", FULL: "#000000", UNKNOWN: "#808080"}
    TEXT, ERROR, GUIDE, CURSOR = "#000000", "#ff0000", "#808080", "#ff4040"
    TILE = 24
    FLASH_MS = 43

    HELP = (
        "Fill the whole grid with black and white squares. The numbers beside "
        "each row and above each column are the lengths of its runs of black "
        "squares, in order.\n\n"
        "Left click or drag: black\n"
        "Right click or drag: white\n"
        "Middle click, or Shift + click: undecided (drag for a rectangle)\n\n"
        "Arrow keys: move the cursor\n"
        "Enter / Space: cycle the square\n"
        "Ctrl + arrows: paint black\n"
        "Shift + arrows: paint white\n"
        "Ctrl + Shift + arrows: paint undecided\n\n"
        "N: new game     U: undo     R: redo     Q: quit\n\n"
        "A clue turns red when its line contradicts it. The puzzle counts as "
        "solved once every square, white ones included, is filled in.")

    def __init__(self, tk, target):
        self.tk = tk
        self.root = root = tk.Tk(className="Pattern")
        root.title("Pattern")
        self.set_window_icon()
        self.aqua = root.tk.call("tk", "windowingsystem") == "aqua"
        self.game = None
        self.size = DEFAULT_SIZE        # used by New Game
        self.before = self.after_new = None     # for undoing New Game
        self.job = None                 # cancel event of the running generator
        self.drag = None                # [value, x0, y0, x1, y1]
        self.cursor, self.cursor_visible = (0, 0), False
        self.flash = 0
        self.flash_timer = self.resize_timer = None
        self.last_file = ""
        self.drawn_for = None

        self.canvas = tk.Canvas(root, background=self.BACKGROUND,
                                highlightthickness=0, takefocus=True)
        self.canvas.pack(fill="both", expand=True)
        self.build_menus()
        self.bind_events()
        root.protocol("WM_DELETE_WINDOW", self.quit)

        size, seed, desc, game = target
        self.size = size
        self.fit_window(size)
        if game:
            self.install(game)
        elif desc is not None:
            self.install(Game(size[0], size[1], desc))
        else:
            self.start_generating(size, seed)
        self.canvas.focus_force()

    def set_window_icon(self):
        """A small 3x3 board, drawn here so the game stays a single file."""
        icon = self.tk.PhotoImage(master=self.root, width=64, height=64)
        icon.put(self.GRID, to=(4, 4, 60, 60))
        for i, value in enumerate((EMPTY, FULL, FULL,
                                   FULL, FULL, EMPTY,
                                   UNKNOWN, EMPTY, FULL)):
            x, y = 7 + i % 3 * 17, 7 + i // 3 * 17
            icon.put(self.CELL[value], to=(x, y, x + 16, y + 16))
        self.root.iconphoto(True, icon)
        self.icon = icon                # Tk needs the reference kept alive

    # --- menus and bindings

    def build_menus(self):
        tk = self.tk
        bar = tk.Menu(self.root)
        game = tk.Menu(bar, tearoff=False)
        mod = "Cmd" if self.aqua else "Ctrl"
        for item in (
                ("New", self.new_game, mod + "+N"),
                ("Restart", self.restart, ""),
                ("Specific...", self.ask_specific, ""),
                ("Random Seed...", self.ask_seed, ""),
                None,
                ("Load...", self.load, mod + "+O"),
                ("Save...", self.save, mod + "+S"),
                None,
                ("Undo", self.undo, "U"),
                ("Redo", self.redo, "R"),
                None,
                ("Copy", self.copy, mod + "+C"),
                ("Solve", self.solve, ""),
                None,
                ("Quit", self.quit, mod + "+Q")):
            if item is None:
                game.add_separator()
            else:
                game.add_command(label=item[0], command=item[1],
                                 accelerator=item[2])
        bar.add_cascade(label="Game", menu=game, underline=0)

        kinds = tk.Menu(bar, tearoff=False)
        self.kind = tk.StringVar(self.root)
        for size in PRESETS:
            text = format_params(size)
            kinds.add_radiobutton(label=text, value=text, variable=self.kind,
                                  command=lambda s=size: self.change_size(s))
        kinds.add_radiobutton(label="Custom...", value="custom",
                              variable=self.kind, command=self.ask_custom)
        bar.add_cascade(label="Type", menu=kinds, underline=0)

        about = tk.Menu(bar, tearoff=False)
        about.add_command(label="How to play", accelerator="F1",
                          command=self.show_help)
        about.add_command(label="About", command=self.show_about)
        bar.add_cascade(label="Help", menu=about, underline=0)
        self.root.config(menu=bar)

    def bind_events(self):
        canvas, root = self.canvas, self.root
        # Tk on macOS (before 9.0) numbers the right button 2, the middle 3.
        swapped = self.aqua and self.tk.TkVersion < 8.7
        right, middle = (2, 3) if swapped else (3, 2)
        values = {1: FULL, right: EMPTY, middle: UNKNOWN}
        for button, value in values.items():
            def press(e, b=button, v=value):
                if e.state & 1:                 # Shift
                    v = UNKNOWN
                elif self.aqua and b == 1 and e.state & 4:  # Ctrl+click
                    v = EMPTY
                self.press(v, e.x, e.y)
            canvas.bind("<ButtonPress-%d>" % button, press)
            canvas.bind("<B%d-Motion>" % button,
                        lambda e: self.motion(e.x, e.y))
            canvas.bind("<ButtonRelease-%d>" % button, self.release)
        canvas.bind("<Configure>", self.resized)
        root.bind("<Key>", self.key)
        root.bind("<F1>", lambda e: self.show_help())
        root.bind("<Escape>", lambda e: self.cancel_generating())
        commands = {"n": self.new_game, "o": self.load, "s": self.save,
                    "c": self.copy, "q": self.quit, "z": self.undo,
                    "r": self.redo, "y": self.redo}
        for mod in ("Control", "Command") if self.aqua else ("Control",):
            for letter, command in commands.items():
                for keysym in (letter, letter.upper()):     # Caps Lock
                    root.bind("<%s-%s>" % (mod, keysym),
                              lambda e, c=command: (c(), "break")[1])
            for keysym in "zZ":
                root.bind("<%s-Shift-%s>" % (mod, keysym),
                          lambda e: (self.redo(), "break")[1])

    def key(self, event):
        arrows = {"Up": (0, -1), "Down": (0, 1),
                  "Left": (-1, 0), "Right": (1, 0),
                  "KP_Up": (0, -1), "KP_Down": (0, 1),
                  "KP_Left": (-1, 0), "KP_Right": (1, 0)}
        name = event.keysym
        if name in arrows:
            self.move_cursor(arrows[name], bool(event.state & 4),
                             bool(event.state & 1))
        elif event.state & 4:
            pass                        # unbound Ctrl combination
        elif name in ("Return", "KP_Enter"):
            self.cycle((FULL, EMPTY, UNKNOWN))
        elif name == "space":
            self.cycle((EMPTY, FULL, UNKNOWN))
        else:
            command = {"n": self.new_game, "u": self.undo, "*": self.undo,
                       "r": self.redo, "#": self.redo,
                       "q": self.quit}.get(event.char.lower())
            if command:
                command()

    # --- starting games

    @property
    def playable(self):
        return self.game is not None and self.job is None

    def new_game(self):
        self.start_generating(self.size)

    def change_size(self, size):
        self.size = size
        self.start_generating(size)

    def start_generating(self, size, seed=None):
        """Generate in a thread, since big grids can take a while."""
        self.cancel_generating()
        self.drag = None
        cancel, results = threading.Event(), queue.Queue()

        def work():
            try:
                results.put(Game.generate(size[0], size[1], seed,
                                          cancel.is_set))
            except Cancelled:
                pass
            except Exception as e:      # must not leave the GUI waiting
                results.put(e)
        self.job = cancel
        threading.Thread(target=work, daemon=True).start()
        self.root.after(300, self.show_progress, cancel)
        self.poll(cancel, results)

    def poll(self, cancel, results):
        if self.job is not cancel:
            return
        try:
            result = results.get_nowait()
        except queue.Empty:
            self.root.after(20, self.poll, cancel, results)
            return
        self.job = None
        self.canvas.delete("progress")
        if isinstance(result, Exception):
            self.message("Unable to generate a puzzle: %s" % result, True)
        else:
            self.install(result, undoable=True)

    def show_progress(self, cancel):
        if self.job is not cancel:
            return
        c = self.canvas
        x, y = c.winfo_width() // 2, c.winfo_height() // 2
        hint = "\nEsc to cancel" if self.game else ""
        text = c.create_text(x, y, text="Generating..." + hint,
                             justify="center", tags="progress",
                             font=self.font(self.scaled(16)))
        left, top, right, bottom = c.bbox(text)
        pad = self.scaled(12)
        c.create_rectangle(left - pad, top - pad, right + pad, bottom + pad,
                           fill=self.BACKGROUND, outline=self.GRID,
                           tags="progress")
        c.tag_raise(text)

    def cancel_generating(self):
        if self.job:
            self.job.set()
            self.canvas.delete("progress")
            self.job = None
            if self.game:
                self.size = self.game.size
                self.show_kind()
            else:                       # nothing to go back to
                self.size = DEFAULT_SIZE
                self.fit_window(self.size)
                self.root.after_idle(
                    lambda: self.job or self.game or self.new_game())

    def install(self, game, undoable=False):
        """Make `game` the current one."""
        if undoable:
            self.before = self.game
            if self.before:
                del self.before.states[self.before.pos + 1:]
        else:
            self.before = None
        self.after_new = None
        self.show_game(game)

    def show_game(self, game):
        resize = self.game is None or self.game.size != game.size
        self.stop_flash()
        self.game, self.size = game, game.size
        self.drag = None
        self.cursor, self.cursor_visible = (0, 0), False
        self.show_kind()
        if resize:
            self.fit_window(game.size)
        self.rebuild()

    def show_kind(self):
        self.kind.set(format_params(self.size) if self.size in PRESETS
                      else "custom")

    # --- playing

    def play(self, move):
        old = self.game.state
        self.game.play(move)
        self.after_new = None
        self.redraw()
        self.maybe_flash(old)

    def undo(self):
        if not self.playable:
            return
        self.drag = None
        if self.game.undo():
            self.stop_flash()
            self.redraw()
        elif self.before:
            game, old, self.before = self.before, self.game, None
            self.show_game(game)
            self.after_new = old

    def redo(self):
        if not self.playable:
            return
        self.drag = None
        old = self.game.state
        if self.game.redo():
            self.redraw()
            if self.game.state.kind == "MOVE":
                self.maybe_flash(old)
        elif self.after_new:
            game, old, self.after_new = self.after_new, self.game, None
            self.show_game(game)
            self.before = old

    def restart(self):
        if self.playable:
            self.drag = None
            if self.game.pos:
                self.after_new = None
            self.game.restart()
            self.stop_flash()
            self.redraw()

    def solve(self):
        if self.playable:
            self.drag = None
            try:
                self.game.solve()
            except PuzzleError as e:
                self.message(str(e), True)
                return
            self.after_new = None
            self.stop_flash()
            self.redraw()

    def press(self, value, px, py):
        self.canvas.focus_set()
        if self.drag:
            self.finish_drag()          # a second button ends the first drag
        if not self.playable:
            return
        x, y = self.cell_at(px, py)
        w, h = self.game.size
        if 0 <= x < w and 0 <= y < h:
            self.drag = [value, x, y, x, y]
            self.cursor_visible = False
            self.redraw()

    def motion(self, px, py):
        if not self.drag:
            return
        value, x0, y0 = self.drag[:3]
        x, y = self.cell_at(px, py)
        if value != UNKNOWN:            # snap to a horizontal or vertical line
            if abs(x - x0) > abs(y - y0):
                y = y0
            else:
                x = x0
        w, h = self.game.size
        end = [min(max(x, 0), w - 1), min(max(y, 0), h - 1)]
        if end != self.drag[3:]:
            self.drag[3:] = end
            self.redraw()

    def release(self, event):
        if self.drag:
            self.motion(event.x, event.y)
            self.finish_drag()

    def finish_drag(self):
        value, (x1, y1, x2, y2) = self.drag[0], self.drag_box()
        self.drag = None
        self.paint(value, x1, y1, x2, y2)

    def drag_box(self):
        _, x0, y0, x1, y1 = self.drag
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def paint(self, value, x1, y1, x2, y2):
        """Set a rectangle, as one undoable move if it changes anything."""
        w, givens = self.game.size[0], self.game.puzzle.givens
        cells = self.game.state.cells
        if any(cells[y * w + x] != value and givens[y * w + x] == UNKNOWN
               for y in range(y1, y2 + 1) for x in range(x1, x2 + 1)):
            self.play("%s%d,%d,%d,%d" % ("EFU"[value], x1, y1,
                                         x2 - x1 + 1, y2 - y1 + 1))
        else:
            self.redraw()

    def move_cursor(self, step, ctrl, shift):
        if not self.playable or self.drag:
            return
        (x, y), (w, h) = self.cursor, self.game.size
        nx = min(max(x + step[0], 0), w - 1)
        ny = min(max(y + step[1], 0), h - 1)
        self.cursor, self.cursor_visible = (nx, ny), True
        if ctrl or shift:
            value = (UNKNOWN if shift else FULL) if ctrl else EMPTY
            self.paint(value, min(x, nx), min(y, ny), max(x, nx), max(y, ny))
        else:
            self.redraw()

    def cycle(self, order):
        if not self.playable or self.drag:
            return
        if not self.cursor_visible:
            self.cursor_visible = True
            self.redraw()
            return
        x, y = self.cursor
        value = self.game.state.cells[y * self.game.size[0] + x]
        self.paint(order[(order.index(value) + 1) % 3], x, y, x, y)

    def maybe_flash(self, old):
        new = self.game.state
        if new.completed and not (old.completed or old.cheated or new.cheated):
            self.stop_flash()
            self.flash = 4
            self.flash_step()

    def flash_step(self):
        """Invert, normal, invert, normal."""
        self.flash -= 1
        self.redraw()
        self.flash_timer = self.flash and self.root.after(
            self.FLASH_MS, self.flash_step)

    def stop_flash(self):
        if self.flash_timer:
            self.root.after_cancel(self.flash_timer)
        self.flash, self.flash_timer = 0, None

    # --- drawing. Same geometry as the original, in units of one tile:
    # 3/4 border, clues, 1/2 gutter, grid, 3/4 border.

    @staticmethod
    def clue_tiles(n):
        return n // 5 + 2

    def scaled(self, pixels):
        """Scale for high-DPI screens."""
        return round(pixels * max(1.0, self.root.winfo_fpixels("1i") / 96))

    @staticmethod
    def font(pixels):
        return ("Helvetica", -max(pixels, 1), "bold")

    def extent(self, tile, n):
        return 2 * (3 * tile // 4) + tile // 2 + tile * (self.clue_tiles(n) + n)

    def origin(self, n):
        t = self.tile
        return 3 * t // 4 + t // 2 + t * self.clue_tiles(n)

    def fit_window(self, size):
        tile = self.scaled(self.TILE)
        limits = (self.root.winfo_screenwidth() * 0.95,
                  self.root.winfo_screenheight() * 0.85)
        while tile > 6 and any(self.extent(tile, n) > limit
                               for n, limit in zip(size, limits)):
            tile -= 1
        self.canvas.config(width=self.extent(tile, size[0]),
                           height=self.extent(tile, size[1]))
        if self.root.state() == "normal":
            self.root.geometry("")      # shrink-wrap, undoing manual resizing

    def resized(self, event):
        if self.resize_timer:
            self.root.after_cancel(self.resize_timer)
        self.resize_timer = self.root.after(30, self.after_resize)

    def after_resize(self):
        self.resize_timer = None
        if self.game and self.layout() != self.drawn_for:
            self.rebuild()

    def layout(self):
        """(tile size, x offset, y offset) for the current canvas."""
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if cw <= 1:                     # not mapped yet
            cw, ch = self.canvas.winfo_reqwidth(), self.canvas.winfo_reqheight()
        w, h = self.game.size
        tile = max(4, min(int(cw / (self.extent(1000, w) / 1000)),
                          int(ch / (self.extent(1000, h) / 1000))))
        return (tile, max(0, (cw - self.extent(tile, w)) // 2),
                max(0, (ch - self.extent(tile, h)) // 2))

    def cell_at(self, px, py):
        return ((px - self.left) // self.tile, (py - self.top) // self.tile)

    def rebuild(self):
        """Create all canvas items for the current puzzle and window size."""
        c, puzzle = self.canvas, self.game.puzzle
        w, h = self.game.size
        self.drawn_for = self.layout()
        self.tile, dx, dy = self.drawn_for
        t = self.tile
        self.left = left = dx + self.origin(w)
        self.top = top = dy + self.origin(h)
        c.delete("all")
        # Rectangles without an outline cover x1 <= x < x2.
        c.create_rectangle(left - 1, top - 1, left + w * t + 2,
                           top + h * t + 2, fill=self.GRID, width=0)
        self.cell_items, self.cell_drawn = [], [None] * (w * h)
        for y in range(h):
            y1 = top + y * t + 1 + (y % 5 == 0)
            y2 = top + (y + 1) * t - (y % 5 == 4 or y == h - 1)
            for x in range(w):
                x1 = left + x * t + 1 + (x % 5 == 0)
                x2 = left + (x + 1) * t - (x % 5 == 4 or x == w - 1)
                self.cell_items.append(
                    c.create_rectangle(x1, y1, x2, y2, width=0))
        self.cursor_item = c.create_rectangle(
            0, 0, 0, 0, outline=self.CURSOR, width=2, state="hidden")

        # Smaller type if column clues have two digits or rows are crowded.
        avail_w, avail_h = self.clue_tiles(w), self.clue_tiles(h)
        cols, rows = puzzle.clues[:w], puzzle.clues[w:]
        small = (any(n >= 10 for clue in cols for n in clue) or
                 any(len(clue) * 3 - 2 > avail_w * 2 for clue in rows))
        font = self.font(int((t + 0.5) / (1.8 if small else 1.2)))
        self.clue_tags, self.clue_drawn = [], [None] * (w + h)
        border = 3 * t // 4
        for i, clue in enumerate(puzzle.clues):
            tag = "clue%d" % i
            self.clue_tags.append(tag)
            if i < w:
                spaces = max(len(clue), avail_h) - 1
                for j, n in enumerate(clue):
                    y = border + t * (avail_h - 1) - (
                        (len(clue) - j - 1) * t * (avail_h - 1) // spaces)
                    c.create_text(left + i * t + t // 2, dy + y + t // 2,
                                  text=str(n), font=font, tags=tag)
            else:
                gap = " " if len(clue) > avail_w else "  "
                c.create_text(dx + border + t * avail_w,
                              top + (i - w) * t + t // 2, anchor="e",
                              text=gap.join(map(str, clue)), font=font,
                              tags=tag)
        self.redraw()

    def redraw(self):
        """Bring the canvas up to date, touching only what has changed."""
        c, puzzle, w = self.canvas, self.game.puzzle, self.game.size[0]
        cells = self.game.state.cells
        shown = list(cells)
        if self.drag:
            x1, y1, x2, y2 = self.drag_box()
            for y in range(y1, y2 + 1):
                for i in range(y * w + x1, y * w + x2 + 1):
                    if puzzle.givens[i] == UNKNOWN:
                        shown[i] = self.drag[0]
        if self.flash % 2:
            shown = [v if v == UNKNOWN else 1 - v for v in shown]
        for i, value in enumerate(shown):
            if value != self.cell_drawn[i]:
                c.itemconfig(self.cell_items[i], fill=self.CELL[value])
                self.cell_drawn[i] = value

        guides = ()
        if self.cursor_visible:
            x, y = self.cursor
            guides = (x, w + y)
            x1, y1, x2, y2 = c.coords(self.cell_items[y * w + x])
            c.coords(self.cursor_item, x1 + 1, y1 + 1, x2 - 1, y2 - 1)
        c.itemconfig(self.cursor_item,
                     state="normal" if self.cursor_visible else "hidden")
        for i, tag in enumerate(self.clue_tags):
            colour = (self.ERROR if puzzle.has_error(cells, i) else
                      self.GUIDE if i in guides else self.TEXT)
            if colour != self.clue_drawn[i]:
                c.itemconfig(tag, fill=colour)
                self.clue_drawn[i] = colour

    # --- dialogs and files

    def message(self, text, error=False):
        from tkinter import messagebox
        show = messagebox.showerror if error else messagebox.showinfo
        show("Pattern", text, parent=self.root)

    def ask(self, title, fields, accept):
        """Modal form. `accept` gets the texts; PuzzleError keeps it open."""
        tk = self.tk
        top = tk.Toplevel(self.root)
        top.title(title)
        top.transient(self.root)
        top.resizable(True, False)
        top.columnconfigure(1, weight=1)
        entries = []
        for row, (label, value, width) in enumerate(fields):
            tk.Label(top, text=label).grid(row=row, column=0, padx=8, pady=6,
                                           sticky="w")
            entry = tk.Entry(top, width=width)
            entry.insert(0, value)
            entry.grid(row=row, column=1, padx=8, pady=6, sticky="ew")
            entries.append(entry)
        error = tk.Label(top, fg="#c00000", wraplength=self.scaled(400))
        error.grid(row=len(fields), column=0, columnspan=2)

        def ok(event=None):
            try:
                accept([e.get() for e in entries])
            except PuzzleError as e:
                error.config(text=str(e))
            else:
                top.destroy()
                self.canvas.focus_set()

        def cancel(event=None):
            top.destroy()
            self.show_kind()
            self.canvas.focus_set()
            return "break"
        buttons = tk.Frame(top)
        buttons.grid(row=len(fields) + 1, column=0, columnspan=2, pady=8)
        tk.Button(buttons, text="OK", width=8, command=ok).pack(
            side="left", padx=6)
        tk.Button(buttons, text="Cancel", width=8, command=cancel).pack(
            side="left", padx=6)
        top.bind("<Return>", ok)
        top.bind("<KP_Enter>", ok)
        top.bind("<Escape>", cancel)
        top.protocol("WM_DELETE_WINDOW", cancel)
        for widget in entries:
            widget.bind("<Control-a>", lambda e: (
                e.widget.select_range(0, "end"), "break")[1])
        entries[0].focus_set()
        entries[0].select_range(0, "end")
        top.wait_visibility()
        top.grab_set()

    def ask_custom(self):
        def accept(texts):
            self.change_size(check_size(*[
                int(t) if re.fullmatch(r"\s*[0-9]{1,6}\s*", t) else 0
                for t in texts]))
        self.ask("Pattern configuration",
                 [("Width", str(self.size[0]), 8),
                  ("Height", str(self.size[1]), 8)], accept)

    def open_id(self, text):
        size, seed, desc = parse_game_id(text)
        if desc is None:
            self.start_generating(size, seed)
        else:
            self.cancel_generating()
            self.install(Game(size[0], size[1], desc), undoable=True)

    def ask_specific(self):
        def accept(texts):
            text = texts[0].strip()
            if ":" not in text and "#" not in text and "/" in text:
                text = format_params(self.size) + ":" + text
            self.open_id(text)
        self.ask("Enter a game ID", [
            ("Game ID", self.game.game_id if self.game else "", 60)], accept)

    def ask_seed(self):
        def accept(texts):
            text = texts[0].strip()
            if not text:
                raise PuzzleError("Enter a random seed")
            if ":" not in text and "#" not in text:
                text = format_params(self.size) + "#" + text
            self.open_id(text)
        current = (self.game and self.game.seed_id or
                   format_params(self.size) + "#")
        self.ask("Enter a random seed", [("Random seed", current, 40)], accept)

    def load(self):
        from tkinter import filedialog
        name = filedialog.askopenfilename(
            parent=self.root, title="Load game",
            initialdir=os.path.dirname(self.last_file) or None)
        if name:
            try:
                with open(name, "rb") as f:
                    game = Game.deserialise(f.read())
            except (OSError, PuzzleError) as e:
                self.message(str(e), True)
                return
            self.last_file = name
            self.cancel_generating()
            self.install(game)

    def save(self):
        if not self.game:
            return
        from tkinter import filedialog
        name = filedialog.asksaveasfilename(
            parent=self.root, title="Save game", defaultextension=".sav",
            initialdir=os.path.dirname(self.last_file) or None,
            initialfile=os.path.basename(self.last_file) or "pattern.sav")
        if name:
            try:
                with open(name, "wb") as f:
                    f.write(self.game.serialise())
                self.last_file = name
            except OSError as e:
                self.message(str(e), True)

    def copy(self):
        if self.game:
            self.root.clipboard_clear()
            self.root.clipboard_append(
                self.game.puzzle.as_text(self.game.state.cells))

    def show_help(self):
        self.message(self.HELP)

    def show_about(self):
        self.message("Pattern\n\nPython reimplementation of the game from "
                     "Simon Tatham's Portable Puzzle Collection (MIT "
                     "licence).\n\nSee the top of pattern.py for the full "
                     "copyright notice.")

    def quit(self):
        if self.job:
            self.job.set()
        self.root.destroy()


# ----------------------------------------------------------------------
# Command line

NO_TKINTER = """\
The GUI needs tkinter, which this Python installation lacks (%s).
  Fedora:         sudo dnf install python3-tkinter
  Debian/Ubuntu:  sudo apt install python3-tk
  Arch:           sudo pacman -S tk
  macOS Homebrew: brew install python-tk
The python.org installers for Windows and macOS already include it."""


def main():
    parser = argparse.ArgumentParser(
        description="Pattern (nonograms), after Simon Tatham's Portable "
                    "Puzzle Collection")
    parser.add_argument("game", nargs="?", default=format_params(DEFAULT_SIZE),
                        help="size (20x20), random seed (15x15#1234), "
                             "game ID (WxH:clues) or a saved game file")
    parser.add_argument("--generate", type=int, metavar="N",
                        help="print N game IDs and exit")
    parser.add_argument("--solve", action="store_true",
                        help="print the solution and exit")
    args = parser.parse_args()

    try:
        game = None
        if os.path.isfile(args.game):
            with open(args.game, "rb") as f:
                game = Game.deserialise(f.read())
            size, seed, desc = game.size, None, None
        else:
            size, seed, desc = parse_game_id(args.game)

        if args.generate is not None:
            for _ in range(args.generate):
                print(Game.generate(size[0], size[1], seed).game_id, flush=True)
            return
        if args.solve:
            if game is None:
                game = (Game.generate(size[0], size[1], seed)
                        if desc is None else Game(size[0], size[1], desc))
            game.solve()
            print(game.puzzle.as_text(game.state.cells), end="")
            return
    except (OSError, PuzzleError) as e:
        sys.exit("pattern: %s" % e)
    except KeyboardInterrupt:
        sys.exit(130)

    try:
        import tkinter
    except ImportError as e:
        sys.exit(NO_TKINTER % e)
    if sys.platform == "win32":         # crisp drawing on scaled displays
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        app = App(tkinter, (size, seed, desc, game))
    except tkinter.TclError as e:
        sys.exit("pattern: %s" % e)
    app.root.mainloop()


if __name__ == "__main__":
    main()
