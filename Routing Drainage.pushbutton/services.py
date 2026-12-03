# -*- coding: utf-8 -*-
"""
services.py - what is DIFFERENT about each kind of service.

The Routing button works the same way for every service: pick an open end,
choose angles, preview, accept. Only a handful of things change between
pipework, conduit, ductwork and cable tray, and they all live here:

    * which Revit element it is (Pipe, Conduit, Duct, CableTray)
    * how to create a new length of it
    * how its size is read, compared, shown and copied
    * where its elbows come from
          pipe / duct:          Type > Routing Preferences
          conduit / cable tray: Type Properties > Fittings > Elbow
    * which project angle settings apply
    * what it is called in messages ("pipe", "conduit", ...)
    * whether it can be insulated / lined (pipe: insulation; duct:
      insulation and lining; conduit and cable tray: neither)
    * for rectangular and oval duct: keeping the duct the right way up, as
      it can't twist (see DuctService)

script.py asks find_service(element) which service an element belongs to,
then talks to that service object only. Adding a service later means adding
one class here and listing it in SERVICES.

Written for pyRevit's IronPython 2.7 AND CPython 3 engines (no f-strings).
"""
from __future__ import division, print_function

import math
import re

from Autodesk.Revit import DB
from Autodesk.Revit.DB.Electrical import CableTray, Conduit, ElectricalSetting
from Autodesk.Revit.DB.Mechanical import (Duct, DuctInsulation, DuctLining,
                                          DuctSettings)
from Autodesk.Revit.DB.Plumbing import Pipe, PipeInsulation, PipeSettings

import revit_compat as rc

DEG = u"\u00b0"


class RouteError(Exception):
    """An expected problem with a plain-English message."""
    pass


class Covering(object):
    """
    One kind of covering a service can have: insulation or (duct) lining.

    kind          "insulation" or "lining" (used in messages)
    create_class  the Revit class whose .Create() adds it
                  (PipeInsulation, DuctInsulation, DuctLining)
    ids_method    how to find it on an element ("GetInsulationIds" /
                  "GetLiningIds" on InsulationLiningBase)
    spec          project units for its thickness
    """

    def __init__(self, kind, create_class, ids_method, spec):
        self.kind = kind
        self.create_class = create_class
        self.ids_method = ids_method
        self.spec = spec


class InsulationInfo(object):
    """
    The insulation (or lining) on the picked element: what to copy onto new
    ones. covering says which kind it is.
    """

    def __init__(self, type_id, type_name, thickness, thickness_text,
                 covering=None):
        self.type_id = type_id
        self.type_name = type_name
        self.thickness = thickness
        self.thickness_text = thickness_text
        self.covering = covering

    @property
    def kind(self):
        return self.covering.kind if self.covering else "insulation"

    def describe(self):
        return u"{0}{1}, {2} thick".format(
            "Lining: " if self.kind == "lining" else "",
            self.type_name, self.thickness_text)


# =============================================================================
# The common base: everything a service must answer
# =============================================================================
class Service(object):
    """
    One kind of service. Subclasses fill in the details.

    name          shown to the user, e.g. "Pipework"
    noun / nouns  "pipe" / "pipes": used to reword the shared messages
    type_label    the Revit type's name, e.g. "Pipe Type"
    system_label  e.g. "System Type" (pipe) or "Service Type" (conduit)
    size_spec     project units used for its size, e.g. "PipeSize"
    classes       the Revit API classes this service routes
    available     False = recognised, but routing isn't built yet
    """
    name = ""
    noun = "pipe"
    nouns = "pipes"
    type_label = "Pipe Type"
    system_label = "System Type"
    size_spec = "PipeSize"
    classes = ()
    available = True

    # -- recognising elements ---------------------------------------------
    def matches(self, element):
        try:
            return isinstance(element, self.classes)
        except Exception:
            return False

    def selection_filter(self):
        """Only lets the user pick this kind of element."""
        return rc.make_selection_filter(self.classes)

    # -- wording ------------------------------------------------------------
    def say(self, text):
        """
        Reword a shared message for this service: "pipe" -> "conduit",
        "Pipes" -> "Conduits" and so on. The shared code and route maths are
        written with "pipe"; this keeps them readable without copying every
        message four times.
        """
        if not text or self.noun == "pipe":
            return text
        noun, nouns = self.noun, self.nouns

        def swap(match):
            word = nouns if match.group(2) else noun
            if match.group(1) == "P":
                word = word[0].upper() + word[1:]
            return word

        return re.sub(r"\b([Pp])ipe(s?)\b", swap, u"{0}".format(text))

    @property
    def title(self):
        return u"Routing - {0}".format(self.name)

    # -- size ------------------------------------------------------------
    def read_size(self, element):
        raise NotImplementedError

    def apply_size(self, element, size):
        raise NotImplementedError

    def same_size(self, a, b):
        return abs(a - b) <= 1e-6

    def size_text(self, doc, size):
        return rc.format_size(doc, size, self.size_spec)

    def size_scale(self, size):
        """A typical cross-section dimension (used to size test elbows)."""
        return size

    # -- system ----------------------------------------------------------
    def system_type_id(self, element):
        """The element's system type id, or None if it has none."""
        return None

    def system_text(self, doc, element):
        return "-"

    def check_target(self, doc, source, target, notes):
        """
        Can source and target be joined? Raise RouteError if not; add
        anything worth mentioning to notes.
        """
        return

    # -- creating -------------------------------------------------------
    def create(self, doc, ctx, start, end):
        """Create one straight length between two points. Returns it."""
        raise NotImplementedError

    def finish_new_elements(self, doc, ctx, element_ids, log):
        """Tidy-up after creation (e.g. make sure the system matches)."""
        return

    # -- fittings and angles ---------------------------------------------
    def angle_settings(self, doc):
        raise NotImplementedError

    def elbow_rules(self, doc, curve_type, size):
        """List of rc.ElbowRule; [] = no elbow at all; None = unreadable."""
        raise NotImplementedError

    # -- insulation and lining ---------------------------------------------
    # coverings: what this service can be covered with (see Covering).
    # Empty = it can't be insulated in Revit (conduit, cable tray).
    coverings = ()

    @property
    def covering_label(self):
        """The tick box text, e.g. 'Add matching insulation / lining'."""
        kinds = [c.kind for c in self.coverings] or ["insulation"]
        return u"Add matching " + u" / ".join(kinds)

    def read_coverings(self, doc, element):
        """A list of InsulationInfo: the element's insulation and lining."""
        found = []
        for covering in self.coverings:
            existing = rc.covering_of(doc, element.Id, covering.ids_method)
            if existing is None:
                continue
            type_id = existing.GetTypeId()
            thickness = existing.Thickness
            found.append(InsulationInfo(
                type_id, rc.element_name(doc.GetElement(type_id)),
                thickness, rc.format_size(doc, thickness, covering.spec),
                covering))
        return found

    def read_insulation(self, doc, element):
        """Just the insulation (not lining), or None."""
        for info in self.read_coverings(doc, element) if element else []:
            if info.kind == "insulation":
                return info
        return None

    def insulation_text(self, infos):
        """One line for the dialog's summary."""
        if isinstance(infos, InsulationInfo):
            infos = [infos]
        if not self.coverings:
            return u"Not used ({0} can't be insulated in Revit)".format(
                self.nouns)
        if not infos:
            kinds = u" or ".join(c.kind for c in self.coverings)
            what = u"insulated" if kinds == u"insulation" else \
                u"insulated or lined"
            return u"None (the picked {0} isn't {1})".format(self.noun, what)
        return u"\n".join(info.describe() for info in infos)

    def apply_coverings(self, doc, infos, element_ids, log):
        """
        Give every new element the same insulation / lining type and
        thickness. Revit sometimes insulates a new fitting by itself
        (copying from the pipe it joins); that insulation is corrected
        rather than doubled. Returns a list of problems (empty = all fine).
        A problem doesn't stop the route: the new pipes are still worth
        keeping.
        """
        problems = []
        if isinstance(infos, InsulationInfo):
            infos = [infos]
        for info in infos or []:
            covering = info.covering or self.coverings[0]
            for eid in element_ids:
                try:
                    existing = rc.covering_of(doc, eid, covering.ids_method)
                    if existing is None:
                        covering.create_class.Create(doc, eid, info.type_id,
                                                     info.thickness)
                        log.add(u"{0} added".format(covering.kind.title()),
                                "id {0}".format(rc.id_value(eid)))
                        continue
                    if rc.id_value(existing.GetTypeId()) != \
                            rc.id_value(info.type_id):
                        existing.ChangeTypeId(info.type_id)
                    if abs(existing.Thickness - info.thickness) > 1e-9:
                        existing.Thickness = info.thickness
                    log.add(u"{0} matched".format(covering.kind.title()),
                            "id {0}".format(rc.id_value(eid)))
                except Exception as ex:
                    problems.append(u"{0} on id {1}: {2}".format(
                        covering.kind, rc.id_value(eid), ex))
        return problems

    # Kept so older callers keep working.
    apply_insulation = apply_coverings

    # -- shape-specific rules (only rectangular / oval duct uses these) -------
    def shape_text(self, ctx):
        """Extra words for the Size line, e.g. 'Rectangular'."""
        return ""

    def rolling_block_reason(self, ctx):
        """Text if rolling offsets aren't allowed for this element, else None."""
        return None

    def check_plan(self, ctx, plan):
        """Extra checks on a finished route. Text if it can't be built."""
        return None

    def orient_new(self, doc, ctx, plan, new_curves, log):
        """Turn new lengths to line up with the source (rectangular duct)."""
        return

    def probe_directions(self, ctx, u, v):
        """
        Where to test an elbow: a list of (label, from, towards). Normally
        just the route's own plane. Flat-sided sections (rectangular duct,
        cable tray) also test rising / dropping bends - see FlatSidedMixin.
        """
        return [("route", u, v)]

    def prepare_probe(self, doc, first, second, base, log):
        """Called after making the two test lengths, before the elbow."""
        return

    # Messages about where elbows come from (overridden per service).
    fittings_source = "this pipe type's routing preferences"
    fittings_fix = "Pipe Type > Edit Type > Routing Preferences > Elbows"
    union_text = "Union from the pipe type's routing preferences"

    def no_elbow_text(self):
        return ("This {0} has no elbow ({1}).".format(
            self.type_label.lower(), self.fittings_fix))

    def no_elbow_for_size_text(self, size_text):
        return "No elbow in {0} covers size {1}.".format(
            self.fittings_source, size_text)

    def angle_not_supported_text(self, angle_text, detail):
        return u"No elbow in {0} supports {1}. {2}".format(
            self.fittings_source, angle_text, detail)

    def friendly_api_error(self, ex):
        """Turn a Revit exception into something a non-programmer can act on."""
        text = u"{0}".format(ex).lower()
        if "union" in text:
            return ("Revit could not place a union. Check {0} includes a "
                    "Union.".format(self.fittings_source))
        if "fitting" in text or "elbow" in text or "routing" in text:
            return ("Revit could not fit an elbow here with {0}.".format(
                self.fittings_source))
        if "too short" in text or "length" in text:
            return "One of the {0} would be too short for Revit to create." \
                .format(self.nouns)
        return "Revit refused the operation ({0}).".format(type(ex).__name__)


# =============================================================================
# Pipework and Ductwork share a System Type and Routing Preferences
# =============================================================================
class MechanicalService(Service):
    """
    The parts pipe and duct have in common: a System Type (which must match
    when connecting) and elbows from the type's Routing Preferences.
    system_param  the System Type parameter (piping or duct)
    """
    system_label = "System Type"
    system_param = None

    def system_type_id(self, element):
        param = rc.get_param(element, self.system_param)
        sid = param.AsElementId() if param is not None else None
        if not rc.is_valid_id(sid):
            try:
                sid = element.MEPSystem.GetTypeId()
            except Exception:
                sid = None
        if not rc.is_valid_id(sid):
            raise RouteError(
                "The picked pipe has no System Type, so new pipes can't be "
                "matched to it. Give it a System Type and try again.")
        return sid

    def system_text(self, doc, element):
        return rc.element_name(doc.GetElement(self.system_type_id(element)))

    def check_target(self, doc, source, target, notes):
        source_system = self.system_type_id(source)
        target_system = self.system_type_id(target)
        if rc.id_value(target_system) != rc.id_value(source_system):
            raise RouteError(
                "The target pipe is on a different System Type ({0}) from "
                "the pipe you are routing from ({1}), so they shouldn't be "
                "joined.".format(
                    rc.element_name(doc.GetElement(target_system)),
                    rc.element_name(doc.GetElement(source_system))))

    def finish_new_elements(self, doc, ctx, element_ids, log):
        """Make sure every new element has the source's System Type."""
        wanted = rc.id_value(ctx.system_type_id)
        for eid in element_ids:
            element = doc.GetElement(eid)
            if element is None:
                continue
            param = rc.get_param(element, self.system_param)
            if param is None:
                continue
            current = rc.id_value(param.AsElementId())
            if current == wanted:
                continue
            if param.IsReadOnly:
                log.add("System type mismatch (read-only, not changed)",
                        "id {0}: {1}".format(rc.id_value(eid), current))
            else:
                param.Set(ctx.system_type_id)
                log.add("System type corrected",
                        "id {0}".format(rc.id_value(eid)))

    def elbow_rules(self, doc, curve_type, size):
        return rc.read_elbow_rules(
            doc, curve_type, size, lambda v: self.size_text(doc, v))


# =============================================================================
# Pipework
# =============================================================================
class PipeService(MechanicalService):
    key = "pipe"
    name = "Pipework"
    noun, nouns = "pipe", "pipes"
    type_label = "Pipe Type"
    size_spec = "PipeSize"
    classes = (Pipe,)
    system_param = DB.BuiltInParameter.RBS_PIPING_SYSTEM_TYPE_PARAM
    coverings = (Covering("insulation", PipeInsulation, "GetInsulationIds",
                          "PipeInsulationThickness"),)

    def read_size(self, element):
        return element.Diameter

    def apply_size(self, element, size):
        param = rc.get_param(element, DB.BuiltInParameter.RBS_PIPE_DIAMETER_PARAM)
        if param is not None and not param.IsReadOnly:
            param.Set(size)

    def create(self, doc, ctx, start, end):
        return Pipe.Create(doc, ctx.system_type_id, ctx.type_id,
                           ctx.level_id, start, end)

    def angle_settings(self, doc):
        return rc.read_angle_settings(
            lambda: PipeSettings.GetPipeSettings(doc), "pipe",
            "Mechanical Settings > Pipe Settings > Angles")


# =============================================================================
# Conduit and Cable Tray share a Service Type and Electrical Settings
# =============================================================================
class ElectricalService(Service):
    """
    The parts conduit and cable tray have in common:
      * no System Type - a "Service Type" text instead, which is copied
        onto the new lengths and fittings;
      * fittings are set on the type itself (Edit Type > Fittings), not in
        Routing Preferences;
      * angle settings live in Electrical Settings > Angles;
      * they can't be insulated.
    """
    system_label = "Service Type"

    @staticmethod
    def service_type(element):
        param = rc.get_param(element, DB.BuiltInParameter.RBS_CTC_SERVICE_TYPE)
        if param is None:
            return ""
        return param.AsString() or ""

    def system_text(self, doc, element):
        return self.service_type(element) or "(none)"

    def check_target(self, doc, source, target, notes):
        a, b = self.service_type(source), self.service_type(target)
        if a != b:
            notes.append(
                u"The target {0} has a different Service Type ({1}). The "
                u"new {2} use the source {0}'s ({3}).".format(
                    self.noun, b or "none", self.nouns, a or "none"))

    def finish_new_elements(self, doc, ctx, element_ids, log):
        """Copy the source's Service Type onto the new elements."""
        wanted = self.service_type(ctx.source)
        if not wanted:
            return
        for eid in element_ids:
            element = doc.GetElement(eid)
            if element is None:
                continue
            param = rc.get_param(element,
                                 DB.BuiltInParameter.RBS_CTC_SERVICE_TYPE)
            if param is None or param.IsReadOnly:
                continue
            if (param.AsString() or "") != wanted:
                param.Set(wanted)
                log.add("Service Type set", "id {0}".format(rc.id_value(eid)))

    def angle_settings(self, doc):
        return rc.read_angle_settings(
            lambda: ElectricalSetting.GetElectricalSettings(doc),
            "conduit / cable tray", "Electrical Settings > Angles")


# =============================================================================
# Conduit
# =============================================================================
class ConduitService(ElectricalService):
    """
    Conduit works like pipe, except for the Electrical differences above.
    Its bend is the conduit type's Elbow fitting.
    """
    key = "conduit"
    name = "Conduit"
    noun, nouns = "conduit", "conduits"
    type_label = "Conduit Type"
    size_spec = "ConduitSize"
    classes = (Conduit,)

    fittings_source = "this conduit type's Elbow fitting"
    fittings_fix = "Conduit Type > Edit Type > Fittings > Elbow"
    union_text = "Union from the conduit type (Edit Type > Fittings > Union)"

    def read_size(self, element):
        param = rc.get_param(element,
                             DB.BuiltInParameter.RBS_CONDUIT_DIAMETER_PARAM)
        if param is not None:
            try:
                value = param.AsDouble()
                if value > 0:
                    return value
            except Exception:
                pass
        return element.Diameter

    def apply_size(self, element, size):
        param = rc.get_param(element,
                             DB.BuiltInParameter.RBS_CONDUIT_DIAMETER_PARAM)
        if param is not None and not param.IsReadOnly:
            param.Set(size)

    def create(self, doc, ctx, start, end):
        # Note the argument order: Conduit.Create(doc, type, start, end, level)
        return Conduit.Create(doc, ctx.type_id, start, end, ctx.level_id)

    def elbow_rules(self, doc, curve_type, size):
        symbol = rc.type_parameter_fitting(
            doc, curve_type, DB.BuiltInParameter.RBS_CURVETYPE_DEFAULT_ELBOW_PARAM)
        if symbol is None:
            return []
        return [rc.ElbowRule(rc.family_and_type_name(symbol), True,
                             "all sizes")]


# =============================================================================
# Ductwork
# =============================================================================
ROUND, RECTANGULAR, OVAL = "round", "rectangular", "oval"
TWIST_TOLERANCE_DEG = 1.0   # a bend this close to flat/upright is fine


class DuctSize(object):
    """
    A duct size: its shape plus diameter (round) or width x height.
    Width and height are as Revit reports them for the duct.
    """

    def __init__(self, shape, width, height=None):
        self.shape = shape
        self.width = width
        self.height = width if height is None else height

    @property
    def flat_sided(self):
        """True for rectangular and oval: these can't twist."""
        return self.shape != ROUND

    @property
    def square(self):
        return abs(self.width - self.height) <= 1e-6

    def __repr__(self):
        return "DuctSize({0}, {1}, {2})".format(self.shape, self.width,
                                                 self.height)


def _shape_name(value):
    """'round' / 'rectangular' / 'oval' from Revit's ConnectorProfileType."""
    text = u"{0}".format(value).lower()
    for name in (ROUND, RECTANGULAR, OVAL):
        if name in text:
            return name
    return None


# --- small vector helpers (Revit XYZ maths, both Python engines) -----------
def _unit(v):
    length = v.GetLength()
    return v.Divide(length) if length > 1e-12 else None


def _square_to(v, axis):
    """v with its part along axis removed (unit), or None."""
    return _unit(v.Subtract(axis.Multiply(v.DotProduct(axis))))


def _rotate_between(v, a, b):
    """
    Turn v by the same rotation that turns direction a into direction b
    (as an elbow turns the duct). a and b are unit vectors.
    """
    k = a.CrossProduct(b)
    s = k.GetLength()
    c = a.DotProduct(b)
    if s < 1e-9:
        return v
    k = k.Divide(s)
    return v.Multiply(c).Add(k.CrossProduct(v).Multiply(s)).Add(
        k.Multiply(k.DotProduct(v) * (1.0 - c)))


def _bend_is_square(x, a, b):
    """
    Can a flat-sided duct whose width runs along x bend from a to b without
    twisting? Only if the bend is flat (turns across the width) or upright
    (turns across the height): the bend's axis must line up with x or be
    square to it.
    """
    n = _unit(a.CrossProduct(b))
    if n is None:
        return True
    d = abs(n.DotProduct(x))
    tol = math.sin(math.radians(TWIST_TOLERANCE_DEG))
    return d > math.cos(math.radians(TWIST_TOLERANCE_DEG)) or d < tol


def _turn_angle(axis, current, wanted):
    """
    The smallest turn about axis that lines current up with wanted, either
    way round (a duct turned by 180 degrees is the same duct). Radians.
    """
    cur = _square_to(current, axis)
    want = _square_to(wanted, axis)
    if cur is None or want is None:
        return 0.0
    theta = math.atan2(axis.DotProduct(cur.CrossProduct(want)),
                       cur.DotProduct(want))
    if theta > math.pi / 2.0:
        theta -= math.pi
    elif theta <= -math.pi / 2.0:
        theta += math.pi
    return theta


def _width_axis(element, point):
    """The cross-section X axis of the element's end connector at point."""
    connector = rc.nearest_end_connector(element, point)
    if connector is None:
        return None
    return connector.CoordinateSystem.BasisX


def _line_up(doc, element, start, end, wanted_x, log):
    """Turn a straight duct about its own centre line so its cross-section
    X axis lines up with wanted_x (as the duct before it)."""
    current = _width_axis(element, end)
    axis = _unit(end.Subtract(start))
    if current is None or axis is None:
        return
    theta = _turn_angle(axis, current, wanted_x)
    if abs(theta) < 1e-6:
        return
    DB.ElementTransformUtils.RotateElement(
        doc, element.Id, DB.Line.CreateBound(start, end), theta)
    log.add("Duct turned to line up", "id {0}: {1} deg".format(
        rc.id_value(element.Id), rc._num(math.degrees(theta), 1)))


class FlatSidedMixin(object):
    """
    Rules for sections with a width and a height that can't twist:
    rectangular / oval duct and cable tray. (Round duct skips all of this:
    ctx.size.flat_sided is False.)

      * every bend must be flat (across the width) or upright (across the
        height) - so rolling offsets are switched off;
      * each new length is turned about its centre line to line up with the
        one before it;
      * a target must be lined up the same way;
      * elbows are tested lying flat AND rising (and dropping, where the
        families differ), and each bend in a route must have a fitting
        that can make it.
    """
    # Which upright bends to test as well as flat ones. "down" is only
    # worth testing when a different family is used (cable tray).
    vertical_tests = ("up",)
    # What the fitting is called for each kind of bend (for messages).
    bend_names = {"flat": "elbow", "up": "elbow", "down": "elbow"}

    def section_name(self, ctx):
        """e.g. 'rectangular duct' or 'cable tray' (for messages)."""
        return u"{0} {1}".format(ctx.size.shape, self.noun)

    def same_size(self, a, b):
        return (a.shape == b.shape and abs(a.width - b.width) <= 1e-6 and
                abs(a.height - b.height) <= 1e-6)

    def size_scale(self, size):
        return max(size.width, size.height)

    def rolling_block_reason(self, ctx):
        if ctx.size.flat_sided:
            return (u"Rolling offsets would twist a {0}, so only Vertical "
                    u"rise / drop is offered.".format(self.section_name(ctx)))
        return None

    def check_plan(self, ctx, plan):
        """
        Follow the section along the route, bend by bend, as the fittings
        would turn it. Every bend must be flat or upright to the section,
        have a fitting that can make it, and (when connecting) the section
        must arrive lined up with the target. Saves the cross-section
        direction for each new length in plan.duct_frames for orient_new().
        """
        size = ctx.size
        if not size.flat_sided:
            return None
        name = self.section_name(ctx)
        x = _square_to(ctx.connector.CoordinateSystem.BasisX, ctx.u_real)
        if x is None:
            return None
        points = plan.points
        angles = dict(plan.elbows)
        dirs = [ctx.u_real] + [_unit(points[i + 1].Subtract(points[i]))
                               for i in range(len(points) - 1)]
        if ctx.connect:
            dirs.append(ctx.d)
        frames = []
        for k in range(len(points)):
            if k + 1 < len(dirs):
                a, b = dirs[k], dirs[k + 1]
                if not _bend_is_square(x, a, b):
                    return (u"A {0} can't make this route without twisting: "
                            u"one of its bends is neither flat nor upright to "
                            u"it. Try Vertical rise / drop, a different "
                            u"angle, or a plan or section view.".format(name))
                problem = self._bend_available(ctx, x, a, b, angles.get(k))
                if problem:
                    return problem
                x = _square_to(_rotate_between(x, a, b), b) or x
            if k < len(points) - 1:
                frames.append(x)
        plan.duct_frames = frames
        if not ctx.connect:
            return None

        # Does it arrive lined up with the target?
        target_x = ctx.target_connector.CoordinateSystem.BasisX
        d = abs(x.DotProduct(_square_to(target_x, ctx.d) or x))
        if d > math.cos(math.radians(TWIST_TOLERANCE_DEG)):
            return None
        if d < math.sin(math.radians(TWIST_TOLERANCE_DEG)):
            if size.square:
                return None
            return (u"This route would reach the target {0} on its side "
                    u"(width and height swapped). A {1} can't twist, so try "
                    u"a different layout.".format(self.noun, name))
        return (u"The target {0} is turned at a different angle around its "
                u"length, so a {1} would have to twist to join it."
                .format(self.noun, name))

    @staticmethod
    def bend_kind(x, a, b):
        """'flat', 'up' or 'down' for a bend from a to b (width along x)."""
        n = _unit(a.CrossProduct(b))
        if n is None:
            return None
        if abs(n.DotProduct(x)) < math.cos(math.radians(TWIST_TOLERANCE_DEG)):
            return "flat"
        return "up" if b.Subtract(a).Z > 0 else "down"

    def _bend_available(self, ctx, x, a, b, angle):
        """Text if no fitting can make this bend, else None."""
        kind = self.bend_kind(x, a, b)
        probe = getattr(ctx, "probe_elbow", None)
        if kind is None or probe is None:
            return None
        if angle is None:
            angle = math.degrees(math.acos(max(-1.0, min(1.0,
                                                         a.DotProduct(b)))))
        planes = getattr(probe(angle), "planes", None) or {}
        ok = planes.get(kind)
        if ok is None and kind == "down":
            ok = planes.get("up")
        if ok is not False:
            return None
        what = {"flat": "flat", "up": "rising", "down": "dropping"}[kind]
        return (u"This route needs a {0} {1}{2} bend, and {3} can't make it "
                u"({4}).".format(what, rc._num(angle, 1), DEG,
                                 self.fittings_source, self.bend_names[kind]))

    def orient_new(self, doc, ctx, plan, new_curves, log):
        frames = getattr(plan, "duct_frames", None)
        if not frames or not ctx.size.flat_sided:
            return
        for i, element in enumerate(new_curves):
            if i < len(frames):
                _line_up(doc, element, plan.points[i], plan.points[i + 1],
                         frames[i], log)

    def probe_directions(self, ctx, u, v):
        """Flat-sided: test lying flat, rising (and dropping)."""
        if not ctx.size.flat_sided:
            return [("route", u, v)]
        up = DB.XYZ.BasisZ
        h = _square_to(u, up) or DB.XYZ.BasisX
        side = _unit(up.CrossProduct(h))
        tests = [("flat", h, side)]
        if "up" in self.vertical_tests:
            tests.append(("up", h, up))
        if "down" in self.vertical_tests:
            tests.append(("down", h, up.Negate()))
        return tests

    def prepare_probe(self, doc, first, second, base, log):
        """Line the second test length up with the first (see _line_up)."""
        if self.shape_of(first) == ROUND:
            return
        a0 = first.Location.Curve.GetEndPoint(0)
        a1 = first.Location.Curve.GetEndPoint(1)
        b0 = second.Location.Curve.GetEndPoint(0)
        b1 = second.Location.Curve.GetEndPoint(1)
        a = _unit(a1.Subtract(a0))
        b = _unit(b1.Subtract(b0))
        x = _width_axis(first, base)
        if x is None or a is None or b is None:
            return
        wanted = _rotate_between(_square_to(x, a) or x, a, b)
        _line_up(doc, second, b0, b1, wanted, log)


class DuctService(FlatSidedMixin, MechanicalService):
    """
    Ductwork works like pipework (System Type, Routing Preferences, same
    route maths) plus:
      * three shapes - round, rectangular and oval. The duct type you pick
        decides the shape, so its Routing Preferences only offer elbows of
        that shape;
      * rectangular and oval ducts can't twist. Every bend must be flat or
        upright to the duct, so rolling offsets are switched off, each new
        duct is turned to line up with the one before it, and a target duct
        must be lined up the same way;
      * a rectangular elbow is a different size bending flat or upright,
        so both are tested;
      * insulation AND lining are copied.
    """
    key = "duct"
    name = "Ductwork"
    noun, nouns = "duct", "ducts"
    type_label = "Duct Type"
    size_spec = "DuctSize"
    classes = (Duct,)
    system_param = DB.BuiltInParameter.RBS_DUCT_SYSTEM_TYPE_PARAM
    coverings = (
        Covering("insulation", DuctInsulation, "GetInsulationIds",
                 "DuctInsulationThickness"),
        Covering("lining", DuctLining, "GetLiningIds",
                 "DuctLiningThickness"),
    )
    fittings_source = "this duct type's routing preferences"
    fittings_fix = "Duct Type > Edit Type > Routing Preferences > Elbow"
    union_text = "Union from the duct type's routing preferences"

    # -- shape and size ------------------------------------------------------
    @staticmethod
    def shape_of(element):
        shape = None
        try:
            shape = _shape_name(element.DuctType.Shape)
        except Exception:
            shape = None
        if shape is None:
            for connector in rc.end_connectors(element):
                try:
                    shape = _shape_name(connector.Shape)
                except Exception:
                    shape = None
                if shape:
                    break
        return shape or ROUND

    def read_size(self, element):
        shape = self.shape_of(element)
        if shape == ROUND:
            return DuctSize(ROUND, element.Diameter)
        return DuctSize(shape, element.Width, element.Height)

    def apply_size(self, element, size):
        bip = DB.BuiltInParameter
        if size.shape == ROUND:
            values = [(bip.RBS_CURVE_DIAMETER_PARAM, size.width)]
        else:
            values = [(bip.RBS_CURVE_WIDTH_PARAM, size.width),
                      (bip.RBS_CURVE_HEIGHT_PARAM, size.height)]
        for param_id, value in values:
            param = rc.get_param(element, param_id)
            if param is not None and not param.IsReadOnly:
                param.Set(value)

    def size_text(self, doc, size):
        if not isinstance(size, DuctSize):      # a single number (a range)
            return rc.format_size(doc, size, self.size_spec)
        if size.shape == ROUND:
            return u"{0} (round)".format(
                rc.format_size(doc, size.width, self.size_spec))
        return u"{0} x {1} ({2})".format(
            rc.format_size(doc, size.width, self.size_spec),
            rc.format_size(doc, size.height, self.size_spec), size.shape)

    def create(self, doc, ctx, start, end):
        return Duct.Create(doc, ctx.system_type_id, ctx.type_id,
                           ctx.level_id, start, end)

    def angle_settings(self, doc):
        return rc.read_angle_settings(
            lambda: DuctSettings.GetDuctSettings(doc), "duct",
            "Mechanical Settings > Duct Settings > Angles")

    def elbow_rules(self, doc, curve_type, size):
        # Routing Preference size ranges are checked for round duct only;
        # for rectangular/oval the test elbow shows whether a size works.
        diameter = size.width if size.shape == ROUND else None
        return rc.read_elbow_rules(
            doc, curve_type, diameter,
            lambda v: rc.format_size(doc, v, self.size_spec))


# =============================================================================
# Cable Tray
# =============================================================================
class CableTrayService(FlatSidedMixin, ElectricalService):
    """
    Cable tray = the Electrical rules (Service Type, Electrical Settings,
    no insulation) + the flat-sided rules (it can't twist).

    Its bends are set on the type (Edit Type > Fittings): one family for
    turning flat (Horizontal Bend) and one each for turning up and down
    (Vertical Inside / Outside Bend). Revit picks the right one for each
    bend; the tool tests all three and checks each bend in a route.
    """
    key = "cabletray"
    name = "Cable Tray"
    noun, nouns = "cable tray", "cable trays"
    type_label = "Cable Tray Type"
    size_spec = "CableTraySize"
    classes = (CableTray,)
    vertical_tests = ("up", "down")
    bend_names = {"flat": "Horizontal Bend",
                  "up": "Vertical Inside / Outside Bend",
                  "down": "Vertical Inside / Outside Bend"}

    fittings_source = "this cable tray type's bend fittings"
    fittings_fix = ("Cable Tray Type > Edit Type > Fittings: Horizontal "
                    "Bend, Vertical Inside Bend, Vertical Outside Bend")
    union_text = ("Union from the cable tray type (Edit Type > Fittings > "
                  "Union)")

    # The bend settings on a cable tray type. Built-in parameter names
    # first (any language), then the English names as a fallback.
    BEND_PARAMS = (
        ("Horizontal Bend", ("RBS_CURVETYPE_DEFAULT_HORIZONTAL_BEND_PARAM",)),
        ("Vertical Inside Bend", (
            "RBS_CURVETYPE_DEFAULT_ELBOWUP_PARAM",
            "RBS_CURVETYPE_DEFAULT_VERTICAL_INSIDE_BEND_PARAM",
            "RBS_CURVETYPE_DEFAULT_VERTICALINSIDE_BEND_PARAM")),
        ("Vertical Outside Bend", (
            "RBS_CURVETYPE_DEFAULT_ELBOWDOWN_PARAM",
            "RBS_CURVETYPE_DEFAULT_VERTICAL_OUTSIDE_BEND_PARAM",
            "RBS_CURVETYPE_DEFAULT_VERTICALOUTSIDE_BEND_PARAM")),
    )

    def section_name(self, ctx):
        return self.noun

    @staticmethod
    def shape_of(element):
        return RECTANGULAR

    def read_size(self, element):
        width = rc.param_double(element, ("RBS_CABLETRAY_WIDTH_PARAM",),
                                ("Width",))
        height = rc.param_double(element, ("RBS_CABLETRAY_HEIGHT_PARAM",),
                                 ("Height",))
        if width is None:
            width = element.Width
        if height is None:
            height = element.Height
        return DuctSize(RECTANGULAR, width, height)

    def apply_size(self, element, size):
        rc.param_set(element, ("RBS_CABLETRAY_WIDTH_PARAM",), ("Width",),
                     size.width)
        rc.param_set(element, ("RBS_CABLETRAY_HEIGHT_PARAM",), ("Height",),
                     size.height)

    def size_text(self, doc, size):
        if not isinstance(size, DuctSize):
            return rc.format_size(doc, size, self.size_spec)
        return u"{0} wide x {1} deep".format(
            rc.format_size(doc, size.width, self.size_spec),
            rc.format_size(doc, size.height, self.size_spec))

    def create(self, doc, ctx, start, end):
        # Same argument order as conduit: (doc, type, start, end, level)
        return CableTray.Create(doc, ctx.type_id, start, end, ctx.level_id)

    def elbow_rules(self, doc, curve_type, size):
        """
        The bends set on the type. [] = none set at all; None = couldn't
        read the settings (the test bends then decide).
        """
        rules = []
        readable = False
        for label, bip_names in self.BEND_PARAMS:
            param = rc.find_param(curve_type, bip_names, (label,))
            if param is None:
                continue
            readable = True
            symbol = rc.type_parameter_fitting_from(doc, param)
            if symbol is not None:
                rules.append(rc.ElbowRule(u"{0}: {1}".format(
                    label, rc.family_and_type_name(symbol)), True,
                    "all sizes"))
        if not readable:
            return None
        return rules


# The order here is the order the services are listed to the user.
SERVICES = [PipeService(), DuctService(), CableTrayService(), ConduitService()]


def all_classes():
    """Every Revit class the Routing button can recognise."""
    classes = []
    for service in SERVICES:
        classes.extend(service.classes)
    return tuple(classes)


def find_service(element):
    """The Service for this element, or None."""
    for service in SERVICES:
        if service.matches(element):
            return service
    return None


def available_names():
    return [s.name for s in SERVICES if s.available]
