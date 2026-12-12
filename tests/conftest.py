"""Models, presets and projects made up on the spot: the tests ship no slicer files."""

import json
import zipfile
from pathlib import Path

import pytest

from anycubic_3mf_mcp.install import Install
from anycubic_3mf_mcp.presets import PresetStore
from anycubic_3mf_mcp.project import Project

FACES = [
    (0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
    (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5),
]  # fmt: skip


def box(x, y, z):
    """Corners of a box centred on the origin."""
    return [(a * x, b * y, c * z) for c in (-0.5, 0.5) for b in (-0.5, 0.5) for a in (-0.5, 0.5)]


def write_box_stl(path: Path, x, y, z) -> Path:
    corners = box(x, y, z)
    lines = ["solid box"]
    for face in FACES:
        lines += ["facet normal 0 0 0", "outer loop"]
        lines += ["vertex {:g} {:g} {:g}".format(*corners[i]) for i in face]
        lines += ["endloop", "endfacet"]
    path.write_text("\n".join([*lines, "endsolid box", ""]))
    return path


PRINTER = {
    "type": "machine", "name": "Printer A 0.4", "inherits": "", "instantiation": "true",
    "printer_model": "Printer A", "printable_area": ["0x0", "200x0", "200x200", "0x200"],
    "printable_height": "200", "machine_max_speed_x": ["500", "200"], "nozzle_diameter": ["0.4"], "nozzle_type": "hardened_steel",
    "default_print_profile": "Normal @A", "default_filament_profile": ["PLA @A"],
}  # fmt: skip
PROCESS = {
    "type": "process", "name": "Normal @A", "inherits": "", "instantiation": "true",
    "compatible_printers": ["Printer A 0.4"], "layer_height": "0.2", "wall_loops": "2",
    "sparse_infill_density": "15%", "sparse_infill_pattern": "grid", "enable_support": "0",
    "support_type": "tree(auto)", "post_process": [],
}  # fmt: skip
FILAMENT = {
    "type": "filament", "name": "PLA @A", "inherits": "", "instantiation": "true",
    "compatible_printers": ["Printer A 0.4"], "filament_type": ["PLA"], "nozzle_temperature": ["205"],
    "nozzle_temperature_initial_layer": ["230"],
    "nozzle_temperature_HS": ["205"], "nozzle_temperature_BRASS": ["220"],
}  # fmt: skip


def write_presets(root: Path) -> Install:
    system, user = root / "profiles/Vendor", root / "data/user/42"
    presets = [
        (system / "machine", PRINTER),
        (system / "machine", PRINTER | {
            "name": "Printer B 0.4", "printer_model": "Printer B", "printable_height": "300", "nozzle_type": "brass",
            "printable_area": ["0x0", "300x0", "300x300", "0x300"],
            "default_print_profile": "Normal @B", "default_filament_profile": ["PLA @B"],
        }),
        (system / "process", PROCESS),
        (system / "process", PROCESS | {"name": "Fine @A", "layer_height": "0.12", "sparse_infill_pattern": "gyroid"}),
        (system / "process", PROCESS | {"name": "Normal @B", "compatible_printers": ["Printer B 0.4"]}),
        (system / "filament", FILAMENT),
        (system / "filament", FILAMENT | {"name": "PETG @A", "filament_type": ["PETG"], "nozzle_temperature": ["240"],
                                          "nozzle_temperature_HS": ["245"], "nozzle_temperature_BRASS": ["240"]}),
        (system / "filament", FILAMENT | {"name": "PLA @B", "compatible_printers": ["Printer B 0.4"]}),
        (system / "filament", {k: v for k, v in FILAMENT.items() if "_HS" not in k and "_BRASS" not in k}
         | {"name": "Plain PLA @A", "nozzle_temperature": ["199"]}),
        (user / "process", {"name": "My walls", "from": "User", "inherits": "Normal @A", "wall_loops": "4"}),
        (user / "filament", {"name": "Warm PLA", "from": "User", "inherits": "PLA @A", "nozzle_temperature": ["230"]}),
    ]  # fmt: skip
    for folder, preset in presets:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{preset['name']}.json").write_text(json.dumps(preset))
    conf = {
        "app": {"preset_folder": "42"},
        "presets": {"machine": "Printer A 0.4"},
        "cloud": {"token": "SECRET"},
    }
    (root / "data/AnycubicSlicerNext.conf").write_text(json.dumps(conf))
    return Install(root / "no-such-binary", root / "profiles", root / "data")


def write_project(path: Path, boxes=((30, 20, 10), (10, 10, 40)), plates=1, **config) -> Path:
    """A project in the slicer's layout, one box per object, every object in the middle of a plate."""
    step = 200 * 1.2
    resources, items, settings, placed, members = [], [], [], [[] for _ in range(plates)], {}
    for n, size in enumerate(boxes):
        mesh_id, object_id, plate = 2 * n + 1, 2 * n + 2, n % plates
        vertices = "\n".join('<vertex x="{:g}" y="{:g}" z="{:g}"/>'.format(*v) for v in box(*size))
        triangles = "\n".join('<triangle v1="{}" v2="{}" v3="{}"/>'.format(*f) for f in FACES)
        members[f"3D/Objects/box_{n}.model"] = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
            f'<resources>\n<object id="{mesh_id}" type="model">\n<mesh>\n<vertices>\n{vertices}\n</vertices>\n'
            f"<triangles>\n{triangles}\n</triangles>\n</mesh>\n</object>\n</resources>\n<build/>\n</model>\n"
        )
        resources.append(
            f'<object id="{object_id}" p:UUID="0000000{n}-61cb-4c03-9d28-80fed5dfa1dc" type="model"><components>'
            f'<component p:path="/3D/Objects/box_{n}.model" objectid="{mesh_id}" '
            'transform="1 0 0 0 1 0 0 0 1 0 0 0"/></components></object>'
        )
        items.append(
            f'<item objectid="{object_id}" transform="1 0 0 0 1 0 0 0 1 {100 + plate * step:g} 100 {size[2] / 2:g}"'
            ' printable="1"/>'
        )
        settings.append(
            f'<object id="{object_id}"><metadata key="name" value="box {n}"/><metadata key="extruder" value="1"/>'
            f'<part id="{mesh_id}" subtype="normal_part"><metadata key="name" value="box {n}"/></part></object>'
        )
        placed[plate].append(
            f'<model_instance><metadata key="object_id" value="{object_id}"/><metadata key="instance_id" value="0"/>'
            f'<metadata key="identify_id" value="{100 + n}"/></model_instance>'
        )
    members["3D/3dmodel.model"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">'
        f"<resources>{''.join(resources)}</resources><build>{''.join(items)}</build></model>"
    )
    members["3D/_rels/3dmodel.model.rels"] = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Target="/3D/Objects/box_{n}.model" Id="rel-{n}" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            for n in range(len(boxes))
        )
        + "</Relationships>"
    )
    members["Metadata/model_settings.config"] = (
        f"<config>{''.join(settings)}"
        + "".join(
            f'<plate><metadata key="plater_id" value="{i + 1}"/><metadata key="plater_name" value=""/>'
            f"{''.join(entries)}</plate>"
            for i, entries in enumerate(placed)
        )
        + "<assemble/></config>"
    )
    skip = ("type", "name", "inherits", "instantiation", "compatible_printers", "default_print_profile",
            "default_filament_profile")  # fmt: skip
    merged = {k: v for preset in (PRINTER, PROCESS, FILAMENT) for k, v in preset.items() if k not in skip}
    merged |= {
        "name": "project_settings", "from": "project", "version": "2.0.0.3",
        "printer_settings_id": "Printer A 0.4", "print_settings_id": "Normal @A",
        "filament_settings_id": ["PLA @A"], "different_settings_to_system": ["", "", ""],
        "curr_bed_type": "Textured PEI Plate", "filament_colour": ["#FFFFFF"],
    }  # fmt: skip
    members["Metadata/project_settings.config"] = json.dumps(merged | config)
    members["Metadata/plate_1.gcode"] = "; from an earlier slice\n"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in members.items():
            z.writestr(name, text)
    return path


@pytest.fixture
def install(tmp_path):
    return write_presets(tmp_path / "slicer")


@pytest.fixture
def store(install):
    return PresetStore(install)


@pytest.fixture
def open_project(tmp_path, store):
    def make(**options) -> Project:
        folder = tmp_path / f"work{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        return Project(write_project(folder / "source.3mf", **options), folder, store)

    return make
