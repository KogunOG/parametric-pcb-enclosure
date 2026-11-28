# Parametric PCB Enclosure Generator

A single-file, production-oriented generator for a two-part enclosure, its 2D
manufacturing drawing, and an optional injection-mould-ready PP family-mould package.
Geometry and drawings are derived from one `EnclosureConfig`, so changing a parameter
updates the STEP models, STL meshes, configuration snapshots, and orthographic/isometric
drawings together.

**Defaults:** 85 × 55 × 1.6 mm PCB, 101.8 × 71.8 mm housing, 20.5 mm assembled height.

## 3D preview

![3D view of the parametric PCB enclosure](docs/images/enclosure_3d.png)

## What is generated

| File | Purpose |
| --- | --- |
| `outputs/enclosure_base.step` | Base housing, exact B-rep for CAD/CAM |
| `outputs/enclosure_lid.step` | Lipped lid, exact B-rep for CAD/CAM |
| `outputs/enclosure_base.stl` | Base mesh for slicing (0.05 mm deflection) |
| `outputs/enclosure_lid.stl` | Lid mesh for slicing (0.05 mm deflection) |
| `outputs/config_used.json` | Every parameter, derived dimension and tool version |
| `outputs/manufacturing_drawing_2d.svg` | A3 multi-view drawing (top/front/right/isometric) |

With `--mould-ready` the following are also written to `outputs/mould/`:

| File | Purpose |
| --- | --- |
| `mould_ready_base.step`, `mould_ready_lid.step` | Drafted, ejection-friendly part CAD |
| `mould_cavity_base.step`, `mould_cavity_lid.step` | Same parts scaled for 1.5% PP shrinkage (cavity steel reference) |
| `mould_design_config.json` | Mould parameters, clamp estimate and tooling notes |
| `mould_design_2d.svg` | A3 drawing with draft, gusset, ejection and side-slide notes |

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
python enclosure_generator.py --mould-ready
python enclosure_generator.py --mould-config my_mould.json   # implies --mould-ready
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

## Injection-mould-ready PP family mould

Run `python enclosure_generator.py --mould-ready` to generate a second package in
`outputs/mould/`. The standard print-oriented outputs are regenerated unchanged.

The mould variant is sized for **polypropylene (PP)** with a family layout (base + lid
in one shot). Relative to the printed design it makes these changes:

- **Draft:** 1.5° on outer walls, 2° on internal walls/lip, 1° on bosses, standoffs and
  hole cores, with the neutral plane at the `Z = 18 mm` parting line.
- **Ejection:** eight Ø3.5 × 0.4 mm ejector pads on the base underside and four on the
  lid inner face; core surfaces should be polished in the pull direction.
- **Boss strength:** eight drafted gussets (0.8 × 3 × 4 mm) at the boss roots instead of
  locally thick, sink-prone boss walls.
- **Wall/fit:** base floor reduced to 2.2 mm; lid lip clearance tightened to 0.2 mm
  total (0.1 mm per side) for the lower-shrink, more stable moulded parts.
- **Shrinkage:** cavity steel is exported at 1.5% larger size
  (103.327 × 72.877 mm for the outer envelope).
- **USB-C side action:** the front slot is drafted along the side-slide direction and
  requires a horizontal slide/lifter; this is the main tooling-cost driver.

For the default envelope, projected area is 14,618 mm² (22.66 in²) for both parts.
At 30 MPa cavity pressure with a 1.2 allowance, clamp force is **53.7 tonne-force**;
the generator recommends a **75 t** press. Lower fill-pressure grades or fewer cavities
reduce this; PC/ABS or PC would require substantially more. Override any mould input
with a JSON file in the same `{"parameters": {...}}` shape as the enclosure config.
See `outputs/mould/mould_design_config.json` for a complete example.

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
  OK  outputs/config_used.json (1,808 B)
  OK  outputs/manufacturing_drawing_2d.svg (395,544 B)
All 6 deliverables verified in .../outputs

Generating PP family-mould design in .../outputs/mould
  OK  outputs/mould/mould_ready_base.step (395,171 B)
  OK  outputs/mould/mould_ready_lid.step (133,274 B)
  OK  outputs/mould/mould_cavity_base.step (416,540 B)
  OK  outputs/mould/mould_cavity_lid.step (139,538 B)
  OK  outputs/mould/mould_design_config.json (984 B)
  OK  outputs/mould/mould_design_2d.svg (529,036 B)
Family mould clamp estimate: 53.7 tf (30 MPa PP, 1.2x allowance)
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
- For injection moulding use the `outputs/mould/` parts, not the printed STEP files:
  they include draft, gussets, ejector pads and PP shrinkage compensation. Confirm the
  resin grade, cavity count and actual cavity pressure with the moulder before ordering
  steel or selecting a press.
