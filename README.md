# Parametric PCB Enclosure Generator

A single-file, production-oriented generator for a two-part 3D-printed enclosure and
its 2D manufacturing drawing. Geometry and drawing are both derived from one
`EnclosureConfig`, so changing a parameter updates the STEP models, STL meshes,
configuration snapshot, and orthographic/isometric drawing together.

**Defaults:** 85 × 55 × 1.6 mm PCB, 101.8 × 71.8 mm housing, 20.5 mm assembled height.

## What is generated

| File | Purpose |
| --- | --- |
| `outputs/enclosure_base.step` | Base housing, exact B-rep for CAD/CAM |
| `outputs/enclosure_lid.step` | Lipped lid, exact B-rep for CAD/CAM |
| `outputs/enclosure_base.stl` | Base mesh for slicing (0.05 mm deflection) |
| `outputs/enclosure_lid.stl` | Lid mesh for slicing (0.05 mm deflection) |
| `outputs/config_used.json` | Every parameter, derived dimension and tool version |
| `outputs/manufacturing_drawing_2d.svg` | A3 multi-view drawing (top/front/right/isometric) |

The base includes a hollow cavity with filleted outer corners, four interior lid screw
bosses, four interior PCB standoffs, and a front-wall USB-C cutout centred on the PCB
top surface. The lid has a locating lip with boss relief pockets and four M3 clearance
holes. Hidden lines in the drawing come from build123d's hidden-line projection of the
actual solids, not from hand-drawn geometry.

## Setup

Python 3.10+ is required. Install into a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
```

The only runtime dependency is [`build123d`](https://github.com/gumyr/build123d) (0.13+
was used for development). Its OCCT shared libraries can take a few seconds to load on
the first import; later runs are faster.

## Usage

```bash
python enclosure_generator.py
```

That writes all six files to `outputs/` and validates each one (non-empty) before
exiting. Optional arguments:

```bash
python enclosure_generator.py --output-dir ./build
python enclosure_generator.py --config my_config.json
```

A config file only needs the parameters you want to override; the rest keep their
defaults:

```json
{
  "parameters": {
    "pcb_length": 100.0,
    "pcb_width": 70.0,
    "usb_port_width": 9.0,
    "usb_port_center_above_pcb_top": 1.4
  }
}
```

`config_used.json` is written in exactly this format, so a previous run can be reused
as the input for the next one.

## Parametric workflow

1. Edit `EnclosureConfig` in `enclosure_generator.py`, or supply a partial JSON config.
2. Run `python enclosure_generator.py`.
3. Inspect `outputs/config_used.json` for derived values (envelope, PCB stack-up,
   fastener centres).
4. Review `outputs/manufacturing_drawing_2d.svg` in a browser or vector editor.
5. Send the STEP/STL files to CAD/slicer; the drawing is the inspection reference.

### Key parameters

| Parameter | Default (mm) | Meaning |
| --- | ---: | --- |
| `pcb_length`, `pcb_width`, `pcb_thickness` | 85, 55, 1.6 | PCB envelope |
| `wall_thickness` | 2.0 | Side wall and cavity offset |
| `floor_thickness` | 2.5 | Solid base beneath the cavity |
| `base_height` | 18.0 | Base bottom to lid mating plane |
| `standoff_height` | 3.0 | Clearance under the PCB |
| `corner_radius` | 4.0 | Fillet on all vertical housing corners |
| `boss_diameter`, `boss_gap`, `boss_wall_gap` | 5.0, 0.6, 0.8 | Corner boss sizing/placement |
| `boss_tap_diameter` | 2.5 | M3 × 0.5 tap drill in base bosses |
| `lid_screw_clearance_diameter` | 3.2 | M3 clearance through the lid |
| `lid_thickness`, `lip_height`, `lip_clearance` | 2.5, 3.0, 0.4 | Lid plate and locating lip |
| `lip_wall_width` | 1.5 | Width of the hollow locating rim |
| `usb_port_width`, `usb_port_height` | 9.0, 3.4 | Rounded USB-C opening |
| `usb_port_center_above_pcb_top` | 0.0 | Vertical offset from PCB top (0 = centred on it) |

Derived automatically: outer/envelope length and width, inner cavity, PCB bottom/top
heights, boss centres, PCB mounting-hole centres, and USB-C centre height. The
envelope grows with the PCB so the corner bosses always stay outside the PCB outline.

### Coordinate reference

- PCB is centred on X/Y; base bottom is `Z = 0`.
- PCB underside is `Z = floor_thickness + standoff_height`; its top is 1.6 mm higher.
- The front wall is `-Y`; the USB-C cutout is centred on the PCB top surface by default.
- Lid mating plane is `Z = base_height`, lid top is `Z = base_height + lid_thickness`.
- Fasteners: four M3 screws through the lid into the four tapped base bosses; four
  additional blind tapped holes in the PCB standoffs.

The drawing uses third-angle projection and explicitly marks the PCB outline as a
reference (phantom line); it is not part of the exported solids.

## Sample run

```text
Base: 101.80 x 71.80 x 18.00 mm, volume=29733.0 mm^3
Lid:  101.80 x 71.80 x 2.50 mm, volume=19516.6 mm^3
  OK  outputs/enclosure_base.step (157,368 B)
  OK  outputs/enclosure_lid.step (112,121 B)
  OK  outputs/enclosure_base.stl (482,484 B)
  OK  outputs/enclosure_lid.stl (211,084 B)
  OK  outputs/config_used.json (1,597 B)
  OK  outputs/manufacturing_drawing_2d.svg (395,544 B)
All 6 deliverables verified in .../outputs
```

(Exact sizes and volumes vary with parameters and library version.)

## Notes for fabrication

- Print the base upright with the open cavity facing up; supports are normally not
  needed with the filleted corners and 2 mm walls.
- The 2.5 mm pilot holes in the bosses are sized for self-tapping M3 × 0.5 threads or
  for a thread-forming insert; chase them after printing if using machine screws.
- Check the USB-C receptacle datasheet before production and adjust
  `usb_port_width`, `usb_port_height` and `usb_port_center_above_pcb_top` to match.
- The hollow locating lip provides 0.2 mm clearance per side; tune `lip_clearance`
  and `lip_wall_width` for your printer.
