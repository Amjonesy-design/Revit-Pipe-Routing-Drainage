# -*- coding: utf-8 -*-
"""
drainage_geometry.py - the "pencil and paper" maths for Routing Drainage.

This file never talks to Revit, so it can be tested on any computer
(see tests/test_drainage_geometry.py). script.py turns the answers into
real pipes and fittings.

PLAIN-ENGLISH OVERVIEW
----------------------
Drainage is routed in two steps:

1. PLAN. Work out the route as seen from above: the existing pipe is
   lengthened, bends turn it (e.g. 45 deg left, 45 deg right), and it ends at
   the target. Plan lengths and plan angles are what you'd measure on a
   floor plan.

2. LONG SECTION. Work out the heights along the route. Every new length of
   pipe falls at the chosen gradient (e.g. 1:40) in the direction the water
   flows. Lengthened existing pipes keep their own gradient. Stacks and drops
   are truly vertical.

When BOTH ends are fixed in height (connecting into the open end of a
sloped / level pipe, or a junction into the side of one), the fall rarely
matches the height difference exactly. Two answers are offered:

    "adjust"  change the fall of the new pipes so it fits exactly (only if
              the new fall stays between the steepest and flattest allowed).
    "drop"    keep the fall and take up the difference with a vertical drop
              (two bends and a vertical length) near the picked pipe or near
              the target.

When one end is a vertical stack, the stack is simply lengthened (or the
junction slides up/down it), so the chosen fall always fits.

COORDINATES
-----------
Model coordinates (x, y, z), z = up, in any one length unit (script.py
uses Revit's internal decimal feet). Directions in plan are unit (dx, dy).
A "slope" is the change in height per unit of PLAN length, signed, in the
direction stated (e.g. -0.025 = falling 1:40).

Runs on IronPython 2.7 AND CPython 3 (no f-strings, no "{:.2f}" on whole
numbers - see _num()).
"""
from __future__ import division, print_function

import math

DEG = u"\u00b0"
INF = float("inf")
ANGLE_TOL = 0.5          # degrees: angles closer than this count as equal

# What the route connects into (or starts from)
END_LINE = "line"          # open end of a level / sloped pipe
END_VERTICAL = "vertical"  # open end of a vertical stack
END_MAIN = "main"          # junction into the side of a level / sloped pipe
END_STACK = "stack"        # junction into the side of a vertical stack

# How the heights are worked out
PROFILE_FALL = "fall"      # one end is free: the chosen fall decides
PROFILE_EXACT = "exact"    # both ends fixed and the fall fits as it is
PROFILE_ADJUST = "adjust"  # both ends fixed: the fall is changed to fit
PROFILE_DROP = "drop"      # both ends fixed: keep the fall, add a drop
PROFILE_UNION = "union"    # pipes already in line: extend and join

DROP_START = "start"       # drop near the picked pipe
DROP_END = "end"           # drop near the target

DROP_VERTICAL = "vertical"  # drop pipe truly vertical (bends about 88.6 deg)
DROP_45 = "45"              # drop pipe at 45 deg to the falling pipes


# =============================================================================
# Small helpers
# =============================================================================
def _num(value, places=2):
    """Format a number without pointless trailing zeros (45, 22.5)."""
    # Old-style % formatting with float() is used on purpose: IronPython
    # 2.7 refuses "{0:.2f}" when the value is a whole number such as 45.
    text = ("%." + str(int(places)) + "f") % float(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    return text


def _default_fmt(value):
    return "%.3f" % float(value)


def ratio_text(slope):
    """A gradient as '1:40 (2.5%)', or 'level'."""
    if slope is None:
        return "-"
    slope = abs(slope)
    if slope < 1e-7:
        return "level"
    return u"1:{0} ({1}%)".format(_num(1.0 / slope, 1),
                                  _num(slope * 100.0, 2))


def _rot(v, degrees):
    r = math.radians(degrees)
    c, s = math.cos(r), math.sin(r)
    return (v[0] * c - v[1] * s, v[0] * s + v[1] * c)


def _sub2(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _dot2(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _cross2(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _unit2(v):
    length = math.hypot(v[0], v[1])
    if length < 1e-12:
        return None
    return (v[0] / length, v[1] / length)


def signed_turn(a, b):
    """Turn (degrees, + = left) from plan direction a to plan direction b."""
    return math.degrees(math.atan2(_cross2(a, b), _dot2(a, b)))


def _dir3(d2, slope):
    """A 3D direction from a plan direction and a slope (not normalised)."""
    return (d2[0], d2[1], slope)


def angle3(a, b):
    """Angle in degrees between two 3D directions."""
    la = math.sqrt(sum(x * x for x in a))
    lb = math.sqrt(sum(x * x for x in b))
    if la < 1e-12 or lb < 1e-12:
        return 0.0
    c = sum(a[i] * b[i] for i in range(3)) / (la * lb)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def _dist3(p, q):
    return math.sqrt(sum((p[i] - q[i]) ** 2 for i in range(3)))


class _Fail(Exception):
    """A plain-English reason why a route can't be built."""

    def __init__(self, message):
        Exception.__init__(self, message)
        self.message = message


# =============================================================================
# The two ends of a route
# =============================================================================
class Source(object):
    """
    The open end the route starts from.

    point      (x, y, z) of the open end
    direction  plan direction OUT of the open end, or None for a stack
    slope      height change per plan length moving out of the open end
    up         stacks only: +1 if the open end faces up, -1 if down
    length     length of the pipe (fittings at the open end use it up)
    """

    def __init__(self, point, direction=None, slope=0.0, length=0.0, up=0):
        self.point = tuple(point)
        self.direction = _unit2(direction) if direction else None
        self.slope = slope
        self.length = length
        self.up = up

    @property
    def kind(self):
        return END_LINE if self.direction is not None else END_VERTICAL


class Target(object):
    """
    What the route connects into.

    END_LINE      point = open end; direction = plan direction INTO the
                  target pipe; slope = height change per plan length moving
                  into it; length = its length.
    END_VERTICAL  point = open end of a stack; up = +1 if the open end faces
                  up, -1 if down; length = its length.
    END_MAIN      junction into the side of a level / sloped pipe.
                  point = its upstream end; direction = plan direction the
                  water flows in it; slope = height change per plan length
                  that way; s_range = (0, plan length); s_pref = plan
                  distance from point where the user clicked; angle = the
                  junction angle (branch to main, e.g. 45).
    END_STACK     junction into the side of a vertical stack.
                  point = (x, y, -); z_range = (bottom, top).
    """

    def __init__(self, kind, point, direction=None, slope=0.0, length=0.0,
                 up=0, s_range=None, s_pref=0.0, angle=None, z_range=None):
        self.kind = kind
        self.point = tuple(point)
        self.direction = _unit2(direction) if direction else None
        self.slope = slope
        self.length = length
        self.up = up
        self.s_range = s_range
        self.s_pref = s_pref
        self.angle = angle
        self.z_range = z_range

    @property
    def fixed_direction(self):
        return self.kind in (END_LINE, END_MAIN)


class Settings(object):
    """
    The user's choices.

    slope        fall of the new pipes (positive number, e.g. 1/40)
    flow         +1 = water flows from the picked pipe towards the target,
                 -1 = from the target towards the picked pipe
    slope_range  (flattest, steepest) allowed when the fall is adjusted
    drop_at      DROP_START or DROP_END
    drop_kind    DROP_VERTICAL or DROP_45
    drop_ats     every drop position route_options() should try (default:
                 just drop_at). Each one is listed as its own route.
    drop_kinds   every drop type route_options() should try (default: just
                 drop_kind), e.g. [DROP_VERTICAL, DROP_45]. A vertical drop
                 needs two near-90 deg bends, so it needs more height than a
                 45 deg one: trying both finds routes for small drops.
    allow_trim   True = the picked / target pipes may also be SHORTENED
                 (cut back from their open ends) when that makes room for
                 the fittings. Routes that don't need it are preferred.
    min_len      shortest straight pipe allowed between fittings
    flip         True = keep the bends near the target
    level_tol    a height mismatch this small is absorbed by the fall
    line_tol     pipes this close count as in line
    fmt          function turning a length into text
    """

    def __init__(self, slope, flow=1, slope_range=(0.0, 1.0),
                 drop_at=DROP_END, min_len=0.164, flip=False,
                 level_tol=0.0066, line_tol=0.0033, fmt=None,
                 drop_kind=DROP_VERTICAL, allow_trim=False, drop_ats=None,
                 drop_kinds=None):
        self.slope = abs(slope)
        self.flow = 1 if flow >= 0 else -1
        self.slope_range = slope_range
        self.drop_at = drop_at
        self.drop_kind = drop_kind
        self.drop_ats = list(drop_ats) if drop_ats else [drop_at]
        self.drop_kinds = list(drop_kinds) if drop_kinds else [drop_kind]
        self.allow_trim = allow_trim
        self.min_len = min_len
        self.flip = flip
        self.level_tol = level_tol
        self.line_tol = line_tol
        self.fmt = fmt or _default_fmt

    def with_drop(self, drop_at, drop_kind):
        """A copy of these settings with one drop position and type."""
        other = Settings.__new__(Settings)
        other.__dict__.update(self.__dict__)
        other.drop_at = drop_at
        other.drop_kind = drop_kind
        return other

    def drop_variants(self):
        """Every (position, type) of drop to try, in the user's order."""
        found = []
        for kind in self.drop_kinds:
            for at in self.drop_ats:
                if (at, kind) not in found:
                    found.append((at, kind))
        return found or [(self.drop_at, self.drop_kind)]


class Fittings(object):
    """
    What fittings exist (script.py supplies a version that asks Revit).

    elbow(angle, vertical)  centre-to-end length of an elbow, or None.
                            vertical=True for bends into/out of a stack or
                            drop (project angle settings don't apply).
    elbow_reason(angle, vertical)  why not, in plain English.
    tee(angle, stack)       (branch length, main length) of a junction
                            fitting at this angle, or None.
    tee_reason(angle, stack)
    """

    def elbow(self, angle, vertical=False):
        return 0.1

    def elbow_reason(self, angle, vertical=False):
        return u"No elbow is available for {0}{1}.".format(_num(angle), DEG)

    def tee(self, angle, stack=False):
        return (0.15, 0.15)

    def tee_reason(self, angle, stack=False):
        return u"No junction fitting is available for {0}{1}.".format(
            _num(angle), DEG)


# =============================================================================
# The answer
# =============================================================================
class Route(object):
    """
    ok              True if it can be built
    reason          why not (plain English)
    turns           signed plan bends (+ = left)
    profile         PROFILE_* name
    slope           fall of the new pipes (positive), as built
    drop            height of the vertical drop (signed; 0 = none)
    points          (x, y, z) where fittings go; new pipes run between them
    fittings        (point index, kind, angle) - kind "elbow", "tee",
                    "union"
    source_extend   how far the picked pipe is lengthened (true length;
                    negative = shortened)
    target_extend   how far the target pipe is lengthened (negative =
                    shortened)
    junction        (x, y, z) of the junction, or None
    nodes           every point from the picked pipe's open end to the
                    target, for drawing (with kinds of the pieces between)
    """

    def __init__(self, turns=(), profile=PROFILE_FALL):
        self.ok = False
        self.reason = ""
        self.turns = list(turns)
        self.profile = profile
        self.slope = None
        self.drop = 0.0
        self.drop_at = None
        self.drop_kind = DROP_VERTICAL
        self.points = []
        self.fittings = []
        self.source_extend = 0.0
        self.target_extend = 0.0
        self.junction = None
        self.union = False
        self.nodes = []
        self.piece_kinds = []
        self.notes = []
        self.label = ""
        self.end_angle = None

    @property
    def pipe_count(self):
        if self.union:
            return 0
        return max(len(self.points) - 1, 0)

    @property
    def trimmed(self):
        """How much existing pipe is cut back in total."""
        return max(-self.source_extend, 0.0) + max(-self.target_extend, 0.0)

    @property
    def fitting_count(self):
        return len(self.fittings)

    @property
    def new_length(self):
        total = max(self.source_extend, 0.0) + max(self.target_extend, 0.0)
        for i in range(len(self.points) - 1):
            total += _dist3(self.points[i], self.points[i + 1])
        return total

    def fail(self, reason):
        self.ok = False
        self.reason = reason
        return self


# =============================================================================
# Which bends could make the turn?
# =============================================================================
def turn_sequences(phi, allowed, auto=True, max_bends=3):
    """
    Every way to make a total plan turn of phi degrees from bends whose
    angles are in 'allowed' (all positive, <= 90). Each answer is a list of
    signed turns (+ left, - right). auto=True also lets the LAST bend of a
    two-bend route be whatever angle finishes the turn.
    """
    def ok_angle(a):
        return any(abs(abs(a) - x) < ANGLE_TOL for x in allowed)

    def usable(a):
        return ANGLE_TOL <= abs(a) <= 90.0 + 1e-6

    signed = []
    for a in allowed:
        signed += [float(a), -float(a)]
    found = []
    keys = []

    def add(seq):
        seq = [round(x, 6) for x in seq]
        key = tuple(round(x, 3) for x in seq)
        if key not in keys:
            keys.append(key)
            found.append(seq)

    if ok_angle(phi) and usable(phi):
        add([phi])
    if max_bends >= 2:
        for t1 in signed:
            t2 = phi - t1
            if usable(t2) and (ok_angle(t2) or (auto and t1 * phi > 0)):
                add([t1, t2])
    if max_bends >= 3:
        for t1 in signed:
            for t2 in signed:
                t3 = phi - t1 - t2
                if usable(t3) and ok_angle(t3):
                    add([t1, t2, t3])
    return found


def free_sequences(allowed, max_bends=2):
    """Bend lists when one end can be approached from any direction."""
    signed = []
    for a in allowed:
        signed += [float(a), -float(a)]
    found = [[]]
    for t1 in signed:
        found.append([t1])
    if max_bends >= 2:
        for t1 in signed:
            for t2 in signed:
                if abs(t1 + t2) <= 180.0 + 1e-6:
                    found.append([t1, t2])
    return found


def turns_text(turns):
    if not turns:
        return u"Straight"
    if len(turns) == 1:
        return u"Single {0}{1} bend {2}".format(
            _num(abs(turns[0]), 1), DEG, "left" if turns[0] > 0 else "right")
    return u", ".join(u"{0}{1} {2}".format(_num(abs(t), 1), DEG,
                                           "L" if t > 0 else "R")
                      for t in turns)


def branch_direction(source, target):
    """Plan direction a branch flows in to meet a main at its angle."""
    m = target.direction
    side = _cross2(m, _sub2(source.point, target.point))
    if abs(side) < 1e-6:
        raise _Fail("The picked pipe's open end is in line with the target "
                    "pipe (in plan), so it can't join it from the side.")
    a = float(target.angle)
    return _unit2(_rot(m, -a if side > 0 else a))


# =============================================================================
# Plan: lengths of the straight legs
# =============================================================================
def _solve_lengths(dirs, mins, goal, kinds, settings, slide=None):
    """
    Find plan lengths L[i] >= mins[i] so that the legs (each along dirs[i])
    reach 'goal' (a plan vector from the start). slide = (direction, lo,
    hi, preferred): the end point may also move along 'direction' (a
    junction sliding along its main) by s, lo <= s <= hi.

    With more unknowns than the two equations, every choice of "two free,
    the rest as short as allowed" is tried and the best one kept.
    Returns (lengths, s). Raises _Fail with a plain-English reason.
    """
    fmt = settings.fmt
    n = len(dirs)
    vdirs = list(dirs)
    lows = list(mins)
    highs = [INF] * n
    # Fixed legs sit at their minimum, but an existing pipe is only
    # shortened when nothing else works.
    prefs = [max(v, 0.0) for v in mins]
    if slide is not None:
        sdir, lo, hi, pref = slide
        vdirs.append((-sdir[0], -sdir[1]))
        lows.append(lo)
        highs.append(hi)
        prefs.append(min(max(pref, lo), hi))
    m = len(vdirs)

    solutions = []
    if m == 1:
        d = vdirs[0]
        if abs(_cross2(d, goal)) <= settings.line_tol:
            solutions.append([_dot2(d, goal)])
    else:
        for i in range(m):
            for j in range(i + 1, m):
                den = _cross2(vdirs[i], vdirs[j])
                if abs(den) < 1e-9:
                    continue
                vals = list(prefs)
                rx, ry = goal
                for q in range(m):
                    if q not in (i, j):
                        rx -= vdirs[q][0] * vals[q]
                        ry -= vdirs[q][1] * vals[q]
                vals[i] = _cross2((rx, ry), vdirs[j]) / den
                vals[j] = _cross2(vdirs[i], (rx, ry)) / den
                solutions.append(vals)
    if not solutions:
        raise _Fail("These bends can't reach the target.")

    def short(vals):
        return max(max(lows[q] - vals[q], vals[q] - highs[q])
                   for q in range(m))

    fits = [v for v in solutions if short(v) <= 1e-7]
    if fits:
        def key(v):
            k1 = abs(v[n] - prefs[n]) if slide is not None else 0.0
            cut = sum(max(-v[i], 0.0) for i in range(n))
            if settings.flip:
                k2 = abs(v[n - 1] - prefs[n - 1])
            else:
                k2 = abs(v[0] - prefs[0])
            return (round(cut, 4), round(k1, 4), round(k2, 4),
                    sum(max(x, 0.0) for x in v[:n]))
        best = min(fits, key=key)
        return best[:n], (best[n] if slide is not None else None)

    best = min(solutions, key=short)
    worst = max(range(m), key=lambda q: max(lows[q] - best[q],
                                            best[q] - highs[q]))
    val = best[worst]
    if slide is not None and worst == n:
        raise _Fail("The junction would have to be beyond the end of the "
                    "target pipe (or too close to its ends for the junction "
                    "fitting). Try other angles, or click the target pipe "
                    "nearer to where the junction should go.")
    kind = kinds[worst]
    if worst == 0 and kind == "source":
        if val < -1e-9 and settings.allow_trim:
            why = ("The picked pipe would have to be shortened by {0}, which "
                   "would leave too little of it for the fittings.".format(
                       fmt(-val)))
        elif val < -1e-9:
            why = ("The route would have to start behind the open end of the "
                   "picked pipe. Tick 'Shorten existing pipes if needed' to "
                   "allow it to be cut back.")
        else:
            why = ("There isn't enough room after the open end of the picked "
                   "pipe for the fittings ({0} available, {1} needed).".format(
                       fmt(val), fmt(lows[worst])))
    elif worst == n - 1 and kind == "target":
        if val < -1e-9 and settings.allow_trim:
            why = ("The target pipe would have to be shortened by {0}, which "
                   "would leave too little of it for the fittings.".format(
                       fmt(-val)))
        elif val < -1e-9:
            why = ("The route would have to finish inside the target pipe "
                   "(past its open end). Tick 'Shorten existing pipes if "
                   "needed' to allow it to be cut back.")
        else:
            why = ("There isn't enough room before the target pipe for the "
                   "fittings ({0} available, {1} needed).".format(
                       fmt(val), fmt(lows[worst])))
    else:
        why = ("A pipe between two fittings would be {0} long but needs at "
               "least {1}.".format(fmt(max(val, 0.0)), fmt(lows[worst])))
    raise _Fail(why + " Try other angles.")


# =============================================================================
# One route
# =============================================================================
def solve(source, target, turns, settings, fittings, profile):
    """
    Work out ONE route: these plan bends, this way of dealing with heights.
    Always returns a Route (check .ok).
    """
    route = Route(turns, profile)
    try:
        if (source.kind == END_LINE and target.kind == END_LINE
                and not turns):
            _solve_inline(route, source, target, settings, fittings, profile)
        else:
            _solve(route, source, target, list(turns), settings, fittings,
                   profile)
        route.ok = True
    except _Fail as failure:
        route.ok = False
        route.reason = failure.message
    _label(route, source, target, settings)
    return route


def _need_elbow(fittings, angle, vertical):
    if angle > 90.0 + 1e-6:
        raise _Fail(u"This would need a {0}{1} bend, which is more than "
                    u"90{1}: the water would have to turn back on itself. "
                    u"Check which way the water flows.".format(
                        _num(angle, 1), DEG))
    e = fittings.elbow(angle, vertical)
    if e is None:
        raise _Fail(fittings.elbow_reason(angle, vertical))
    return e


def _solve(route, src, tgt, turns, st, fit, profile):
    flow = st.flow
    g = st.slope
    S = src.point

    # --- 1. Plan directions of the legs ------------------------------------
    arrival = None
    if tgt.kind == END_LINE:
        arrival = tgt.direction
    elif tgt.kind == END_MAIN:
        arrival = branch_direction(src, tgt)
    if src.kind == END_LINE:
        dirs = [src.direction]
        for t in turns:
            dirs.append(_unit2(_rot(dirs[-1], t)))
        if arrival is not None:
            if abs(signed_turn(dirs[-1], arrival)) > ANGLE_TOL:
                raise _Fail("These bends don't line up with the target.")
            dirs[-1] = arrival
    elif arrival is not None:
        if tgt.kind == END_MAIN:
            raise _Fail("Routing out of a vertical stack into the side of "
                        "another pipe isn't supported. Pick the other pipe "
                        "first and route back to the stack instead.")
        dirs = [arrival]
        for t in reversed(turns):
            dirs.insert(0, _unit2(_rot(dirs[0], -t)))
    else:
        if turns:
            raise _Fail("Stacks are joined with one straight pipe.")
        goal = _unit2(_sub2(tgt.point, S))
        if goal is None:
            raise _Fail("The two stacks are directly above each other.")
        dirs = [goal]
    n = len(dirs)

    kinds = ["route"] * n
    if src.kind == END_LINE:
        kinds[0] = "source"
    if tgt.kind == END_LINE:
        kinds[-1] = "target"

    def zslope(kind, gg):
        if kind == "source":
            return src.slope
        if kind == "target":
            return tgt.slope
        return -flow * gg

    # --- 2. How much straight pipe each fitting needs ------------------------
    bend_e = [None]
    for t in turns:
        bend_e.append(_need_elbow(fit, abs(t), False))
    e_start = 0.0
    if src.kind == END_VERTICAL:
        a = angle3((0.0, 0.0, float(src.up)),
                   _dir3(dirs[0], zslope(kinds[0], g)))
        e_start = _need_elbow(fit, a, True)
    e_end = 0.0
    tee_main = 0.0
    last3 = _dir3(dirs[-1], zslope(kinds[-1], g))
    if tgt.kind == END_VERTICAL:
        route.end_angle = angle3(last3, (0.0, 0.0, -float(tgt.up)))
        e_end = _need_elbow(fit, route.end_angle, True)
    elif tgt.kind in (END_MAIN, END_STACK):
        stack = tgt.kind == END_STACK
        if stack:
            route.end_angle = angle3(last3, (0.0, 0.0, -1.0))
        else:
            route.end_angle = float(tgt.angle)
        tee = fit.tee(route.end_angle, stack)
        if tee is None:
            raise _Fail(fit.tee_reason(route.end_angle, stack))
        e_end, tee_main = tee

    def leg_min(kind, start_eat, end_eat):
        if kind == "source":
            v = end_eat + st.min_len - src.length
            return v if st.allow_trim else max(0.0, v)
        if kind == "target":
            v = start_eat + st.min_len - tgt.length
            return v if st.allow_trim else max(0.0, v)
        return start_eat + end_eat + st.min_len

    def eats(i):
        start_eat = e_start if i == 0 else bend_e[i]
        end_eat = e_end if i == n - 1 else bend_e[i + 1]
        return start_eat, end_eat

    base_mins = [leg_min(kinds[i], *eats(i)) for i in range(n)]

    # --- 3. Where the end is --------------------------------------------------
    slide = None
    goal = _sub2(tgt.point, S)
    if tgt.kind == END_MAIN:
        lo = tgt.s_range[0] + tee_main + st.min_len
        hi = tgt.s_range[1] - tee_main - st.min_len
        if lo > hi:
            raise _Fail("The target pipe is too short for a junction fitting.")
        slide = (tgt.direction, lo, hi, tgt.s_pref)

    z_start = S[2] if src.kind == END_LINE else None

    def z_end_for(s):
        if tgt.kind == END_LINE:
            return tgt.point[2]
        if tgt.kind == END_MAIN:
            return tgt.point[2] + s * tgt.slope
        return None

    both_fixed = z_start is not None and tgt.kind in (END_LINE, END_MAIN)
    if both_fixed and profile not in (PROFILE_ADJUST, PROFILE_DROP):
        profile = PROFILE_DROP
    if not both_fixed:
        profile = PROFILE_FALL

    # --- 4. Plan lengths, then heights (maybe twice: without, with drop) ----
    drop = None
    extra_plan = 0.0          # room reserved for a 45 degree drop
    for attempt in range(8):
        mins = list(base_mins)
        split = None
        if drop is not None:
            idx = 0 if st.drop_at == DROP_START else n - 1
            pre_kind = kinds[idx] if (idx == 0 and kinds[0] == "source") \
                else "route"
            post_kind = kinds[idx] if (idx == n - 1 and
                                       kinds[-1] == "target") else "route"
            d2 = dirs[idx]
            tan_t, cos_t, vdrop = _drop_shape(st, d2, g)
            e_top = _need_elbow(fit, angle3(_dir3(d2, zslope(pre_kind, g)),
                                            vdrop), True)
            e_bot = _need_elbow(fit, angle3(vdrop, _dir3(d2, zslope(
                post_kind, g))), True)
            start_eat, end_eat = eats(idx)
            pre_min = leg_min(pre_kind, start_eat, e_top)
            post_min = leg_min(post_kind, e_bot, end_eat)
            # A 45 degree drop also needs some plan length of its own.
            mins[idx] = pre_min + post_min + max(
                (e_top + e_bot + st.min_len) * cos_t, extra_plan)
            split = (idx, pre_kind, post_kind, pre_min, post_min, e_top,
                     e_bot, tan_t, cos_t)

        lengths, s = _solve_lengths(dirs, mins, goal, kinds, st, slide)

        # Pieces in order: (kind, plan direction, plan length) or "drop".
        pieces = []
        for i in range(n):
            if split is not None and split[0] == i:
                pre_kind, post_kind, pre_min, post_min = split[1:5]
                # As close to its end as allowed, without cutting back an
                # existing pipe unless the leg is too short otherwise.
                if st.drop_at == DROP_START:
                    pre_len = min(max(pre_min, 0.0), lengths[i] - post_min)
                    post_len = lengths[i] - pre_len
                else:
                    post_len = min(max(post_min, 0.0), lengths[i] - pre_min)
                    pre_len = lengths[i] - post_len
                pieces.append((pre_kind, dirs[i], pre_len))
                pieces.append(("drop", dirs[i], 0.0))
                pieces.append((post_kind, dirs[i], post_len))
            else:
                pieces.append((kinds[i], dirs[i], lengths[i]))

        fixed_dz = sum(zslope(kd, 0.0) * ln for kd, d2, ln in pieces
                       if kd in ("source", "target"))
        route_len = sum(ln for kd, d2, ln in pieces if kd == "route")
        z_end = z_end_for(s)
        gg = g
        D = 0.0
        if both_fixed:
            need = z_end - z_start - fixed_dz
            if profile == PROFILE_ADJUST:
                if route_len <= 1e-9:
                    raise _Fail("There is no new sloping pipe between the "
                                "bends whose fall could be changed. Use the "
                                "drop option, or allow more bends.")
                gg = -need / (flow * route_len)
                flat_g, steep_g = st.slope_range
                if gg < -1e-9:
                    raise _Fail(_uphill(st, abs(gg) * route_len, None))
                gg = max(gg, 0.0)
                if gg < flat_g * (1 - 1e-6) - 1e-12:
                    raise _Fail(
                        u"To fit, the fall would be {0}: flatter than the "
                        u"flattest allowed ({1}). Use the drop option, or "
                        u"allow a flatter fall.".format(ratio_text(gg),
                                                        ratio_text(flat_g)))
                if gg > steep_g * (1 + 1e-6):
                    raise _Fail(
                        u"To fit, the fall would be {0}: steeper than the "
                        u"steepest allowed ({1}). Use the drop option, or "
                        u"allow a steeper fall.".format(ratio_text(gg),
                                                        ratio_text(steep_g)))
            else:
                D = need + flow * g * route_len
                if D * flow > st.level_tol:
                    raise _Fail(_uphill(st, abs(D), g))
                if drop is None:
                    if abs(D) <= st.level_tol and route_len > 1e-9:
                        gg = -need / (flow * route_len)
                        D = 0.0
                        profile = PROFILE_EXACT
                    elif abs(D) <= 1e-4:
                        D = 0.0
                        profile = PROFILE_EXACT
                    else:
                        drop = True
                        continue      # solve again with room for the drop
                elif split[7] is not None:
                    D, short = _make_angled_drop(pieces, split, D, flow, g,
                                                 st, zslope)
                    if short:
                        if attempt == 7:
                            raise _Fail(
                                u"There isn't enough straight run for a "
                                u"45{0} drop here. Use a vertical drop."
                                .format(DEG))
                        # Lay the route out again with room for the drop.
                        extra_plan = max(extra_plan, short) * 1.02 + 1e-6
                        continue
                else:
                    need_d = split[5] + split[6] + st.min_len
                    if abs(D) < need_d - 1e-9:
                        # Too small for two bends: use the smallest drop
                        # that fits and make the fall flatter to suit.
                        flat_g, steep_g = st.slope_range
                        D = -flow * need_d
                        gg = None
                        if route_len > 1e-9:
                            gg = -(need - D) / (flow * route_len)
                        if gg is None or gg < flat_g * (1 - 1e-6) - 1e-12 \
                                or gg > steep_g * (1 + 1e-6):
                            raise _Fail(
                                u"The drop would only be {0}, but at least "
                                u"{1} is needed for its two bends. A 45"
                                u"\u00b0 drop needs less height (tick it "
                                u"under Drop types), or use the 'fall "
                                u"adjusted' option.".format(st.fmt(abs(need + flow * g *
                                                          route_len)),
                                                st.fmt(need_d)))
                        route.notes.append(
                            u"The smallest possible drop is used and the "
                            u"fall flattened to {0} to suit.".format(
                                ratio_text(gg)))
        break

    route.profile = profile
    route.slope = gg
    if route_len <= 1e-9 and src.kind == END_LINE:
        # No new sloping pipe: only the picked pipe is lengthened.
        route.slope = abs(src.slope)
    route.drop = D
    route.drop_at = st.drop_at if (split is not None and D) else None
    drop_tan = split[7] if split is not None else None
    if route.drop_at:
        route.drop_kind = st.drop_kind
    if drop_tan is not None:
        # The angled drop replaced part of a sloping piece, so recount.
        route_len = sum(ln for kd, d2, ln in pieces if kd == "route")

    # --- 5. Heights of the start and end ------------------------------------
    total_dz = fixed_dz - flow * gg * route_len + D
    if z_start is not None:
        z0 = z_start
    elif z_end is not None:
        z0 = z_end - total_dz
    else:
        z0 = S[2]

    src_ext_v = 0.0
    if src.kind == END_VERTICAL:
        src_ext_v = (z0 - S[2]) * src.up
        if src_ext_v < -st.line_tol and not st.allow_trim:
            raise _Fail(
                u"At this fall the route would have to leave the stack from "
                u"inside it ({0} {1} its open end). Tick 'Shorten existing "
                u"pipes if needed', pick the stack's other end, or change "
                u"the fall.".format(st.fmt(abs(z0 - S[2])),
                                    "below" if z0 < S[2] else "above"))
        if not st.allow_trim:
            src_ext_v = max(src_ext_v, 0.0)
        if src.length + src_ext_v < e_start + st.min_len - 1e-9:
            raise _Fail("The stack you picked is too short for the bend at "
                        "its end.")

    # --- 6. Walk along the route building the 3D points -------------------
    nodes = [(S[0], S[1], z0)]
    meta = [None]
    piece_kinds = []
    p = nodes[0]
    bend_index = 0
    for idx, (kind, d2, ln) in enumerate(pieces):
        if kind == "drop" and ln > 0:
            q = (p[0] + d2[0] * ln, p[1] + d2[1] * ln,
                 p[2] - flow * drop_tan * ln)
        elif kind == "drop":
            q = (p[0], p[1], p[2] + D)
        else:
            q = (p[0] + d2[0] * ln, p[1] + d2[1] * ln,
                 p[2] + zslope(kind, gg) * ln)
        piece_kinds.append(kind)
        nodes.append(q)
        nxt = pieces[idx + 1] if idx + 1 < len(pieces) else None
        if nxt is None:
            meta.append("end")
        elif kind == "drop" or nxt[0] == "drop":
            meta.append("drop")
        else:
            bend_index += 1
            meta.append(("bend", abs(turns[bend_index - 1])))
        p = q

    end = nodes[-1]
    tgt_ext = 0.0
    if tgt.kind == END_LINE:
        if _dist3(end, tgt.point) > max(st.level_tol, 1e-4) * 2 + 1e-6:
            raise _Fail("The route doesn't meet the target pipe (internal "
                        "check). Please report this.")
    elif tgt.kind == END_MAIN:
        route.junction = end
    elif tgt.kind == END_VERTICAL:
        tgt_ext = (end[2] - tgt.point[2]) * tgt.up
        if tgt_ext < -st.line_tol and not st.allow_trim:
            raise _Fail(
                u"At this fall the route reaches the stack {0} {1} its open "
                u"end, so it would have to finish inside the stack. Tick "
                u"'Shorten existing pipes if needed', pick the stack's other "
                u"end, or change the fall.".format(
                    st.fmt(abs(end[2] - tgt.point[2])),
                    "below" if end[2] < tgt.point[2] else "above"))
        if not st.allow_trim:
            tgt_ext = max(tgt_ext, 0.0)
        if tgt.length + tgt_ext < e_end + st.min_len - 1e-9:
            raise _Fail("The target stack is too short for the bend at its "
                        "end.")
    elif tgt.kind == END_STACK:
        lo = tgt.z_range[0] + tee_main + st.min_len
        hi = tgt.z_range[1] - tee_main - st.min_len
        if not lo - 1e-9 <= end[2] <= hi + 1e-9:
            raise _Fail(
                u"At this fall the branch reaches the stack {0} its {1} "
                u"(allowing for the junction fitting). Change the fall, or "
                u"use a different stack.".format(
                    "below" if end[2] < lo else "above",
                    "bottom" if end[2] < lo else "top"))
        route.junction = end

    # --- 7. Which points get fittings, and their angles ----------------------
    first = 1 if piece_kinds and piece_kinds[0] == "source" else 0
    last = len(nodes) - 2 if piece_kinds[-1] == "target" else len(nodes) - 1
    if first > last:
        raise _Fail("Nothing to build.")

    def piece_dir(i):
        kind, d2, ln = pieces[i]
        if kind == "drop" and ln > 0:
            return _dir3(d2, -flow * drop_tan)
        if kind == "drop":
            return (0.0, 0.0, D)
        return _dir3(d2, zslope(kind, gg))

    src_dir = (0.0, 0.0, float(src.up)) if src.kind == END_VERTICAL else \
        _dir3(src.direction, src.slope)
    if tgt.kind == END_LINE:
        tgt_dir = _dir3(tgt.direction, tgt.slope)
    elif tgt.kind == END_VERTICAL:
        tgt_dir = (0.0, 0.0, -float(tgt.up))
    elif tgt.kind == END_MAIN:
        tgt_dir = _dir3(tgt.direction, tgt.slope)
    else:
        tgt_dir = (0.0, 0.0, -1.0)

    points = []
    fittings = []
    for j, i in enumerate(range(first, last + 1)):
        din = piece_dir(i - 1) if i >= 1 else src_dir
        dout = piece_dir(i) if i < len(pieces) else tgt_dir
        actual = angle3(din, dout)
        info = meta[i]
        if i == len(nodes) - 1 and tgt.kind in (END_MAIN, END_STACK):
            fittings.append((j, "tee", route.end_angle))
            if tgt.kind == END_MAIN and abs(actual - route.end_angle) > \
                    ANGLE_TOL:
                raise _Fail(u"The junction would be {0}{1} in 3D because the "
                            u"pipes slope differently.".format(
                                _num(actual, 1), DEG))
        else:
            if isinstance(info, tuple) and abs(actual - info[1]) > ANGLE_TOL:
                raise _Fail(u"The {0}{1} bend would be {2}{1} in 3D because "
                            u"the pipes either side slope differently."
                            .format(_num(info[1], 1), DEG, _num(actual, 1)))
            nominal = info[1] if isinstance(info, tuple) else actual
            fittings.append((j, "elbow", nominal))
        points.append(nodes[i])

    route.points = points
    route.fittings = fittings
    route.nodes = nodes
    route.piece_kinds = piece_kinds
    # Lengthened pipes (true lengths along their own lines)
    # (negative = the pipe is shortened)
    if piece_kinds[0] == "source":
        route.source_extend = pieces[0][2] * math.sqrt(1 + src.slope ** 2)
    else:
        route.source_extend = src_ext_v
    if piece_kinds[-1] == "target":
        route.target_extend = pieces[-1][2] * math.sqrt(1 + tgt.slope ** 2)
    else:
        route.target_extend = tgt_ext
    if src.kind == END_VERTICAL and abs(src_ext_v) > 1e-9:
        route.nodes = [S] + nodes
        route.piece_kinds = ["source"] + piece_kinds
    if tgt.kind == END_VERTICAL and abs(tgt_ext) > 1e-9:
        route.nodes = route.nodes + [tgt.point]
        route.piece_kinds = route.piece_kinds + ["target"]
    _notes(route, st, tgt)


def _uphill(st, height, slope):
    """Plain-English 'the water would run uphill' message."""
    if st.flow > 0:
        where = u"too high: water has to fall from the picked pipe to the " \
                u"target"
    else:
        where = u"too low: water has to fall from the target back to the " \
                u"picked pipe"
    fall = u" at {0}".format(ratio_text(slope)) if slope else u""
    return (u"The target end is {0} {1}{2}, so it would run uphill. Choose a "
            u"flatter fall, check 'Water flows', or move one of the pipes "
            u"in Revit.".format(st.fmt(height), where, fall))


def _drop_shape(st, d2, slope):
    """
    (tan, cos, direction) of the drop pipe. A 45 degree drop is set at 45
    degrees PLUS the fall, so both its bends are exactly 45 degrees to the
    sloping pipes either side (standard 45 degree bends fit). A vertical
    drop has tan None.
    """
    if st.drop_kind == DROP_45:
        theta = math.radians(45.0 + math.degrees(math.atan(abs(slope))))
        tan_t = math.tan(theta)
        return tan_t, math.cos(theta), _dir3(d2, -st.flow * tan_t)
    return None, 0.0, (0.0, 0.0, -float(st.flow))


def _make_angled_drop(pieces, split, D, flow, g, st, zslope):
    """
    Turn the (so far zero-length) drop piece into a 45 degree one that loses
    the height D, taking its plan length from the sloping piece next to it.
    Returns (the drop's own height change, 0), or (None, plan length
    needed) when the piece next to it is too short to give that room.
    """
    pre_min, post_min, e_top, e_bot, tan_t, cos_t = split[3:9]
    at = [i for i, pc in enumerate(pieces) if pc[0] == "drop"][0]
    donor = at + 1 if st.drop_at == DROP_START else at - 1
    donor_min = post_min if st.drop_at == DROP_START else pre_min
    kind, d2, length = pieces[donor]
    rate = -flow * tan_t - zslope(kind, g)
    x = D / rate if abs(rate) > 1e-12 else -1.0
    if x <= 0:
        raise _Fail("A 45" + DEG + " drop can't be made here. Use a vertical "
                    "drop.")
    need = e_top + e_bot + st.min_len
    if x / cos_t < need - 1e-9:
        raise _Fail(
            u"The 45{0} drop would only be {1} long, but at least {2} is "
            u"needed for its two bends. Use the 'fall adjusted' option, or a "
            u"vertical drop.".format(DEG, st.fmt(x / cos_t), st.fmt(need)))
    if length - x < donor_min - 1e-9:
        return None, x
    pieces[donor] = (kind, d2, length - x)
    pieces[at] = ("drop", d2, x)
    return -flow * tan_t * x, 0.0


def _solve_inline(route, src, tgt, st, fit, profile):
    """Target straight ahead in plan: a union, or a drop between the two."""
    u = src.direction
    S, T = src.point, tgt.point
    w = _sub2(T, S)
    if abs(_cross2(u, w)) > st.line_tol or \
            abs(signed_turn(u, tgt.direction)) > ANGLE_TOL:
        raise _Fail("The pipes aren't in line.")
    Lp = _dot2(w, u)
    if Lp <= st.line_tol:
        raise _Fail("The target is behind the open end of the picked pipe.")
    z_on_src = S[2] + src.slope * Lp
    if abs(tgt.slope - src.slope) <= 1e-4 and \
            abs(z_on_src - T[2]) <= st.line_tol:
        route.profile = PROFILE_UNION
        route.union = True
        route.slope = abs(src.slope)
        route.source_extend = Lp * math.sqrt(1 + src.slope ** 2)
        route.points = [tuple(T)]
        route.fittings = [(0, "union", 0.0)]
        route.nodes = [tuple(S), tuple(T)]
        route.piece_kinds = ["source"]
        route.notes.append(u"The pipes are in line: the picked pipe is "
                           u"lengthened by {0} and joined to the target with "
                           u"a union.".format(st.fmt(route.source_extend)))
        return
    if profile == PROFILE_ADJUST:
        raise _Fail("The pipes are in line in plan, so there is no new "
                    "sloping pipe whose fall could be changed. Use the drop "
                    "option.")
    route.profile = PROFILE_DROP
    tan_t, cos_t, vz = _drop_shape(st, u, src.slope)
    e_top = _need_elbow(fit, angle3(_dir3(u, src.slope), vz), True)
    e_bot = _need_elbow(fit, angle3(vz, _dir3(u, tgt.slope)), True)
    a_min = max(0.0, e_top + st.min_len - src.length)
    b_min = max(0.0, e_bot + st.min_len - tgt.length)
    if a_min + b_min > Lp + 1e-9:
        raise _Fail("There isn't enough room between the pipes for a drop.")
    x = 0.0
    if tan_t is not None:
        # plan length x of the 45 degree drop, so the levels meet
        ss, ts, flow = src.slope, tgt.slope, st.flow
        if st.drop_at == DROP_START:
            rate = flow * tan_t + ts
            x = (S[2] + ss * a_min + ts * (Lp - a_min) - T[2]) / rate \
                if abs(rate) > 1e-12 else -1.0
        else:
            rate = ss + flow * tan_t
            x = (S[2] + ss * (Lp - b_min) + ts * b_min - T[2]) / rate \
                if abs(rate) > 1e-12 else -1.0
        if x <= 0 or a_min + b_min + x > Lp + 1e-9:
            raise _Fail("There isn't room for a 45" + DEG + " drop between "
                        "the pipes. Use a vertical drop.")
    a = a_min if st.drop_at == DROP_START else Lp - b_min - x
    top = (S[0] + u[0] * a, S[1] + u[1] * a, S[2] + src.slope * a)
    b = Lp - a - x
    z_bot = T[2] - tgt.slope * b
    bot = (top[0] + u[0] * x, top[1] + u[1] * x, z_bot)
    D = z_bot - top[2]
    if D * st.flow > 0:
        raise _Fail("The target is higher than the picked pipe, so the water "
                    "would run uphill. Check which way the water flows.")
    need_d = e_top + e_bot + st.min_len
    if _dist3(top, bot) < need_d - 1e-9:
        raise _Fail(
            u"The pipes are in line but {0} apart in height: too little for "
            u"a drop (its pipe would be under {1}). Line the pipes up in "
            u"Revit first.".format(st.fmt(abs(D)), st.fmt(need_d)))
    route.slope = None
    route.drop = D
    route.drop_at = st.drop_at
    route.drop_kind = st.drop_kind
    route.points = [top, bot]
    route.fittings = [(0, "elbow", angle3(_dir3(u, src.slope), vz)),
                      (1, "elbow", angle3(vz, _dir3(u, tgt.slope)))]
    route.source_extend = _dist3(S, top)
    route.target_extend = _dist3(bot, T)
    route.nodes = [tuple(S), top, bot, tuple(T)]
    route.piece_kinds = ["source", "drop", "target"]
    _notes(route, st, tgt)


def _notes(route, st, tgt):
    fmt = st.fmt
    for value, what in ((route.source_extend, u"picked"),
                        (route.target_extend, u"target")):
        if value > 1e-9:
            route.notes.append(u"The {0} pipe is lengthened by {1}.".format(
                what, fmt(value)))
        elif value < -1e-9:
            route.notes.append(u"The {0} pipe is SHORTENED by {1} to make "
                               u"room.".format(what, fmt(-value)))
    if route.drop:
        route.notes.append(u"{0} drop of {1} near the {2}.".format(
            u"45" + DEG if route.drop_kind == DROP_45 else u"Vertical",
            fmt(abs(route.drop)),
            "picked pipe" if route.drop_at == DROP_START else "target"))
    if route.profile == PROFILE_ADJUST:
        route.notes.append(u"The fall of the new pipes is adjusted to {0} so "
                           u"the levels meet exactly.".format(
                               ratio_text(route.slope)))
    if route.junction is not None and tgt.kind == END_MAIN:
        route.notes.append(u"Junction {0} from the upstream end of the target "
                           u"pipe.".format(fmt(math.hypot(
                               route.junction[0] - tgt.point[0],
                               route.junction[1] - tgt.point[1]))))


def _label(route, src, tgt, st):
    if route.profile == PROFILE_UNION:
        route.label = u"Straight on, joined with a union"
        return
    parts = [turns_text(route.turns)]
    if not route.turns and src.kind == END_LINE and tgt.kind == END_LINE:
        parts = [u"Straight on"]
    if route.profile == PROFILE_ADJUST:
        parts.append(u"fall adjusted to " + (ratio_text(route.slope)
                                             if route.ok else u"suit"))
    elif route.profile == PROFILE_DROP:
        where = u"near the picked pipe" if st.drop_at == DROP_START else \
            u"near the target"
        if st.drop_kind == DROP_45:
            where = u"(45" + DEG + u") " + where
        if route.ok and route.drop:
            if route.slope is not None:
                parts.append(u"{0} + {1} drop {2}".format(
                    ratio_text(route.slope), st.fmt(abs(route.drop)), where))
            else:
                parts.append(u"{0} drop {1}".format(st.fmt(abs(route.drop)),
                                                    where))
        else:
            parts.append(u"{0} + drop {1}".format(ratio_text(st.slope),
                                                   where))
    elif route.profile == PROFILE_EXACT:
        parts.append(u"{0} (fits exactly)".format(ratio_text(route.slope)))
    else:
        parts.append(ratio_text(route.slope if route.slope is not None
                                else st.slope))
    if route.ok and route.trimmed > 1e-6:
        parts.append(u"shortens existing pipe")
    if tgt.kind == END_MAIN:
        parts.append(u"{0}{1} junction".format(_num(tgt.angle, 1), DEG))
    elif tgt.kind == END_STACK:
        parts.append(u"junction into stack")
    elif tgt.kind == END_VERTICAL:
        parts.append(u"bend into stack")
    route.label = u", ".join(parts)


# =============================================================================
# Every route worth showing
# =============================================================================
def route_options(source, target, settings, fittings, allowed, auto=True,
                  max_bends=3, limit_good=16, limit_bad=4):
    """
    All routes for the allowed bend angles, best first: ones that work,
    fewest fittings, shortest. A few that don't work are added at the end
    (with their reasons) so the user can see why.

    Routes with a drop are tried with every drop position and type in
    settings.drop_ats / settings.drop_kinds (e.g. vertical AND 45 deg, near
    the picked pipe AND near the target), so a route that only works one
    of those ways is still found.
    """
    routes = []
    try:
        seqs = _sequences(source, target, settings, allowed, auto, max_bends)
    except _Fail as failure:
        return [Route().fail(failure.message)]
    fixed = source.kind == END_LINE and target.kind in (END_LINE, END_MAIN)
    profiles = [PROFILE_DROP, PROFILE_ADJUST] if fixed else [PROFILE_FALL]
    variants = settings.drop_variants() if fixed else \
        [(settings.drop_at, settings.drop_kind)]
    for turns in seqs:
        found = []
        union = False
        for profile in profiles:
            tries = variants if profile == PROFILE_DROP else variants[:1]
            for drop_at, drop_kind in tries:
                st = settings.with_drop(drop_at, drop_kind)
                route = solve(source, target, turns, st, fittings, profile)
                if route.profile == PROFILE_UNION:
                    found = [route]
                    union = True
                    break
                if profile == PROFILE_ADJUST and any(
                        r.ok and r.profile == PROFILE_EXACT for r in found):
                    continue     # same answer as the exact fit
                found.append(route)
                if route.ok and route.profile == PROFILE_EXACT:
                    break        # no drop needed: the other drops are the same
            if union:
                break
        routes.extend(found)

    good = [r for r in routes if r.ok]
    bad = [r for r in routes if not r.ok]
    # Routes that leave the existing pipes alone come first.
    good.sort(key=lambda r: (r.trimmed > 1e-6, r.fitting_count,
                             round(r.new_length, 4),
                             r.profile != PROFILE_ADJUST))
    unique = []
    seen = []
    for r in good:
        key = tuple(tuple(round(c, 4) for c in p) for p in r.points)
        if key not in seen:
            seen.append(key)
            unique.append(r)
    bad_unique = []
    seen_reasons = []
    for r in bad:
        if r.reason not in seen_reasons:
            seen_reasons.append(r.reason)
            bad_unique.append(r)
    if not unique and not bad_unique:
        return [Route().fail("None of the allowed angles can make this "
                             "route. Tick more angles.")]
    return unique[:limit_good] + bad_unique[:limit_bad]


def _sequences(src, tgt, st, allowed, auto, max_bends):
    if src.kind == END_LINE and tgt.fixed_direction:
        if tgt.kind == END_LINE:
            arrival = tgt.direction
            aim = _sub2(tgt.point, src.point)
        else:
            arrival = branch_direction(src, tgt)
            aim = _sub2((tgt.point[0] + tgt.direction[0] * tgt.s_pref,
                         tgt.point[1] + tgt.direction[1] * tgt.s_pref),
                        src.point)
        phi = signed_turn(src.direction, arrival)
        if abs(abs(phi) - 180.0) < ANGLE_TOL:
            phi = 180.0 if _cross2(src.direction, aim) >= 0 else -180.0
        seqs = turn_sequences(phi, allowed, auto, max_bends)
        if abs(phi) < ANGLE_TOL:
            if tgt.kind == END_MAIN or \
                    abs(_cross2(src.direction, aim)) <= st.line_tol:
                seqs = [[]] + seqs
        if not seqs:
            raise _Fail(u"None of the allowed angles can make the {0}{1} turn "
                        u"needed. Tick more angles, or 'any last bend'."
                        .format(_num(abs(phi), 1), DEG))
        return seqs
    if src.kind == END_LINE or tgt.fixed_direction:
        if src.kind == END_VERTICAL and tgt.kind == END_MAIN:
            raise _Fail("Routing out of a vertical stack into the side of "
                        "another pipe isn't supported. Pick the other pipe "
                        "first and route back to the stack instead.")
        return free_sequences(allowed, min(max_bends, 2))
    return [[]]
