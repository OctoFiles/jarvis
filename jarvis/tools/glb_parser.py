"""GLB -> einfache Geometrie-JSON fuer den 3D-Viewer (ohne GLTFLoader)."""
from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_CT = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2),
       5125: ("I", 4), 5126: ("f", 4)}
_NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
       "MAT4": 16}


def _vec3(value, default: Tuple[float, float, float]) -> List[float]:
    try:
        out = [float(x) for x in value][:3]
    except (TypeError, ValueError):
        return [float(d) for d in default]
    while len(out) < 3:
        out.append(float(default[len(out)]))
    return out


def _list_at(container: dict, key: str, idx) -> Optional[dict]:
    items = container.get(key)
    if not isinstance(items, list):
        return None
    if not isinstance(idx, int) or idx < 0 or idx >= len(items):
        return None
    item = items[idx]
    return item if isinstance(item, dict) else None


def _read_accessor(gltf: dict, idx: int, binchunk: bytes) -> List[float]:
    acc = _list_at(gltf, "accessors", idx)
    if acc is None:
        return []
    bv = _list_at(gltf, "bufferViews", acc.get("bufferView"))
    if bv is None:
        return []
    fmt_size = _CT.get(acc.get("componentType"))
    if fmt_size is None:
        return []
    fmt, size = fmt_size
    ncomp = _NC.get(acc.get("type"))
    if not ncomp:
        return []
    count = acc.get("count")
    if not isinstance(count, int) or count < 0:
        return []
    try:
        off = int(bv.get("byteOffset", 0) or 0) + int(acc.get("byteOffset", 0) or 0)
        stride = int(bv.get("byteStride") or 0) or (size * ncomp)
    except (TypeError, ValueError):
        return []
    if off < 0 or stride <= 0:
        return []
    out: List[float] = []
    try:
        for i in range(count):
            base = off + i * stride
            if base < 0 or base + size * ncomp > len(binchunk):
                break
            vals = struct.unpack_from("<" + fmt * ncomp, binchunk, base)
            out.extend(vals)
    except struct.error:
        return out
    return out


def parse_glb(path: str) -> Tuple[Dict, bytes]:
    data = Path(path).read_bytes()
    if len(data) < 12:
        raise ValueError("keine glb-Datei")
    magic, ver, _total = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise ValueError("keine glb-Datei")
    off = 12
    gltf: dict = {}
    binchunk = b""
    while off + 8 <= len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        start = off + 8
        end = start + clen
        if clen < 0 or end > len(data):
            break
        if ctype == 0x4E4F534A:  # 'JSON'
            gltf = json.loads(data[start:end].decode("utf-8"))
        elif ctype == 0x004E4942:  # 'BIN'
            binchunk = data[start:end]
        off = end + (clen % 4)
    if not isinstance(gltf, dict):
        raise ValueError("keine glb-Datei")
    return gltf, binchunk


def extract_meshes(path: str, out_dir: str = "") -> Dict:
    """Liefert {'meshes': [{name,pos,norm,uv,idx,color,tex}], 'animations': n}.

    Eingebettete Texturbilder (PNG/JPG) werden nach ``out_dir`` geschrieben.
    """
    gltf, binchunk = parse_glb(path)

    # ---- Texturen extrahieren -------------------------------------------
    tex_urls: Dict[int, str] = {}
    if out_dir:
        outp = Path(out_dir)
        outp.mkdir(parents=True, exist_ok=True)
        ext_map = {"image/png": ".png", "image/jpeg": ".jpg",
                   "image/webp": ".webp"}
        for ii, img in enumerate(gltf.get("images", [])):
            if not isinstance(img, dict):
                continue
            bv = img.get("bufferView")
            if bv is None:
                continue
            view = _list_at(gltf, "bufferViews", bv)
            if view is None:
                continue
            try:
                off = int(view.get("byteOffset", 0) or 0)
                ln = int(view.get("byteLength", 0) or 0)
            except (TypeError, ValueError):
                continue
            if off < 0 or ln <= 0:
                continue
            blob = binchunk[off:off + ln]
            ext = ext_map.get(img.get("mimeType", ""), ".png")
            fname = f"tex_{ii}{ext}"
            try:
                (outp / fname).write_bytes(blob)
                tex_urls[ii] = f"/models/{fname}"
            except Exception:
                continue

    def mat_info(mi):
        color = [0.75, 0.78, 0.85]
        tex = ""
        mat = _list_at(gltf, "materials", mi)
        if mat is not None:
            pbr = mat.get("pbrMetallicRoughness")
            pbr = pbr if isinstance(pbr, dict) else {}
            color = _vec3(pbr.get("baseColorFactor", color), (0.75, 0.78, 0.85))
            bct = pbr.get("baseColorTexture")
            if isinstance(bct, dict):
                tex_entry = _list_at(gltf, "textures", bct.get("index"))
                if tex_entry is not None:
                    src = tex_entry.get("source")
                    if src is not None:
                        tex = tex_urls.get(src, "")
        return color, tex

    meshes_out: List[dict] = []

    def walk(node_idx: int, parent: Tuple[List[float], List[float], float]):
        node = _list_at(gltf, "nodes", node_idx)
        if node is None:
            return
        t = _vec3(node.get("translation", [0, 0, 0]), (0.0, 0.0, 0.0))
        s = _vec3(node.get("scale", [1, 1, 1]), (1.0, 1.0, 1.0))
        if "matrix" in node:
            m = node["matrix"]
            try:
                t = [float(m[12]), float(m[13]), float(m[14])]
            except (TypeError, ValueError, IndexError):
                t = [0.0, 0.0, 0.0]
        pt, pr, ps = parent
        wt = [pt[i] + t[i] * ps for i in range(3)]
        ws = ps * (s[0] + s[1] + s[2]) / 3.0
        if "mesh" in node:
            mesh = _list_at(gltf, "meshes", node.get("mesh"))
            prims = mesh.get("primitives") if mesh else None
            if isinstance(prims, list):
                for prim in prims:
                    if not isinstance(prim, dict):
                        continue
                    attrs = prim.get("attributes")
                    if not isinstance(attrs, dict):
                        continue
                    pos_acc = attrs.get("POSITION")
                    if pos_acc is None:
                        continue
                    pos = _read_accessor(gltf, pos_acc, binchunk)
                    norm_acc = attrs.get("NORMAL")
                    norm = _read_accessor(gltf, norm_acc, binchunk) if norm_acc is not None else []
                    uv_acc = attrs.get("TEXCOORD_0")
                    uv = _read_accessor(gltf, uv_acc, binchunk) if uv_acc is not None else []
                    idx_acc = prim.get("indices")
                    indices = ([int(v) for v in _read_accessor(gltf, idx_acc, binchunk)]
                               if idx_acc is not None else [])
                    color, tex = mat_info(prim.get("material"))
                    meshes_out.append({
                        "name": node.get("name") or mesh.get("name") or f"teil_{len(meshes_out)}",
                        "pos": pos, "norm": norm, "uv": uv, "idx": indices,
                        "color": color, "tex": tex,
                        "offset": wt, "uniform_scale": ws,
                    })
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, int):
                    walk(child, (wt, pr, ws))

    scenes = gltf.get("scenes")
    scene_nodes: List[int] = []
    if isinstance(scenes, list) and scenes:
        scene_idx = gltf.get("scene", 0)
        if not isinstance(scene_idx, int) or not (0 <= scene_idx < len(scenes)):
            scene_idx = 0
        scene = scenes[scene_idx]
        if isinstance(scene, dict):
            nodes = scene.get("nodes")
            if isinstance(nodes, list):
                scene_nodes = [n for n in nodes if isinstance(n, int)]
    for n in scene_nodes:
        walk(n, ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0], 1.0))

    anims = gltf.get("animations")
    return {
        "meshes": meshes_out,
        "animations": len(anims) if isinstance(anims, list) else 0,
        "source": Path(path).name,
    }
