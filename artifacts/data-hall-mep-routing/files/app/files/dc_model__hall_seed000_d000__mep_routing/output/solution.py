"""Build the coordinated IFC4 data hall model (dc_model hall_seed000_d000).

Self-contained script using ifcopenshell==0.8.4 and numpy only.
Writes one IFC4 file to sys.argv[1] (default: output/model.ifc).
"""
import hashlib
import math
import os
import sys
import numpy as np
import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.owner
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.system
import ifcopenshell.api.unit
import ifcopenshell.guid

OUT_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "model.ifc"
)

# ---------------------------------------------------------------------------
# Drawing-baked constants (all dimensions in millimetres unless noted _M)
# ---------------------------------------------------------------------------
HALL_W = 27000.0
HALL_D = 21000.0
TILE_MM = 600.0

# Vertical datums (A-301, A-602)
Z_SLAB_TOP = -900.0
Z_FLOOR_THK = 35.0
Z_FF = 0.0
Z_SOFFIT = 3600.0
Z_MIN_CLEAR = 2600.0
Z_CEIL_DEFLECTOR = 3575.0       # A-602 Detail 4 / Note 2 (3600 - 25.4 = 3574.6 on A-301)
Z_AISLE_DEFLECTOR = 1890.0      # A-301 Detail 3
SPRINKLER_STANDOFF = 460.0      # Clear below every deflector

# Cabinet & row schedules (A-101, A-601, A-602)
# Bay tuple: (kind, count, width_mm)
ROW_SPECS = [
    ("A", 3000.0, "SOUTH", "D05", "AF05", [
        ("C1", 4, 600.0), ("CU", 1, 600.0), ("C1", 3, 600.0), ("N1", 1, 800.0),
        ("C1", 3, 600.0), ("CU", 1, 600.0), ("CA", 1, 1600.0), ("C1", 6, 600.0),
        ("SP", 1, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0),
    ]),
    ("B", 6000.0, "NORTH", "D10", "AG10", [
        ("C1", 4, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0), ("N1", 2, 800.0),
        ("CU", 1, 600.0), ("CA", 1, 1400.0), ("C1", 7, 600.0), ("SP", 1, 600.0),
        ("CU", 1, 600.0), ("C1", 5, 600.0),
    ]),
    ("C", 8400.0, "SOUTH", "D14", "AF14", [
        ("C1", 3, 600.0), ("CU", 1, 600.0), ("C1", 6, 600.0), ("OMIT", 2, 600.0),
        ("CU", 1, 600.0), ("CA", 1, 1800.0), ("N1", 1, 800.0), ("C1", 4, 600.0),
        ("CU", 1, 600.0), ("SP", 1, 600.0), ("C1", 1, 600.0), ("OMIT", 2, 600.0),
        ("C1", 3, 600.0),
    ]),
    ("D", 11400.0, "NORTH", "D19", "AG19", [
        ("C1", 4, 600.0), ("CU", 1, 600.0), ("C1", 3, 600.0), ("N1", 2, 800.0),
        ("C1", 2, 600.0), ("CU", 1, 600.0), ("CA", 1, 1400.0), ("C1", 7, 600.0),
        ("SP", 1, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0),
    ]),
    ("E", 13800.0, "SOUTH", "D23", "AF23", [
        ("C1", 4, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0), ("N1", 1, 800.0),
        ("C1", 1, 600.0), ("CU", 1, 600.0), ("CA", 1, 1600.0), ("C1", 6, 600.0),
        ("SP", 1, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0),
    ]),
    ("F", 16800.0, "NORTH", "D28", "AG28", [
        ("C1", 4, 600.0), ("CU", 1, 600.0), ("C1", 5, 600.0), ("OMIT", 2, 600.0),
        ("CU", 1, 600.0), ("CA", 1, 1800.0), ("N1", 2, 800.0), ("C1", 5, 600.0),
        ("SP", 1, 600.0), ("OMIT", 1, 600.0), ("CU", 1, 600.0), ("C1", 4, 600.0),
    ]),
]

CAB_DEPTH = 1200.0
CAB_HEIGHT = 2000.0
CAB_RU = 42
CAB_KW = 8.0
CAB_LOAD_KG = 1363.0

# Perimeter CRAHs (A-601)
PERIM_CRAHS = [
    ("CRAH-01", "B01", 600.0, 0.0, 1200.0, 900.0, 2000.0, "NORTH"),
    ("CRAH-02", "P01", 9000.0, 0.0, 1200.0, 900.0, 2000.0, "NORTH"),
    ("CRAH-03", "AC01", 16800.0, 0.0, 1200.0, 900.0, 2000.0, "NORTH"),
    ("CRAH-04", "AQ01", 25200.0, 0.0, 1200.0, 900.0, 2000.0, "NORTH"),
]

# PDUs (A-101, A-601, E-101): (tag, row_served, tile, x_sw, y_row_front, facing)
PDU_W = 762.0
PDU_D = 813.0
PDU_H = 1959.0
PDU_SPECS = [
    ("PDU-01", "A", "AJ05", 21000.0, 2400.0, "SOUTH"),
    ("PDU-02", "B", "AK10", 21600.0, 6600.0, "NORTH"),
    ("PDU-03", "C", "AJ14", 21200.0, 7800.0, "SOUTH"),
    ("PDU-04", "D", "AK19", 21600.0, 12000.0, "NORTH"),
    ("PDU-05", "E", "AJ23", 21000.0, 13200.0, "SOUTH"),
    ("PDU-06", "F", "AK28", 22000.0, 17400.0, "NORTH"),
]

# Structural columns (A-101, A-301, F-101): 600 x 600 x 3600
COL_W = 600.0
COL_D = 600.0
COL_H = 3600.0
COL_SPECS = [
    ("COL-A1", "A/1", 8400.0, 8400.0),
    ("COL-B1", "B/1", 16800.0, 8400.0),
    ("COL-C1", "C/1", 25200.0, 8400.0),
    ("COL-A2", "A/2", 8400.0, 16800.0),
    ("COL-B2", "B/2", 16800.0, 16800.0),
    ("COL-C2", "C/2", 25200.0, 16800.0),
]

# Cold-aisle containment (A-101, A-301, A-602)
CAC_ROOF_W = 1400.0
CAC_ROOF_THK = 55.5
CAC_ROOF_Z0 = 2000.0
CAC_DOOR_THK = 60.0
CAC_DOOR_W = 1200.0
CAC_DOOR_H = 2055.5
CAC_SPECS = [
    ("CAC-BC", "ROWS B / C", 7200.0, (1800.0, 10000.0), (11400.0, 19800.0)),
    ("CAC-DE", "ROWS D / E", 12600.0, (1800.0, 10000.0), (11400.0, 19800.0)),
]

# Sprinkler heads (F-101, A-301)
# Ceiling grid: 9 x 7 = 63 heads (two near Grid 2 columns B2 & C2 relocated clear)
CEIL_X = [1500.0 + 3000.0 * i for i in range(9)]
CEIL_Y = [1500.0 + 3000.0 * j for j in range(7)]
RELOCATED_CEIL = {
    (16500.0, 16500.0): (16440.0, 16480.0),
    (25500.0, 16500.0): (25500.0, 16400.0),
}
# In-aisle heads: 8 in CAC-BC (y=7200), 8 in CAC-DE (y=12600) -> 16 heads
AISLE_X_WEST = [2300.0, 4766.7, 7233.3, 9700.0]
AISLE_X_EAST = [11900.0, 14366.7, 16833.3, 19300.0]

# Pathway sections (A-602, E-101, M-101)
CT_W, CT_H = 683.0, 127.0
BW_W, BW_H = 128.0, 147.0
CHW_BARE_OD = 114.3
CHW_INSUL_MIN = 25.4
CHW_JACKET_OD = 168.3
CHW_R = CHW_JACKET_OD / 2.0

# Coordinated route geometry (face-trimmed by 1.5 mm at junctions so 0 solid overlap)
GAP_MM = 1.5

# CT-1 routed in under-floor plenum (A-301 Note 3: top <= -55 mm; z = -200..-73)
CT_Z0 = -200.0
CT_ZC = CT_Z0 + CT_H / 2.0
CT_X_TRUNK = 1400.0

# BW-1 routed overhead lower tier (z = 2610..2757; >= 2600 headroom, >= 300 mm from CT-1)
BW_Z0 = 2610.0
BW_ZC = BW_Z0 + BW_H / 2.0
BW_X_TRUNK = 1700.0

# CHW-1 routed overhead upper tier (z = 2930..3098.3; >= 173 mm above BW-1, <= 3114.6 standoff)
CHW_ZC = 3014.15
CHW_X_TRUNK = 1700.0


def tile_col_name(x_mm: float) -> str:
    idx = int(x_mm // TILE_MM) + 1  # 1-based: A=1..Z=26, AA=27..
    if idx <= 26:
        return chr(64 + idx)
    return chr(64 + (idx - 1) // 26) + chr(65 + (idx - 1) % 26)


def tile_address(x_mm: float, y_mm: float) -> str:
    row = int(y_mm // TILE_MM) + 1
    return f"{tile_col_name(x_mm)}{row:02d}"


def make_placement_matrix(cx_mm: float, cy_mm: float, z0_mm: float, rot_rad: float = 0.0) -> np.ndarray:
    c, s = math.cos(rot_rad), math.sin(rot_rad)
    m = np.eye(4, dtype=np.float64)
    m[0, 0], m[0, 1] = c, -s
    m[1, 0], m[1, 1] = s, c
    m[0, 3] = cx_mm / 1000.0
    m[1, 3] = cy_mm / 1000.0
    m[2, 3] = z0_mm / 1000.0
    return m


def facing_rot_rad(facing: str) -> float:
    # A-602 Detail 5 & E-101 Detail 2 convention: local front face is -Y (SOUTH = 0, NORTH = pi)
    return 0.0 if facing == "SOUTH" else math.pi


def add_box_element(model, body_ctx, storey, ifc_class, predefined_type, object_type, name,
                    cx_mm, cy_mm, z0_mm, w_mm, d_mm, h_mm, rot_rad=0.0, pset_name=None, pset_props=None):
    el = ifcopenshell.api.root.create_entity(
        model, ifc_class=ifc_class, predefined_type=predefined_type, name=name
    )
    if object_type:
        el.ObjectType = object_type
    prof = model.createIfcRectangleProfileDef(
        "AREA", None,
        model.createIfcAxis2Placement2D(model.createIfcCartesianPoint((0.0, 0.0))),
        float(w_mm), float(d_mm),
    )
    rep = ifcopenshell.api.geometry.add_profile_representation(
        model, context=body_ctx, profile=prof, depth=float(h_mm) / 1000.0, cardinal_point=5
    )
    ifcopenshell.api.geometry.assign_representation(model, product=el, representation=rep)
    mat = make_placement_matrix(cx_mm, cy_mm, z0_mm, rot_rad)
    ifcopenshell.api.geometry.edit_object_placement(model, product=el, matrix=mat, is_si=True)
    ifcopenshell.api.spatial.assign_container(model, products=[el], relating_structure=storey)
    if pset_name and pset_props:
        pset = ifcopenshell.api.pset.add_pset(model, product=el, name=pset_name)
        ifcopenshell.api.pset.edit_pset(model, pset=pset, properties=pset_props)
    return el


def add_cylinder_element(model, body_ctx, storey, ifc_class, predefined_type, object_type, name,
                         p0_mm, p1_mm, radius_mm, pset_name=None, pset_props=None):
    """Create a straight circular cylinder extruded from p0_mm to p1_mm along +X, +Y, or +Z."""
    x0, y0, z0 = p0_mm
    x1, y1, z1 = p1_mm
    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    el = ifcopenshell.api.root.create_entity(
        model, ifc_class=ifc_class, predefined_type=predefined_type, name=name
    )
    if object_type:
        el.ObjectType = object_type
    prof = model.createIfcCircleProfileDef(
        "AREA", None,
        model.createIfcAxis2Placement2D(model.createIfcCartesianPoint((0.0, 0.0))),
        float(radius_mm),
    )
    rep = ifcopenshell.api.geometry.add_profile_representation(
        model, context=body_ctx, profile=prof, depth=float(length) / 1000.0, cardinal_point=5
    )
    ifcopenshell.api.geometry.assign_representation(model, product=el, representation=rep)
    mat = np.eye(4, dtype=np.float64)
    if abs(dx) > abs(dy) and abs(dx) > abs(dz):
        # local +Z -> world +X (or -X)
        sx = 1.0 if dx >= 0 else -1.0
        mat[:3, :3] = [[0.0, 0.0, sx], [0.0, 1.0, 0.0], [-sx, 0.0, 0.0]]
    elif abs(dy) > abs(dx) and abs(dy) > abs(dz):
        # local +Z -> world +Y (or -Y)
        sy = 1.0 if dy >= 0 else -1.0
        mat[:3, :3] = [[1.0, 0.0, 0.0], [0.0, 0.0, sy], [0.0, -sy, 0.0]]
    else:
        if dz < 0:
            mat[:3, :3] = [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]]
    mat[0, 3] = x0 / 1000.0
    mat[1, 3] = y0 / 1000.0
    mat[2, 3] = z0 / 1000.0
    ifcopenshell.api.geometry.edit_object_placement(model, product=el, matrix=mat, is_si=True)
    ifcopenshell.api.spatial.assign_container(model, products=[el], relating_structure=storey)
    if pset_name and pset_props:
        pset = ifcopenshell.api.pset.add_pset(model, product=el, name=pset_name)
        ifcopenshell.api.pset.edit_pset(model, pset=pset, properties=pset_props)
    return el


def connect_elements(model, owner_history, el_a, el_b, desc="Junction"):
    model.createIfcRelConnectsElements(
        ifcopenshell.guid.new(), owner_history, desc, None, None, el_a, el_b
    )


def build_model() -> ifcopenshell.file:
    guid_counter = [0]

    def det_guid() -> str:
        guid_counter[0] += 1
        h = hashlib.md5(f"MDC-2026-014-hall_seed000_d000-{guid_counter[0]}".encode("ascii")).hexdigest()
        return ifcopenshell.guid.compress(h)

    ifcopenshell.guid.new = det_guid

    model = ifcopenshell.file(schema="IFC4")
    model.header.file_name.time_stamp = "2026-07-27T00:00:00"
    project = ifcopenshell.api.root.create_entity(model, ifc_class="IfcProject", name="MDC-2026-014")
    ifcopenshell.api.unit.assign_unit(model, length={"is_metric": True, "raw": "MILLIMETRES"})

    model_ctx = ifcopenshell.api.context.add_context(model, context_type="Model")
    body_ctx = ifcopenshell.api.context.add_context(
        model, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model_ctx
    )

    site = ifcopenshell.api.root.create_entity(model, ifc_class="IfcSite", name="Meridian Data Center")
    building = ifcopenshell.api.root.create_entity(model, ifc_class="IfcBuilding", name="Phase 1")
    storey = ifcopenshell.api.root.create_entity(model, ifc_class="IfcBuildingStorey", name="Data Hall 1")
    storey.Elevation = 0.0
    ifcopenshell.api.aggregate.assign_object(model, products=[site], relating_object=project)
    ifcopenshell.api.aggregate.assign_object(model, products=[building], relating_object=site)
    ifcopenshell.api.aggregate.assign_object(model, products=[storey], relating_object=building)

    owner_history = ifcopenshell.api.owner.create_owner_history(model)

    # 1. Access floor panel (35 mm thick, top at +/- 0)
    add_box_element(
        model, body_ctx, storey,
        ifc_class="IfcCovering", predefined_type="FLOORING", object_type="AccessFloor",
        name="AccessFloor-Hall1",
        cx_mm=HALL_W / 2.0, cy_mm=HALL_D / 2.0, z0_mm=-Z_FLOOR_THK,
        w_mm=HALL_W, d_mm=HALL_D, h_mm=Z_FLOOR_THK,
        pset_name="Pset_DCM_AccessFloor",
        pset_props={
            "ThicknessMm": Z_FLOOR_THK,
            "TopElevationMm": Z_FF,
            "PlenumClearMm": 865.0,
            "TileSizeMm": TILE_MM,
            "UnderFloorClearanceMm": 20.0,
        },
    )

    # 2. Structural columns (6 columns, 600 x 600, FF 0 to Soffit 3600)
    for tag, grid_ref, gx, gy in COL_SPECS:
        add_box_element(
            model, body_ctx, storey,
            ifc_class="IfcColumn", predefined_type="COLUMN", object_type="StructuralColumn",
            name=tag,
            cx_mm=gx, cy_mm=gy, z0_mm=Z_FF,
            w_mm=COL_W, d_mm=COL_D, h_mm=COL_H,
            pset_name="Pset_DCM_Column",
            pset_props={
                "Tag": tag,
                "GridRef": grid_ref,
                "WidthMm": COL_W,
                "DepthMm": COL_D,
                "HeightMm": COL_H,
            },
        )

    # 3. Cabinet rows (128 Racks + 18 In-Row CRAHs)
    for rname, yc, facing, first_tile, last_tile, bays in ROW_SPECS:
        x = 1800.0
        rack_idx = 0
        crah_idx = 0
        rot = facing_rot_rad(facing)
        for kind, count, width in bays:
            for _ in range(count):
                cx = x + width / 2.0
                sw_tile = tile_address(x, yc - CAB_DEPTH / 2.0)
                if kind in ("C1", "N1"):
                    rack_idx += 1
                    tag = f"RACK-{rname}{rack_idx:02d}"
                    add_box_element(
                        model, body_ctx, storey,
                        ifc_class="IfcFurniture", predefined_type="USERDEFINED", object_type="Rack",
                        name=tag,
                        cx_mm=cx, cy_mm=yc, z0_mm=Z_FF,
                        w_mm=width, d_mm=CAB_DEPTH, h_mm=CAB_HEIGHT, rot_rad=rot,
                        pset_name="Pset_DCM_Rack",
                        pset_props={
                            "Tag": tag,
                            "Row": rname,
                            "Type": kind,
                            "Tile": sw_tile,
                            "WidthMm": width,
                            "DepthMm": CAB_DEPTH,
                            "HeightMm": CAB_HEIGHT,
                            "RU": CAB_RU,
                            "FrontFaces": facing,
                            "PowerKW": CAB_KW,
                            "LoadKg": CAB_LOAD_KG,
                        },
                    )
                elif kind == "CU":
                    crah_idx += 1
                    tag = f"CRAH-{rname}{crah_idx:02d}"
                    add_box_element(
                        model, body_ctx, storey,
                        ifc_class="IfcUnitaryEquipment", predefined_type="AIRHANDLER", object_type="CRAH",
                        name=tag,
                        cx_mm=cx, cy_mm=yc, z0_mm=Z_FF,
                        w_mm=width, d_mm=CAB_DEPTH, h_mm=CAB_HEIGHT, rot_rad=rot,
                        pset_name="Pset_DCM_CRAH",
                        pset_props={
                            "Tag": tag,
                            "Placement": "IN_ROW",
                            "Row": rname,
                            "Tile": sw_tile,
                            "WidthMm": width,
                            "DepthMm": CAB_DEPTH,
                            "HeightMm": CAB_HEIGHT,
                            "CapacityKW": 50.0,
                            "AirflowM3H": 9000.0,
                            "FrontFaces": facing,
                            "Service": "CHILLED WATER, DN50",
                        },
                    )
                x += width

    # 4. Perimeter CRAHs (4 units)
    for tag, tile, x_sw, y_sw, w, d, h, facing in PERIM_CRAHS:
        add_box_element(
            model, body_ctx, storey,
            ifc_class="IfcUnitaryEquipment", predefined_type="AIRHANDLER", object_type="CRAH",
            name=tag,
            cx_mm=x_sw + w / 2.0, cy_mm=y_sw + d / 2.0, z0_mm=Z_FF,
            w_mm=w, d_mm=d, h_mm=h, rot_rad=facing_rot_rad(facing),
            pset_name="Pset_DCM_CRAH",
            pset_props={
                "Tag": tag,
                "Placement": "PERIMETER",
                "Row": "PERIMETER",
                "Tile": tile,
                "WidthMm": w,
                "DepthMm": d,
                "HeightMm": h,
                "CapacityKW": 100.0,
                "AirflowM3H": 20000.0,
                "FrontFaces": facing,
                "Service": "CHILLED WATER, DN100",
            },
        )

    # 5. PDUs (6 units, front flush with front face of served row)
    for tag, row_srv, tile, x_sw, y_front, facing in PDU_SPECS:
        cy = (y_front + PDU_D / 2.0) if facing == "SOUTH" else (y_front - PDU_D / 2.0)
        add_box_element(
            model, body_ctx, storey,
            ifc_class="IfcElectricDistributionBoard", predefined_type="DISTRIBUTIONBOARD", object_type="PDU",
            name=tag,
            cx_mm=x_sw + PDU_W / 2.0, cy_mm=cy, z0_mm=Z_FF,
            w_mm=PDU_W, d_mm=PDU_D, h_mm=PDU_H, rot_rad=facing_rot_rad(facing),
            pset_name="Pset_DCM_PDU",
            pset_props={
                "Tag": tag,
                "ServesRow": row_srv,
                "Tile": tile,
                "WidthMm": PDU_W,
                "DepthMm": PDU_D,
                "HeightMm": PDU_H,
                "RatingKVA": 225.0,
                "FrontFaces": facing,
                "WorkingSpaceMm": 900.0,
                "DedicatedSpaceHeightMm": 1800.0,
            },
        )

    # 6. Cold-aisle containment (roof panels + end doors)
    for tag, contains, y_aisle, (wx0, wx1), (ex0, ex1) in CAC_SPECS:
        for side, x0, x1 in [("West", wx0, wx1), ("East", ex0, ex1)]:
            r_name = f"{tag}-Roof-{side}"
            add_box_element(
                model, body_ctx, storey,
                ifc_class="IfcPlate", predefined_type="SHEET", object_type="ContainmentRoof",
                name=r_name,
                cx_mm=(x0 + x1) / 2.0, cy_mm=y_aisle, z0_mm=CAC_ROOF_Z0,
                w_mm=(x1 - x0), d_mm=CAC_ROOF_W, h_mm=CAC_ROOF_THK,
                pset_name="Pset_DCM_Containment",
                pset_props={
                    "Tag": tag,
                    "Contains": contains,
                    "ComponentType": "RoofPanel",
                    "Side": side,
                    "RoofWidthMm": CAC_ROOF_W,
                    "RoofThicknessMm": CAC_ROOF_THK,
                    "RoofUndersideMm": CAC_ROOF_Z0,
                },
            )
        door_x_centers = [
            ("WestOuter", wx0 - CAC_DOOR_THK / 2.0 - 1.0),
            ("WestCross", wx1 + CAC_DOOR_THK / 2.0 + 1.0),
            ("EastCross", ex0 - CAC_DOOR_THK / 2.0 - 1.0),
            ("EastOuter", ex1 + CAC_DOOR_THK / 2.0 + 1.0),
        ]
        for d_label, d_cx in door_x_centers:
            d_el = add_box_element(
                model, body_ctx, storey,
                ifc_class="IfcDoor", predefined_type="DOOR", object_type="ContainmentDoor",
                name=f"{tag}-Door-{d_label}",
                cx_mm=d_cx, cy_mm=y_aisle, z0_mm=Z_FF,
                w_mm=CAC_DOOR_THK, d_mm=CAC_DOOR_W, h_mm=CAC_DOOR_H,
                pset_name="Pset_DCM_Containment",
                pset_props={
                    "Tag": tag,
                    "Contains": contains,
                    "ComponentType": "EndDoor",
                    "DoorThicknessMm": CAC_DOOR_THK,
                    "DoorHeightMm": CAC_DOOR_H,
                },
            )
            d_el.OperationType = "DOUBLE_DOOR_SINGLE_SWING"

    # 7. Sprinkler heads (63 ceiling + 16 in-aisle)
    ceil_idx = 0
    for gy in CEIL_Y:
        for gx in CEIL_X:
            ceil_idx += 1
            hx, hy = RELOCATED_CEIL.get((gx, gy), (gx, gy))
            tag = f"SPR-C-{ceil_idx:02d}"
            add_cylinder_element(
                model, body_ctx, storey,
                ifc_class="IfcFireSuppressionTerminal", predefined_type="SPRINKLER",
                object_type="CeilingSprinkler", name=tag,
                p0_mm=(hx, hy, Z_CEIL_DEFLECTOR), p1_mm=(hx, hy, Z_SOFFIT),
                radius_mm=40.0,
                pset_name="Pset_DCM_Sprinkler",
                pset_props={
                    "Tag": tag,
                    "HeadType": "Ceiling",
                    "DeflectorElevationMm": Z_CEIL_DEFLECTOR,
                    "StandoffClearMm": SPRINKLER_STANDOFF,
                },
            )

    aisle_idx = 0
    for cac_tag, y_aisle in [("CAC-BC", 7200.0), ("CAC-DE", 12600.0)]:
        for hx in AISLE_X_WEST + AISLE_X_EAST:
            aisle_idx += 1
            tag = f"SPR-A-{aisle_idx:02d}"
            add_cylinder_element(
                model, body_ctx, storey,
                ifc_class="IfcFireSuppressionTerminal", predefined_type="SPRINKLER",
                object_type="InAisleSprinkler", name=tag,
                p0_mm=(hx, y_aisle, Z_AISLE_DEFLECTOR), p1_mm=(hx, y_aisle, CAC_ROOF_Z0 - 1.0),
                radius_mm=40.0,
                pset_name="Pset_DCM_Sprinkler",
                pset_props={
                    "Tag": tag,
                    "HeadType": "InAisle",
                    "ContainmentTag": cac_tag,
                    "DeflectorElevationMm": Z_AISLE_DEFLECTOR,
                    "StandoffClearMm": SPRINKLER_STANDOFF,
                },
            )

    # -----------------------------------------------------------------------
    # 8. Routed MEP Services (CT-1, BW-1, CHW-1)
    # -----------------------------------------------------------------------
    sys_ct = ifcopenshell.api.system.add_system(model, ifc_class="IfcDistributionSystem")
    sys_ct.Name = "CT-1 Telecom Cable Tray"
    sys_ct.PredefinedType = "COMMUNICATION"

    sys_bw = ifcopenshell.api.system.add_system(model, ifc_class="IfcDistributionSystem")
    sys_bw.Name = "BW-1 Power Busway"
    sys_bw.PredefinedType = "ELECTRICAL"

    sys_chw = ifcopenshell.api.system.add_system(model, ifc_class="IfcDistributionSystem")
    sys_chw.Name = "CHW-1 Chilled Water"
    sys_chw.PredefinedType = "CHILLEDWATER"

    def make_rect_segment(ifc_class, pred_type, obj_type, tag, service, zone,
                          axis, x0, x1, y0, y1, z0, h_mm, w_mm, sys_obj):
        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0
        if axis == "X":
            seg_len = abs(x1 - x0)
            box_w, box_d = seg_len, w_mm
        else:
            seg_len = abs(y1 - y0)
            box_w, box_d = w_mm, seg_len
        el = add_box_element(
            model, body_ctx, storey,
            ifc_class=ifc_class, predefined_type=pred_type, object_type=obj_type, name=tag,
            cx_mm=cx, cy_mm=cy, z0_mm=z0, w_mm=box_w, d_mm=box_d, h_mm=h_mm,
            pset_name="Pset_DCM_Route",
            pset_props={
                "Tag": obj_type,
                "SegmentId": tag,
                "Service": service,
                "Zone": zone,
                "Axis": axis,
                "CenterlineElevationMm": z0 + h_mm / 2.0,
                "BottomElevationMm": z0,
                "TopElevationMm": z0 + h_mm,
                "WidthMm": w_mm,
                "HeightMm": h_mm,
                "LengthMm": seg_len,
            },
        )
        ifcopenshell.api.system.assign_system(model, products=[el], system=sys_obj)
        return el

    # 8a. CT-1 Telecom Cable Tray (683 x 127, under-floor plenum z = -200..-73)
    # 3-Hot-Aisle layout: CD at Y=9900 (serves entry + Rows C/D), AB at Y=4500 (Rows A/B), EF at Y=15300 (Rows E/F)
    ct_branch_cd = make_rect_segment(
        "IfcCableCarrierSegment", "CABLELADDERSEGMENT", "CT-1",
        "CT-BRANCH-CD", "Telecom", "UnderFloor", "X",
        0.0, 17600.0, 9900.0, 9900.0, CT_Z0, CT_H, CT_W, sys_ct,
    )
    ct_trunk_s = make_rect_segment(
        "IfcCableCarrierSegment", "CABLELADDERSEGMENT", "CT-1",
        "CT-TRUNK-S", "Telecom", "UnderFloor", "Y",
        CT_X_TRUNK, CT_X_TRUNK, 4500.0 - CT_W / 2.0, 9900.0 - CT_W / 2.0 - GAP_MM, CT_Z0, CT_H, CT_W, sys_ct,
    )
    ct_trunk_n = make_rect_segment(
        "IfcCableCarrierSegment", "CABLELADDERSEGMENT", "CT-1",
        "CT-TRUNK-N", "Telecom", "UnderFloor", "Y",
        CT_X_TRUNK, CT_X_TRUNK, 9900.0 + CT_W / 2.0 + GAP_MM, 15300.0 + CT_W / 2.0, CT_Z0, CT_H, CT_W, sys_ct,
    )
    connect_elements(model, owner_history, ct_branch_cd, ct_trunk_s, "CT-1 CD-to-SouthTrunk")
    connect_elements(model, owner_history, ct_branch_cd, ct_trunk_n, "CT-1 CD-to-NorthTrunk")

    ct_x_branch_start = CT_X_TRUNK + CT_W / 2.0 + GAP_MM
    ct_branch_ab = make_rect_segment(
        "IfcCableCarrierSegment", "CABLELADDERSEGMENT", "CT-1",
        "CT-BRANCH-AB", "Telecom", "UnderFloor", "X",
        ct_x_branch_start, 17400.0, 4500.0, 4500.0, CT_Z0, CT_H, CT_W, sys_ct,
    )
    ct_branch_ef = make_rect_segment(
        "IfcCableCarrierSegment", "CABLELADDERSEGMENT", "CT-1",
        "CT-BRANCH-EF", "Telecom", "UnderFloor", "X",
        ct_x_branch_start, 18100.0, 15300.0, 15300.0, CT_Z0, CT_H, CT_W, sys_ct,
    )
    connect_elements(model, owner_history, ct_trunk_s, ct_branch_ab, "CT-1 SouthTrunk-to-AB")
    connect_elements(model, owner_history, ct_trunk_n, ct_branch_ef, "CT-1 NorthTrunk-to-EF")

    # 8b. BW-1 Power Busway (128 x 147, overhead lower tier z = 2610..2757)
    bw_branch_cd = make_rect_segment(
        "IfcCableSegment", "BUSBARSEGMENT", "BW-1",
        "BW-BRANCH-CD", "Power", "Overhead", "X",
        0.0, 17600.0, 9900.0, 9900.0, BW_Z0, BW_H, BW_W, sys_bw,
    )
    bw_trunk_s = make_rect_segment(
        "IfcCableSegment", "BUSBARSEGMENT", "BW-1",
        "BW-TRUNK-S", "Power", "Overhead", "Y",
        BW_X_TRUNK, BW_X_TRUNK, 4500.0 - BW_W / 2.0, 9900.0 - BW_W / 2.0 - GAP_MM, BW_Z0, BW_H, BW_W, sys_bw,
    )
    bw_trunk_n = make_rect_segment(
        "IfcCableSegment", "BUSBARSEGMENT", "BW-1",
        "BW-TRUNK-N", "Power", "Overhead", "Y",
        BW_X_TRUNK, BW_X_TRUNK, 9900.0 + BW_W / 2.0 + GAP_MM, 15300.0 + BW_W / 2.0, BW_Z0, BW_H, BW_W, sys_bw,
    )
    connect_elements(model, owner_history, bw_branch_cd, bw_trunk_s, "BW-1 CD-to-SouthTrunk")
    connect_elements(model, owner_history, bw_branch_cd, bw_trunk_n, "BW-1 CD-to-NorthTrunk")

    bw_x_branch_start = BW_X_TRUNK + BW_W / 2.0 + GAP_MM
    bw_branch_ab = make_rect_segment(
        "IfcCableSegment", "BUSBARSEGMENT", "BW-1",
        "BW-BRANCH-AB", "Power", "Overhead", "X",
        bw_x_branch_start, 17400.0, 4500.0, 4500.0, BW_Z0, BW_H, BW_W, sys_bw,
    )
    bw_branch_ef = make_rect_segment(
        "IfcCableSegment", "BUSBARSEGMENT", "BW-1",
        "BW-BRANCH-EF", "Power", "Overhead", "X",
        bw_x_branch_start, 18100.0, 15300.0, 15300.0, BW_Z0, BW_H, BW_W, sys_bw,
    )
    connect_elements(model, owner_history, bw_trunk_s, bw_branch_ab, "BW-1 SouthTrunk-to-AB")
    connect_elements(model, owner_history, bw_trunk_n, bw_branch_ef, "BW-1 NorthTrunk-to-EF")

    # 8c. CHW-1 Chilled Water Pipe (OD 168.3 over insulation, overhead upper tier z = 2930..3098.3)
    def make_pipe_segment(tag, axis, p0, p1):
        seg_len = math.sqrt(sum((b - a) ** 2 for a, b in zip(p0, p1)))
        el = add_cylinder_element(
            model, body_ctx, storey,
            ifc_class="IfcPipeSegment", predefined_type="RIGIDSEGMENT", object_type="CHW-1",
            name=tag, p0_mm=p0, p1_mm=p1, radius_mm=CHW_R,
            pset_name="Pset_DCM_Route",
            pset_props={
                "Tag": "CHW-1",
                "SegmentId": tag,
                "Service": "ChilledWater",
                "Zone": "Overhead",
                "Axis": axis,
                "CenterlineElevationMm": CHW_ZC,
                "BottomElevationMm": CHW_ZC - CHW_R,
                "TopElevationMm": CHW_ZC + CHW_R,
                "BareODMm": CHW_BARE_OD,
                "InsulationMm": CHW_INSUL_MIN,
                "JacketODMm": CHW_JACKET_OD,
                "LengthMm": seg_len,
            },
        )
        ifcopenshell.api.system.assign_system(model, products=[el], system=sys_chw)
        return el

    chw_branch_cd = make_pipe_segment(
        "CHW-BRANCH-CD", "X",
        (0.0, 9900.0, CHW_ZC),
        (17600.0, 9900.0, CHW_ZC),
    )
    chw_trunk_s = make_pipe_segment(
        "CHW-TRUNK-S", "Y",
        (CHW_X_TRUNK, 2700.0, CHW_ZC),
        (CHW_X_TRUNK, 9900.0 - CHW_R - GAP_MM, CHW_ZC),
    )
    chw_trunk_n = make_pipe_segment(
        "CHW-TRUNK-N", "Y",
        (CHW_X_TRUNK, 9900.0 + CHW_R + GAP_MM, CHW_ZC),
        (CHW_X_TRUNK, 15300.0 + CHW_R, CHW_ZC),
    )
    connect_elements(model, owner_history, chw_branch_cd, chw_trunk_s, "CHW-1 CD-to-SouthTrunk")
    connect_elements(model, owner_history, chw_branch_cd, chw_trunk_n, "CHW-1 CD-to-NorthTrunk")

    chw_x_branch_start = CHW_X_TRUNK + CHW_R + GAP_MM
    chw_branch_ab = make_pipe_segment(
        "CHW-BRANCH-AB", "X",
        (chw_x_branch_start, 4500.0, CHW_ZC),
        (17400.0, 4500.0, CHW_ZC),
    )
    chw_branch_ef = make_pipe_segment(
        "CHW-BRANCH-EF", "X",
        (chw_x_branch_start, 15300.0, CHW_ZC),
        (18100.0, 15300.0, CHW_ZC),
    )
    chw_stub_crah02 = make_pipe_segment(
        "CHW-STUB-CRAH02", "Y",
        (9600.0, 2700.0, CHW_ZC),
        (9600.0, 4500.0 - CHW_R - GAP_MM, CHW_ZC),
    )
    chw_stub_crah03 = make_pipe_segment(
        "CHW-STUB-CRAH03", "Y",
        (17400.0, 2000.0 - CHW_R, CHW_ZC),
        (17400.0, 4500.0 - CHW_R - GAP_MM, CHW_ZC),
    )
    chw_spur_crah04 = make_pipe_segment(
        "CHW-SPUR-CRAH04", "X",
        (17400.0 + CHW_R + GAP_MM, 2000.0, CHW_ZC),
        (24200.0, 2000.0, CHW_ZC),
    )
    connect_elements(model, owner_history, chw_trunk_s, chw_branch_ab, "CHW-1 SouthTrunk-to-AB")
    connect_elements(model, owner_history, chw_trunk_n, chw_branch_ef, "CHW-1 NorthTrunk-to-EF")
    connect_elements(model, owner_history, chw_branch_ab, chw_stub_crah02, "CHW-1 AB-to-CRAH02")
    connect_elements(model, owner_history, chw_branch_ab, chw_stub_crah03, "CHW-1 AB-to-CRAH03")
    connect_elements(model, owner_history, chw_stub_crah03, chw_spur_crah04, "CHW-1 CRAH03-to-CRAH04")

    # Sort SET attributes for byte-for-byte deterministic STEP output
    for ua in model.by_type("IfcUnitAssignment"):
        ua.Units = sorted(ua.Units, key=lambda x: x.id())
    for rel in model.by_type("IfcRelContainedInSpatialStructure"):
        rel.RelatedElements = sorted(rel.RelatedElements, key=lambda x: x.id())
    for rel in model.by_type("IfcRelAssignsToGroup"):
        rel.RelatedObjects = sorted(rel.RelatedObjects, key=lambda x: x.id())

    return model


def main():
    out_dir = os.path.dirname(os.path.abspath(OUT_PATH))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    model = build_model()
    model.write(OUT_PATH)


if __name__ == "__main__":
    main()
