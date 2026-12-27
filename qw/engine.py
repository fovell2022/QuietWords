"""Spaced retrieval with per-word deadlines and bounded in-round practice."""
from __future__ import annotations

import random
from dataclasses import dataclass, field

WEIGHT_DEFAULT = 1.0
WEIGHT_DOWN = 0.55     # know: easier than before
WEIGHT_FUZZY = 1.25    # fuzzy / unsure: a little harder
WEIGHT_UP = 1.8        # unknown: clearly hard
WEIGHT_MIN = 0.15
WEIGHT_MAX = 8.0

RATING_KNOW = "know"
RATING_FUZZY = "fuzzy"
RATING_UNKNOWN = "unknown"
RATINGS = (RATING_KNOW, RATING_FUZZY, RATING_UNKNOWN)
_WEIGHT_FACTORS = {
    RATING_KNOW: WEIGHT_DOWN,
    RATING_FUZZY: WEIGHT_FUZZY,
    RATING_UNKNOWN: WEIGHT_UP,
}

# Legacy fallback for imported records without usable timestamps.
LADDER_DAYS = (1, 3, 7, 18, 45, 120)
STEPS = len(LADDER_DAYS)

CHECK_GAP = 3      # draws between learning checks of a new word
CHECK_GAP_LONG = 6  # draws after another "unknown" on the same new word
NEW_ACTIVE_LIMIT = 5  # new words allowed in the learning window at once
RELEARN_GAP = 4    # draws before a missed review word comes back
FUZZY_SETTLE = 2   # consecutive fuzzy rechecks before a timed retry
MAX_NEW_TRIES = 6  # also bound alternating know / fuzzy / unknown answers

# Past this many new words a day the review debt grows faster than it clears;
# the app only warns, it never blocks.
NEW_SOFT_LIMIT = 100


def adjust_weight(weight: float, rating: str) -> float:
    """Apply one rating (know / fuzzy / unknown) to a weight."""
    base = weight if weight and weight > 0 else WEIGHT_DEFAULT
    nxt = base * _WEIGHT_FACTORS.get(rating, WEIGHT_UP)
    return round(max(WEIGHT_MIN, min(WEIGHT_MAX, nxt)), 3)


def weight_ratio(weight: float) -> float:
    """Rough relative difficulty (1.0 = baseline), used for UI copy."""
    return round(weight / WEIGHT_DEFAULT, 2)


def interval_days(step: int) -> int:
    """Days to wait after reaching ``step`` (1-based)."""
    step = max(1, min(int(step), STEPS))
    return LADDER_DAYS[step - 1]


MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR
MAX_INTERVAL = 180 * DAY


@dataclass(frozen=True)
class Schedule:
    step: int
    delay: int

    @property
    def label(self) -> str:
        if self.delay >= DAY and self.delay % DAY == 0:
            return f"{self.delay // DAY} 天后"
        if self.delay >= HOUR and self.delay % HOUR == 0:
            return f"{self.delay // HOUR} 小时后"
        return f"{self.delay // MINUTE} 分钟后"


def schedule(word, action: str, now: float) -> Schedule:
    """Compute the next real deadline, including a fallback if a round stops.

    R(t) = 0.9 ** (t / interval) is a relative forgetting model, not a
    measured recall probability. The last scheduled interval is our scale.
    The bounded bonus only applies to successful delayed retrieval.
    """
    if action == "learned_fast":
        return Schedule(1, DAY)
    if action == "learned":
        return Schedule(1, 4 * HOUR)
    if action in ("new_fuzzy", "fuzzy_again", "learned_fuzzy", "relearn_fuzzy"):
        return Schedule(0 if not word.learned else 1, 30 * MINUTE)
    if action in ("new_retry", "deferred", "due_fail_again", "due_fail"):
        return Schedule(0 if not word.learned else 1, 10 * MINUTE)
    if action in ("confirm_again", "relearn_ok"):
        return Schedule(1 if word.learned or action == "relearn_ok" else 0, HOUR)
    if action not in ("due_ok", "due_fuzzy"):
        raise ValueError(f"Unknown scheduling action: {action}")

    step = max(1, min(word.step, STEPS))
    last = word.last_review_at if word.last_review_at is not None else word.learned_at
    if last is None or word.next_due_at is None:
        interval = interval_days(step) * DAY if word.learned else 10 * MINUTE
    else:
        interval = max(10 * MINUTE, word.next_due_at - last)
        if not word.learned:
            # An old review date may predate a manual return to learning.
            interval = min(interval, HOUR)
        elif word.last_review_at is None and step == 1 and interval > DAY:
            # Resetting a mature card preserves the original learned_at.
            # The time since acquisition is not its new review interval.
            interval = DAY
            last = word.next_due_at - DAY
    if action == "due_fuzzy":
        # Even a very mature word should return soon when recall is uncertain.
        minutes = max(30, min(2 * DAY // MINUTE, round(interval / (3 * MINUTE))))
        if minutes >= 60:
            minutes = round(minutes / 60) * 60
        return Schedule(max(int(word.learned), step - 1), minutes * MINUTE)
    if interval < DAY:
        return Schedule(1, 4 * HOUR if interval < HOUR else DAY)

    elapsed = max(0, now - last) if last is not None else interval
    recall = 0.9 ** (elapsed / interval)
    bonus = min(0.45, max(0.0, (0.9 - recall) * 2.5))
    miss_rate = word.fail_count / (word.review_count + 3)
    difficulty = min(1.0, 0.6 * miss_rate + 0.4 * min(word.weight / 3, 1.0))
    factor = 2.65 - 1.25 * difficulty + bonus
    days = max(2, round(interval * factor / DAY))
    return Schedule(min(STEPS, step + 1), min(MAX_INTERVAL, days * DAY))


def remaining_quota(cap: int, used: int) -> int | None:
    """None means unlimited. Zero remaining means reviews only."""
    return max(0, cap - used) if cap > 0 else None


def plan_round(size: int, due: int, left_new: int,
               new_quota: int | None = None) -> tuple[int, int]:
    """Fill the requested budget with due reviews before any new words."""
    size = max(0, int(size))
    reviews = min(max(0, int(due)), size)
    fresh = min(size - reviews, max(0, int(left_new)))
    if new_quota is not None:
        fresh = min(fresh, max(0, int(new_quota)))
    return reviews, fresh


def suggest_round(due: int, new_target: int, left_new: int,
                  new_quota: int | None = None) -> int:
    """Include all due reviews plus as many new words as the quota allows."""
    return max(0, int(due)) + plan_round(new_target, 0, left_new, new_quota)[1]

def pick_dock_edge(
    x: int,
    y: int,
    w: int,
    h: int,
    work_area: tuple[int, int, int, int],
    snap: int,
) -> str | None:
    """Return the screen edge a window is close to or has been pushed past.

    Gaps are signed: positive while the window sits inside the work area and
    negative once an edge is dragged beyond it. Dragging the card by its
    middle to the screen border pushes most of it off-screen, so overshoot
    still means "dock here".
    """
    left, top, right, bottom = work_area
    gaps = {
        "left": x - left,
        "right": right - (x + w),
        "top": y - top,
        "bottom": bottom - (y + h),
    }
    edge, gap = min(gaps.items(), key=lambda item: item[1])
    return edge if gap <= snap else None


@dataclass
class Round:
    """One study round: new words to learn plus the reviews that are due.

    ``next_word()`` hands out a word id and its kind:

    * ``new``    - first exposure (meaning hidden until revealed);
    * ``recheck``- a new word coming back after fuzzy / unknown;
    * ``due``    - a scheduled review;
    * ``relearn``- a review that was just missed and is being re-checked.
    """

    new_ids: list[int]
    due_ids: list[int]
    passes: dict[int, int] = field(default_factory=dict)
    pending: dict[int, int] = field(default_factory=dict)
    relearn: dict[int, int] = field(default_factory=dict)
    soft: dict[int, int] = field(default_factory=dict)
    unknowns: dict[int, int] = field(default_factory=dict)
    tries: dict[int, int] = field(default_factory=dict)
    first_sight: set[int] = field(default_factory=set)
    new_done: int = 0
    due_done: int = 0
    graded: int = 0
    correct: int = 0
    _fresh: list[int] = field(default_factory=list, repr=False)
    _due: list[int] = field(default_factory=list, repr=False)
    _done: set[int] = field(default_factory=set, repr=False)
    _last_pending: bool = field(default=False, repr=False)
    seen_ids: list[int] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._fresh = list(self.new_ids)
        self._due = list(self.due_ids)

    # ------------------------------------------------------------ state
    @property
    def new_total(self) -> int:
        return len(self.new_ids)

    @property
    def due_total(self) -> int:
        return len(self.due_ids)

    @property
    def total(self) -> int:
        return self.new_total + self.due_total

    @property
    def finished(self) -> bool:
        return self.new_done >= self.new_total and self.due_done >= self.due_total

    @property
    def progress(self) -> int:
        return self.new_done + self.due_done

    def _kind(self, word_id: int) -> str:
        if word_id in self.relearn:
            return "relearn"
        if word_id in self.passes:
            return "recheck"
        if word_id in self.new_ids:
            return "new"
        return "due"

    def remove(self, word_id: int) -> None:
        """Drop a deleted or manually reclassified card from an open round."""
        if word_id in self._done:
            return
        for pool in (self.new_ids, self.due_ids, self._fresh, self._due):
            if word_id in pool:
                pool.remove(word_id)
        self.first_sight.discard(word_id)
        for state in (self.passes, self.pending, self.relearn, self.soft,
                      self.unknowns, self.tries):
            state.pop(word_id, None)

    def defer_if_alone(self, word_id: int) -> bool:
        """Use the saved deadline instead of testing the just-shown answer."""
        if self._fresh or self._due or list(self.pending) != [word_id]:
            return False
        del self.pending[word_id]
        self._done.add(word_id)
        if word_id in self.new_ids:
            self.new_done += 1
        else:
            self.due_done += 1
        return True

    # ------------------------------------------------------------ draw
    def _active_new_count(self) -> int:
        """New words already shown this round and not graduated yet."""
        fresh = set(self._fresh)
        return sum(1 for wid in self.new_ids
                   if wid not in fresh and wid not in self._done)

    def _can_take_new(self) -> bool:
        return bool(self._fresh) and self._active_new_count() < NEW_ACTIVE_LIMIT

    def _draw_other(self, rng: random.Random | None) -> tuple[int, str] | None:
        if self._due:
            return self._due.pop(0), "due"
        if self._can_take_new():
            rng = rng or random
            wid = rng.choice(self._fresh)
            self._fresh.remove(wid)
            return wid, "new"
        return None

    def next_word(self, rng: random.Random | None = None) -> tuple[int, str] | None:
        """Advance one draw and return ``(word_id, kind)``.

        Short-term rechecks (``pending``) are interleaved with due reviews
        and new words, and at most ``NEW_ACTIVE_LIMIT`` new words may be in
        the learning window at once.  A few words repeatedly rated
        fuzzy/unknown therefore neither starve the rest of the round nor
        let the round pile up unlimited new words.
        """
        for wid in list(self.pending):
            self.pending[wid] = max(0, self.pending[wid] - 1)
        ready = [wid for wid, left in self.pending.items() if left <= 0]
        has_other = bool(self._due or self._can_take_new())
        if ready and (not self._last_pending or not has_other):
            wid = ready[0]
            del self.pending[wid]
            self._last_pending = True
            return wid, self._kind(wid)
        other = self._draw_other(rng)
        if other is not None:
            self._last_pending = False
            return other
        if ready:
            wid = ready[0]
            del self.pending[wid]
            self._last_pending = True
            return wid, self._kind(wid)
        if self.pending:
            # Only waiting words are left: show the closest one now.
            wid = min(self.pending, key=lambda k: self.pending[k])
            del self.pending[wid]
            self._last_pending = True
            return wid, self._kind(wid)
        return None

    # ------------------------------------------------------------ grade
    def grade(self, word_id: int, rating: str) -> str:
        """Record one rating (know / fuzzy / unknown).

        Returns an action string so the caller knows what to persist.
        """
        if word_id in self._done or rating not in _WEIGHT_FACTORS:
            return "ignored"
        if word_id not in self.seen_ids:
            self.seen_ids.append(word_id)
        self.graded += 1
        if rating == RATING_KNOW:
            self.correct += 1
        if word_id in self.new_ids:
            self.tries[word_id] = self.tries.get(word_id, 0) + 1
            if word_id in self.passes:
                action = self._grade_recheck(word_id, rating)
                if (word_id not in self._done and
                        (self.unknowns.get(word_id, 0) >= 3 or
                         self.tries[word_id] >= MAX_NEW_TRIES)):
                    self.pending.pop(word_id, None)
                    self.new_done += 1
                    self._done.add(word_id)
                    return "deferred" if rating == RATING_UNKNOWN else "learned_fuzzy"
                return action
            return self._grade_new(word_id, rating)
        return self._grade_review(word_id, rating)

    def _grade_new(self, word_id: int, rating: str) -> str:
        """First exposure of a new word."""
        first = word_id in self.first_sight
        if rating == RATING_KNOW and first:
            # Never seen before and already familiar: skip the rechecks and
            # graduate at once.
            self.new_done += 1
            self._done.add(word_id)
            self.first_sight.discard(word_id)
            return "learned_fast"
        self.first_sight.discard(word_id)
        if rating == RATING_KNOW:
            # Seen in an earlier round: one "know" is only the first
            # confirmation; it needs two in a row to graduate.
            self.passes[word_id] = 1
            self.pending[word_id] = CHECK_GAP
            return "confirm_again"
        # Unsure or unknown: do not hand the card straight back, it returns
        # after a gap for a recheck.
        self.passes[word_id] = 0
        if rating == RATING_FUZZY:
            self.pending[word_id] = CHECK_GAP
            return "new_fuzzy"
        self.unknowns[word_id] = self.unknowns.get(word_id, 0) + 1
        self.pending[word_id] = CHECK_GAP
        return "new_retry"

    def _recheck_gap(self, word_id: int) -> int:
        """Repeated unknowns push the recheck further back (3 -> 6)."""
        if self.unknowns.get(word_id, 0) <= 1:
            return CHECK_GAP
        return CHECK_GAP_LONG

    def _grade_recheck(self, word_id: int, rating: str) -> str:
        """A new word coming back later in the same round."""
        if rating == RATING_KNOW:
            self.soft.pop(word_id, None)
            passes = self.passes.get(word_id, 0) + 1
            self.passes[word_id] = passes
            if passes >= 2:
                self.new_done += 1
                self._done.add(word_id)
                return "learned"
            self.pending[word_id] = CHECK_GAP
            return "confirm_again"
        if rating == RATING_UNKNOWN:
            self.passes[word_id] = 0
            self.soft.pop(word_id, None)
            self.unknowns[word_id] = self.unknowns.get(word_id, 0) + 1
            self.pending[word_id] = self._recheck_gap(word_id)
            return "new_retry"
        self.passes[word_id] = 0
        seen = self.soft.get(word_id, 0) + 1
        self.soft[word_id] = seen
        if seen >= FUZZY_SETTLE:
            # Leave it in learning until the next timed check.
            self.new_done += 1
            self._done.add(word_id)
            return "learned_fuzzy"
        self.pending[word_id] = CHECK_GAP
        return "fuzzy_again"

    def _grade_review(self, word_id: int, rating: str) -> str:
        """A scheduled review (or its relearn recheck)."""
        if word_id in self.relearn:
            if rating == RATING_KNOW:
                del self.relearn[word_id]
                self.due_done += 1
                self._done.add(word_id)
                return "relearn_ok"
            if rating == RATING_FUZZY:
                del self.relearn[word_id]
                self.due_done += 1
                self._done.add(word_id)
                return "relearn_fuzzy"
            fails = self.relearn.get(word_id, 0) + 1
            if fails <= 2:
                self.relearn[word_id] = fails
                self.pending[word_id] = RELEARN_GAP
                return "due_fail_again"
            del self.relearn[word_id]
            self.due_done += 1
            self._done.add(word_id)
            return "due_fail"
        if rating == RATING_KNOW:
            self.due_done += 1
            self._done.add(word_id)
            return "due_ok"
        if rating == RATING_FUZZY:
            self.due_done += 1
            self._done.add(word_id)
            return "due_fuzzy"
        self.relearn[word_id] = 1
        self.pending[word_id] = RELEARN_GAP
        return "due_fail_again"

    # ------------------------------------------------------------ copy
    def summary(self) -> str:
        acc = self.correct / self.graded if self.graded else 0.0
        return (f"新词 {self.new_done}/{self.new_total} · "
                f"复习 {self.due_done}/{self.due_total} · 正确率 {acc * 100:.0f}%")

    # ------------------------------------------------------------ state
    def to_state(self) -> dict:
        """JSON-friendly snapshot so a round can resume after a restart."""
        return {
            "new_ids": list(self.new_ids),
            "due_ids": list(self.due_ids),
            "passes": {str(k): v for k, v in self.passes.items()},
            "pending": {str(k): v for k, v in self.pending.items()},
            "relearn": {str(k): v for k, v in self.relearn.items()},
            "soft": {str(k): v for k, v in self.soft.items()},
            "unknowns": {str(k): v for k, v in self.unknowns.items()},
            "tries": {str(k): v for k, v in self.tries.items()},
            "first_sight": sorted(self.first_sight),
            "fresh": list(self._fresh),
            "due": list(self._due),
            "done": sorted(self._done),
            "last_pending": self._last_pending,
            "seen_ids": list(self.seen_ids),
            "new_done": self.new_done,
            "due_done": self.due_done,
            "graded": self.graded,
            "correct": self.correct,
        }

    @classmethod
    def from_state(cls, data: dict) -> "Round":
        round_ = cls(new_ids=[int(i) for i in data.get("new_ids", [])],
                     due_ids=[int(i) for i in data.get("due_ids", [])])
        round_.passes = {int(k): int(v)
                         for k, v in data.get("passes", {}).items()}
        round_.pending = {int(k): int(v)
                          for k, v in data.get("pending", {}).items()}
        round_.relearn = {int(k): int(v)
                          for k, v in data.get("relearn", {}).items()}
        round_.soft = {int(k): int(v)
                       for k, v in data.get("soft", {}).items()}
        round_.unknowns = {int(k): int(v)
                           for k, v in data.get("unknowns", {}).items()}
        round_.tries = {int(k): int(v) for k, v in data.get("tries", {}).items()}
        round_.first_sight = {int(i) for i in data.get("first_sight", [])}
        round_._fresh = [int(i) for i in data.get("fresh", [])]
        round_._due = [int(i) for i in data.get("due", [])]
        round_._done = {int(i) for i in data.get("done", [])}
        round_._last_pending = bool(data.get("last_pending", False))
        round_.seen_ids = [int(i) for i in data.get("seen_ids", [])]
        round_.new_done = int(data.get("new_done", 0))
        round_.due_done = int(data.get("due_done", 0))
        round_.graded = int(data.get("graded", 0))
        round_.correct = int(data.get("correct", 0))
        return round_
