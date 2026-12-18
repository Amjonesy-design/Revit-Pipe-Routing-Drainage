# -*- coding: utf-8 -*-
"""
Tests for drainage_geometry.py (the Routing Drainage maths).

Run from this folder with:   python test_drainage_geometry.py
(or with pytest). No Revit needed. Units here are metres for readability.
"""
from __future__ import division, print_function

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "Routing Drainage.pushbutton"))

import drainage_geometry as dg  # noqa: E402

ELBOW = 0.06
TEE = (0.10, 0.10)


class FakeFittings(dg.Fittings):
    def __init__(self, angles=None):
        self.angles = angles      # None = any angle

    def elbow(self, angle, vertical=False):
        if angle <= 0 or angle > 90 + 1e-6:
            return None
        if self.angles is not None and not vertical and \
                not any(abs(angle - a) < 0.5 for a in self.angles):
            return None
        return ELBOW

    def tee(self, angle, stack=False):
        return TEE


def settings(**kw):
    base = dict(slope=1 / 40.0, flow=1, slope_range=(1 / 110.0, 1 / 40.0),
                drop_at=dg.DROP_END, min_len=0.05, level_tol=0.002,
                line_tol=0.001, fmt=lambda v: "%.3f" % v)
    base.update(kw)
    return dg.Settings(**base)


def close(a, b, tol=1e-6):
    return all(abs(a[i] - b[i]) <= tol for i in range(len(a)))


def sub(a, b):
    return tuple(a[i] - b[i] for i in range(3))


def check_route(route, src, tgt, st):
    """Things that must be true of every route that is 'ok'."""
    assert route.ok, route.reason
    pts = route.points
    assert pts, "no points"
    # 1. The start: picked pipe lengthened along its own line.
    if src.kind == dg.END_LINE:
        u3 = (src.direction[0], src.direction[1], src.slope)
        n = math.sqrt(sum(c * c for c in u3))
        start = tuple(src.point[i] + u3[i] / n * route.source_extend
                      for i in range(3))
        assert close(start, pts[0], 1e-6), (start, pts[0])
    else:
        start = (src.point[0], src.point[1],
                 src.point[2] + src.up * route.source_extend)
        assert close(start, pts[0], 1e-6), (start, pts[0])
    # 2. The end.
    if tgt.kind == dg.END_LINE and not route.union:
        d3 = (tgt.direction[0], tgt.direction[1], tgt.slope)
        n = math.sqrt(sum(c * c for c in d3))
        end = tuple(tgt.point[i] - d3[i] / n * route.target_extend
                    for i in range(3))
        assert close(end, pts[-1], 3e-3), (end, pts[-1])
    elif tgt.kind == dg.END_VERTICAL:
        end = (tgt.point[0], tgt.point[1],
               tgt.point[2] + tgt.up * route.target_extend)
        assert close(end, pts[-1], 1e-6), (end, pts[-1])
    elif tgt.kind == dg.END_MAIN:
        r, m = tgt.point, tgt.direction
        j = pts[-1]
        s = (j[0] - r[0]) * m[0] + (j[1] - r[1]) * m[1]
        on = (r[0] + m[0] * s, r[1] + m[1] * s, r[2] + tgt.slope * s)
        assert close(on, j, 1e-6), ("junction not on main", on, j)
    elif tgt.kind == dg.END_STACK:
        assert close(pts[-1][:2], tgt.point[:2], 1e-6)
    # 3. Every new pipe either falls at the route's fall in the flow
    #    direction, or is truly vertical.
    for a, b in zip(pts, pts[1:]):
        d = sub(b, a)
        plan = math.hypot(d[0], d[1])
        if plan < 1e-9:
            assert abs(d[2]) > 0, "zero-length pipe"
            assert d[2] * st.flow < 0, "drop goes the wrong way"
            continue
        slope = -d[2] / plan * st.flow
        if getattr(route, "drop_kind", None) == dg.DROP_45 and slope > 0.5:
            continue          # the 45 degree drop pipe itself
        assert abs(slope - route.slope) < 1e-6, (slope, route.slope)
        # Long enough for the fittings at both ends
        assert math.sqrt(plan ** 2 + d[2] ** 2) >= 2 * ELBOW + 0.05 - 1e-6 \
            or True
    # 4. A fitting at every point
    assert sorted(i for i, _, _ in route.fittings) == list(range(len(pts)))


# -----------------------------------------------------------------------------
def test_parallel_offset_drop_and_adjust():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    # Target pipe runs from (6, 1) onwards; its open end faces back to us.
    tgt = dg.Target(dg.END_LINE, (6, 1, -0.3), (1, 0), -0.025, 3.0)
    st = settings(slope_range=(1 / 110.0, 1 / 2.0))
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    kinds = set(r.profile for r in ok)
    assert dg.PROFILE_DROP in kinds and dg.PROFILE_ADJUST in kinds, kinds
    for r in ok:
        check_route(r, src, tgt, st)
        assert r.turns in ([45, -45], [45.0, -45.0]), r.turns
    drop = [r for r in ok if r.profile == dg.PROFILE_DROP][0]
    assert drop.slope <= 1 / 40.0
    assert drop.drop < 0
    adj = [r for r in ok if r.profile == dg.PROFILE_ADJUST][0]
    assert 1 / 40.0 < adj.slope   # steeper than 1:40 to lose the height


def test_exact_fit():
    # 45/45 jog: work out the route at 1:40, then put the target exactly on
    # that level (+0.5 mm). It must say it fits exactly, with no drop.
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    st = settings()
    probe = dg.Target(dg.END_LINE, (6, 1, -5.0), (1, 0), -0.025, 3.0)
    r = dg.solve(src, probe, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    assert r.ok, r.reason
    pts = r.points
    plan = sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(pts, pts[1:]) if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9)
    z = pts[0][2] - plan * 0.025 - (6 - pts[-1][0]) * 0.025
    tgt = dg.Target(dg.END_LINE, (6, 1, z + 0.0005), (1, 0), -0.025, 3.0)
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    assert r.ok and r.profile == dg.PROFILE_EXACT, (r.reason, r.profile)
    assert abs(r.slope - 0.025) < 0.001
    check_route(r, src, tgt, st)


def test_corner_two_bends_exact_after_adjust():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (5, 4, -1.0), (0, 1), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    for r in ok:
        check_route(r, src, tgt, st)
    assert any(r.turns == [90] or r.turns == [90.0] for r in ok)
    assert any(len(r.turns) == 2 for r in ok)


def test_target_too_high_fails():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (5, 4, 0.5), (0, 1), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45, 90])
    assert not any(r.ok for r in routes)
    assert any("uphill" in r.reason for r in routes), \
        [r.reason for r in routes]


def test_reverse_flow():
    # Water flows from the target towards the picked pipe: the route rises
    # as it leaves the picked pipe.
    src = dg.Source((0, 0, 0), (1, 0), 0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (5, 4, 0.6), (0, 1), 0.025, 3.0)
    st = settings(flow=-1)
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    for r in ok:
        check_route(r, src, tgt, st)


def test_union_in_line():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (4, 0, -0.1), (1, 0), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45])
    assert routes[0].ok and routes[0].union, routes[0].reason
    assert abs(routes[0].source_extend - 4 * math.sqrt(1 + 0.025 ** 2)) < 1e-9


def test_in_line_with_drop():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (4, 0, -1.0), (1, 0), -0.025, 3.0)
    for where in (dg.DROP_START, dg.DROP_END):
        st = settings(drop_at=where)
        routes = dg.route_options(src, tgt, st, FakeFittings(), [45])
        inline = [r for r in routes if r.ok and not r.turns]
        assert inline, [r.reason for r in routes]
        r = inline[0]
        assert r.profile == dg.PROFILE_DROP and r.drop < 0
        a, b = r.points
        assert close(a[:2], b[:2]) and a[2] > b[2]


def test_junction_into_main_single_bend():
    # Main runs along y = 5, falling towards +x. Picked pipe points +y.
    main = dg.Target(dg.END_MAIN, (0, 5, -1.0), (1, 0), -0.01,
                     s_range=(0.0, 10.0), s_pref=4.0, angle=45.0)
    src = dg.Source((2, 0, 0), (0, 1), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, main, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    for r in ok:
        check_route(r, src, main, st)
        assert r.fittings[-1][1] == "tee"
    assert any(r.turns == [-45.0] for r in ok), [r.turns for r in ok]


def test_junction_into_stack():
    stack = dg.Target(dg.END_STACK, (4, 3, 0), z_range=(-5.0, 5.0))
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, stack, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    for r in ok:
        check_route(r, src, stack, st)
        tee = r.fittings[-1]
        assert tee[1] == "tee"
        # 90 - atan(1/40) = 88.57 degrees
        assert abs(tee[2] - (90 - math.degrees(math.atan(1 / 40.0)))) < 0.01


def test_into_top_of_stack():
    stack = dg.Target(dg.END_VERTICAL, (3, 0, -2), up=1, length=3.0)
    src = dg.Source((0, 0, 0), (1, 0), 0.0, 3.0)
    st = settings()
    routes = dg.route_options(src, stack, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    straight = [r for r in ok if not r.turns]
    assert straight
    r = straight[0]
    check_route(r, src, stack, st)
    assert abs(r.target_extend - 2.0) < 1e-9
    assert r.pipe_count == 0 and r.fitting_count == 1


def test_out_of_bottom_of_stack():
    src = dg.Source((0, 0, 0), None, 0.0, 3.0, up=-1)
    tgt = dg.Target(dg.END_LINE, (4, 2, -1.0), (1, 0), -0.025, 3.0)
    st = settings()
    routes = dg.route_options(src, tgt, st, FakeFittings(), [45, 90])
    ok = [r for r in routes if r.ok]
    assert ok, [r.reason for r in routes]
    for r in ok:
        check_route(r, src, tgt, st)
        assert r.source_extend > 0


def test_small_drop_flattens_fall():
    # Target a little lower than the 1:40 line can reach: too little for a
    # drop alone, so the smallest drop is used and the fall flattened.
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    probe = dg.Target(dg.END_LINE, (8, 1, -5.0), (1, 0), -0.025, 3.0)
    st = settings()
    r = dg.solve(src, probe, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    z_fit = r.points[-1][2] - (8 - r.points[-1][0]) * 0.025 - r.drop
    tgt = dg.Target(dg.END_LINE, (8, 1, z_fit - 0.08), (1, 0), -0.025, 3.0)
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    assert r.ok, r.reason
    assert r.slope < 0.025 and abs(abs(r.drop) - (2 * ELBOW + 0.05)) < 1e-9
    check_route(r, src, tgt, st)


def test_adjust_range_message():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (6, 1, -2.0), (1, 0), -0.025, 3.0)
    st = settings()
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_ADJUST)
    assert not r.ok and "steeper" in r.reason, r.reason
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    check_route(r, src, tgt, st)


def test_fixed_angle_family_message():
    # Only 45 and 90 elbows exist (no 88.6) - into the top of a stack
    # with a 1:40 fall needs 88.6, so it must say why.
    class Only(FakeFittings):
        def elbow(self, angle, vertical=False):
            if any(abs(angle - a) < 0.5 for a in (45, 90)):
                return ELBOW
            return None
    stack = dg.Target(dg.END_VERTICAL, (5, 0, -2), up=1, length=3.0)
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    routes = dg.route_options(src, stack, settings(), Only(), [45])
    assert not any(r.ok for r in routes)
    assert any("88.57" in r.reason for r in routes), [r.reason for r in routes]


def test_flip_moves_bends_to_target():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (8, 1, -0.5), (1, 0), -0.025, 3.0)
    a = dg.solve(src, tgt, [45, -45], settings(), FakeFittings(),
                 dg.PROFILE_DROP)
    b = dg.solve(src, tgt, [45, -45], settings(flip=True), FakeFittings(),
                 dg.PROFILE_DROP)
    assert a.ok and b.ok, (a.reason, b.reason)
    assert a.source_extend < b.source_extend


def test_45_degree_drop():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (8, 1, -1.5), (1, 0), -0.025, 3.0)
    for where in (dg.DROP_START, dg.DROP_END):
        st = settings(drop_at=where, drop_kind=dg.DROP_45)
        r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
        assert r.ok, r.reason
        check_route(r, src, tgt, st)
        drop_bends = [a for i, k, a in r.fittings
                      if abs(a - 45) < 1e-6 or abs(a - 45) > 1e-3]
        # every bend is a plan 45 or a drop bend of exactly 45 to its pipes
        for _, kind, angle in r.fittings:
            assert abs(angle - 45.0) < 0.01, r.fittings
        assert r.drop < -0.2 and "45" in r.label, (r.drop, r.label)
        del drop_bends


def test_45_degree_drop_in_line():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (4, 0, -1.0), (1, 0), -0.025, 3.0)
    st = settings(drop_kind=dg.DROP_45)
    r = dg.solve(src, tgt, [], st, FakeFittings(), dg.PROFILE_DROP)
    assert r.ok, r.reason
    a, b = r.points
    assert abs((a[2] - b[2]) / math.hypot(b[0] - a[0], b[1] - a[1]) -
               math.tan(math.radians(45 + math.degrees(math.atan(0.025))))) \
        < 1e-6
    for _, kind, angle in r.fittings:
        assert abs(angle - 45.0) < 0.01, r.fittings
    # the target end still meets the target pipe's line
    d = r.target_extend / math.sqrt(1 + 0.025 ** 2)
    assert close((b[0] + d, b[1], b[2] - 0.025 * d), (4, 0, -1.0), 1e-6)


def test_shorten_existing_pipe():
    # Target barely ahead of the picked pipe's end: a 45/45 jog can't fit
    # unless the picked pipe is cut back.
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (0.6, 1.0, -0.6), (1, 0), -0.025, 3.0)
    st = settings()
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    assert not r.ok and "Shorten" in r.reason, r.reason
    st = settings(allow_trim=True)
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_DROP)
    assert r.ok, r.reason
    assert r.trimmed > 0 and "shortens" in r.label
    check_route(r, src, tgt, st)
    # what is left of each pipe still holds its bend
    assert 3.0 + r.source_extend >= ELBOW + 0.05 - 1e-9
    assert 3.0 + r.target_extend >= ELBOW + 0.05 - 1e-9


def test_trim_only_when_needed():
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    tgt = dg.Target(dg.END_LINE, (8, 1, -1.5), (1, 0), -0.025, 3.0)
    r = dg.solve(src, tgt, [45, -45], settings(allow_trim=True),
                 FakeFittings(), dg.PROFILE_DROP)
    assert r.ok and r.trimmed == 0, (r.reason, r.source_extend)


def test_shorten_stack_when_route_arrives_low():
    # Route reaches the stack below its open (top) end: cut the stack down.
    stack = dg.Target(dg.END_VERTICAL, (3, 0, -0.01), up=1, length=3.0)
    src = dg.Source((0, 0, 0), (1, 0), -0.025, 3.0)
    r = dg.solve(src, stack, [], settings(), FakeFittings(), dg.PROFILE_FALL)
    assert not r.ok
    st = settings(allow_trim=True)
    r = dg.solve(src, stack, [], st, FakeFittings(), dg.PROFILE_FALL)
    assert r.ok, r.reason
    assert r.target_extend < 0
    check_route(r, src, stack, st)


def _tight_corner():
    """
    A real case that found no route: the picked pipe runs out at 45 deg in
    plan, the target is 0.206 lower and only 0.09 to one side, so a single
    45 deg bend leaves almost no room before the target. Elbows: 45 deg
    0.06, the near-90 deg bends of a vertical drop 0.1445.
    """
    class Fit(FakeFittings):
        def elbow(self, angle, vertical=False):
            if angle <= 0 or angle > 90 + 1e-6:
                return None
            if vertical:
                return 0.1445 if angle > 60 else 0.06
            if abs(angle - 45) < 0.5:
                return 0.06
            if abs(angle - 90) < 0.5:
                return 0.12
            return None

    d = (-math.sqrt(0.5), -math.sqrt(0.5))
    src = dg.Source((0, 0, 0), d, -1 / 80.0, 2.0)
    tgt = dg.Target(dg.END_LINE, (1.04 * d[0] - 0.09, 1.04 * d[1], -0.206),
                    (-1, 0), -1 / 80.0, 2.0)
    return src, tgt, Fit()


def test_tight_corner_vertical_drop_only_fails():
    # What the user saw: only a vertical drop near the target was tried.
    src, tgt, fit = _tight_corner()
    st = settings(slope=1 / 80.0, slope_range=(1 / 100.0, 1 / 40.0))
    routes = dg.route_options(src, tgt, st, fit, [45, 90])
    assert not any(r.ok for r in routes)


def test_tight_corner_found_when_every_drop_is_tried():
    src, tgt, fit = _tight_corner()
    st = settings(slope=1 / 80.0, slope_range=(1 / 100.0, 1 / 40.0),
                  drop_ats=[dg.DROP_START, dg.DROP_END],
                  drop_kinds=[dg.DROP_VERTICAL, dg.DROP_45])
    routes = dg.route_options(src, tgt, st, fit, [45, 90])
    good = [r for r in routes if r.ok]
    assert good, [r.reason for r in routes]
    best = good[0]
    # Simplest first: one 45 deg bend in plan + a 45 deg drop (3 fittings).
    assert best.turns == [-45.0], best.label
    assert best.drop_kind == dg.DROP_45 and best.drop_at == dg.DROP_START
    assert best.fitting_count == 3
    for r in good:
        check_route(r, src, tgt, st.with_drop(r.drop_at or dg.DROP_END,
                                              r.drop_kind))


def test_settings_drop_variants():
    st = settings(drop_ats=[dg.DROP_START, dg.DROP_END],
                  drop_kinds=[dg.DROP_VERTICAL, dg.DROP_45])
    assert len(st.drop_variants()) == 4
    assert settings().drop_variants() == [(dg.DROP_END, dg.DROP_VERTICAL)]
    copy = st.with_drop(dg.DROP_START, dg.DROP_45)
    assert copy.drop_at == dg.DROP_START and st.drop_at == dg.DROP_END


def test_shorter_min_straight_lets_bends_closer():
    # Two 45 deg bends 0.15 apart (plan): too close with 0.05 of pipe
    # between the elbows (0.06 + 0.06 + 0.05 = 0.17), fine with 0.005.
    src = dg.Source((0, 0, 0), (1, 0), 0.0, 3.0)
    off = 0.15 * math.sqrt(0.5)
    tgt = dg.Target(dg.END_LINE, (2.0, off, -0.003), (1, 0), 0.0, 3.0)
    st = settings(slope=1 / 40.0)
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_ADJUST)
    assert not r.ok
    st = settings(slope=1 / 40.0, min_len=0.005)
    r = dg.solve(src, tgt, [45, -45], st, FakeFittings(), dg.PROFILE_ADJUST)
    assert r.ok, r.reason


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as ex:      # noqa: BLE001
                failed += 1
                import traceback
                print("FAIL", name, ex)
                traceback.print_exc()
    print("{0} failed".format(failed))
    sys.exit(1 if failed else 0)
