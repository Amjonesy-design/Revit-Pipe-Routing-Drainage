# -*- coding: utf-8 -*-
"""
Routing Drainage - connect drainage pipework while keeping it on a fall.

A separate button from "Routing" because drainage pipes are sloped: every
new length of pipe falls at the gradient you choose (e.g. 1:40) in the
direction the water flows, and stacks / drops stay truly vertical.

WHAT HAPPENS WHEN YOU CLICK THE BUTTON
--------------------------------------
1. Check the Revit version is supported (2023 - 2027).
2. Pick the drainage pipe near the open end you want to route from.
3. Pick the pipe to connect into:
       * near one of its OPEN ENDS   -> the route joins that open end, or
       * anywhere along it           -> the route joins into its side with
                                        a junction (Y-branch / tee), which
                                        Revit takes from the target pipe
                                        type's Routing Preferences >
                                        Junctions.
   (You can swap between the two in the dialog.)
4. The dialog opens: choose the fall, which way the water flows, the bend
   angles allowed, and how any height difference is taken up. Click a
   route in the list to preview it (plan + long section), then Accept.
5. Everything is created inside ONE transaction group, so a single Ctrl+Z
   removes it all. Insulation on the picked pipe is copied if ticked.

WHEN BOTH ENDS ARE AT FIXED HEIGHTS
-----------------------------------
The fall rarely meets the target exactly, so two kinds of route are listed:
    "fall adjusted to 1:52"   the new pipes' fall is changed so it fits
                              (only between the steepest and flattest
                              falls you allow)
    "1:40 + 312 mm drop"      keep the fall, add a vertical drop near the
                              picked pipe or near the target
A drop can be vertical, or at 45 degrees (set at 45 degrees plus the fall,
so both its bends are exactly 45 degrees to the sloping pipes).
Into a vertical stack (its open end, or a junction in its side) the stack
just gets longer / the junction moves up or down, so the fall always fits.

TIP: Shift+click the button to always print a detailed log to the pyRevit
output window (normally it only appears when something goes wrong).

The route maths is in drainage_geometry.py (no Revit code, so it can be
tested on any computer). Written for pyRevit's IronPython 2.7 engine
(default) AND its CPython 3 engine: no f-strings, no "{0:.2f}" formatting,
XYZ maths via methods (.Add, .Subtract ...).
"""
from __future__ import division, print_function

import math
import os
import sys
import traceback

from pyrevit import forms, revit, script

# -----------------------------------------------------------------------------
# Load the helper files that sit next to this script. The Routing button has
# files with the same names, so any copies already loaded are dropped first:
# this button always uses its own.
# -----------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE in sys.path:
    sys.path.remove(_HERE)
sys.path.insert(0, _HERE)

HELPER_FILES = ("revit_compat.py", "services.py", "drainage_geometry.py")
for _module in ("revit_compat", "services", "drainage_geometry"):
    sys.modules.pop(_module, None)

try:
    import revit_compat as rc
    import services as svc
    import drainage_geometry as dg
    from services import RouteError
except ImportError as _err:
    print("Routing Drainage could not load its helper files ({0}).".format(
        _err))
    print("Looked in: " + _HERE)
    for _name in HELPER_FILES:
        _path = os.path.join(_HERE, _name)
        print("  {0}  {1}".format(
            "FOUND  " if os.path.isfile(_path) else "MISSING", _path))
    forms.alert(
        "Routing Drainage can't find its helper files (revit_compat.py, "
        "services.py and drainage_geometry.py).\n\n"
        "They must be in the same folder as script.py:\n{0}\n\n"
        "If the folder is on ACC/BIM 360, make sure Desktop Connector has "
        "finished syncing the files. Details are in the output window."
        .format(_HERE),
        title="Routing Drainage")
    script.exit()

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System.Windows.Controls import Canvas, ComboBoxItem, TextBlock
from System.Windows.Media import Brushes, DoubleCollection
from System.Windows.Shapes import Ellipse, Line as WpfLine, Rectangle

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Plumbing import Pipe, PlumbingUtils
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ObjectType

# -----------------------------------------------------------------------------
# Settings you might want to tweak
# -----------------------------------------------------------------------------
TITLE = "Routing Drainage"
PRESET_ANGLES = [15, 30, 45, 60, 90]   # plan bend angles offered
DEFAULT_ANGLES = [45, 90]              # ticked when the dialog opens
SLOPE_PRESETS = [40, 60, 80, 100]      # falls offered, as 1:X
DEFAULT_SLOPE = 40                     # used when the picked pipe is level
STEEPEST_DEFAULT = 40                  # "adjust the fall" range, as 1:X
FLATTEST_DEFAULT = 100
JUNCTION_ANGLES = [45.0, 87.5, 90.0]   # branch-to-main angles offered
DEFAULT_JUNCTION = 45.0
MIN_STRAIGHT_MM = 50.0      # shortest straight pipe allowed between fittings
#                             (the dialog's starting value; the user can change
#                             it, but not below SMALLEST_STRAIGHT_MM)
SMALLEST_STRAIGHT_MM = 5.0  # Revit can't reliably fit elbows to shorter pipes
LEVEL_TOLERANCE_MM = 2.0    # height mismatch the fall can absorb unnoticed
LINE_TOLERANCE_MM = 1.0     # pipes this close count as in line
ANGLE_TOLERANCE_DEG = 0.5   # a fitting must come out within this angle
END_PICK_MM = 1000.0        # click within this of an open end = connect to it
END_PICK_FRACTION = 0.25    # ... or within this fraction of the pipe length
PROBE_OFFSET_FT = 30.0      # test fittings are made this far from your model
JOIN_TOLERANCE_FT = 0.001   # connectors closer than this count as touching

SLOPED = 1e-4               # a fall flatter than this counts as level

DEG = u"\u00b0"
XAML_FILE = os.path.join(_HERE, "ui.xaml")
SERVICE = svc.PipeService()

MODE_END = "end"
MODE_JUNCTION = "junction"

# Shift+click = verbose logging
try:
    from pyrevit import EXEC_PARAMS
    VERBOSE = bool(EXEC_PARAMS.config_mode)
except Exception:
    VERBOSE = False


# =============================================================================
# Logging - collects details and prints them to the pyRevit output window
# =============================================================================
class RunLog(object):
    """Notes everything useful so it can be copied back for support."""

    def __init__(self):
        self.items = []

    def add(self, label, value=""):
        self.items.append((label, u"{0}".format(value)))

    def dump(self, heading):
        output = script.get_output()
        output.print_md(u"## Routing Drainage - {0}".format(heading))
        output.print_md(u"*Copy everything below when reporting a problem.*")
        for label, value in self.items:
            print(u"{0}: {1}".format(label, value))


# =============================================================================
# Small helpers
# =============================================================================
def tup(xyz):
    return (xyz.X, xyz.Y, xyz.Z)


def xyz(p):
    return DB.XYZ(p[0], p[1], p[2])


def is_vertical(vector):
    return abs(vector.Z) > 0.999


def move_pipe_end(pipe, old_end, new_end):
    """Move the end of a pipe that sits at old_end to new_end."""
    location = pipe.Location
    line = location.Curve
    p0, p1 = line.GetEndPoint(0), line.GetEndPoint(1)
    if p0.DistanceTo(old_end) < p1.DistanceTo(old_end):
        location.Curve = DB.Line.CreateBound(new_end, p1)
    else:
        location.Curve = DB.Line.CreateBound(p0, new_end)


def ratio_value(text):
    """'40' or '1:40' -> 40.0, or None."""
    text = (text or "").strip().replace(",", ".")
    if ":" in text:
        text = text.split(":")[-1].strip()
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 else None


def make_source(connector, pipe):
    """The picked open end, as the route maths needs it."""
    u = connector.CoordinateSystem.BasisZ.Normalize()
    length = pipe.Location.Curve.Length
    if is_vertical(u):
        return dg.Source(tup(connector.Origin), None, 0.0, length,
                         up=1 if u.Z > 0 else -1)
    h = math.hypot(u.X, u.Y)
    return dg.Source(tup(connector.Origin), (u.X / h, u.Y / h), u.Z / h,
                     length)


def make_end_target(connector, pipe):
    """An open end of the target pipe, as the route maths needs it."""
    out = connector.CoordinateSystem.BasisZ.Normalize()
    length = pipe.Location.Curve.Length
    if is_vertical(out):
        return dg.Target(dg.END_VERTICAL, tup(connector.Origin),
                         up=1 if out.Z > 0 else -1, length=length)
    d = out.Negate()                    # direction INTO the target pipe
    h = math.hypot(d.X, d.Y)
    return dg.Target(dg.END_LINE, tup(connector.Origin), (d.X / h, d.Y / h),
                     d.Z / h, length)


# =============================================================================
# Facts about the picked pipes, the project and the fittings available
# =============================================================================
class ElbowOption(object):
    def __init__(self, degrees):
        self.degrees = degrees
        self.ok = False
        self.reason = ""
        self.elbow_len = 0.0
        self.elbow_name = ""

    def tooltip(self):
        return u"Uses: {0}".format(self.elbow_name) if self.ok else \
            self.reason


class ProbeResult(object):
    def __init__(self, degrees):
        self.degrees = degrees
        self.ok = False
        self.reason = ""
        self.elbow_len = 0.0
        self.name = ""


class TeeResult(object):
    def __init__(self, degrees, stack):
        self.degrees = degrees
        self.stack = stack
        self.ok = False
        self.reason = ""
        self.branch_len = 0.0
        self.main_len = 0.0
        self.name = ""
        self.method = "tee"      # "tee" or "takeoff"


class RevitFittings(dg.Fittings):
    """Answers the route maths' questions about fittings by asking Revit."""

    def __init__(self, ctx):
        self.ctx = ctx

    def elbow(self, angle, vertical=False):
        option = self.ctx.evaluate_angle(angle, vertical)
        return option.elbow_len if option.ok else None

    def elbow_reason(self, angle, vertical=False):
        return self.ctx.evaluate_angle(angle, vertical).reason

    def tee(self, angle, stack=False):
        result = self.ctx.probe_tee(angle, stack)
        return (result.branch_len, result.main_len) if result.ok else None

    def tee_reason(self, angle, stack=False):
        return self.ctx.probe_tee(angle, stack).reason


class DrainageContext(object):
    """Everything the dialog and the builder need to know."""

    def __init__(self, doc, view, pipe, connector, target_pipe, pick_point,
                 log):
        self.service = SERVICE
        self.doc = doc
        self.view = view
        self.view_kind = rc.classify_view(view)
        self.pipe = pipe
        self.source_pipe = pipe
        self.connector = connector
        self.target_pipe = target_pipe
        self.pick_point = pick_point
        self.log = log
        self.notes = []
        self.fmt = lambda value: rc.format_length(doc, value)
        service = self.service

        # --- The picked pipe ------------------------------------------------
        self.origin = connector.Origin
        self.u_real = connector.CoordinateSystem.BasisZ.Normalize()
        self.size = service.read_size(pipe)
        self.type_id = pipe.GetTypeId()
        self.curve_type = doc.GetElement(self.type_id)
        self.system_type_id = service.system_type_id(pipe)
        self.level_id = self._level_id(pipe)
        self.level = doc.GetElement(self.level_id)
        self.system_name = service.system_text(doc, pipe)
        self.type_name = rc.element_name(self.curve_type)
        self.size_text = service.size_text(doc, self.size)
        try:
            self.coverings = service.read_coverings(doc, pipe)
        except Exception as ex:
            self.coverings = []
            log.add("Reading insulation failed", ex)
        self.min_len = rc.mm_to_internal(MIN_STRAIGHT_MM)
        self.source = make_source(connector, pipe)
        if self.source.kind == dg.END_LINE:
            self.source_slope = abs(self.source.slope)
        else:
            self.source_slope = None

        # --- The target pipe --------------------------------------------------
        tp = target_pipe
        self.target_size = service.read_size(tp)
        self.target_size_text = service.size_text(doc, self.target_size)
        self.target_type_id = tp.GetTypeId()
        try:
            self.target_system_type_id = service.system_type_id(tp)
        except RouteError:
            self.target_system_type_id = self.system_type_id
            self.notes.append("The target pipe has no System Type.")
        if rc.id_value(self.target_system_type_id) != \
                rc.id_value(self.system_type_id):
            self.notes.append(
                u"The target pipe is on a different System Type ({0}). The "
                u"new pipes use the picked pipe's ({1}).".format(
                    rc.element_name(doc.GetElement(
                        self.target_system_type_id)), self.system_name))
        curve = tp.Location.Curve
        self.target_line = (curve.GetEndPoint(0), curve.GetEndPoint(1))
        self.target_len = curve.Length
        self.target_vertical = is_vertical(
            curve.GetEndPoint(1).Subtract(curve.GetEndPoint(0)).Normalize())
        self.end_connector, self.end_reason = self._find_open_end()
        self.junction_reason = None
        if self.source.kind == dg.END_VERTICAL and not self.target_vertical:
            self.junction_reason = (
                "A junction from a vertical stack into the side of another "
                "pipe isn't supported. Pick the other pipe first and route "
                "back to the stack instead.")
        self.default_mode = self._default_mode()

        # --- Project rules ----------------------------------------------------
        self.angle_settings = service.angle_settings(doc)
        try:
            self.elbow_rules = service.elbow_rules(doc, self.curve_type,
                                                   self.size)
        except Exception as ex:
            self.elbow_rules = None
            log.add("Reading the available elbows failed", ex)
        self._option_cache = {}
        self._probe_cache = {}
        self._tee_cache = {}
        self.fittings = RevitFittings(self)

        if self.source.kind == dg.END_LINE and self.source_slope < 1e-5:
            self.notes.append(u"The picked pipe is level, so the fall starts "
                              u"at 1:{0}.".format(DEFAULT_SLOPE))

    # -- set-up helpers -----------------------------------------------------
    @staticmethod
    def _level_id(pipe):
        try:
            level = pipe.ReferenceLevel
            if level is not None:
                return level.Id
        except Exception:
            pass
        param = rc.get_param(pipe, DB.BuiltInParameter.RBS_START_LEVEL_PARAM)
        if param is not None and rc.is_valid_id(param.AsElementId()):
            return param.AsElementId()
        raise RouteError("The picked pipe has no Reference Level.")

    def _find_open_end(self):
        """(connector, None) or (None, why the open end can't be used)."""
        tp = self.target_pipe
        open_ends = [c for c in rc.end_connectors(tp) if not c.IsConnected]
        if not open_ends:
            return None, ("Both ends of the target pipe are already "
                          "connected. Use a junction instead.")
        best = min(open_ends,
                   key=lambda c: c.Origin.DistanceTo(self.pick_point))
        if not self.service.same_size(self.target_size, self.size):
            return None, (u"The target pipe is a different size ({0}) from "
                          u"the picked pipe ({1}). Reducers aren't supported "
                          u"for joining open ends; use a junction instead."
                          .format(self.target_size_text, self.size_text))
        return best, None

    def _default_mode(self):
        if self.end_connector is None:
            return MODE_JUNCTION
        if self.junction_reason:
            return MODE_END
        near = self.end_connector.Origin.DistanceTo(self.pick_point)
        if near <= min(END_PICK_FRACTION * self.target_len,
                       rc.mm_to_internal(END_PICK_MM)):
            return MODE_END
        return MODE_JUNCTION

    # -- what to connect into ------------------------------------------------
    def end_target(self):
        return make_end_target(self.end_connector, self.target_pipe)

    def main_target(self, angle, reverse):
        """The target pipe as a main to join into with a junction."""
        a, b = self.target_line
        if self.target_vertical:
            return dg.Target(dg.END_STACK, (a.X, a.Y, 0.0),
                             z_range=(min(a.Z, b.Z), max(a.Z, b.Z)))
        v = b.Subtract(a)
        if v.Z > 1e-6:                # rises from a to b: water flows b -> a
            start, m = b, v.Negate()
        else:
            start, m = a, v
        if reverse:
            start = b if start is a else a
            m = m.Negate()
        h = math.hypot(m.X, m.Y)
        direction = (m.X / h, m.Y / h)
        pick = self.pick_point
        s_pref = (pick.X - start.X) * direction[0] + \
            (pick.Y - start.Y) * direction[1]
        return dg.Target(dg.END_MAIN, tup(start), direction, m.Z / h,
                         s_range=(0.0, h), s_pref=s_pref, angle=angle)

    def default_flow(self, mode):
        """+1 if water should flow towards the target, -1 if back."""
        if mode == MODE_JUNCTION:
            return 1
        # 1. The picked pipe's own fall: water runs downhill in it.
        source_flow = self.source_flow()
        if source_flow:
            return source_flow
        if self.end_connector is None:
            return 1
        # 2. The target pipe's fall.
        target = self.end_target()
        if target.kind == dg.END_LINE and abs(target.slope) > SLOPED:
            return 1 if target.slope < 0 else -1
        # 3. Whichever end is lower.
        dz = self.end_connector.Origin.Z - self.origin.Z
        return -1 if dz > rc.mm_to_internal(LEVEL_TOLERANCE_MM) else 1

    def source_flow(self):
        """
        +1 if the picked pipe falls towards its open end (water flows out
        of it into the route), -1 if it falls away from it (water flows
        into it), 0 if it is level or vertical.
        """
        src = self.source
        if src.kind == dg.END_LINE and abs(src.slope) > SLOPED:
            return 1 if src.slope < 0 else -1
        return 0

    # -- which elbows are possible? ----------------------------------------
    def evaluate_angle(self, degrees, vertical=False):
        """
        Can an elbow make this angle? vertical=True for the bends into and
        out of stacks and drops: those angles are set by the fall, so the
        project's angle settings don't apply to them.
        """
        degrees = round(float(degrees), 2)
        key = (degrees, bool(vertical))
        if key in self._option_cache:
            return self._option_cache[key]
        option = ElbowOption(degrees)
        allowed, why = self.angle_settings.allows(degrees)
        sized = [r for r in (self.elbow_rules or []) if r.size_ok]
        if degrees <= 0 or degrees > 90 + 1e-6:
            option.reason = ("The angle must be more than 0" + DEG +
                             " and no more than 90" + DEG + ".")
        elif not vertical and not allowed:
            option.reason = why
        elif self.elbow_rules is not None and not self.elbow_rules:
            option.reason = self.service.no_elbow_text()
        elif self.elbow_rules is not None and not sized:
            option.reason = self.service.no_elbow_for_size_text(
                self.size_text)
        else:
            probe = self.probe_elbow(degrees)
            if probe.ok:
                option.ok = True
                option.elbow_len = probe.elbow_len
                option.elbow_name = probe.name
            else:
                option.reason = self.service.angle_not_supported_text(
                    dg._num(degrees) + DEG, probe.reason)
                if vertical:
                    option.reason += (
                        u" (A pipe at a fall meets a vertical pipe at a bit "
                        u"less than 90{0}, so this bend has to be {1}{0}.)"
                        .format(DEG, dg._num(degrees, 1)))
        self._option_cache[key] = option
        return option

    def elbow_name(self, degrees):
        for vertical in (False, True):
            key = (round(float(degrees), 2), vertical)
            option = self._option_cache.get(key)
            if option is not None and option.ok:
                return option.elbow_name
        return u"elbow"

    def _create_pipe(self, start, end, target=False):
        doc = self.doc
        if target:
            pipe = Pipe.Create(doc, self.target_system_type_id,
                               self.target_type_id, self.level_id, start,
                               end)
            self.service.apply_size(pipe, self.target_size)
        else:
            pipe = Pipe.Create(doc, self.system_type_id, self.type_id,
                               self.level_id, start, end)
            self.service.apply_size(pipe, self.size)
        return pipe

    def probe_elbow(self, degrees):
        """
        Find out, for real, which elbow Revit uses at this angle and how big
        it is: two short test pipes are made well away from your model,
        joined with an elbow and measured, then the test is undone (rolled
        back - it never appears in your model or your undo list).
        """
        key = round(degrees, 2)
        if key in self._probe_cache:
            return self._probe_cache[key]
        doc = self.doc
        result = ProbeResult(degrees)
        actual = None
        messages = []
        u, v = DB.XYZ.BasisX, DB.XYZ.BasisY
        base = self.origin.Add(DB.XYZ.BasisZ.Multiply(PROBE_OFFSET_FT))
        length = max(3.0, self.size * 20.0)
        theta = math.radians(degrees)
        direction = u.Multiply(math.cos(theta)).Add(
            v.Multiply(math.sin(theta)))
        t = DB.Transaction(doc, "Routing Drainage: test elbow")
        t.Start()
        handler = rc.attach_quiet_failures(t, messages)  # noqa: F841
        try:
            pipe_a = self._create_pipe(base.Subtract(u.Multiply(length)),
                                       base)
            pipe_b = self._create_pipe(base,
                                       base.Add(direction.Multiply(length)))
            doc.Regenerate()
            fitting = doc.Create.NewElbowFitting(
                rc.nearest_end_connector(pipe_a, base),
                rc.nearest_end_connector(pipe_b, base))
            doc.Regenerate()
            conns = rc.end_connectors(fitting) if fitting else []
            if len(conns) < 2:
                result.reason = "Revit did not create a usable elbow."
            else:
                d1 = conns[0].CoordinateSystem.BasisZ
                d2 = conns[1].CoordinateSystem.BasisZ
                dot = max(-1.0, min(1.0, d1.DotProduct(d2)))
                actual = 180.0 - math.degrees(math.acos(dot))
                result.elbow_len = max(c.Origin.DistanceTo(base)
                                       for c in conns)
                result.name = rc.family_and_type_name(fitting.Symbol)
                if abs(actual - degrees) > ANGLE_TOLERANCE_DEG:
                    result.reason = (u"The elbow ({0}) came out at {1}{2} "
                                     u"instead.".format(
                                         result.name, dg._num(actual, 1),
                                         DEG))
                else:
                    result.ok = True
        except Exception as ex:
            result.reason = self.service.friendly_api_error(ex)
            self.log.add(u"Test elbow {0}{1} error".format(
                dg._num(degrees), DEG), ex)
        finally:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
        self.log.add(u"Test elbow {0}{1}".format(dg._num(degrees), DEG),
                     u"ok={0}, elbow='{1}', actual={2}, centre-to-end={3} "
                     u"{4} {5}".format(
                         result.ok, result.name,
                         dg._num(actual, 2) if actual is not None else "-",
                         self.fmt(result.elbow_len) if result.ok else "-",
                         result.reason, "; ".join(messages)))
        self._probe_cache[key] = result
        return result

    def probe_tee(self, degrees, stack=False):
        """
        Like probe_elbow, for the junction: a test main (two pipes of the
        target's type and size) and a test branch (the picked pipe's type
        and size) meeting at this angle are joined with
        NewTeeFitting; if the type's junction is a tap, NewTakeoffFitting
        is tried instead. Measured, then rolled back.
        """
        degrees = round(float(degrees), 2)
        key = (degrees, bool(stack))
        if key in self._tee_cache:
            return self._tee_cache[key]
        result = TeeResult(degrees, stack)
        if degrees <= 0 or degrees > 90 + 1e-6:
            result.reason = (u"A junction must be more than 0{0} and no more "
                             u"than 90{0}.".format(DEG))
            self._tee_cache[key] = result
            return result
        for method in ("tee", "takeoff"):
            self._probe_tee_once(result, degrees, stack, method)
            if result.ok:
                break
        if not result.ok and not result.reason:
            result.reason = "Revit could not make a junction fitting."
        if not result.ok:
            result.reason = (
                u"No junction at {0}{1}: {2} Check Pipe Type > Edit Type > "
                u"Routing Preferences > Junctions for the target pipe's "
                u"type.".format(dg._num(degrees, 1), DEG, result.reason))
        self._tee_cache[key] = result
        return result

    def _probe_tee_once(self, result, degrees, stack, method):
        doc = self.doc
        messages = []
        if stack:
            m, w = DB.XYZ.BasisZ.Negate(), DB.XYZ.BasisX
        else:
            m, w = DB.XYZ.BasisX, DB.XYZ.BasisY
        theta = math.radians(degrees)
        b = m.Multiply(math.cos(theta)).Add(w.Multiply(math.sin(theta)))
        base = self.origin.Add(DB.XYZ.BasisZ.Multiply(PROBE_OFFSET_FT)).Add(
            DB.XYZ.BasisX.Multiply(PROBE_OFFSET_FT))
        length = max(3.0, max(self.size, self.target_size) * 20.0)
        t = DB.Transaction(doc, "Routing Drainage: test junction")
        t.Start()
        handler = rc.attach_quiet_failures(t, messages)  # noqa: F841
        try:
            branch = self._create_pipe(base.Subtract(b.Multiply(length)),
                                       base)
            if method == "tee":
                main_a = self._create_pipe(base.Subtract(m.Multiply(length)),
                                           base, target=True)
                main_b = self._create_pipe(base, base.Add(
                    m.Multiply(length)), target=True)
                doc.Regenerate()
                fitting = doc.Create.NewTeeFitting(
                    rc.nearest_end_connector(main_a, base),
                    rc.nearest_end_connector(main_b, base),
                    rc.nearest_end_connector(branch, base))
            else:
                main = self._create_pipe(base.Subtract(m.Multiply(length)),
                                         base.Add(m.Multiply(length)),
                                         target=True)
                doc.Regenerate()
                fitting = doc.Create.NewTakeoffFitting(
                    rc.nearest_end_connector(branch, base), main)
            doc.Regenerate()
            conns = rc.connectors_of(fitting) if fitting else []
            if not conns:
                result.reason = "Revit did not create a usable fitting."
            else:
                outward = b.Negate()
                branch_conn = max(conns, key=lambda c: c.CoordinateSystem
                                  .BasisZ.DotProduct(outward))
                into = branch_conn.CoordinateSystem.BasisZ.Negate()
                dot = max(-1.0, min(1.0, into.DotProduct(m)))
                actual = math.degrees(math.acos(dot))
                others = [c for c in conns if c is not branch_conn]
                result.branch_len = branch_conn.Origin.DistanceTo(base)
                result.main_len = max([c.Origin.DistanceTo(base)
                                       for c in others] + [0.0])
                if method == "takeoff":
                    result.main_len = result.branch_len
                result.name = rc.family_and_type_name(fitting.Symbol)
                result.method = method
                if abs(actual - degrees) > ANGLE_TOLERANCE_DEG:
                    result.reason = (u"the fitting ({0}) came out at {1}{2}."
                                     .format(result.name,
                                             dg._num(actual, 1), DEG))
                else:
                    result.ok = True
                    result.reason = ""
        except Exception as ex:
            if not result.reason:
                result.reason = u"Revit refused ({0}).".format(
                    type(ex).__name__)
            self.log.add(u"Test junction {0}{1} ({2}) error".format(
                dg._num(degrees), DEG, method), ex)
        finally:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
        self.log.add(u"Test junction {0}{1} ({2}{3})".format(
            dg._num(degrees), DEG, method, ", stack" if stack else ""),
            u"ok={0}, fitting='{1}', branch={2}, main={3} {4} {5}".format(
                result.ok, result.name, self.fmt(result.branch_len),
                self.fmt(result.main_len), result.reason,
                "; ".join(messages)))

    def tee_name(self, degrees, stack):
        result = self._tee_cache.get((round(float(degrees), 2), bool(stack)))
        if result is not None and result.ok:
            return result.name
        return u"junction"

    # -- helpers for the summary ------------------------------------------
    def level_text(self, z):
        """A centreline height relative to the picked pipe's level."""
        try:
            base = self.level.ProjectElevation
            name = rc.element_name(self.level)
        except Exception:
            base, name = 0.0, "internal origin"
        value = z - base
        text = rc.format_length(self.doc, abs(value))
        return u"{0}{1} from {2}".format("+" if value >= 0 else "-", text,
                                         name)


# =============================================================================
# Pick the target
# =============================================================================
def pick_target_pipe(doc, uidoc, source_pipe, log):
    """Returns (pipe, click point) or None if Esc was pressed."""
    try:
        reference = uidoc.Selection.PickObject(
            ObjectType.Element, rc.make_selection_filter((Pipe,)),
            "Pick the pipe to connect into: near its open end, or where the "
            "junction should go (Esc to cancel)")
    except OperationCanceledException:
        return None
    pipe = doc.GetElement(reference.ElementId)
    if rc.id_value(pipe.Id) == rc.id_value(source_pipe.Id):
        raise RouteError("You picked the same pipe you are routing from. "
                         "Pick a different pipe to connect into.")
    point = reference.GlobalPoint or pipe.Location.Curve.Evaluate(0.5, True)
    # The click is on the pipe's surface: use the nearest point on its axis.
    try:
        point = pipe.Location.Curve.Project(point).XYZPoint
    except Exception:
        pass
    log.add("Target pipe id", rc.id_value(pipe.Id))
    log.add("Target click", rc.format_xyz_mm(point))
    return pipe, point


# =============================================================================
# The dialog
# =============================================================================
class DrainageDialog(forms.WPFWindow):
    """The options / preview / summary window defined in ui.xaml."""

    def __init__(self, xaml_path, ctx):
        forms.WPFWindow.__init__(self, xaml_path)
        self._ready = False
        self._busy = False
        self.ctx = ctx
        self.accepted = False
        self.route = None
        self.routes = []
        self.target = None
        self.mode = ctx.default_mode
        self.settings = None

        c = self._c
        self.rb_end = c("rbEnd")
        self.rb_junction = c("rbJunction")
        self.junction_combo = c("junctionCombo")
        self.cb_reverse = c("cbReverseMain")
        self.rb_flow_target = c("rbFlowTarget")
        self.rb_flow_source = c("rbFlowSource")
        self.slope_combo = c("slopeCombo")
        self.slope_box = c("slopeBox")
        self.steep_box = c("steepBox")
        self.flat_box = c("flatBox")
        self.cb_drop_start = c("cbDropStart")
        self.cb_drop_end = c("cbDropEnd")
        self.cb_drop_vertical = c("cbDropVertical")
        self.cb_drop_45 = c("cbDrop45")
        self.min_len_box = c("minLenBox")
        self.angle_boxes = [(deg, c("cb{0}".format(deg)))
                            for deg in PRESET_ANGLES]
        self.cb_custom = c("cbCustom")
        self.custom_box = c("customBox")
        self.cb_auto = c("cbAuto")
        self.flip = c("flipToggle")
        self.canvas = c("previewCanvas")
        self.options_list = c("optionsList")
        self.status = c("statusText")
        self.accept_button = c("acceptButton")
        self.insulation_toggle = c("insulationToggle")
        self.cb_trim = c("cbTrim")

        # --- Connect to -----------------------------------------------------
        self.rb_end.IsEnabled = ctx.end_connector is not None
        self.rb_end.ToolTip = ctx.end_reason or (
            "Join the open end of the target pipe nearest to where you "
            "clicked.")
        self.rb_junction.IsEnabled = ctx.junction_reason is None
        self.rb_junction.ToolTip = ctx.junction_reason or (
            "Join into the side of the target pipe with a junction fitting "
            "(from its type's Routing Preferences > Junctions), near where "
            "you clicked.")
        if self.mode == MODE_END:
            self.rb_end.IsChecked = True
        else:
            self.rb_junction.IsChecked = True

        self.junction_angles = []
        if ctx.target_vertical:
            item = ComboBoxItem()
            item.Content = u"Set by the fall (about 88.6{0} at 1:40)".format(
                DEG)
            self.junction_combo.Items.Add(item)
            self.junction_combo.SelectedIndex = 0
            self.junction_combo.IsEnabled = False
            self.cb_reverse.IsEnabled = False
            self.cb_reverse.ToolTip = "Stacks always flow downwards."
        elif ctx.junction_reason is None:
            index = 0
            for i, deg in enumerate(JUNCTION_ANGLES):
                result = ctx.probe_tee(deg, False)
                item = ComboBoxItem()
                item.Content = dg._num(deg, 1) + DEG
                item.IsEnabled = result.ok
                item.ToolTip = (u"Uses: {0}".format(result.name)
                                if result.ok else result.reason)
                self.junction_combo.Items.Add(item)
                self.junction_angles.append(deg)
                if result.ok and abs(deg - DEFAULT_JUNCTION) < 1e-6:
                    index = i
            self.junction_combo.SelectedIndex = index

        # --- Fall ------------------------------------------------------------
        self.slope_values = []
        if ctx.source_slope is not None and ctx.source_slope > 1e-5:
            self.slope_values.append(ctx.source_slope)
            self.slope_combo.Items.Add(u"As picked pipe: " +
                                       dg.ratio_text(ctx.source_slope))
        for x in SLOPE_PRESETS:
            self.slope_values.append(1.0 / x)
            self.slope_combo.Items.Add(dg.ratio_text(1.0 / x))
        self.slope_values.append(None)
        self.slope_combo.Items.Add(u"Custom (type below)")
        if ctx.source_slope is not None and ctx.source_slope > 1e-5:
            self.slope_combo.SelectedIndex = 0
        else:
            self.slope_combo.SelectedIndex = SLOPE_PRESETS.index(
                DEFAULT_SLOPE) if DEFAULT_SLOPE in SLOPE_PRESETS else 0
        self.steep_box.Text = dg._num(STEEPEST_DEFAULT)
        self.flat_box.Text = dg._num(FLATTEST_DEFAULT)
        # Try every drop position and type: a route that only works one way
        # (e.g. a small drop that only a 45 degree drop can make) is found.
        for box in (self.cb_drop_start, self.cb_drop_end,
                    self.cb_drop_vertical, self.cb_drop_45):
            box.IsChecked = True
        self.min_len_box.Text = dg._num(MIN_STRAIGHT_MM)
        self.min_len_box.ToolTip = (
            u"The shortest straight length of new pipe between two fittings "
            u"(and the least of an existing pipe left behind a fitting). "
            u"Lower it to squeeze fittings closer together; {0} mm at "
            u"least.".format(dg._num(SMALLEST_STRAIGHT_MM)))

        # --- Water flows ----------------------------------------------------
        self._set_flow(ctx.default_flow(self.mode))

        # --- Bend angles ----------------------------------------------------
        for deg, box in self.angle_boxes:
            option = ctx.evaluate_angle(deg)
            box.IsEnabled = option.ok
            box.ToolTip = option.tooltip()
            box.IsChecked = option.ok and deg in DEFAULT_ANGLES
        ok, tip = ctx.angle_settings.custom_allowed(PRESET_ANGLES)
        self.cb_custom.IsEnabled = ok
        self.custom_box.IsEnabled = ok
        self.cb_custom.ToolTip = tip
        self.cb_auto.IsChecked = True
        self.cb_trim.IsChecked = True

        # --- Fixed summary lines ---------------------------------------------
        c("systemText").Text = ctx.system_name
        c("typeText").Text = ctx.type_name
        size = ctx.size_text
        if not ctx.service.same_size(ctx.size, ctx.target_size):
            size += u"  (target pipe: {0})".format(ctx.target_size_text)
        c("sizeText").Text = size
        coverings = ctx.coverings or []
        c("insulationText").Text = ctx.service.insulation_text(coverings)
        self.insulation_toggle.IsChecked = bool(coverings)
        self.insulation_toggle.IsEnabled = bool(coverings)

        # --- Recalculate whenever something changes -------------------------
        for control in (self.rb_end, self.rb_junction, self.rb_flow_target,
                        self.rb_flow_source):
            control.Checked += self._on_change
        for control in [box for _, box in self.angle_boxes] + [
                self.cb_custom, self.cb_auto, self.flip, self.cb_reverse,
                self.cb_trim, self.cb_drop_start, self.cb_drop_end,
                self.cb_drop_vertical, self.cb_drop_45]:
            control.Checked += self._on_change
            control.Unchecked += self._on_change
        self.junction_combo.SelectionChanged += self._on_change
        self.slope_combo.SelectionChanged += self._on_change
        self.slope_box.TextChanged += self._on_slope_text
        self.steep_box.TextChanged += self._on_change
        self.flat_box.TextChanged += self._on_change
        self.min_len_box.TextChanged += self._on_change
        self.custom_box.TextChanged += self._on_custom_text
        self.options_list.SelectionChanged += self._on_option
        self.accept_button.Click += self._on_accept
        c("cancelButton").Click += self._on_cancel

        self._ready = True
        self._refresh()

    def _c(self, name):
        return self.FindName(name)

    def _set_flow(self, flow):
        self._busy = True
        if flow > 0:
            self.rb_flow_target.IsChecked = True
        else:
            self.rb_flow_source.IsChecked = True
        self._busy = False

    # -- events --------------------------------------------------------------
    def _on_change(self, sender, args):
        if not self._busy:
            self._refresh()

    def _on_slope_text(self, sender, args):
        if self.slope_combo.SelectedIndex != len(self.slope_values) - 1:
            self.slope_combo.SelectedIndex = len(self.slope_values) - 1
        else:
            self._refresh()

    def _on_custom_text(self, sender, args):
        if self.cb_custom.IsEnabled and self.cb_custom.IsChecked != True:
            self.cb_custom.IsChecked = True
        else:
            self._refresh()

    def _on_option(self, sender, args):
        if self._busy:
            return
        index = self.options_list.SelectedIndex
        if 0 <= index < len(self.routes):
            self._show(self.routes[index])

    def _on_accept(self, sender, args):
        if self.route is not None and self.route.ok:
            self.accepted = True
            self.Close()

    def _on_cancel(self, sender, args):
        self.accepted = False
        self.Close()

    @property
    def copy_insulation(self):
        return self.insulation_toggle.IsChecked == True

    # -- reading the choices ------------------------------------------------
    def _slope(self):
        """(fall, None) or (None, reason)."""
        index = self.slope_combo.SelectedIndex
        if 0 <= index < len(self.slope_values) and \
                self.slope_values[index] is not None:
            return self.slope_values[index], None
        x = ratio_value(self.slope_box.Text)
        if x is None:
            return None, "Type the custom fall as a number, e.g. 50 for 1:50."
        return 1.0 / x, None

    def _range(self):
        steep = ratio_value(self.steep_box.Text)
        flat = ratio_value(self.flat_box.Text)
        if steep is None or flat is None:
            return None, ("Type the steepest and flattest falls as numbers, "
                          "e.g. 40 and 100.")
        if steep > flat:
            steep, flat = flat, steep
        return (1.0 / flat, 1.0 / steep), None

    def _allowed(self):
        angles = [float(deg) for deg, box in self.angle_boxes
                  if box.IsEnabled and box.IsChecked == True]
        if self.cb_custom.IsEnabled and self.cb_custom.IsChecked == True:
            value = ratio_value(self.custom_box.Text)
            if value is not None and 0 < value <= 90 and \
                    self.ctx.evaluate_angle(value).ok:
                angles.append(value)
        return angles

    def _min_len(self):
        """(shortest straight, in Revit units, None) or (None, reason)."""
        value = ratio_value(self.min_len_box.Text)
        if value is None:
            return None, ("Type the shortest pipe between fittings in mm, "
                          "e.g. 50.")
        if value < SMALLEST_STRAIGHT_MM:
            return None, (u"The shortest pipe between fittings must be at "
                          u"least {0} mm: Revit can't fit elbows to shorter "
                          u"pipes.".format(dg._num(SMALLEST_STRAIGHT_MM)))
        return rc.mm_to_internal(value), None

    def _drops(self):
        """([positions], [types]) of drop ticked, or a reason."""
        ats = []
        if self.cb_drop_start.IsChecked == True:
            ats.append(dg.DROP_START)
        if self.cb_drop_end.IsChecked == True:
            ats.append(dg.DROP_END)
        kinds = []
        if self.cb_drop_vertical.IsChecked == True:
            kinds.append(dg.DROP_VERTICAL)
        if self.cb_drop_45.IsChecked == True:
            kinds.append(dg.DROP_45)
        if not ats or not kinds:
            return None, None, ("Tick at least one drop type and one place "
                                "to put a drop.")
        return ats, kinds, None

    def _junction_angle(self):
        index = self.junction_combo.SelectedIndex
        if 0 <= index < len(self.junction_angles):
            return self.junction_angles[index]
        return DEFAULT_JUNCTION

    # -- recalculate ---------------------------------------------------------
    def _refresh(self):
        if not self._ready:
            return
        ctx = self.ctx
        mode = MODE_JUNCTION if self.rb_junction.IsChecked == True \
            else MODE_END
        if mode != self.mode:
            self.mode = mode
            self._set_flow(ctx.default_flow(mode))
        junction = mode == MODE_JUNCTION
        self.junction_combo.IsEnabled = junction and not ctx.target_vertical
        self.cb_reverse.IsEnabled = junction and not ctx.target_vertical
        self.rb_flow_target.IsEnabled = not junction
        self.rb_flow_source.IsEnabled = not junction
        if junction and self.rb_flow_target.IsChecked != True:
            self._set_flow(1)
        self.slope_box.IsEnabled = \
            self.slope_combo.SelectedIndex == len(self.slope_values) - 1

        problem = None
        slope, why = self._slope()
        problem = problem or why
        slope_range, why = self._range()
        problem = problem or why
        min_len, why = self._min_len()
        problem = problem or why
        allowed = self._allowed()
        try:
            if junction:
                self.target = ctx.main_target(self._junction_angle(),
                                              self.cb_reverse.IsChecked == True)
            else:
                self.target = ctx.end_target()
        except Exception as ex:
            self.target = None
            problem = problem or u"{0}".format(ex)
        both_fixed = ctx.source.kind == dg.END_LINE and self.target is not \
            None and self.target.kind in (dg.END_LINE, dg.END_MAIN)
        for control in (self.cb_drop_start, self.cb_drop_end,
                        self.cb_drop_vertical, self.cb_drop_45,
                        self.steep_box, self.flat_box):
            control.IsEnabled = both_fixed
        drop_ats, drop_kinds, why = self._drops()
        if both_fixed:
            problem = problem or why
        if not drop_ats:
            drop_ats, drop_kinds = [dg.DROP_END], [dg.DROP_VERTICAL]
        if not allowed and problem is None:
            problem = ("Tick at least one bend angle (greyed-out angles can't "
                       "be made with this pipe type - hover to see why).")

        routes = []
        if problem is None:
            flow = 1 if self.rb_flow_target.IsChecked == True else -1
            st = dg.Settings(
                slope, flow, slope_range, drop_ats[0], min_len,
                self.flip.IsChecked == True,
                rc.mm_to_internal(LEVEL_TOLERANCE_MM),
                rc.mm_to_internal(LINE_TOLERANCE_MM), ctx.fmt,
                drop_kinds[0], self.cb_trim.IsChecked == True,
                drop_ats=drop_ats, drop_kinds=drop_kinds)
            self.settings = st
            try:
                routes = dg.route_options(ctx.source, self.target, st,
                                          ctx.fittings, allowed,
                                          self.cb_auto.IsChecked == True)
            except Exception as ex:
                ctx.log.add("Route maths error", traceback.format_exc())
                problem = u"Something went wrong working out the routes " \
                          u"({0}).".format(ex)
        if problem is not None:
            routes = [dg.Route().fail(problem)]
            routes[0].label = "-"

        previous = self.route.label if self.route is not None else None
        self._busy = True
        self.routes = routes
        self.options_list.Items.Clear()
        for route in routes:
            if route.ok:
                text = u"\u2713  {0}   ({1} fitting(s), {2} of pipe)".format(
                    route.label, route.fitting_count,
                    ctx.fmt(route.new_length))
            else:
                text = u"\u2717  {0}: {1}".format(route.label, route.reason)
            self.options_list.Items.Add(text)
        keep = [i for i, r in enumerate(routes)
                if r.label == previous and r.ok]
        self.options_list.SelectedIndex = keep[0] if keep else 0
        self._busy = False
        self._show(routes[self.options_list.SelectedIndex])

    # -- show one route --------------------------------------------------------
    def _show(self, route):
        ctx = self.ctx
        self.route = route
        warning = self._flow_warning()
        if not route.ok:
            self.status.Text = u"Not possible: " + route.reason
            if warning:
                self.status.Text += u"\n" + warning[0]
            self.status.Foreground = Brushes.Firebrick
        else:
            self.status.Text = u"OK - {0}. Press Accept to create the " \
                               u"route.".format(route.label)
            self.status.Foreground = Brushes.DarkGreen
        self.accept_button.IsEnabled = route.ok
        self._summary(route)
        try:
            flow = self.settings.flow if self.settings is not None else 1
            draw_preview(self.canvas, ctx, route, self.target, flow)
        except Exception:
            ctx.log.add("Preview error", traceback.format_exc())

    def _flow_warning(self):
        """A note if 'Water flows' disagrees with the picked pipe's fall."""
        if self.settings is None or self.mode == MODE_JUNCTION:
            return []
        natural = self.ctx.source_flow()
        if natural and natural != self.settings.flow:
            return [u"CHECK 'Water flows': the picked pipe falls {0} its "
                    u"open end, so water in it flows {1}.".format(
                        "towards" if natural > 0 else "away from",
                        "out into the new route" if natural > 0 else
                        "into it from the new route")]
        return []

    def _summary(self, route):
        ctx = self.ctx
        c = self._c
        tp = ctx.target_pipe
        if self.mode == MODE_JUNCTION:
            what = u"stack" if ctx.target_vertical else u"pipe"
            c("targetText").Text = u"Junction into the side of {0} id {1}" \
                .format(what, rc.id_value(tp.Id))
        else:
            dz = ctx.end_connector.Origin.Z - ctx.origin.Z \
                if ctx.end_connector is not None else 0.0
            c("targetText").Text = u"Open end of pipe id {0} ({1})".format(
                rc.id_value(tp.Id),
                "same height" if abs(dz) < 1e-6 else u"{0} {1}".format(
                    ctx.fmt(abs(dz)), "higher" if dz > 0 else "lower"))
        if not route.ok:
            for name in ("fallText", "levelsText", "elbowText",
                         "countsText"):
                c(name).Text = "-"
            c("notesText").Text = u"\n".join(
                self._flow_warning() + list(ctx.notes)) or "-"
            return
        if route.union:
            fall = u"As the existing pipes"
        elif route.slope is None:
            fall = u"No new sloping pipe (pipes in line)"
        else:
            fall = dg.ratio_text(route.slope)
        if route.drop:
            fall += u", with a {0} {1} drop".format(
                ctx.fmt(abs(route.drop)),
                u"45" + DEG if route.drop_kind == dg.DROP_45 else
                u"vertical")
        c("fallText").Text = fall
        nodes = route.nodes or route.points
        c("levelsText").Text = u"Start: {0}\nEnd: {1}\n(pipe centreline)" \
            .format(ctx.level_text(nodes[0][2]), ctx.level_text(nodes[-1][2]))
        names = []
        for _, kind, angle in route.fittings:
            if kind == "union":
                text = u"Union (from routing preferences)"
            elif kind == "tee":
                text = u"{0} ({1}{2} junction)".format(
                    ctx.tee_name(angle, ctx.target_vertical),
                    dg._num(angle, 1), DEG)
            else:
                text = u"{0} ({1}{2})".format(ctx.elbow_name(angle),
                                              dg._num(angle, 1), DEG)
            if text not in names:
                names.append(text)
        c("elbowText").Text = u"\n".join(names) or "-"
        c("countsText").Text = u"{0} new pipe(s), {1} fitting(s), {2} of " \
            u"new pipe".format(route.pipe_count, route.fitting_count,
                               ctx.fmt(route.new_length))
        notes = self._flow_warning() + list(ctx.notes) + list(route.notes)
        c("notesText").Text = u"\n".join(notes) if notes else "-"


# =============================================================================
# Preview drawing: plan (top) and unfolded long section (bottom)
# =============================================================================
def _dashes():
    dashes = DoubleCollection()
    dashes.Add(4.0)
    dashes.Add(3.0)
    return dashes


def _line(canvas, p1, p2, brush, thickness, dashed=False):
    line = WpfLine()
    line.X1, line.Y1 = p1
    line.X2, line.Y2 = p2
    line.Stroke = brush
    line.StrokeThickness = thickness
    if dashed:
        line.StrokeDashArray = _dashes()
    canvas.Children.Add(line)


def _circle(canvas, centre, radius, stroke, fill):
    dot = Ellipse()
    dot.Width = dot.Height = radius * 2.0
    dot.Stroke = stroke
    dot.Fill = fill
    dot.StrokeThickness = 1.5
    Canvas.SetLeft(dot, centre[0] - radius)
    Canvas.SetTop(dot, centre[1] - radius)
    canvas.Children.Add(dot)


def _square(canvas, centre, half, stroke, fill):
    box = Rectangle()
    box.Width = box.Height = half * 2.0
    box.Stroke = stroke
    box.Fill = fill
    box.StrokeThickness = 1.5
    Canvas.SetLeft(box, centre[0] - half)
    Canvas.SetTop(box, centre[1] - half)
    canvas.Children.Add(box)


def _text(canvas, text, x, y, brush, bold=False):
    label = TextBlock()
    label.Text = text
    label.Foreground = brush
    label.FontSize = 11
    if bold:
        from System.Windows import FontWeights
        label.FontWeight = FontWeights.Bold
    Canvas.SetLeft(label, x)
    Canvas.SetTop(label, y)
    canvas.Children.Add(label)


def _fit(points, left, top, width, height, margin=30.0, exaggerate=False):
    """Scale 2D points into a box. Returns (to_screen, y_factor)."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    span_x = max(max_x - min_x, 1e-6)
    span_y = max(max_y - min_y, 1e-6)
    sx = (width - 2 * margin) / span_x
    sy = (height - 2 * margin) / span_y
    if exaggerate:
        # Falls are tiny next to the lengths, so heights may be stretched
        # (up to 25 times) to make them visible.
        if sy <= sx:
            sx = sy
        else:
            sy = min(sy, sx * 25.0)
    else:
        sx = sy = min(sx, sy)
    off_x = left + (width - span_x * sx) / 2.0
    off_y = top + (height - span_y * sy) / 2.0

    def screen(p):
        return (off_x + (p[0] - min_x) * sx,
                off_y + (max_y - p[1]) * sy)
    return screen, sy / sx


def draw_preview(canvas, ctx, route, target, flow=1):
    canvas.Children.Clear()
    width = float(canvas.Width)
    height = float(canvas.Height)
    plan_h = height * 0.56
    half = width / 2.0
    _draw_plan(canvas, ctx, route, target, 0.0, 0.0, half, plan_h)
    _draw_3d(canvas, ctx, route, target, half, 0.0, half, plan_h)
    _line(canvas, (half, 0), (half, plan_h), Brushes.LightGray, 1)
    _line(canvas, (0, plan_h), (width, plan_h), Brushes.LightGray, 1)
    _draw_section(canvas, ctx, route, target, plan_h, width, height - plan_h,
                  flow)


def _target_point(ctx, target):
    if target is None:
        return ctx.pick_point
    if target.kind in (dg.END_LINE, dg.END_VERTICAL):
        return xyz(target.point)
    return ctx.pick_point


def _draw_plan(canvas, ctx, route, target, left, top, width, height):
    view = ctx.view
    if ctx.view_kind == "plan":
        ax, ay = view.RightDirection, view.UpDirection
    else:
        ax, ay = DB.XYZ.BasisX, DB.XYZ.BasisY
    origin = ctx.origin

    def flat2(p):
        if not isinstance(p, DB.XYZ):
            p = xyz(p)
        w = p.Subtract(origin)
        return (w.DotProduct(ax), w.DotProduct(ay))

    ok = route is not None and route.ok
    nodes = list(route.nodes) if ok else []
    tpoint = _target_point(ctx, target)
    reach = [tpoint.DistanceTo(origin)] + [
        xyz(n).DistanceTo(origin) for n in nodes]
    stub = 0.25 * max(reach + [1e-3])
    items = [origin, tpoint] + [xyz(n) for n in nodes]
    src_back = None
    if ctx.source.kind == dg.END_LINE:
        d = ctx.source.direction
        src_back = origin.Subtract(DB.XYZ(d[0], d[1], 0.0).Multiply(stub))
        items.append(src_back)
    tgt_line = None
    if target is not None and target.kind == dg.END_LINE:
        d = target.direction
        tgt_line = (tpoint, tpoint.Add(DB.XYZ(d[0], d[1], 0).Multiply(stub)))
    elif target is not None and target.kind == dg.END_MAIN:
        j = xyz(route.junction) if ok and route.junction else tpoint
        d = DB.XYZ(target.direction[0], target.direction[1], 0)
        tgt_line = (j.Subtract(d.Multiply(stub * 1.5)),
                    j.Add(d.Multiply(stub * 1.5)))
    if tgt_line:
        items += list(tgt_line)
    screen2, _ = _fit([flat2(p) for p in items], left, top, width, height)

    def screen(p):
        return screen2(flat2(p))

    _text(canvas, "Plan", left + 6, top + 4, Brushes.DimGray, True)
    good = Brushes.SteelBlue
    bad = Brushes.Firebrick
    # Existing pipes
    if src_back is not None:
        _line(canvas, screen(src_back), screen(origin), Brushes.Gray, 7)
        sx, sy = screen(src_back)
        _text(canvas, "Picked pipe", sx - 30, sy + 8, Brushes.DimGray)
    else:
        _circle(canvas, screen(origin), 7, Brushes.Gray, Brushes.LightGray)
        sx, sy = screen(origin)
        _text(canvas, "Picked stack", sx - 30, sy + 10, Brushes.DimGray)
    _circle(canvas, screen(origin), 3, Brushes.DimGray, Brushes.White)
    if tgt_line:
        _line(canvas, screen(tgt_line[0]), screen(tgt_line[1]), Brushes.Gray,
              7)
        bx, by = screen(tgt_line[1])
        _text(canvas, "Target pipe", bx - 60, by - 24, Brushes.DimGray)
    elif target is not None:
        _circle(canvas, screen(tpoint), 7, Brushes.Gray, Brushes.LightGray)
        bx, by = screen(tpoint)
        _text(canvas, "Target stack", bx - 84, by - 22, Brushes.DimGray)

    if ok:
        kinds = route.piece_kinds
        for i in range(len(nodes) - 1):
            kind = kinds[i] if i < len(kinds) else "route"
            a, b = xyz(nodes[i]), xyz(nodes[i + 1])
            if kind == "drop":
                if math.hypot(b.X - a.X, b.Y - a.Y) > 1e-6:   # 45 deg drop
                    _line(canvas, screen(a), screen(b), Brushes.Purple, 5)
                    pa, pb = screen(a), screen(b)
                    _text(canvas, u"45" + DEG + u" drop",
                          (pa[0] + pb[0]) / 2 - 20, (pa[1] + pb[1]) / 2 - 22,
                          Brushes.Purple, True)
                else:
                    _square(canvas, screen(a), 5, Brushes.Purple,
                            Brushes.Plum)
                continue
            if _is_cut_back(route, kinds, i):
                _line(canvas, screen(a), screen(b), Brushes.Tomato, 5, True)
                pa, pb = screen(a), screen(b)
                _text(canvas, u"cut back", (pa[0] + pb[0]) / 2 - 20,
                      (pa[1] + pb[1]) / 2 + 6, Brushes.Tomato, True)
                continue
            brush = good if kind == "route" else Brushes.LightSteelBlue
            _line(canvas, screen(a), screen(b), brush, 5)
            pa, pb = screen(a), screen(b)
            px = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
            if px > 40 and kind == "route":
                nx, ny = -(pb[1] - pa[1]) / px * 14, (pb[0] - pa[0]) / px * 14
                plan_len = math.hypot(b.X - a.X, b.Y - a.Y)
                _text(canvas, ctx.fmt(plan_len),
                      (pa[0] + pb[0]) / 2 + nx - 18,
                      (pa[1] + pb[1]) / 2 + ny - 8, good)
        for index, kind, angle in route.fittings:
            p = xyz(route.points[index])
            centre = screen(p)
            if kind == "tee":
                _circle(canvas, centre, 7, Brushes.DarkGreen,
                        Brushes.LightGreen)
                _text(canvas, u"junction", centre[0] + 10, centre[1] + 6,
                      Brushes.DarkGreen, True)
            else:
                _circle(canvas, centre, 6, Brushes.DarkOrange, Brushes.Orange)
        def plan_key(p):
            return (round(p[0], 4), round(p[1], 4))
        keys = [plan_key(p) for p in route.points]
        shown = []
        for index, kind, angle in route.fittings:
            if kind != "elbow":
                continue
            key = keys[index]
            if key in shown:
                continue
            shown.append(key)
            cx, cy = screen(xyz(route.points[index]))
            if keys.count(key) > 1:
                # the two bends of a drop sit on top of each other in plan
                _square(canvas, (cx, cy), 6, Brushes.Purple, Brushes.Plum)
                _text(canvas, u"drop", cx - 38, cy - 6, Brushes.Purple, True)
            elif angle > 80.0 and route.end_angle is not None and \
                    index == len(route.points) - 1 and \
                    target is not None and target.kind == dg.END_VERTICAL:
                _text(canvas, u"bend into stack", cx + 9, cy + 2,
                      Brushes.DarkOrange, True)
            else:
                _text(canvas, dg._num(angle, 1) + DEG, cx + 8, cy + 2,
                      Brushes.DarkOrange, True)
    else:
        _line(canvas, screen(origin), screen(tpoint), bad, 1.5, True)


def _is_cut_back(route, kinds, i):
    """Is piece i the part of an existing pipe that gets cut off?"""
    if i == 0 and kinds and kinds[0] == "source" and \
            route.source_extend < -1e-9:
        return True
    if i == len(kinds) - 1 and kinds[-1] == "target" and \
            route.target_extend < -1e-9:
        return True
    return False


def _view_axes_3d(ctx):
    """
    Screen right / up for the 3D sketch: the active 3D view's own
    orientation, or else an isometric view from the bottom right of the
    plan (as the plan is shown).
    """
    view = ctx.view
    if ctx.view_kind == "3d":
        return view.RightDirection, view.UpDirection, u"3D (as your view)"
    if ctx.view_kind == "plan":
        right, up = view.RightDirection, view.UpDirection
    else:
        right, up = DB.XYZ.BasisX, DB.XYZ.BasisY
    right = DB.XYZ(right.X, right.Y, 0.0).Normalize()
    up = DB.XYZ(up.X, up.Y, 0.0).Normalize()
    eye = right.Subtract(up).Add(DB.XYZ.BasisZ.Multiply(1.15)).Normalize()
    forward = eye.Negate()
    ax = forward.CrossProduct(DB.XYZ.BasisZ).Normalize()
    ay = ax.CrossProduct(forward).Normalize()
    return ax, ay, u"3D (isometric)"


def _draw_3d(canvas, ctx, route, target, left, top, width, height):
    ax, ay, title = _view_axes_3d(ctx)
    origin = ctx.origin

    def flat2(p):
        if not isinstance(p, DB.XYZ):
            p = xyz(p)
        w = p.Subtract(origin)
        return (w.DotProduct(ax), w.DotProduct(ay))

    ok = route is not None and route.ok
    nodes = [xyz(n) for n in route.nodes] if ok else []
    tpoint = _target_point(ctx, target)
    if ok and route.junction:
        tpoint = xyz(route.junction)
    stub = 0.25 * max([tpoint.DistanceTo(origin)] +
                      [n.DistanceTo(origin) for n in nodes] + [1e-3])
    src_body = origin.Subtract(ctx.u_real.Multiply(stub))
    tgt_body = None
    if target is not None:
        if target.kind in (dg.END_LINE, dg.END_VERTICAL):
            out = ctx.end_connector.CoordinateSystem.BasisZ.Normalize()
            tgt_body = (tpoint, tpoint.Subtract(out.Multiply(stub)))
        elif target.kind == dg.END_MAIN:
            m = DB.XYZ(target.direction[0], target.direction[1],
                       target.slope).Normalize()
            tgt_body = (tpoint.Subtract(m.Multiply(stub * 1.5)),
                        tpoint.Add(m.Multiply(stub * 1.5)))
        else:
            tgt_body = (tpoint.Add(DB.XYZ.BasisZ.Multiply(stub)),
                        tpoint.Subtract(DB.XYZ.BasisZ.Multiply(stub)))
    items = [origin, tpoint, src_body] + nodes + (list(tgt_body)
                                                  if tgt_body else [])
    screen2, _ = _fit([flat2(p) for p in items], left, top, width, height)

    def screen(p):
        return screen2(flat2(p))

    _text(canvas, title, left + 6, top + 4, Brushes.DimGray, True)
    _line(canvas, screen(src_body), screen(origin), Brushes.Gray, 7)
    sx, sy = screen(src_body)
    _text(canvas, u"Picked", sx - 18, sy + 6, Brushes.DimGray)
    if tgt_body:
        _line(canvas, screen(tgt_body[0]), screen(tgt_body[1]), Brushes.Gray,
              7)
        tx, ty = screen(tgt_body[1])
        _text(canvas, u"Target", tx - 18, ty + 6, Brushes.DimGray)
    if not ok:
        _line(canvas, screen(origin), screen(tpoint), Brushes.Firebrick, 1.5,
              True)
        return
    kinds = route.piece_kinds
    for i in range(len(nodes) - 1):
        kind = kinds[i] if i < len(kinds) else "route"
        a, b = nodes[i], nodes[i + 1]
        if _is_cut_back(route, kinds, i):
            _line(canvas, screen(a), screen(b), Brushes.Tomato, 5, True)
            continue
        if kind == "drop":
            brush = Brushes.Purple
        elif kind == "route":
            brush = Brushes.SteelBlue
        else:
            brush = Brushes.LightSteelBlue
        _line(canvas, screen(a), screen(b), brush, 5)
    for index, kind, angle in route.fittings:
        centre = screen(xyz(route.points[index]))
        if kind == "tee":
            _circle(canvas, centre, 6, Brushes.DarkGreen, Brushes.LightGreen)
        else:
            _circle(canvas, centre, 5, Brushes.DarkOrange, Brushes.Orange)
    # A small "up" arrow so the orientation is clear.
    bx, by = left + width - 18, top + height - 14
    _line(canvas, (bx, by), (bx, by - 22), Brushes.DimGray, 1.5)
    _line(canvas, (bx - 4, by - 16), (bx, by - 22), Brushes.DimGray, 1.5)
    _line(canvas, (bx + 4, by - 16), (bx, by - 22), Brushes.DimGray, 1.5)
    _text(canvas, u"up", bx - 26, by - 18, Brushes.DimGray)


def _draw_section(canvas, ctx, route, target, top, width, height, flow):
    _text(canvas, "Long section (unfolded along the route)", 6, top + 4,
          Brushes.DimGray, True)
    ok = route is not None and route.ok
    if not ok:
        _text(canvas, "No route to show.", 12, top + 26, Brushes.Firebrick)
        return
    nodes = route.nodes
    dist = [0.0]
    for a, b in zip(nodes, nodes[1:]):
        dist.append(dist[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    pts = [(dist[i], nodes[i][2]) for i in range(len(nodes))]
    total = max(dist[-1], 1e-3)
    stub = 0.15 * total
    src = ctx.source
    if src.kind == dg.END_LINE:
        src_stub = (-stub, nodes[0][2] - src.slope * stub)
    else:
        src_stub = (0.0, src.point[2] + src.up * stub)
        # A picked stack: nodes start at its open end.
    tgt_stub = None
    if target is not None:
        end = pts[-1]
        if target.kind == dg.END_LINE:
            tgt_stub = (end[0] + stub, end[1] + target.slope * stub)
        elif target.kind == dg.END_VERTICAL:
            tgt_stub = (end[0], end[1] - target.up * stub)
        elif target.kind == dg.END_STACK:
            tgt_stub = None
    extra = [src_stub] + ([tgt_stub] if tgt_stub else [])
    if target is not None and target.kind == dg.END_STACK:
        extra += [(pts[-1][0], pts[-1][1] + stub), (pts[-1][0],
                                                    pts[-1][1] - stub)]
    screen, factor = _fit(pts + extra, 0.0, top + 12, width, height - 12,
                          margin=34.0, exaggerate=True)
    good = Brushes.SteelBlue
    first = pts[0]
    _line(canvas, screen(src_stub), screen(first), Brushes.Gray, 6)
    if tgt_stub:
        _line(canvas, screen(pts[-1]), screen(tgt_stub), Brushes.Gray, 6)
    if target is not None and target.kind == dg.END_STACK:
        _line(canvas, screen((pts[-1][0], pts[-1][1] + stub)),
              screen((pts[-1][0], pts[-1][1] - stub)), Brushes.Gray, 6)
    if target is not None and target.kind == dg.END_MAIN:
        sx, sy = screen(pts[-1])
        _line(canvas, (sx - 26, sy), (sx + 26, sy), Brushes.Gray, 6)
    kinds = route.piece_kinds
    for i in range(len(pts) - 1):
        kind = kinds[i] if i < len(kinds) else "route"
        a, b = screen(pts[i]), screen(pts[i + 1])
        if _is_cut_back(route, kinds, i):
            _line(canvas, a, b, Brushes.Tomato, 4, True)
            continue
        brush = good if kind in ("route", "drop") else Brushes.LightSteelBlue
        _line(canvas, a, b, brush, 4)
        if kind == "route" and abs(b[0] - a[0]) > 50:
            plan_len = pts[i + 1][0] - pts[i][0]
            fall = abs(pts[i + 1][1] - pts[i][1]) / max(plan_len, 1e-9)
            _text(canvas, dg.ratio_text(fall).split(" ")[0],
                  (a[0] + b[0]) / 2 - 14, (a[1] + b[1]) / 2 - 18, good)
        if kind == "drop":
            _text(canvas, ctx.fmt(abs(pts[i + 1][1] - pts[i][1])) + " drop",
                  a[0] + 6, (a[1] + b[1]) / 2 - 7, Brushes.Purple, True)
    for p in route.points:
        near = min(range(len(nodes)), key=lambda i: sum(
            (nodes[i][k] - p[k]) ** 2 for k in range(3)))
        _circle(canvas, screen((dist[near], p[2])), 4, Brushes.DarkOrange,
                Brushes.Orange)
    fx, fy = screen(first)
    _text(canvas, ctx.level_text(nodes[0][2]), fx + 4, fy - 20,
          Brushes.DimGray)
    lx, ly = screen(pts[-1])
    _text(canvas, ctx.level_text(nodes[-1][2]), max(lx - 150, 4), ly + 8,
          Brushes.DimGray)
    arrow = u"water flows \u2192" if flow > 0 else u"\u2190 water flows"
    _text(canvas, arrow, width - 110, top + 4, Brushes.SteelBlue)
    if factor > 1.5:
        _text(canvas, u"heights \u00d7{0}".format(dg._num(factor, 0)),
              width - 110, top + 20, Brushes.DimGray)


# =============================================================================
# Build the route in the model
# =============================================================================
def _touching(element, point, what):
    """The end connector of element at point, or a RouteError."""
    conn = rc.nearest_end_connector(element, point)
    if conn is None or conn.Origin.DistanceTo(point) > JOIN_TOLERANCE_FT:
        raise RouteError(u"Couldn't find the end of the {0} where the "
                         u"fitting should go.".format(what))
    return conn


def make_junction(doc, ctx, branch, point, angle, log):
    """
    Join 'branch' (its end is at 'point', on the target pipe's centre line)
    into the side of the target pipe. The target pipe is split at the point
    and a tee (Y-branch) is added; if the type's junction is a tap, a
    takeoff is used instead. Returns the fitting.
    """
    main = ctx.target_pipe
    probe = ctx.probe_tee(angle, ctx.target_vertical)
    methods = ["tee", "takeoff"]
    if probe.ok and probe.method == "takeoff":
        methods.reverse()
    errors = []
    for method in methods:
        branch_conn = _touching(branch, point, "new pipe")
        sub = DB.SubTransaction(doc)
        sub.Start()
        try:
            if method == "tee":
                new_id = PlumbingUtils.BreakCurve(doc, main.Id, point)
                doc.Regenerate()
                piece = doc.GetElement(new_id)
                fitting = doc.Create.NewTeeFitting(
                    _touching(main, point, "target pipe"),
                    _touching(piece, point, "target pipe"), branch_conn)
            else:
                fitting = doc.Create.NewTakeoffFitting(branch_conn, main)
            if fitting is None:
                raise RouteError("Revit did not create a junction fitting.")
            doc.Regenerate()
            sub.Commit()
            log.add("New junction ({0})".format(method),
                    u"id {0} ({1})".format(
                        rc.id_value(fitting.Id),
                        rc.family_and_type_name(fitting.Symbol)))
            return fitting
        except Exception as ex:
            errors.append(u"{0}: {1}".format(method, ex))
            if sub.HasStarted() and not sub.HasEnded():
                sub.RollBack()
    log.add("Junction errors", "; ".join(errors))
    raise RouteError(
        "Revit could not place a junction fitting. Check the target pipe "
        "type's Routing Preferences > Junctions has a fitting for this size "
        "and angle.")


def create_route(ctx, route, mode, log, copy_insulation=True):
    """
    Create the pipes and fittings. Everything is undone if anything fails.
    Returns (new element ids, insulation problems).
    """
    doc = ctx.doc
    service = ctx.service
    new_ids = []           # new pipes and elbows (get system + insulation)
    other_ids = []         # junction fittings (belong to the target too)
    messages = []
    insulation_problems = []
    group = DB.TransactionGroup(doc, "Routing Drainage")
    group.Start()
    t = None
    try:
        t = DB.Transaction(doc, "Create drainage pipes and fittings")
        t.Start()
        handler = rc.attach_quiet_failures(t, messages)  # noqa: F841

        # Lengthen (or, if negative, shorten) the existing pipes along their
        # own lines.
        if abs(route.source_extend) > 1e-9:
            new_end = ctx.origin.Add(ctx.u_real.Multiply(route.source_extend))
            move_pipe_end(ctx.pipe, ctx.origin, new_end)
            log.add("Picked pipe {0} by".format(
                "lengthened" if route.source_extend > 0 else "shortened"),
                ctx.fmt(abs(route.source_extend)))
        if mode == MODE_END and abs(route.target_extend) > 1e-9:
            tc = ctx.end_connector
            out = tc.CoordinateSystem.BasisZ.Normalize()
            new_end = tc.Origin.Add(out.Multiply(route.target_extend))
            move_pipe_end(ctx.target_pipe, tc.Origin, new_end)
            log.add("Target pipe {0} by".format(
                "lengthened" if route.target_extend > 0 else "shortened"),
                ctx.fmt(abs(route.target_extend)))
        doc.Regenerate()

        points = [xyz(p) for p in route.points]
        if route.union:
            union = doc.Create.NewUnionFitting(
                _touching(ctx.pipe, points[0], "picked pipe"),
                _touching(ctx.target_pipe, points[0], "target pipe"))
            new_ids.append(union.Id)
            log.add("New union", "id {0}".format(rc.id_value(union.Id)))
        else:
            pipes = []
            for i in range(len(points) - 1):
                pipe = Pipe.Create(doc, ctx.system_type_id, ctx.type_id,
                                   ctx.level_id, points[i], points[i + 1])
                service.apply_size(pipe, ctx.size)
                pipes.append(pipe)
                new_ids.append(pipe.Id)
                log.add("New pipe", u"id {0} from {1} to {2}".format(
                    rc.id_value(pipe.Id), rc.format_xyz_mm(points[i]),
                    rc.format_xyz_mm(points[i + 1])))
            doc.Regenerate()
            chain = [(ctx.pipe, "picked pipe")]
            chain += [(p, "new pipe") for p in pipes]
            if mode == MODE_END:
                chain.append((ctx.target_pipe, "target pipe"))
            for index, kind, angle in route.fittings:
                point = points[index]
                first, first_name = chain[index]
                if kind == "tee":
                    fitting = make_junction(doc, ctx, first, point, angle,
                                            log)
                    other_ids.append(fitting.Id)
                    continue
                second, second_name = chain[index + 1]
                fitting = doc.Create.NewElbowFitting(
                    _touching(first, point, first_name),
                    _touching(second, point, second_name))
                if fitting is None:
                    raise RouteError("Revit did not create an elbow.")
                new_ids.append(fitting.Id)
                log.add("New elbow", u"id {0} ({1}, {2}{3})".format(
                    rc.id_value(fitting.Id),
                    rc.family_and_type_name(fitting.Symbol),
                    dg._num(angle, 1), DEG))

        status = t.Commit()
        if status != DB.TransactionStatus.Committed:
            raise RouteError("Revit rejected the new pipes: " +
                             "; ".join(messages))

        t = DB.Transaction(doc, "Match system type and insulation")
        t.Start()
        service.finish_new_elements(doc, ctx, new_ids, log)
        coverings = ctx.coverings or []
        if copy_insulation and coverings:
            doc.Regenerate()
            insulation_problems = service.apply_coverings(
                doc, coverings, new_ids, log)
            for problem in insulation_problems:
                log.add("Insulation problem", problem)
        t.Commit()

        group.Assimilate()   # ONE undo step
    except Exception:
        if t is not None and t.HasStarted() and not t.HasEnded():
            t.RollBack()
        if group.HasStarted() and not group.HasEnded():
            group.RollBack()
        log.add("Revit messages", "; ".join(messages) or "none")
        raise

    log.add("Revit messages", "; ".join(messages) or "none")
    return new_ids + other_ids, insulation_problems


# =============================================================================
# Main
# =============================================================================
def main(log):
    doc = revit.doc
    uidoc = revit.uidoc

    version = rc.get_revit_version()
    log.add("Revit version", version)
    log.add("pyRevit version", rc.pyrevit_version())
    log.add("Python engine", rc.python_engine())
    status, message = rc.check_revit_version(version)
    if status == "too_old":
        forms.alert(message, title=TITLE)
        return
    if status == "too_new" and not forms.alert(message, title=TITLE,
                                                yes=True, no=True):
        return

    view = doc.ActiveView
    view_kind = rc.classify_view(view)
    log.add("View", u"{0} ({1})".format(rc.element_name(view), view_kind))
    if view_kind is None:
        forms.alert("Please open a plan, section, elevation or 3D view and "
                    "try again.", title=TITLE)
        return

    # --- Step 1: the pipe to route from -------------------------------------
    try:
        reference = uidoc.Selection.PickObject(
            ObjectType.Element, rc.make_selection_filter((Pipe,)),
            "Pick the drainage pipe near the open end you want to route "
            "from (Esc to cancel)")
    except OperationCanceledException:
        return
    pipe = doc.GetElement(reference.ElementId)
    pick_point = reference.GlobalPoint or pipe.Location.Curve.Evaluate(
        0.5, True)
    connector = rc.nearest_end_connector(pipe, pick_point)
    log.add("Source id", rc.id_value(pipe.Id))
    if connector is None:
        forms.alert("That pipe has no end connectors.", title=TITLE)
        return
    log.add("Open end", rc.format_xyz_mm(connector.Origin))
    log.add("Open end direction", connector.CoordinateSystem.BasisZ)
    if connector.IsConnected:
        joined = rc.connected_owner_names(connector)
        forms.alert(
            "The end of the pipe nearest to where you clicked is already "
            "connected{0}.\n\nPick the pipe closer to an open end.".format(
                " to " + ", ".join(joined) if joined else ""), title=TITLE)
        return

    # --- Step 2: the pipe to connect into ------------------------------------
    picked = pick_target_pipe(doc, uidoc, pipe, log)
    if picked is None:
        return
    target_pipe, target_click = picked

    # --- Step 3: facts ---------------------------------------------------------
    ctx = DrainageContext(doc, view, pipe, connector, target_pipe,
                          target_click, log)
    log.add("System Type", ctx.system_name)
    log.add("Pipe Type", ctx.type_name)
    log.add("Size", ctx.size_text)
    log.add("Picked pipe fall", dg.ratio_text(ctx.source_slope)
            if ctx.source_slope is not None else "vertical")
    log.add("Target size", ctx.target_size_text)
    log.add("Target vertical", ctx.target_vertical)
    log.add("Open end usable", ctx.end_reason or "yes")
    log.add("Junction usable", ctx.junction_reason or "yes")
    log.add("Default mode", ctx.default_mode)
    log.add("Angle settings", ctx.angle_settings.describe())
    log.add("Available elbows", "; ".join(
        u"{0} [{1}{2}]".format(r.name, r.size_text,
                                "" if r.size_ok else ", wrong size")
        for r in (ctx.elbow_rules or [])) or "none / unreadable")
    if ctx.end_reason and ctx.junction_reason:
        raise RouteError(ctx.end_reason + "\n\n" + ctx.junction_reason)

    # --- Step 4: dialog ---------------------------------------------------------
    dialog = DrainageDialog(XAML_FILE, ctx)
    dialog.ShowDialog()
    if not dialog.accepted:
        log.add("Result", "Cancelled in the dialog")
        return
    route = dialog.route
    log.add("Mode", dialog.mode)
    log.add("Chosen route", route.label)
    log.add("Turns", route.turns)
    log.add("Profile", route.profile)
    log.add("Fall", dg.ratio_text(route.slope))
    log.add("Drop", ctx.fmt(abs(route.drop)) if route.drop else "none")
    log.add("Points", "; ".join(rc.format_xyz_mm(xyz(p))
                                for p in route.points))

    # --- Step 5: build ---------------------------------------------------------
    new_ids, insulation_problems = create_route(ctx, route, dialog.mode, log,
                                                dialog.copy_insulation)
    log.add("Result", "Created {0} element(s)".format(len(new_ids)))
    if insulation_problems:
        LOG_PROBLEM[0] = True
        forms.alert(
            u"The route was created, but insulation couldn't be added in {0} "
            u"place(s). Please check the new elements and add it by hand "
            u"(Modify | Pipes > Add Insulation). Details are in the output "
            u"window.".format(len(insulation_problems)), title=TITLE)
    try:
        id_list = List[DB.ElementId]()
        for eid in new_ids:
            id_list.Add(eid)
        uidoc.Selection.SetElementIds(id_list)   # highlight the new route
    except Exception:
        pass


# Set to True when something went partly wrong, so the log is printed.
LOG_PROBLEM = [False]

if __name__ == "__main__":
    LOG = RunLog()
    try:
        main(LOG)
        if VERBOSE or LOG_PROBLEM[0]:
            LOG.dump("run details")
    except OperationCanceledException:
        pass   # Esc pressed somewhere unexpected - just stop quietly
    except RouteError as err:
        LOG.add("Stopped", err)
        LOG.dump("route not created")
        forms.alert(u"{0}\n\nThe model has not been changed.".format(err),
                    title=TITLE)
    except Exception as err:
        LOG.add("Error", u"{0}: {1}".format(type(err).__name__, err))
        LOG.add("Traceback", traceback.format_exc())
        LOG.dump("error")
        forms.alert(
            u"Sorry - the route could not be created. {0}\n\nThe model has "
            u"not been changed. Technical details are in the pyRevit output "
            u"window; please copy them if you report this.".format(
                SERVICE.friendly_api_error(err)),
            title=TITLE)
