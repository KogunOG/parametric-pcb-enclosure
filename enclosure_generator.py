#!/usr/bin/env python3
"""Parametric PCB enclosure and manufacturing drawing generator.

The module is intentionally self-contained: edit :class:`EnclosureConfig` (or pass a
JSON file with ``--config``) and re-run the script to regenerate every deliverable.

Geometry is built with build123d solids and exported as STEP/STL.  The 2D drawing is
produced from the *actual* solids with build123d's hidden-line projection, so the
drawing can never drift away from the exported models.

Coordinate system (all dimensions millimetres):
    * PCB is centred on X/Y, its lower face is at ``pcb_bottom_z``.
    * Base bottom is Z=0, lid mating plane is Z=``base_height``.
    * The USB-C opening is in the front (-Y) wall, centred on the PCB top surface.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass, fields, replace
from datetime import date
from html import escape
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Iterable

from build123d import (
    Align,
    Axis,
    Box,
    CenterOf,
    Compound,
    Cone,
    Cylinder,
    Face,
    Location,
    Plane,
    PositionMode,
    RectangleRounded,
    Vector,
    export_step,
    export_stl,
    loft,
)

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
DRAWING_WIDTH_MM = 420.0  # A3 landscape
DRAWING_HEIGHT_MM = 297.0


@dataclass(frozen=True)
class EnclosureConfig:
    """All dimensions are millimetres unless stated otherwise.

    The defaults describe an 85 x 55 x 1.6 mm PCB in a 101.8 x 71.8 x 20.5 mm
    two-part enclosure.  Derived dimensions (see the properties below) keep the
    corner screw bosses outside the PCB outline automatically.
    """

    # PCB and stack-up
    pcb_length: float = 85.0
    pcb_width: float = 55.0
    pcb_thickness: float = 1.6
    pcb_hole_inset: float = 5.0
    pcb_mount_hole_diameter: float = 3.2

    # Housing shell
    wall_thickness: float = 2.0
    floor_thickness: float = 2.5
    base_height: float = 18.0
    corner_radius: float = 4.0

    # PCB standoffs (integral to the base floor)
    standoff_height: float = 3.0
    standoff_diameter: float = 6.0
    standoff_tap_diameter: float = 2.5

    # Lid screw bosses (integral to the base floor)
    boss_diameter: float = 5.0
    boss_gap: float = 0.6  # clear distance from PCB edge to boss OD
    boss_wall_gap: float = 0.8  # clear distance from boss OD to inner wall
    boss_tap_diameter: float = 2.5  # M3 x 0.5 tap drill
    lid_screw_clearance_diameter: float = 3.2  # M3 clearance

    # Lid
    lid_thickness: float = 2.5
    lip_height: float = 3.0
    lip_clearance: float = 0.4  # total diametral clearance in the base cavity
    lip_wall_width: float = 1.5  # width of the locating rim (not a solid plug)
    lip_relief_clearance: float = 0.3  # radial clearance around the screw bosses

    # Front-wall USB-C opening
    usb_port_width: float = 9.0
    usb_port_height: float = 3.4
    usb_port_corner_radius: float = 0.6
    usb_port_x_offset: float = 0.0
    usb_port_center_above_pcb_top: float = 0.0

    def __post_init__(self) -> None:
        numeric = {f.name: getattr(self, f.name) for f in fields(self)}
        for name, value in numeric.items():
            if isinstance(value, (int, float)) and value < 0:
                raise ValueError(f"{name} must not be negative (got {value})")
        if self.pcb_length <= 0 or self.pcb_width <= 0 or self.pcb_thickness <= 0:
            raise ValueError("PCB length, width and thickness must be positive")
        if self.wall_thickness <= 0 or self.corner_radius <= self.wall_thickness:
            raise ValueError("corner_radius must be greater than wall_thickness")
        if self.floor_thickness <= 0 or self.floor_thickness >= self.base_height:
            raise ValueError("floor_thickness must be between 0 and base_height")
        if self.standoff_height <= 0 or self.lid_thickness <= 0 or self.lip_height <= 0:
            raise ValueError("standoff_height, lid_thickness and lip_height must be positive")
        # The boss/shell corner centres coincide; a boss must straddle that arc to fuse.
        corner_centre_x = self.outer_length / 2 - self.corner_radius
        corner_centre_y = self.outer_width / 2 - self.corner_radius
        boss_distance = math.hypot(
            self.boss_offset_x - corner_centre_x,
            self.boss_offset_y - corner_centre_y,
        )
        if boss_distance - self.boss_radius >= self.corner_radius:
            raise ValueError("corner_radius is too large for the corner bosses to join the shell")
        if boss_distance + self.boss_radius <= self.inner_corner_radius:
            raise ValueError("corner_radius is too small: corner bosses fall inside the cavity")
        if self.pcb_top_z + 2.0 >= self.base_height:
            raise ValueError("base_height leaves no headroom above the PCB")
        if self.standoff_tap_diameter >= self.standoff_diameter:
            raise ValueError("standoff_tap_diameter must be smaller than standoff_diameter")
        if self.boss_tap_diameter >= self.boss_diameter:
            raise ValueError("boss_tap_diameter must be smaller than boss_diameter")
        if self.lid_screw_clearance_diameter >= self.boss_diameter:
            raise ValueError("lid screw clearance must be smaller than the boss diameter")
        if self.lip_clearance <= 0 or self.lip_clearance >= self.inner_length:
            raise ValueError("lip_clearance is out of range")
        if self.lip_wall_width <= 0 or 2 * self.lip_wall_width >= min(
            self.inner_length - self.lip_clearance,
            self.inner_width - self.lip_clearance,
        ):
            raise ValueError("lip_wall_width is out of range")
        if self.inner_corner_radius - self.lip_clearance / 2 - self.lip_wall_width <= 0:
            raise ValueError("lip wall/clearance makes the lip corner radius non-positive")
        if self.usb_port_width <= 2 * self.usb_port_corner_radius:
            raise ValueError("usb_port_corner_radius is too large for the port width")
        if self.usb_port_height <= 2 * self.usb_port_corner_radius:
            raise ValueError("usb_port_corner_radius is too large for the port height")
        if self.usb_port_center_z + self.usb_port_height / 2 >= self.base_height:
            raise ValueError("USB-C cutout is above the base wall")
        if self.usb_port_center_z - self.usb_port_height / 2 <= self.floor_thickness:
            raise ValueError("USB-C cutout is below the base floor")
        if abs(self.usb_port_x_offset) + self.usb_port_width / 2 >= self.outer_length / 2:
            raise ValueError("USB-C cutout does not fit in the front wall")

    # --- Derived sizes -------------------------------------------------
    @property
    def boss_radius(self) -> float:
        return self.boss_diameter / 2

    @property
    def boss_offset_x(self) -> float:
        return self.pcb_length / 2 + self.boss_gap + self.boss_radius

    @property
    def boss_offset_y(self) -> float:
        return self.pcb_width / 2 + self.boss_gap + self.boss_radius

    @property
    def outer_length(self) -> float:
        return 2 * (
            self.boss_offset_x + self.boss_radius + self.boss_wall_gap + self.wall_thickness
        )

    @property
    def outer_width(self) -> float:
        return 2 * (
            self.boss_offset_y + self.boss_radius + self.boss_wall_gap + self.wall_thickness
        )

    @property
    def inner_length(self) -> float:
        return self.outer_length - 2 * self.wall_thickness

    @property
    def inner_width(self) -> float:
        return self.outer_width - 2 * self.wall_thickness

    @property
    def inner_corner_radius(self) -> float:
        return self.corner_radius - self.wall_thickness

    @property
    def pcb_bottom_z(self) -> float:
        return self.floor_thickness + self.standoff_height

    @property
    def pcb_top_z(self) -> float:
        return self.pcb_bottom_z + self.pcb_thickness

    @property
    def usb_port_center_z(self) -> float:
        """By default the opening is centred exactly on the PCB top surface."""
        return self.pcb_top_z + self.usb_port_center_above_pcb_top

    @property
    def pcb_hole_offset_x(self) -> float:
        return self.pcb_length / 2 - self.pcb_hole_inset

    @property
    def pcb_hole_offset_y(self) -> float:
        return self.pcb_width / 2 - self.pcb_hole_inset

    @property
    def assembled_height(self) -> float:
        return self.base_height + self.lid_thickness

    @property
    def derived(self) -> dict[str, float]:
        values = {
            "outer_length": self.outer_length,
            "outer_width": self.outer_width,
            "outer_height_assembled": self.assembled_height,
            "inner_length": self.inner_length,
            "inner_width": self.inner_width,
            "inner_corner_radius": self.inner_corner_radius,
            "lip_outer_length": self.inner_length - self.lip_clearance,
            "lip_outer_width": self.inner_width - self.lip_clearance,
            "lip_inner_length": self.inner_length - self.lip_clearance - 2 * self.lip_wall_width,
            "lip_inner_width": self.inner_width - self.lip_clearance - 2 * self.lip_wall_width,
            "pcb_bottom_z": self.pcb_bottom_z,
            "pcb_top_z": self.pcb_top_z,
            "usb_port_center_z": self.usb_port_center_z,
            "boss_offset_x": self.boss_offset_x,
            "boss_offset_y": self.boss_offset_y,
            "pcb_hole_offset_x": self.pcb_hole_offset_x,
            "pcb_hole_offset_y": self.pcb_hole_offset_y,
        }
        return {key: round(value, 6) for key, value in values.items()}

    def to_dict(self) -> dict[str, object]:
        return {"parameters": asdict(self), "derived": self.derived}

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "EnclosureConfig":
        if not isinstance(data, dict):
            raise ValueError("config JSON must be an object")
        parameters = data.get("parameters", data)
        if not isinstance(parameters, dict):
            raise ValueError("config JSON must be an object")
        valid = {f.name for f in fields(cls)}
        unknown = set(parameters) - valid
        if unknown:
            raise ValueError(f"unknown configuration keys: {', '.join(sorted(unknown))}")
        return cls(**parameters)


@dataclass(frozen=True)
class MouldConfig:
    """Injection-moulding inputs for the family mould (both parts in one shot).

    Defaults are for polypropylene (PP): higher shrinkage than ABS, so the cavity
    steel is scaled up and generous draft is used for easy ejection.
    """

    material: str = "PP"
    shrinkage: float = 0.015  # PP: 1.0-2.0%, 1.5% nominal
    outer_draft_deg: float = 1.5
    inner_draft_deg: float = 2.0
    core_draft_deg: float = 1.0
    ejector_pad_diameter: float = 3.5
    ejector_pad_height: float = 0.4
    ejector_pad_inset: float = 8.0
    gusset_width: float = 0.8
    gusset_height: float = 3.0
    gusset_length: float = 4.0
    floor_thickness: float = 2.2  # thinner than FDM floor to avoid sink
    lip_clearance: float = 0.2  # total; tighter than the printed fit
    cavity_pressure_mpa: float = 30.0
    safety_factor: float = 1.2

    def __post_init__(self) -> None:
        if not 0.0 <= self.shrinkage <= 0.05:
            raise ValueError("shrinkage must be between 0 and 0.05")
        for name in ("outer_draft_deg", "inner_draft_deg", "core_draft_deg"):
            value = getattr(self, name)
            if not 0.25 <= value <= 3.0:
                raise ValueError(f"{name} must be between 0.25 and 3 degrees")
        if self.floor_thickness <= 0 or self.lip_clearance <= 0:
            raise ValueError("floor_thickness and lip_clearance must be positive")
        if min(self.gusset_width, self.gusset_height, self.gusset_length) <= 0:
            raise ValueError("gusset dimensions must be positive")
        if self.cavity_pressure_mpa <= 0 or self.safety_factor < 1:
            raise ValueError("invalid clamp-force inputs")

    def clamp_tonnes(self, cfg: EnclosureConfig) -> float:
        """Family-mould clamp force in metric tonne-force (both parts together)."""
        area_mm2 = 2 * cfg.outer_length * cfg.outer_width
        return area_mm2 * self.cavity_pressure_mpa * self.safety_factor / 9806.65

    def to_dict(self, cfg: EnclosureConfig) -> dict[str, object]:
        area_mm2 = 2 * cfg.outer_length * cfg.outer_width
        return {
            "parameters": asdict(self),
            "derived": {
                "projected_area_family_mm2": round(area_mm2, 2),
                "projected_area_family_in2": round(area_mm2 / 645.16, 3),
                "clamp_force_tonne_force": round(self.clamp_tonnes(cfg), 1),
                "recommended_press_tonnes": math.ceil(self.clamp_tonnes(cfg) / 25) * 25,
                "cavity_length_for_shrinkage": round(cfg.outer_length * (1 + self.shrinkage), 3),
                "cavity_width_for_shrinkage": round(cfg.outer_width * (1 + self.shrinkage), 3),
                "parting_line_base": f"Z={cfg.base_height:g} (top rim)",
                "parting_line_lid": f"Z={cfg.base_height:g} (plate underside)",
                "usb_cutout": "requires horizontal side slide (side core)",
            },
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "MouldConfig":
        if not isinstance(data, dict):
            raise ValueError("mould config JSON must be an object")
        parameters = data.get("parameters", data)
        if not isinstance(parameters, dict):
            raise ValueError("mould config JSON must be an object")
        valid = {f.name for f in fields(cls)}
        unknown = set(parameters) - valid
        if unknown:
            raise ValueError(f"unknown mould configuration keys: {', '.join(sorted(unknown))}")
        return cls(**parameters)


def _corners(x: float, y: float) -> Iterable[tuple[float, float]]:
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            yield sx * x, sy * y


def _rounded_box(length: float, width: float, height: float, radius: float, z: float):
    """A box centred on X/Y with filleted vertical corners, starting at ``z``."""
    solid = Box(length, width, height, align=(Align.CENTER, Align.CENTER, Align.MIN))
    vertical_edges = list(solid.edges().filter_by(Axis.Z))
    solid = solid.fillet(radius, vertical_edges)
    return solid.moved(Location((0, 0, z)))


def _cylinder(
    radius: float, height: float, z: float, x: float = 0.0, y: float = 0.0
):
    """A vertical cylinder centred on (x, y) with its lower face at ``z``."""
    solid = Cylinder(
        radius, height, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    return solid.moved(Location((x, y, z)))


def build_base(cfg: EnclosureConfig):
    """Hollow base with USB-C cutout, four lid bosses and four PCB standoffs."""
    # Outer shell and open interior.  The cavity tool extends past the top face.
    base = _rounded_box(
        cfg.outer_length, cfg.outer_width, cfg.base_height, cfg.corner_radius, 0.0
    )
    cavity = _rounded_box(
        cfg.inner_length,
        cfg.inner_width,
        cfg.base_height - cfg.floor_thickness + 1.0,
        cfg.inner_corner_radius,
        cfg.floor_thickness,
    )
    base = base - cavity

    # Front (-Y) wall USB-C opening: rounded rectangle through the full wall.
    port = Box(
        cfg.usb_port_width,
        cfg.wall_thickness + 2.0,
        cfg.usb_port_height,
        align=(Align.CENTER, Align.CENTER, Align.CENTER),
    )
    depth_edges = list(port.edges().filter_by(Axis.Y))
    port = port.fillet(cfg.usb_port_corner_radius, depth_edges)
    port = port.moved(
        Location(
            (
                cfg.usb_port_x_offset,
                -cfg.outer_width / 2 + cfg.wall_thickness / 2,
                cfg.usb_port_center_z,
            )
        )
    )
    base = base - port

    # Integral lid screw bosses.  A 0.01 mm overlap avoids coincident-face fuses.
    overlap = 0.01
    additions = []
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        additions.append(
            _cylinder(
                cfg.boss_radius,
                cfg.base_height - cfg.floor_thickness + overlap,
                cfg.floor_thickness - overlap,
                x,
                y,
            )
        )

    # Integral PCB standoffs; their tops define the PCB underside.
    for x, y in _corners(cfg.pcb_hole_offset_x, cfg.pcb_hole_offset_y):
        additions.append(
            _cylinder(
                cfg.standoff_diameter / 2,
                cfg.standoff_height + overlap,
                cfg.floor_thickness - overlap,
                x,
                y,
            )
        )
    base = base + additions

    # Through-tapped holes in the lid bosses.
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        tap = _cylinder(
            cfg.boss_tap_diameter / 2,
            cfg.base_height - cfg.floor_thickness + 0.2,
            cfg.floor_thickness - 0.1,
            x,
            y,
        )
        base = base - tap

    # Blind tapped holes in the PCB standoffs (the floor is left intact).
    blind_floor = cfg.floor_thickness + min(0.4, cfg.standoff_height / 2)
    for x, y in _corners(cfg.pcb_hole_offset_x, cfg.pcb_hole_offset_y):
        tap = _cylinder(
            cfg.standoff_tap_diameter / 2,
            cfg.pcb_bottom_z - blind_floor + 0.1,
            blind_floor,
            x,
            y,
        )
        base = base - tap

    return base.clean()


def build_lid(cfg: EnclosureConfig):
    """Lipped lid with M3 clearance holes aligned to the base bosses."""
    plate = _rounded_box(
        cfg.outer_length,
        cfg.outer_width,
        cfg.lid_thickness,
        cfg.corner_radius,
        cfg.base_height,
    )
    lip = _rounded_box(
        cfg.inner_length - cfg.lip_clearance,
        cfg.inner_width - cfg.lip_clearance,
        cfg.lip_height,
        cfg.inner_corner_radius - cfg.lip_clearance / 2,
        cfg.base_height - cfg.lip_height,
    )
    # Hollow the plug into a perimeter locating rim.
    lip_opening = _rounded_box(
        cfg.inner_length - cfg.lip_clearance - 2 * cfg.lip_wall_width,
        cfg.inner_width - cfg.lip_clearance - 2 * cfg.lip_wall_width,
        cfg.lip_height + 0.2,
        cfg.inner_corner_radius - cfg.lip_clearance / 2 - cfg.lip_wall_width,
        cfg.base_height - cfg.lip_height - 0.1,
    )
    lip = lip - lip_opening

    # Clear the lip around the base screw bosses so the lid seats on the rim.
    relief_radius = cfg.boss_radius + cfg.lip_relief_clearance
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        relief = _cylinder(
            relief_radius,
            cfg.lip_height + 0.2,
            cfg.base_height - cfg.lip_height - 0.1,
            x,
            y,
        )
        lip = lip - relief

    lid = plate + lip

    # M3 clearance holes through the lid plate, coaxial with the tapped bosses.
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        hole = _cylinder(
            cfg.lid_screw_clearance_diameter / 2,
            cfg.lid_thickness + 0.2,
            cfg.base_height - 0.1,
            x,
            y,
        )
        lid = lid - hole

    return lid.clean()


def build_enclosure(cfg: EnclosureConfig):
    base, lid = build_base(cfg), build_lid(cfg)
    for name, solid in (("base", base), ("lid", lid)):
        if not solid.is_valid:
            raise RuntimeError(f"{name} solid failed geometry validation")
        if len(solid.solids()) != 1:
            raise RuntimeError(f"{name} must be a single solid, got {len(solid.solids())}")
    return base, lid


# ---------------------------------------------------------------------------
# Injection-mould-ready variant (draft, smaller walls, ejection pads, PP shrink)
# ---------------------------------------------------------------------------


def _rounded_face(length: float, width: float, radius: float, z: float):
    """A rounded-rectangle Face in the XY plane at height ``z``."""
    section = RectangleRounded(length, width, radius)
    return section.faces()[0].moved(Location((0, 0, z)))


def _tapered_rib(
    length_x: float,
    length_y: float,
    height: float,
    draft_deg: float,
    x: float,
    y: float,
    z: float,
):
    """A rectangular boss gusset drafted on all four sides."""
    taper = height * math.tan(math.radians(draft_deg))
    if length_x <= 2 * taper or length_y <= 2 * taper:
        raise ValueError("rib is too small for the requested draft")
    bottom = Face.make_rect(length_x, length_y).moved(Location((x, y, z)))
    top = Face.make_rect(
        length_x - 2 * taper, length_y - 2 * taper
    ).moved(Location((x, y, z + height)))
    return loft([bottom, top], ruled=True)


def _drafted_base(cfg: EnclosureConfig, mould: MouldConfig):
    """Base with drafted outer/inner walls, cones and underside ejector pads."""
    outer_taper = cfg.base_height * math.tan(math.radians(mould.outer_draft_deg))
    shell = loft(
        [
            _rounded_face(
                cfg.outer_length - 2 * outer_taper,
                cfg.outer_width - 2 * outer_taper,
                cfg.corner_radius - outer_taper,
                0.0,
            ),
            _rounded_face(cfg.outer_length, cfg.outer_width, cfg.corner_radius, cfg.base_height),
        ],
        ruled=True,
    )

    cavity_height = cfg.base_height + 1.0 - cfg.floor_thickness
    inner_taper = cavity_height * math.tan(math.radians(mould.inner_draft_deg))
    cavity = loft(
        [
            _rounded_face(
                cfg.inner_length - 2 * inner_taper,
                cfg.inner_width - 2 * inner_taper,
                cfg.inner_corner_radius - inner_taper,
                cfg.floor_thickness,
            ),
            _rounded_face(
                cfg.inner_length,
                cfg.inner_width,
                cfg.inner_corner_radius,
                cfg.base_height + 1.0,
            ),
        ],
        ruled=True,
    )
    base = shell - cavity

    # USB-C slot: tapered along the side-slide withdrawal direction (-Y).
    port_taper = cfg.wall_thickness * math.tan(math.radians(mould.inner_draft_deg))
    port_radius = max(0.3, cfg.usb_port_corner_radius - port_taper)

    def port_face(y: float, width: float, height: float):
        face = RectangleRounded(width, height, port_radius).faces()[0]
        # Local X -> global X, local Y -> global Z, normal -> global -Y.
        plane = Plane((cfg.usb_port_x_offset, y, cfg.usb_port_center_z),
                      (1, 0, 0), (0, -1, 0))
        return plane.from_local_coords(face)

    port = loft(
        [
            port_face(-cfg.outer_width / 2 - 1.0, cfg.usb_port_width, cfg.usb_port_height),
            port_face(
                -cfg.outer_width / 2 + cfg.wall_thickness + 1.0,
                cfg.usb_port_width - 2 * port_taper,
                cfg.usb_port_height - 2 * port_taper,
            ),
        ],
        ruled=True,
    )
    base = base - port

    overlap = 0.01
    boss_height = cfg.base_height - cfg.floor_thickness
    core_taper = math.tan(math.radians(mould.core_draft_deg))
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        boss = Cone(
            cfg.boss_radius - boss_height * core_taper,
            cfg.boss_radius,
            boss_height + overlap,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, cfg.floor_thickness - overlap)))
        base = base + boss

        tap = Cone(
            cfg.boss_tap_diameter / 2 - boss_height * core_taper / 2,
            cfg.boss_tap_diameter / 2,
            boss_height + 0.2,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, cfg.floor_thickness - 0.1)))
        base = base - tap

    # Drafted gussets at the boss roots: stiffer moulded bosses without thick walls.
    rib_reach = mould.gusset_length + cfg.boss_radius - overlap
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            bx, by = sx * cfg.boss_offset_x, sy * cfg.boss_offset_y
            base = base + _tapered_rib(
                mould.gusset_length,
                mould.gusset_width,
                mould.gusset_height + overlap,
                mould.core_draft_deg,
                bx - sx * rib_reach / 2,
                by,
                cfg.floor_thickness - overlap,
            )
            base = base + _tapered_rib(
                mould.gusset_width,
                mould.gusset_length,
                mould.gusset_height + overlap,
                mould.core_draft_deg,
                bx,
                by - sy * rib_reach / 2,
                cfg.floor_thickness - overlap,
            )

    for x, y in _corners(cfg.pcb_hole_offset_x, cfg.pcb_hole_offset_y):
        standoff = Cone(
            cfg.standoff_diameter / 2 - cfg.standoff_height * core_taper,
            cfg.standoff_diameter / 2,
            cfg.standoff_height + overlap,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, cfg.floor_thickness - overlap)))
        base = base + standoff

        blind_floor = cfg.floor_thickness + min(0.4, cfg.standoff_height / 2)
        blind_height = cfg.pcb_bottom_z - blind_floor + 0.1
        tap = Cone(
            cfg.standoff_tap_diameter / 2 - blind_height * core_taper / 2,
            cfg.standoff_tap_diameter / 2,
            blind_height,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, blind_floor)))
        base = base - tap

    # Ejector pads on the underside; the mould pushes here, not on the floor face.
    inset_x = cfg.inner_length / 2 - mould.ejector_pad_inset
    inset_y = cfg.inner_width / 2 - mould.ejector_pad_inset
    positions = [
        (x, y)
        for x in (-inset_x, 0.0, inset_x)
        for y in (-inset_y, 0.0, inset_y)
        if x != 0.0 or y != 0.0
    ]
    for x, y in positions:
        pad = Cylinder(
            mould.ejector_pad_diameter / 2,
            mould.ejector_pad_height + overlap,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, -mould.ejector_pad_height)))
        base = base + pad

    return base.clean()


def _drafted_lid(cfg: EnclosureConfig, mould: MouldConfig):
    """Lid with drafted plate/lip, tapered screw holes and ejector pads."""
    outer_taper = cfg.lid_thickness * math.tan(math.radians(mould.outer_draft_deg))
    plate = loft(
        [
            _rounded_face(cfg.outer_length, cfg.outer_width, cfg.corner_radius, cfg.base_height),
            _rounded_face(
                cfg.outer_length + 2 * outer_taper,
                cfg.outer_width + 2 * outer_taper,
                cfg.corner_radius + outer_taper,
                cfg.base_height + cfg.lid_thickness,
            ),
        ],
        ruled=True,
    )

    lip_taper = cfg.lip_height * math.tan(math.radians(mould.inner_draft_deg))
    lip_outer_length = cfg.inner_length - cfg.lip_clearance
    lip_outer_width = cfg.inner_width - cfg.lip_clearance
    lip_outer_radius = cfg.inner_corner_radius - cfg.lip_clearance / 2
    lip_outer = loft(
        [
            _rounded_face(
                lip_outer_length - 2 * lip_taper,
                lip_outer_width - 2 * lip_taper,
                lip_outer_radius - lip_taper,
                cfg.base_height - cfg.lip_height,
            ),
            _rounded_face(
                lip_outer_length, lip_outer_width, lip_outer_radius, cfg.base_height
            ),
        ],
        ruled=True,
    )
    lip_inner_length = lip_outer_length - 2 * cfg.lip_wall_width
    lip_inner_width = lip_outer_width - 2 * cfg.lip_wall_width
    lip_inner_radius = lip_outer_radius - cfg.lip_wall_width
    opening = loft(
        [
            _rounded_face(
                lip_inner_length + 2 * lip_taper,
                lip_inner_width + 2 * lip_taper,
                lip_inner_radius + lip_taper,
                cfg.base_height - cfg.lip_height - 0.1,
            ),
            _rounded_face(
                lip_inner_length, lip_inner_width, lip_inner_radius, cfg.base_height + 0.1
            ),
        ],
        ruled=True,
    )
    lip = lip_outer - opening

    core_taper = math.tan(math.radians(mould.core_draft_deg))
    relief_radius = cfg.boss_radius + cfg.lip_relief_clearance
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        relief = Cone(
            relief_radius - cfg.lip_height * core_taper,
            relief_radius,
            cfg.lip_height + 0.2,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, cfg.base_height - cfg.lip_height - 0.1)))
        lip = lip - relief

    lid = plate + lip
    screw_radius = cfg.lid_screw_clearance_diameter / 2
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        hole = Cone(
            screw_radius - cfg.lid_thickness * core_taper / 2,
            screw_radius,
            cfg.lid_thickness + 0.2,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, cfg.base_height - 0.1)))
        lid = lid - hole

    overlap = 0.01
    for x in (-cfg.inner_length / 2 + mould.ejector_pad_inset,
              cfg.inner_length / 2 - mould.ejector_pad_inset):
        for y in (0.0,):
            pad = Cylinder(
                mould.ejector_pad_diameter / 2,
                mould.ejector_pad_height + overlap,
                align=(Align.CENTER, Align.CENTER, Align.MAX),
            ).moved(Location((x, y, cfg.base_height + overlap)))
            lid = lid + pad
    for y in (-cfg.inner_width / 2 + mould.ejector_pad_inset,
              cfg.inner_width / 2 - mould.ejector_pad_inset):
        pad = Cylinder(
            mould.ejector_pad_diameter / 2,
            mould.ejector_pad_height + overlap,
            align=(Align.CENTER, Align.CENTER, Align.MAX),
        ).moved(Location((0.0, y, cfg.base_height + overlap)))
        lid = lid + pad

    return lid.clean()


def build_mould_parts(cfg: EnclosureConfig, mould: MouldConfig):
    parts = (_drafted_base(cfg, mould), _drafted_lid(cfg, mould))
    for name, solid in zip(("mould base", "mould lid"), parts):
        if not solid.is_valid or len(solid.solids()) != 1:
            raise RuntimeError(f"{name} is not a single valid solid")
    return parts


def generate_mould_design(cfg: EnclosureConfig, mould: MouldConfig, output_dir: Path) -> None:
    """Write the PP family-mould package into ``output_dir/mould``."""
    target = output_dir / "mould"
    target.mkdir(parents=True, exist_ok=True)
    mould_cfg = replace(
        cfg,
        floor_thickness=mould.floor_thickness,
        lip_clearance=mould.lip_clearance,
    )
    base, lid = build_mould_parts(mould_cfg, mould)

    exports = {
        "mould_ready_base.step": lambda p: export_step(base, p),
        "mould_ready_lid.step": lambda p: export_step(lid, p),
        # Shrink-scaled references: cavity steel for PP (part size x 1.015).
        "mould_cavity_base.step": lambda p: export_step(
            base.scale(1 + mould.shrinkage, about=(0, 0, 0)), p
        ),
        "mould_cavity_lid.step": lambda p: export_step(
            lid.scale(1 + mould.shrinkage, about=(0, 0, 0)), p
        ),
    }
    for filename, writer in exports.items():
        if not writer(target / filename):
            raise RuntimeError(f"export failed: {filename}")

    payload = mould.to_dict(cfg)
    payload["generator"] = {
        "name": "enclosure_generator.py --mould-ready",
        "build123d_version": _build123d_version(),
        "units": "mm",
    }
    (target / "mould_design_config.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )
    generate_drawing(mould_cfg, base, lid, target / "mould_design_2d.svg", mould=mould)

    for filename in (*exports, "mould_design_config.json", "mould_design_2d.svg"):
        item = target / filename
        if not item.is_file() or item.stat().st_size == 0:
            raise RuntimeError(f"missing or empty output: {item}")
        print(f"  OK  {item.relative_to(output_dir.parent)} ({item.stat().st_size:,} B)")
    print(
        f"Family mould clamp estimate: {mould.clamp_tonnes(cfg):.1f} tf "
        f"({mould.cavity_pressure_mpa:g} MPa PP, {mould.safety_factor:g}x allowance)"
    )


# ---------------------------------------------------------------------------
# 2D manufacturing drawing
# ---------------------------------------------------------------------------


def _edge_polyline(edge) -> list[tuple[float, float]]:
    """Sample an already-projected edge into viewport (x, y) coordinates.

    build123d's ``project_to_viewport`` returns edges in the camera frame: X is
    ``up x eye``, Y is ``up``, Z is zero, and the origin is the look-at point.
    No further transformation is required (or correct).
    """
    samples = max(4, min(48, math.ceil(edge.length / 0.25)))
    points: list[tuple[float, float]] = []
    for index in range(samples + 1):
        projected = edge.position_at(index / samples, PositionMode.PARAMETER)
        point = (float(projected.X), float(projected.Y))
        if not points or math.dist(point, points[-1]) > 1e-6:
            points.append(point)
    return points


def _project_view(shape, eye: Vector, up: Vector):
    """Return visible/hidden outline polylines for one orthographic camera."""
    eye = eye.normalized()
    up = up.normalized()
    # Bounding-box centre (not mass centre) keeps every view centred on the envelope.
    look_at = shape.center(CenterOf.BOUNDING_BOX)
    origin = look_at + eye * 1000.0
    visible_edges, hidden_edges = shape.project_to_viewport(origin, up, look_at)

    def convert(edges) -> list[list[tuple[float, float]]]:
        lines = []
        for edge in edges:
            polyline = _edge_polyline(edge)
            if len(polyline) >= 2:
                lines.append(polyline)
        return lines

    return convert(visible_edges), convert(hidden_edges)


class _Svg:
    """Small SVG writer; drawing units are millimetres."""

    def __init__(self, width: float, height: float) -> None:
        self.width, self.height = width, height
        self.body: list[str] = []

    def add(self, markup: str) -> None:
        self.body.append(markup)

    def line(self, x1, y1, x2, y2, cls="thin", markers=False) -> None:
        marker = ' marker-start="url(#arrow)" marker-end="url(#arrow)"' if markers else ""
        self.add(
            f'<line class="{cls}" x1="{x1:.3f}" y1="{y1:.3f}" '
            f'x2="{x2:.3f}" y2="{y2:.3f}"{marker}/>'
        )

    def rect(self, x, y, width, height, cls="thin") -> None:
        self.add(
            f'<rect class="{cls}" x="{x:.3f}" y="{y:.3f}" '
            f'width="{width:.3f}" height="{height:.3f}"/>'
        )

    def text(
        self,
        x,
        y,
        content: str,
        cls="note",
        anchor="start",
        rotate: float | None = None,
    ) -> None:
        transform = f' transform="rotate({rotate} {x:.3f} {y:.3f})"' if rotate else ""
        self.add(
            f'<text class="{cls}" x="{x:.3f}" y="{y:.3f}" '
            f'text-anchor="{anchor}"{transform}>{escape(str(content))}</text>'
        )

    def polyline(self, points, cx, cy, scale, cls) -> None:
        pairs = " ".join(
            f"{cx + x * scale:.3f},{cy - y * scale:.3f}" for x, y in points
        )
        self.add(f'<polyline class="{cls}" points="{pairs}"/>')

    def save(self, path: Path) -> None:
        header = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
            f'width="{self.width}mm" height="{self.height}mm" '
            f'viewBox="0 0 {self.width} {self.height}">',
            "<defs>",
            '<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
            'markerWidth="5" markerHeight="5" orient="auto-start-reverse">'
            '<path d="M 0 1 L 10 5 L 0 9 z" fill="#1a1a1a"/></marker>',
            "</defs>",
            "<style>",
            "text{font-family:Arial,Helvetica,sans-serif;fill:#1a1a1a}",
            ".frame{fill:none;stroke:#1a1a1a;stroke-width:0.6}",
            ".thin{fill:none;stroke:#1a1a1a;stroke-width:0.35}",
            ".visible{fill:none;stroke:#1a1a1a;stroke-width:0.45;"
            "stroke-linejoin:round;stroke-linecap:round}",
            ".hidden{fill:none;stroke:#8a8a8a;stroke-width:0.28;"
            "stroke-dasharray:1.8 1.1}",
            ".center{fill:none;stroke:#1f5fa8;stroke-width:0.24;"
            "stroke-dasharray:4 1 1 1}",
            ".phantom{fill:none;stroke:#1f5fa8;stroke-width:0.32;"
            "stroke-dasharray:3 1.5}",
            ".dim{fill:none;stroke:#1a1a1a;stroke-width:0.25}",
            ".ext{fill:none;stroke:#1a1a1a;stroke-width:0.22}",
            ".title{font-size:5.2px;font-weight:bold}",
            ".viewtitle{font-size:3.8px;font-weight:bold}",
            ".dimtxt{font-size:2.9px}",
            ".note{font-size:2.7px}",
            ".notetitle{font-size:3.3px;font-weight:bold}",
            "</style>",
            f'<rect class="frame" x="0.7" y="0.7" width="{self.width - 1.4}" '
            f'height="{self.height - 1.4}"/>',
            f'<rect class="thin" x="8" y="8" width="{self.width - 16}" '
            f'height="{self.height - 16}"/>',
        ]
        path.write_text("\n".join(header + self.body + ["</svg>"]), encoding="utf-8")


def _center_mark(doc: _Svg, x: float, y: float, size: float = 2.4) -> None:
    doc.line(x - size, y, x + size, y, "center")
    doc.line(x, y - size, x, y + size, "center")


def _dimension_h(doc: _Svg, x1, x2, y_feature, y_dim, label) -> None:
    direction = 1 if y_dim > y_feature else -1
    doc.line(x1, y_feature, x1, y_dim + direction * 1.5, "ext")
    doc.line(x2, y_feature, x2, y_dim + direction * 1.5, "ext")
    doc.line(x1, y_dim, x2, y_dim, "dim", markers=True)
    doc.text((x1 + x2) / 2, y_dim - 1.2, label, "dimtxt", "middle")


def _dimension_v(doc: _Svg, x_dim, x_feature, y1, y2, label) -> None:
    direction = 1 if x_dim > x_feature else -1
    doc.line(x_feature, y1, x_dim + direction * 1.5, y1, "ext")
    doc.line(x_feature, y2, x_dim + direction * 1.5, y2, "ext")
    doc.line(x_dim, y1, x_dim, y2, "dim", markers=True)
    doc.text(x_dim - 1.4, (y1 + y2) / 2, label, "dimtxt", "middle", -90)


def generate_drawing(
    cfg: EnclosureConfig,
    base,
    lid,
    path: Path,
    *,
    mould: MouldConfig | None = None,
) -> None:
    """Write an A3 multi-view drawing derived from the actual exported solids."""
    assembly = Compound([base, lid])
    scale = 1.40
    iso_scale = 1.15
    views = {
        "top": (
            (110.0, 74.0),
            scale,
            _project_view(assembly, Vector(0, 0, 1), Vector(0, 1, 0)),
        ),
        "front": (
            (300.0, 62.0),
            scale,
            _project_view(assembly, Vector(0, -1, 0), Vector(0, 0, 1)),
        ),
        "right": (
            (300.0, 130.0),
            scale,
            _project_view(assembly, Vector(1, 0, 0), Vector(0, 0, 1)),
        ),
        "iso": (
            (108.0, 205.0),
            iso_scale,
            _project_view(assembly, Vector(1, -1, 1), Vector(0, 0, 1)),
        ),
    }

    doc = _Svg(DRAWING_WIDTH_MM, DRAWING_HEIGHT_MM)
    doc.text(14, 20, "PARAMETRIC PCB ENCLOSURE", "title")
    doc.text(14, 25, "Orthographic + isometric projection, third-angle, all dimensions mm", "note")

    for name, (center, view_scale, (visible, hidden)) in views.items():
        doc.add(f'<g id="view-{name}" aria-label="{name} view">')
        for polyline in hidden:
            doc.polyline(polyline, center[0], center[1], view_scale, "hidden")
        for polyline in visible:
            doc.polyline(polyline, center[0], center[1], view_scale, "visible")
        doc.add("</g>")

    # Top view: overall envelope, PCB outline (reference) and fastener centres.
    top_cx, top_cy = views["top"][0]
    half_l = cfg.outer_length * scale / 2
    half_w = cfg.outer_width * scale / 2
    _dimension_h(doc, top_cx - half_l, top_cx + half_l, top_cy - half_w, 17.0,
                 f"{cfg.outer_length:.1f}")
    _dimension_v(doc, 26.0, top_cx - half_l, top_cy - half_w, top_cy + half_w,
                 f"{cfg.outer_width:.1f}")
    doc.rect(
        top_cx - cfg.pcb_length * scale / 2,
        top_cy - cfg.pcb_width * scale / 2,
        cfg.pcb_length * scale,
        cfg.pcb_width * scale,
        "phantom",
    )
    doc.text(top_cx, top_cy - cfg.pcb_width * scale / 2 - 2.0,
             f"PCB {cfg.pcb_length:g} x {cfg.pcb_width:g} (reference)", "note", "middle")
    for x, y in _corners(cfg.boss_offset_x, cfg.boss_offset_y):
        _center_mark(doc, top_cx + x * scale, top_cy - y * scale)
    for x, y in _corners(cfg.pcb_hole_offset_x, cfg.pcb_hole_offset_y):
        _center_mark(doc, top_cx + x * scale, top_cy - y * scale, 1.6)
    doc.text(top_cx, 131.0, "TOP VIEW - LID", "viewtitle", "middle")

    # Front view: assembled height and USB-C port callout.
    front_cx, front_cy = views["front"][0]
    half_h = cfg.assembled_height * scale / 2
    _dimension_v(doc, 386.0, front_cx + half_l, front_cy - half_h, front_cy + half_h,
                 f"{cfg.assembled_height:.1f}")
    port_y = front_cy - (cfg.usb_port_center_z - cfg.assembled_height / 2) * scale
    doc.line(front_cx + cfg.usb_port_x_offset * scale, port_y, 252.0, 95.0, "dim")
    doc.text(250.0, 94.0,
             f"USB-C {cfg.usb_port_width:g} x {cfg.usb_port_height:g}; "
             f"centre Z={cfg.usb_port_center_z:g} (PCB top)", "note", "end")
    doc.text(front_cx, 85.0, "FRONT VIEW - USB-C SIDE", "viewtitle", "middle")

    # Right view and isometric view labels.
    right_cx, right_cy = views["right"][0]
    _dimension_h(doc, right_cx - half_w, right_cx + half_w, right_cy + half_h, 160.0,
                 f"{cfg.outer_width:.1f}")
    doc.text(right_cx, 152.0, "RIGHT VIEW", "viewtitle", "middle")
    doc.text(views["iso"][0][0], 271.0, "ISOMETRIC - ASSEMBLY", "viewtitle", "middle")

    # Notes.
    doc.text(225, 174, "NOTES", "notetitle")
    if mould is None:
        notes = [
            f"1. PCB: {cfg.pcb_length:g} x {cfg.pcb_width:g} x {cfg.pcb_thickness:g} mm, "
            f"mounting holes {cfg.pcb_mount_hole_diameter:g} mm at "
            f"{2 * cfg.pcb_hole_offset_x:g} x {2 * cfg.pcb_hole_offset_y:g} mm centres.",
            f"2. Lid screws: 4 x M3 through {cfg.lid_screw_clearance_diameter:g} mm "
            f"clearance into tapped bosses.",
            f"3. USB-C cutout centre is aligned with the PCB top surface "
            f"(Z={cfg.pcb_top_z:g} mm).",
            f"4. Cavity {cfg.inner_length:g} x {cfg.inner_width:g} mm; lid lip clearance "
            f"{cfg.lip_clearance:g} mm total.",
            "5. CAD-derived hidden-line projection; do not scale from print.",
        ]
    else:
        notes = [
            f"1. {mould.material} family mould; {mould.shrinkage * 100:g}% shrinkage. "
            f"Cavity steel {cfg.outer_length * (1 + mould.shrinkage):.2f} x "
            f"{cfg.outer_width * (1 + mould.shrinkage):.2f} mm.",
            f"2. Draft: outer {mould.outer_draft_deg:g} deg, inner "
            f"{mould.inner_draft_deg:g} deg, cores {mould.core_draft_deg:g} deg; "
            f"neutral at parting line.",
            f"3. Ejector pads OD {mould.ejector_pad_diameter:g} x "
            f"{mould.ejector_pad_height:g} mm high on base underside and lid inner face; "
            f"boss roots use {mould.gusset_width:g} x {mould.gusset_height:g} mm drafted gussets.",
            "4. USB-C slot needs a horizontal side slide; side-slide faces also drafted.",
            f"5. Clamp estimate {mould.clamp_tonnes(cfg):.0f} tf at "
            f"{mould.cavity_pressure_mpa:g} MPa; use >= "
            f"{math.ceil(mould.clamp_tonnes(cfg) / 25) * 25} t press.",
        ]
    for index, note in enumerate(notes):
        doc.text(225, 182 + index * 7, note, "note")

    # Title block.
    tx, ty, tw, th = 282.0, 258.0, 130.0, 31.0
    doc.rect(tx, ty, tw, th, "frame")
    doc.line(tx, ty + 10, tx + tw, ty + 10, "thin")
    doc.line(tx, ty + 20, tx + tw, ty + 20, "thin")
    doc.line(tx + 48, ty, tx + 48, ty + th, "thin")
    doc.line(tx + 89, ty, tx + 89, ty + th, "thin")
    doc.text(
        tx + 2,
        ty + 7,
        "MOULD-READY PCB ENCLOSURE" if mould else "PARAMETRIC PCB ENCLOSURE",
        "notetitle",
    )
    doc.text(tx + 2, ty + 17, f"BASE+LID  PCB {cfg.pcb_length:g}x{cfg.pcb_width:g}")
    doc.text(tx + 2, ty + 28, f"UNITS: mm   SCALE: 1:{1 / scale:g}")
    doc.text(
        tx + 50,
        ty + 17,
        f"DRW: {mould.material if mould else 'PCE'}-{cfg.pcb_length:g}x{cfg.pcb_width:g}",
    )
    doc.text(tx + 50, ty + 28, f"DATE: {date.today().isoformat()}")
    doc.text(tx + 91, ty + 17, "SHEET 1/1")
    doc.text(tx + 91, ty + 28, "REV M1" if mould else "REV A")

    doc.save(path)


def _build123d_version() -> str:
    try:
        return version("build123d")
    except PackageNotFoundError:  # pragma: no cover - only for source checkouts
        return "unknown"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        help="JSON file with EnclosureConfig parameter overrides",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"output directory (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--mould-ready",
        action="store_true",
        help="also generate the PP family-mould package in outputs/mould",
    )
    parser.add_argument(
        "--mould-config",
        type=Path,
        help="JSON file with MouldConfig overrides (implies --mould-ready)",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    cfg = (
        EnclosureConfig.from_dict(json.loads(args.config.read_text(encoding="utf-8")))
        if args.config
        else EnclosureConfig()
    )
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    mould = (
        MouldConfig.from_dict(json.loads(args.mould_config.read_text(encoding="utf-8")))
        if args.mould_config
        else MouldConfig() if args.mould_ready else None
    )

    base, lid = build_enclosure(cfg)
    print(
        f"Base: {cfg.outer_length:.2f} x {cfg.outer_width:.2f} x "
        f"{cfg.base_height:.2f} mm, volume={base.volume:.1f} mm^3"
    )
    print(
        f"Lid:  {cfg.outer_length:.2f} x {cfg.outer_width:.2f} x "
        f"{cfg.lid_thickness:.2f} mm, volume={lid.volume:.1f} mm^3"
    )

    exports = {
        "enclosure_base.step": lambda p: export_step(base, p),
        "enclosure_lid.step": lambda p: export_step(lid, p),
        "enclosure_base.stl": lambda p: export_stl(base, p, tolerance=0.05),
        "enclosure_lid.stl": lambda p: export_stl(lid, p, tolerance=0.05),
    }
    for filename, writer in exports.items():
        if not writer(output_dir / filename):
            raise RuntimeError(f"export failed: {filename}")

    config_payload = cfg.to_dict()
    config_payload["generator"] = {
        "name": "enclosure_generator.py",
        "build123d_version": _build123d_version(),
        "units": "mm",
    }
    mould_outputs = (
        []
        if mould is None
        else [
            f"mould/{name}"
            for name in (
                "mould_ready_base.step",
                "mould_ready_lid.step",
                "mould_cavity_base.step",
                "mould_cavity_lid.step",
                "mould_design_config.json",
                "mould_design_2d.svg",
            )
        ]
    )
    config_payload["outputs"] = sorted(
        [*exports, "config_used.json", "manufacturing_drawing_2d.svg", *mould_outputs]
    )
    (output_dir / "config_used.json").write_text(
        json.dumps(config_payload, indent=2) + "\n", encoding="utf-8"
    )

    generate_drawing(cfg, base, lid, output_dir / "manufacturing_drawing_2d.svg")

    expected = [
        "enclosure_base.step",
        "enclosure_lid.step",
        "enclosure_base.stl",
        "enclosure_lid.stl",
        "config_used.json",
        "manufacturing_drawing_2d.svg",
    ]
    for filename in expected:
        target = output_dir / filename
        if not target.is_file() or target.stat().st_size == 0:
            raise RuntimeError(f"missing or empty output: {target}")
        print(f"  OK  {target.relative_to(output_dir.parent)} ({target.stat().st_size:,} B)")
    print(f"All {len(expected)} deliverables verified in {output_dir}")

    if mould is not None:
        print(f"\nGenerating {mould.material} family-mould design in {output_dir / 'mould'}")
        generate_mould_design(cfg, mould, output_dir)


if __name__ == "__main__":
    main()
