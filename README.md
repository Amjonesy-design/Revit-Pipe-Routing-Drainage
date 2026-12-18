# Routing Drainage (pyRevit button)

Connects drainage pipework in Revit while keeping it on a fall. Every new
length of pipe falls at the gradient you choose (as the picked pipe, 1:40,
1:60, 1:80, 1:100 or custom) in the direction the water flows. Stacks and
drops stay truly vertical (or use 45° drops).

Works with Revit 2023 - 2027 on pyRevit (IronPython 2.7 or CPython 3).

## Installing

1. Copy the whole `Routing Drainage.pushbutton` folder (all 7 files) into
   your pyRevit extension, e.g.
   `ModelIssue.extension\LMEP.tab\Modify.panel\`.
2. Wait for Desktop Connector to finish syncing (if the folder is on ACC).
3. In Revit: **pyRevit > Reload**. The button shows as "Routing / Drainage".

## Using it

1. Click the button and pick the drainage pipe near the open end to route
   from.
2. Pick the pipe to connect into:
   * near its **open end** (within 1 m, or a quarter of its length if
     shorter): the route joins that open end;
   * anywhere else along it: the route joins its **side with a junction**
     (tee / Y-branch from the target pipe type's Routing Preferences >
     Junctions; a tap if the type uses taps), at the centreline. Works on
     horizontal mains and vertical stacks.
3. In the dialog choose the fall, which way the water flows, the plan bend
   angles allowed, and the drop type (vertical or 45°) and position.
4. When both ends are at fixed levels the list shows routes both ways:
   * **fall adjusted to suit** (between 1:40 and 1:100 by default), and
   * **fall kept + a drop**. Every drop type (vertical, 45°) and position
     (near the picked pipe, near the target) that is ticked is tried and
     listed, all ticked by default. A vertical drop needs two near-90°
     bends, so small drops (roughly under 300-350 mm on 110 pipe) usually
     only work as 45° drops.
5. Tick **Shorten existing pipes if needed** (on by default) to let the
   picked and target pipes be cut back, as well as lengthened, to make room
   for fittings. Routes that don't need it are listed first; cut-backs show
   dashed red in the preview.
6. **Shortest pipe between fittings** (50 mm by default) can be lowered,
   to 5 mm at least, to squeeze fittings almost back-to-back in tight
   spots.
7. Click a route to preview it in plan, 3D (your 3D view's angle, or
   isometric) and long section, then **Accept**. One Ctrl+Z undoes
   everything.

"Water flows" defaults to the way the picked pipe falls (then the target
pipe's fall, then whichever end is lower). If you change it against the
picked pipe's fall, the dialog warns you.

Shift+click the button to print a detailed log to the pyRevit output
window (useful when reporting a problem).

## Files

| File | What it does |
|---|---|
| `script.py` | The Revit side: picking, test fittings, dialog, preview, building |
| `drainage_geometry.py` | The route maths (no Revit code, so it can be tested anywhere) |
| `ui.xaml` | The dialog layout |
| `bundle.yaml`, `icon.png` | Button name, tooltip and icon |
| `revit_compat.py`, `services.py` | Shared helpers (same as the Routing button) |
| `tests/test_drainage_geometry.py` | Tests for the maths: `python tests/test_drainage_geometry.py` |
