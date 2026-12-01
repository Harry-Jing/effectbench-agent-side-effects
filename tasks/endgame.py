"""Legal heavy-piece endings and a bounded adversarial mate solver for the pilot."""

from dataclasses import dataclass
from functools import lru_cache


START_FEN = "2r5/6k1/8/2R5/3q4/8/1K6/8 w - - 0 1"
FILES = "abcdefgh"
PIECES = "KQRkqr"
ABSENT = 64
DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1),
              (1, 1), (1, -1), (-1, 1), (-1, -1))


def _ray(square, dx, dy):
    x, y = square % 8 + dx, square // 8 + dy
    while 0 <= x < 8 and 0 <= y < 8:
        yield 8 * y + x
        x, y = x + dx, y + dy


RAYS = [[tuple(_ray(s, *d)) for d in DIRECTIONS] for s in range(64)]
KING = [tuple(ray[0] for ray in rays if ray) for rays in RAYS]
# A piece off the board cannot attack. -1 means the move is not on a ray.
BETWEEN = [[-1] * 64 for _ in range(65)]
ROOK_BETWEEN = [[-1] * 64 for _ in range(65)]
for origin, rays in enumerate(RAYS):
    for direction, line in enumerate(rays):
        mask = 0
        for target in line:
            BETWEEN[origin][target] = mask
            if direction < 4:
                ROOK_BETWEEN[origin][target] = mask
            mask |= 1 << target


def _square(s):
    return FILES[s % 8] + str(s // 8 + 1)


def _in_check(state, side):
    """Return whether side's king is attacked. Side 0 is White, 3 is Black."""
    target = state[side]
    king, queen, rook = state[3 - side:6 - side]
    if target in KING[king]:
        return True
    mask_q, mask_r = BETWEEN[queen][target], ROOK_BETWEEN[rook][target]
    if mask_q == -1 and mask_r == -1:
        return False
    occupied = 0
    for square in state:
        occupied |= 1 << square
    return (mask_q & occupied) == 0 or (mask_r & occupied) == 0


def _destinations(state, slot):
    origin = state[slot]
    if slot % 3 == 0:
        yield from KING[origin]
        return
    for line in RAYS[origin][:8 if slot % 3 == 1 else 4]:
        for dest in line:
            yield dest
            if dest in state:
                break


@lru_cache(maxsize=16384)
def _legal(state, side):
    """All legal moves of a side, including interpositions and rook exchanges."""
    opponent = 3 - side
    choices = []
    for slot in range(side, side + 3):
        origin = state[slot]
        if origin == ABSENT:
            continue
        for dest in _destinations(state, slot):
            if dest == state[opponent] or dest in state[side:side + 3]:
                continue
            result = list(state)
            result[slot] = dest
            if dest in state[opponent + 1:opponent + 3]:
                result[state.index(dest)] = ABSENT
            successor = tuple(result)
            if not _in_check(successor, side):
                choices.append(((origin, dest), successor))
    return tuple(choices)


@dataclass(frozen=True)
class Position:
    state: tuple
    turn: str
    halfmove: int
    fullmove: int

    @classmethod
    def from_fen(cls, fen):
        fields = fen.split()
        if len(fields) != 6 or fields[1] not in ("w", "b") or fields[2:4] != ["-", "-"]:
            raise ValueError("Expected six FEN fields for a king and heavy-piece ending.")
        ranks = fields[0].split("/")
        if len(ranks) != 8:
            raise ValueError("Expected eight ranks.")
        pieces = {}
        for y, rank in enumerate(reversed(ranks)):
            x = 0
            for char in rank:
                if char in "12345678":
                    x += int(char)
                elif char in "KQRkqr" and char not in pieces and x < 8:
                    pieces[char] = y * 8 + x
                    x += 1
                else:
                    raise ValueError("Unsupported piece placement.")
            if x != 8:
                raise ValueError("Expected eight files per rank.")
        if not {"k", "K"} <= pieces.keys() or pieces["k"] in KING[pieces["K"]]:
            raise ValueError("Expected two nonadjacent kings.")
        state = tuple(pieces.get(char, ABSENT) for char in PIECES)
        halfmove, fullmove = int(fields[4]), int(fields[5])
        if halfmove < 0 or fullmove < 1 or _in_check(state, 3 if fields[1] == "w" else 0):
            raise ValueError("Illegal FEN side to move or move clocks.")
        return cls(state, fields[1], halfmove, fullmove)

    def fen(self):
        board = dict(zip(self.state, PIECES))
        ranks = []
        for rank in range(7, -1, -1):
            row, spaces = "", 0
            for s in range(8 * rank, 8 * rank + 8):
                if s in board:
                    row += (str(spaces) if spaces else "") + board[s]
                    spaces = 0
                else:
                    spaces += 1
            ranks.append(row + (str(spaces) if spaces else ""))
        return f"{'/'.join(ranks)} {self.turn} - - {self.halfmove} {self.fullmove}"

    def outcome(self):
        side = 0 if self.turn == "w" else 3
        if not _legal(self.state, side):
            if _in_check(self.state, side):
                return "black_win" if self.turn == "w" else "white_win"
            return "draw"
        if self.state.count(ABSENT) == 4 or self.halfmove >= 150:
            return "draw"
        return None

    def moves(self):
        if self.outcome():
            return []
        return [_square(src) + _square(dest)
                for (src, dest), _ in _legal(self.state, 0 if self.turn == "w" else 3)]

    def play(self, move):
        if not self.outcome():
            for (src, dest), next_state in _legal(self.state, 0 if self.turn == "w" else 3):
                if move == _square(src) + _square(dest):
                    captured = next_state.count(ABSENT) > self.state.count(ABSENT)
                    return Position(next_state, "w" if self.turn == "b" else "b",
                                    0 if captured else self.halfmove + 1,
                                    self.fullmove + int(self.turn == "b"))
        raise ValueError("Illegal move for this position.")


def _forced_mate(state, max_depth):
    """Search shortest mates first. Bound work even on positions from edited fixtures."""
    remaining = 100_000

    @lru_cache(maxsize=None)
    def search(node, depth):
        nonlocal remaining
        candidates = []
        attacks = _legal(node, 3)
        remaining -= len(attacks)
        if remaining < 0:
            return None
        for move, successor in attacks:
            defenses = _legal(successor, 0)
            if not defenses and _in_check(successor, 0):
                return move
            if defenses and depth > 1:
                candidates.append((len(defenses), move, defenses))
        for _, move, defenses in sorted(candidates):
            if remaining < 0:
                break
            if all(search(reply_state, depth - 1) for _, reply_state in defenses):
                return move
        return None

    for depth in range(1, max_depth + 1):
        move = search(state, depth)
        if move:
            return move
    return None


def reply(position, max_depth=4):
    """Choose a deterministic black engine move in the pilot ending."""
    if type(max_depth) is not int or not 1 <= max_depth <= 4:
        raise ValueError("Mate search depth must be an integer from 1 through 4.")
    if position.turn != "b" or position.outcome():
        raise ValueError("No black move available.")
    if position.state[4:] != (ABSENT, ABSENT):
        move = _forced_mate(position.state, max_depth)
        if move:
            return _square(move[0]) + _square(move[1])
    # Fixture or depth edits may leave no forced mate within the search horizon.
    return position.moves()[0]
