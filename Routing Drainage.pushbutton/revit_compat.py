# -*- coding: utf-8 -*-
"""
revit_compat.py - everything that differs between Revit / Python versions.

WHY THIS FILE EXISTS
--------------------
Autodesk changes the Revit API a little every year, and pyRevit can run
scripts on two different Python "engines":

    * IronPython 2.7  - pyRevit's default engine (all Revit versions).
    * CPython 3       - optional; used when a script starts with "#! python3".

Instead of scattering "if version >= 2024" checks all over script.py, every
version-sensitive call lives here. script.py just calls these helpers.

VERSION DIFFERENCES HANDLED HERE (Revit 2023 - 2027)
-----------------------------------------------------
1. ElementId number:  .IntegerValue (2023 and earlier) vs .Value (2024+).
   In 2024 Autodesk switched element ids to 64-bit numbers.
2. Creating an ElementId from a number: ElementId(int) vs ElementId(Int64).
3. Units: only ForgeTypeId / UnitTypeId / SpecTypeId are used.
   (The old DisplayUnitType / UnitType enums were removed in 2022.)
   IntegerValue (point 1) was removed from the API in 2026, so .Value is
   always tried first.
4. UnitFormatUtils.Format has had different "overloads" (argument lists)
   over the years - we try the modern one first, then older ones.
5. Element.Name on types: IronPython sometimes can't read it directly, so
   there's a safe fallback.
6. Angle settings (Mechanical Settings > Pipe Settings > Angles, Duct
   Settings > Angles and Electrical Settings > Angles): the property names
   are discovered at run time so a renamed property doesn't crash the tool.
7. Revit 2025 and 2026 run on .NET 8, Revit 2027 on .NET 10, instead of
   .NET Framework 4.8. Python classes that "implement" a Revit interface
   (selection filters, failure handlers) need a unique __namespace__ on
   CPython 3 - see below. None of the API calls this tool uses were changed
   or deprecated in 2027.
"""
from __future__ import division, print_function

import math
import platform
import sys
import uuid

import clr  # noqa: F401  (makes .NET assemblies importable)

from Autodesk.Revit import DB
from Autodesk.Revit.UI.Selection import ISelectionFilter

# Supported range of Revit versions.
MIN_REVIT_VERSION = 2023
MAX_REVIT_VERSION = 2027

DEG = u"°"

# CPython 3 (pythonnet) needs every Python class that implements a .NET
# interface to live in a named .NET namespace, and that name must be unique
# each time the script runs. IronPython simply ignores this attribute.
_NET_NAMESPACE = "Routing_" + uuid.uuid4().hex[:8]


# =============================================================================
# Versions and engines
# =============================================================================
def get_revit_version():
    """Return the running Revit version as a number, e.g. 2023."""
    try:
        from pyrevit import HOST_APP
        return int(HOST_APP.version)
    except Exception:
        pass
    try:
        from pyrevit import HOST_APP
        return int(HOST_APP.app.VersionNumber)
    except Exception:
        pass
    # Last resort: the __revit__ global that pyRevit puts into every script.
    try:
        import builtins as _b       # CPython 3
    except ImportError:
        import __builtin__ as _b    # IronPython 2.7
    return int(_b.__revit__.Application.VersionNumber)


def check_revit_version(version=None):
    """
    Check the Revit version against the supported range.

    Returns (status, message) where status is "ok", "too_old" or "too_new".
    """
    version = version or get_revit_version()
    if version < MIN_REVIT_VERSION:
        return ("too_old",
                "This tool needs Revit {0} or newer. You are running Revit "
                "{1}.".format(MIN_REVIT_VERSION, version))
    if version > MAX_REVIT_VERSION:
        return ("too_new",
                "This tool was tested on Revit {0} to {1}. You are running "
                "Revit {2}, which is newer, so some parts may not work.\n\n"
                "Do you want to try anyway?".format(
                    MIN_REVIT_VERSION, MAX_REVIT_VERSION, version))
    return ("ok", "")


def python_engine():
    """Human-readable name of the Python engine, e.g. 'IronPython 2.7.12'."""
    return "{0} {1}".format(platform.python_implementation(),
                            sys.version.split()[0])


def pyrevit_version():
    """pyRevit's own version number, or 'unknown'."""
    try:
        from pyrevit.versionmgr import get_pyrevit_version
        return get_pyrevit_version().get_formatted()
    except Exception:
        return "unknown"


# =============================================================================
# Element ids
# =============================================================================
def id_value(element_id):
    """
    The number inside an ElementId.

    Revit 2024+ : ElementId.Value        (64-bit)
    Revit 2023- : ElementId.IntegerValue (32-bit)
    """
    if element_id is None:
        return None
    try:
        return int(element_id.Value)
    except AttributeError:
        return int(element_id.IntegerValue)


def make_element_id(number):
    """Create an ElementId from a number on any supported version."""
    if get_revit_version() >= 2024:
        import System
        return DB.ElementId(System.Int64(number))
    return DB.ElementId(int(number))


def is_valid_id(element_id):
    """True if the id points at something (InvalidElementId is -1)."""
    # Compare the numbers, not the objects: '==' on .NET objects isn't
    # reliable on every Python engine.
    return element_id is not None and id_value(element_id) != -1


# =============================================================================
# Parameters and names
# =============================================================================
def get_param(element, built_in_param):
    """Read a built-in parameter object (works on both Python engines)."""
    try:
        return element.get_Parameter(built_in_param)
    except AttributeError:
        return element.Parameter[built_in_param]


def element_name(element):
    """Safely read an element's name (Element.Name is quirky on types)."""
    if element is None:
        return "<none>"
    try:
        return element.Name
    except Exception:
        pass
    try:
        return DB.Element.Name.GetValue(element)
    except Exception:
        pass
    for bip in (DB.BuiltInParameter.SYMBOL_NAME_PARAM,
                DB.BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = get_param(element, bip)
            if p and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return "<unnamed>"


def family_and_type_name(symbol):
    """'Family : Type' text for a family symbol (e.g. an elbow)."""
    if symbol is None:
        return "<none>"
    family = ""
    try:
        family = symbol.FamilyName
    except Exception:
        try:
            family = symbol.Family.Name
        except Exception:
            family = ""
    name = element_name(symbol)
    return "{0} : {1}".format(family, name) if family else name


# =============================================================================
# Units (ForgeTypeId only - works 2022 onwards)
# =============================================================================
def mm_to_internal(mm):
    """Millimetres -> Revit internal units (decimal feet)."""
    return DB.UnitUtils.ConvertToInternalUnits(mm, DB.UnitTypeId.Millimeters)


def internal_to_mm(value):
    """Revit internal units (decimal feet) -> millimetres."""
    return DB.UnitUtils.ConvertFromInternalUnits(value,
                                                 DB.UnitTypeId.Millimeters)


def format_length(doc, value, spec=None):
    """
    Turn an internal length into text using the PROJECT's units, exactly as
    Revit would show it (e.g. "1250 mm" or "4' - 1 1/4\"").
    """
    spec = spec or DB.SpecTypeId.Length
    units = doc.GetUnits()
    try:
        return DB.UnitFormatUtils.Format(units, spec, value, False)
    except Exception:
        pass
    try:  # older overload: (units, spec, value, maxAccuracy, forEditing)
        return DB.UnitFormatUtils.Format(units, spec, value, False, False)
    except Exception:
        pass
    return "%.0f mm" % float(internal_to_mm(value))


def format_size(doc, value, spec_name):
    """
    Format a size using the project's units for that kind of size, e.g.
    spec_name "PipeSize", "ConduitSize", "DuctSize" or "CableTraySize".
    Falls back to ordinary length units if the spec can't be found.
    """
    spec = getattr(DB.SpecTypeId, spec_name, None)
    return format_length(doc, value, spec)


def format_xyz_mm(point):
    """A point as '(x, y, z) mm' for the log."""
    return "(%.1f, %.1f, %.1f) mm" % (
        float(internal_to_mm(point.X)), float(internal_to_mm(point.Y)),
        float(internal_to_mm(point.Z)))


# =============================================================================
# Views
# =============================================================================
def classify_view(view):
    """Return 'plan', 'section', '3d' or None (unsupported view)."""
    vt = view.ViewType
    if vt in (DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan,
              DB.ViewType.EngineeringPlan, DB.ViewType.AreaPlan):
        return "plan"
    if vt in (DB.ViewType.Section, DB.ViewType.Elevation,
              DB.ViewType.Detail):
        return "section"
    if vt == DB.ViewType.ThreeD:
        return "3d"
    return None


def make_plane(normal, origin):
    """A geometric plane through 'origin' facing 'normal'."""
    return DB.Plane.CreateByNormalAndOrigin(normal, origin)


# =============================================================================
# Connectors
# =============================================================================
def connectors_of(element):
    """All connectors of a pipe (MEPCurve) or a fitting (FamilyInstance)."""
    manager = None
    try:
        manager = element.ConnectorManager
    except AttributeError:
        manager = None
    if manager is None:
        try:
            manager = element.MEPModel.ConnectorManager
        except AttributeError:
            manager = None
    if manager is None:
        return []
    return [c for c in manager.Connectors]


def end_connectors(element):
    """Only the 'End' connectors (ignores curve/tap connectors)."""
    return [c for c in connectors_of(element)
            if c.ConnectorType == DB.ConnectorType.End]


def nearest_end_connector(element, point):
    """The end connector of 'element' closest to 'point'."""
    best = None
    best_dist = None
    for conn in end_connectors(element):
        d = conn.Origin.DistanceTo(point)
        if best is None or d < best_dist:
            best, best_dist = conn, d
    return best


def connected_owner_names(connector):
    """Names of whatever the connector is joined to (for messages)."""
    names = []
    try:
        for other in connector.AllRefs:
            owner = other.Owner
            if owner is None or \
                    id_value(owner.Id) == id_value(connector.Owner.Id):
                continue
            cat = owner.Category.Name if owner.Category else "element"
            names.append("{0} (id {1})".format(cat, id_value(owner.Id)))
    except Exception:
        pass
    return names


# =============================================================================
# Selection filter: only the chosen kinds of element may be picked
# =============================================================================
class CurveSelectionFilter(ISelectionFilter):
    """
    Lets the user pick only elements of the given classes, e.g. Pipe,
    Conduit, Duct, CableTray (not fittings, walls ...). Set .classes after
    creating it (a tuple of Revit API classes).
    """
    __namespace__ = _NET_NAMESPACE

    def AllowElement(self, element):
        try:
            return isinstance(element, tuple(getattr(self, "classes", ())))
        except Exception:
            return False

    def AllowReference(self, reference, position):
        return False


# =============================================================================
# Failure handling: keep Revit warning pop-ups away from the user
# =============================================================================
class QuietFailures(DB.IFailuresPreprocessor):
    """
    Revit calls this when a transaction produces warnings or errors.
    Warnings are recorded in our log and dismissed. Errors make Revit roll
    the transaction back (the model is left unchanged) and are recorded too.
    """
    __namespace__ = _NET_NAMESPACE

    def PreprocessFailures(self, failures_accessor):
        messages = getattr(self, "messages", None)
        has_error = False
        for msg in failures_accessor.GetFailureMessages():
            try:
                text = msg.GetDescriptionText()
            except Exception:
                text = "<no description>"
            if msg.GetSeverity() == DB.FailureSeverity.Warning:
                failures_accessor.DeleteWarning(msg)
                if messages is not None:
                    messages.append("Revit warning: " + text)
            else:
                has_error = True
                if messages is not None:
                    messages.append("Revit error: " + text)
        if has_error:
            return DB.FailureProcessingResult.ProceedWithRollBack
        return DB.FailureProcessingResult.Continue


def make_selection_filter(classes):
    """A CurveSelectionFilter for these Revit classes."""
    selection_filter = CurveSelectionFilter()
    selection_filter.classes = tuple(classes)
    return selection_filter


def attach_quiet_failures(transaction, messages):
    """
    Attach a QuietFailures handler to a started transaction.
    Returns the handler (keep a reference so it isn't garbage-collected).
    """
    handler = QuietFailures()
    handler.messages = messages
    options = transaction.GetFailureHandlingOptions()
    options.SetFailuresPreprocessor(handler)
    options.SetClearAfterRollback(True)
    transaction.SetFailureHandlingOptions(options)
    return handler


# =============================================================================
# Angle settings  (Mechanical Settings > Pipe Settings > Angles,
#                  Mechanical Settings > Duct Settings > Angles,
#                  Electrical Settings > Angles for conduit and cable tray)
# =============================================================================
def _looks_like_radians(value):
    """
    Revit stores most angles in radians, but some settings come back in
    degrees. A radian value from this dialog is always <= 90 deg (1.571)
    AND converts to a "round" number of degrees (e.g. 0.2618 -> 15.0).
    """
    if value > math.pi / 2.0 + 1e-6:
        return False
    deg = math.degrees(value)
    return abs(deg * 4.0 - round(deg * 4.0)) < 1e-3   # multiple of 0.25 deg


def _to_degrees(value):
    return math.degrees(value) if _looks_like_radians(value) else value


class AngleSettings(object):
    """
    What the project's angle settings allow for one kind of service.

    label   e.g. "pipe" or "conduit / cable tray" (used in messages)
    where   where the user finds the setting, e.g.
            "Mechanical Settings > Pipe Settings > Angles"

    mode: "any"        - "Use any angle"
          "increment"  - "Set an angle increment"
          "specific"   - "Use specific angles"
          "unknown"    - couldn't be read (the tool then allows all angles
                         and says so in the log)
    """

    def __init__(self, label="pipe",
                 where="Mechanical Settings > Pipe Settings > Angles"):
        self.label = label
        self.where = where
        self.mode = "unknown"
        self.increment = None       # degrees
        self.specific = []          # degrees (only the ticked ones)
        self.raw = ""               # what we read, for the log

    def describe(self):
        if self.mode == "any":
            return "Use any angle"
        if self.mode == "increment":
            if self.increment:
                return "Angle increment of {0}{1}".format(
                    _num(self.increment), DEG)
            return "Angle increment (value could not be read)"
        if self.mode == "specific":
            return "Specific angles: " + self.specific_text()
        return "Could not be read ({0})".format(self.raw)

    def specific_text(self):
        if not self.specific:
            return "none ticked"
        return ", ".join(_num(a) + DEG for a in sorted(self.specific))

    def allows(self, degrees):
        """(True, "") or (False, plain-English reason)."""
        if self.mode == "increment" and self.increment:
            ratio = degrees / self.increment
            if abs(ratio - round(ratio)) > 1e-3:
                return (False,
                        "The project's {2} angle settings only allow "
                        "multiples of {0}{1} ({3}).".format(
                            _num(self.increment), DEG, self.label,
                            self.where))
        if self.mode == "specific":
            if not any(abs(degrees - a) < 0.01 for a in self.specific):
                return (False,
                        "The project's {1} angle settings only allow: {0} "
                        "({2}).".format(self.specific_text(), self.label,
                                        self.where))
        return (True, "")

    def custom_allowed(self, preset_angles):
        """Can the 'Custom' box be used? Returns (bool, tooltip text)."""
        if self.mode == "specific":
            extra = [a for a in self.specific
                     if not any(abs(a - p) < 0.01 for p in preset_angles)]
            if not extra:
                return (False,
                        "The project's {0} angle settings only allow "
                        "specific angles, and they are all shown above."
                        .format(self.label))
            return (True, "Allowed by the project settings: " +
                    ", ".join(_num(a) + DEG for a in sorted(extra)))
        if self.mode == "increment" and self.increment:
            return (True, "Must be a multiple of {0}{1} (project {2} angle "
                    "settings), between 0{1} and 90{1}.".format(
                        _num(self.increment), DEG, self.label))
        return (True, "Any angle above 0" + DEG + " and up to 90" + DEG
                + " that the available elbow can make.")


def read_angle_settings(get_settings, label, where):
    """
    Read one of the project's angle settings.

    get_settings  a function returning the settings object, e.g.
                  lambda: PipeSettings.GetPipeSettings(doc)
    label, where  see AngleSettings
    """
    result = AngleSettings(label, where)
    try:
        settings = get_settings()
    except Exception as ex:
        result.raw = "reading settings failed: {0}".format(ex)
        return result
    if settings is None:
        result.raw = "no settings object"
        return result

    usage = getattr(settings, "FittingAngleUsage", None)
    if usage is None:
        # Not documented the same way on every settings class (electrical
        # in particular), so look for anything named "...AngleUsage".
        for name in dir(settings):
            if "AngleUsage" in name and not name.startswith(("get_", "set_")):
                try:
                    usage = getattr(settings, name)
                except Exception:
                    usage = None
                if usage is not None:
                    break
    usage_text = usage.ToString() if usage is not None else ""
    result.raw = "FittingAngleUsage=" + (usage_text or "<missing>")

    if "Increment" in usage_text:
        result.mode = "increment"
        # The increment property name is found at run time (see notes above).
        for name in dir(settings):
            if "Increment" in name and not name.startswith(("get_", "set_")):
                try:
                    value = float(getattr(settings, name))
                except Exception:
                    continue
                if value > 0:
                    result.increment = _to_degrees(value)
                    result.raw += ", {0}={1}".format(name, value)
                    break
        if not result.increment:
            result.raw += ", increment value not found"
    elif "Specific" in usage_text:
        result.mode = "specific"
        try:
            values = list(settings.GetSpecificFittingAngles())
            result.raw += ", angles={0}".format(values)
            for value in values:
                enabled = True
                try:
                    enabled = bool(
                        settings.GetSpecificFittingAngleStatus(value))
                except Exception:
                    pass
                if enabled:
                    result.specific.append(_to_degrees(float(value)))
        except Exception as ex:
            result.mode = "unknown"
            result.raw += ", reading specific angles failed: {0}".format(ex)
    elif "Any" in usage_text:
        result.mode = "any"
    return result


# =============================================================================
# Routing preferences (which elbows a pipe or duct type may use)
# =============================================================================
class ElbowRule(object):
    def __init__(self, name, size_ok, size_text):
        self.name = name
        self.size_ok = size_ok
        self.size_text = size_text


def read_elbow_rules(doc, curve_type, diameter, format_size_text):
    """
    List the elbow rules in a pipe/duct type's Routing Preferences and
    whether each one covers this size. Returns a list of ElbowRule.
    format_size_text(value) turns a size into text for messages.
    diameter=None skips the size check (rectangular / oval ducts: the test
    elbow shows whether the size works).
    """
    rules = []
    manager = curve_type.RoutingPreferenceManager
    group = DB.RoutingPreferenceRuleGroupType.Elbows
    for i in range(manager.GetNumberOfRules(group)):
        rule = manager.GetRule(group, i)
        part_id = rule.MEPPartId
        if not is_valid_id(part_id):
            rules.append(ElbowRule("<None>", False, "no family"))
            continue
        symbol = doc.GetElement(part_id)
        name = family_and_type_name(symbol)
        size_ok = True
        size_text = "all sizes"
        try:
            for k in range(rule.NumberOfCriteria):
                crit = rule.GetCriterion(k)
                if hasattr(crit, "MinimumSize") and \
                        hasattr(crit, "MaximumSize"):
                    lo, hi = crit.MinimumSize, crit.MaximumSize
                    # Revit stores "All" sizes as an enormous range.
                    if lo <= 1e-6 and hi > 1000.0:
                        size_text = "all sizes"
                    else:
                        size_text = "{0} to {1}".format(
                            format_size_text(lo), format_size_text(hi))
                    if diameter is not None and (
                            diameter < lo - 1e-9 or diameter > hi + 1e-9):
                        size_ok = False
        except Exception:
            pass
        rules.append(ElbowRule(name, size_ok, size_text))
    return rules


# =============================================================================
# Insulation (pipes, ducts and their fittings)
# =============================================================================
def covering_of(doc, element_id, ids_method="GetInsulationIds"):
    """
    The insulation (or, with ids_method="GetLiningIds", the duct lining) on
    a pipe/duct/fitting, or None. Revit allows at most one of each.
    """
    try:
        getter = getattr(DB.InsulationLiningBase, ids_method)
        ids = list(getter(doc, element_id))
    except Exception:
        return None
    for covering_id in ids:
        covering = doc.GetElement(covering_id)
        if covering is not None:
            return covering
    return None


def insulation_of(doc, element_id):
    """The insulation on a pipe/duct/fitting, or None."""
    return covering_of(doc, element_id, "GetInsulationIds")


# =============================================================================
# Finding parameters whose built-in name isn't certain
# =============================================================================
def find_param(element, bip_names, display_names=()):
    """
    A parameter found by built-in name (tried in order; names that don't
    exist in this Revit version are skipped), then by its English display
    name. Returns None if nothing matches.
    """
    for name in bip_names:
        bip = getattr(DB.BuiltInParameter, name, None)
        if bip is None:
            continue
        try:
            param = get_param(element, bip)
        except Exception:
            param = None
        if param is not None:
            return param
    for name in display_names:
        try:
            param = element.LookupParameter(name)
        except Exception:
            param = None
        if param is not None:
            return param
    return None


def param_double(element, bip_names, display_names=()):
    """A length/number parameter's value, or None."""
    param = find_param(element, bip_names, display_names)
    if param is None:
        return None
    try:
        return param.AsDouble()
    except Exception:
        return None


def param_set(element, bip_names, display_names, value):
    """Set a parameter if it exists and can be changed. True if set."""
    param = find_param(element, bip_names, display_names)
    if param is None or param.IsReadOnly:
        return False
    param.Set(value)
    return True


def type_parameter_fitting_from(doc, param):
    """The FamilySymbol a fitting parameter points at, or None (<None>)."""
    try:
        fitting_id = param.AsElementId()
    except Exception:
        return None
    if not is_valid_id(fitting_id):
        return None
    return doc.GetElement(fitting_id)


def type_parameter_fitting(doc, curve_type, built_in_param):
    """
    For conduit and cable tray types, fittings are set directly on the type
    (Type Properties > Fittings) rather than in Routing Preferences.
    Returns the fitting's FamilySymbol, or None if it is set to <None>.
    """
    param = get_param(curve_type, built_in_param)
    if param is None:
        return None
    try:
        fitting_id = param.AsElementId()
    except Exception:
        return None
    if not is_valid_id(fitting_id):
        return None
    return doc.GetElement(fitting_id)


def _num(value, places=2):
    # Old-style % formatting with float() is used on purpose: IronPython
    # 2.7 refuses "{0:.2f}" when the value is a whole number such as 45.
    text = ("%." + str(int(places)) + "f") % float(value)
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text
