import bpy
import sys
import json
import os
import tempfile
from typing import Any, Final


FILE_EXT: Final[dict[str, str]] = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "BMP": ".bmp",
    "TARGA": ".tga",
    "TIFF": ".tif",
}


def linear_to_srgb(c: float) -> float:
    return c * 12.92 if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def remove_aux_collection() -> None:
    aux = bpy.data.collections.get("glTF_not_exported")
    if aux is None:
        return
    for obj in list(aux.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.collections.remove(aux)


def flatten_empty_armature_parents() -> None:
    for obj in list(bpy.data.objects):
        if obj.type != "EMPTY":
            continue
        if not any(child.type == "ARMATURE" for child in obj.children):
            continue
        for child in list(obj.children):
            world = child.matrix_world.copy()
            child.parent = obj.parent
            child.matrix_world = world
        bpy.data.objects.remove(obj, do_unlink=True)


def flatten_all_empty_parents() -> None:
    """Apply parent transform to children and remove empty parents that have no animation/armature purpose."""
    for obj in list(bpy.data.objects):
        if obj.type != "EMPTY":
            continue
        if not obj.children:
            continue
        # Keep empties that have armature children (handled by flatten_empty_armature_parents)
        if any(child.type == "ARMATURE" for child in obj.children):
            continue
        # Keep empties with custom properties or constraints (likely rig-related)
        if obj.constraints or obj.keys():
            continue
        for child in list(obj.children):
            world = child.matrix_world.copy()
            child.parent = obj.parent
            child.matrix_world = world
        bpy.data.objects.remove(obj, do_unlink=True)


def remove_cage_and_dummy_objects() -> None:
    for obj in list(bpy.data.objects):
        if obj.name == "__cage__":
            bpy.data.objects.remove(obj, do_unlink=True)
            continue
        if obj.type == "EMPTY" and not obj.children:
            bpy.data.objects.remove(obj, do_unlink=True)


def unwrap_multiply_factor(node: bpy.types.Node, base: bpy.types.NodeSocket) -> None:
    src = base.links[0].from_node
    if src.type not in ("MIX", "MIX_RGB") or src.blend_type != "MULTIPLY":
        return
    texture = None
    factor = None
    for inp in src.inputs:
        if inp.type != "RGBA":
            continue
        if inp.links and inp.links[0].from_node.type == "TEX_IMAGE":
            texture = inp.links[0].from_node
        elif not inp.links:
            factor = inp.default_value
    if texture is None:
        return
    tree = node.id_data
    tree.links.new(texture.outputs["Color"], base)
    if factor is not None:
        base.default_value = (
            linear_to_srgb(factor[0]),
            linear_to_srgb(factor[1]),
            linear_to_srgb(factor[2]),
            factor[3],
        )


def strip_alpha(tree: bpy.types.NodeTree) -> None:
    """Убирает альфу из материала: FBX-экспортёр превращает её в
    TransparencyFactor и материал становится полупрозрачным («засвеченным»).
    Запечённые карты альфы не содержат — она там всегда 1.0."""
    for node in tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            alpha = node.inputs.get("Alpha")
            if alpha is not None:
                for link in list(alpha.links):
                    tree.links.remove(link)
                alpha.default_value = 1.0
    mat = tree.id_data
    if isinstance(mat, bpy.types.Material):
        mat.blend_method = "OPAQUE"


def find_orm_separate(sock: bpy.types.NodeSocket) -> bpy.types.Node | None:
    """Ищет Separate Color за сокетом, перепрыгивая через Math-множители,
    которые вставляет glTF-импортёр (metallicFactor / roughnessFactor)."""
    node: bpy.types.Node | None = sock.links[0].from_node
    seen: set[str] = set()
    while node is not None and node.name not in seen:
        seen.add(node.name)
        if node.type == "SEPARATE_COLOR":
            return node
        if node.type != "MATH":
            return None
        node = next((link.from_node for inp in node.inputs
                     for link in inp.links), None)
    return None


def replace_orm_with_maps(tree: bpy.types.NodeTree, bsdf: bpy.types.Node,
                          maps: dict[str, str]) -> None:
    """ORM (R=AO, G=rough, B=metal) → отдельные PNG для FBX.

    FBX не знает ORM и не умеет Separate Color: он ждёт картинку прямо в сокете.
    Поэтому roughness/metallic подключаем отдельными файлами, которые бейк уже
    сохранил. Без этого экспортёр молча теряет обе карты.
    """
    for sock_name, map_id in (("Roughness", "roughness"), ("Metallic", "metallic")):
        sock = bsdf.inputs.get(sock_name)
        if sock is None or not sock.links:
            continue
        if find_orm_separate(sock) is None:
            continue
        path = maps.get(map_id)
        if not path or not os.path.exists(path):
            continue
        image = bpy.data.images.load(path, check_existing=True)
        image.colorspace_settings.name = "Non-Color"
        tex = tree.nodes.new("ShaderNodeTexImage")
        tex.image = image
        tex.label = map_id
        tex.location = (-800, -300)
        tree.links.new(tex.outputs["Color"], sock)


def fix_materials(maps: dict[str, str]) -> None:
    for mat in bpy.data.materials:
        tree = mat.node_tree
        if tree is None:
            continue
        strip_alpha(tree)
        for node in tree.nodes:
            if node.type != "BSDF_PRINCIPLED":
                continue
            emit = node.inputs.get("Emission Strength")
            if emit is not None and not emit.links:
                emit.default_value = 0.0
            color = node.inputs.get("Emission Color")
            if color is not None and not color.links:
                color.default_value = (0.0, 0.0, 0.0, 1.0)
            replace_orm_with_maps(tree, node, maps)
            base = node.inputs.get("Base Color")
            if base is not None and base.links:
                unwrap_multiply_factor(node, base)


def flatten_alpha() -> None:
    """Убирает альфу из встроенных PNG: FBX-импортёр подключает Alpha от
    любой RGBA-карты, даже если в FBX альфа-текстуры нет вовсе."""
    import numpy as np

    for img in list(bpy.data.images):
        w, h = img.size
        if img.type != "IMAGE" or min(w, h) <= 0 or img.channels < 4:
            continue
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        flat = bpy.data.images.new(img.name + "_RGB", w, h, alpha=False)
        flat.colorspace_settings.name = img.colorspace_settings.name
        flat.file_format = "PNG"
        # buffer пикселей Blender всегда RGBA, даже у RGB-изображения
        rgba = np.empty((w * h, 4), dtype=np.float32)
        rgba[:, :3] = buf.reshape(-1, 4)[:, :3]
        rgba[:, 3] = 1.0
        flat.pixels.foreach_set(rgba.ravel())
        for mat in bpy.data.materials:
            if mat.node_tree is None:
                continue
            for node in mat.node_tree.nodes:
                if getattr(node, "image", None) == img:
                    node.image = flat
        bpy.data.images.remove(img, do_unlink=True)


def save_embedded_textures() -> None:
    for image in bpy.data.images:
        if os.path.splitext(image.filepath)[1] or not image.has_data:
            continue
        fmt = image.file_format if image.file_format in FILE_EXT else "PNG"
        name = os.path.splitext(os.path.basename(image.name))[0] or "texture"
        image.filepath_raw = os.path.join(tempfile.gettempdir(), name + FILE_EXT[fmt])
        image.file_format = fmt
        image.save()


def main(cfg: dict[str, Any]) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=cfg["in"])
    remove_aux_collection()
    remove_cage_and_dummy_objects()
    bpy.ops.object.select_all(action='DESELECT')
    for obj in bpy.data.objects:
        if obj.type == "MESH":
            obj.select_set(True)
    if bpy.context.selected_objects:
        try:
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
        except Exception:
            pass
    bpy.ops.object.select_all(action='DESELECT')
    fix_materials(cfg.get("maps") or {})
    flatten_alpha()
    save_embedded_textures()
    bpy.ops.export_scene.fbx(
        filepath=cfg["out"],
        use_selection=False,
        bake_anim=True,
        add_leaf_bones=False,
        path_mode="COPY",
        embed_textures=True,
    )
    print("FBX_OK " + cfg["out"])


if __name__ == "__main__":
    argv = sys.argv
    args = argv[argv.index("--") + 1:] if "--" in argv else []
    cfg = json.loads(args[0]) if args else {}
    main(cfg)
