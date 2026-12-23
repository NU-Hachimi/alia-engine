"""`alia assets`: build a project's assets/ from its pipeline/ sources (docs/import.md). Runs in the runtime image
(alia.py copies it and alia_import.py into build/tools/ and starts it there); pure Python, so a test can call
main() directly.

    alia assets            build what changed (assets/.alia-assets.json remembers what each output was made from)
    alia assets --force    build everything again
    alia assets --check    build in memory and compare: fails when a committed output is stale (CI)
    alia assets --strict   also fail when something is over budget ([assets.budget]; reported with --check)

alia.toml:

    [assets]
    build = "pipeline/build.py:build"         # optional: the game's own builder, build(ctx), after the packs
    plugins = ["tomo"]                        # optional: plugins whose assets this project makes (their plugin.toml
                                              # [pipeline] build; ctx.out = <plugin>/<package>/assets)

    [[assets.pack]]
    out = "assets/props.apak"
    glb = ["pipeline/models/*.glb"]           # each: alia_import.import_glb, prefix = the file's name
    png = ["pipeline/textures/*.png"]         # each: alia_import.add_png, name = the file's name
    atlas = { ui = ["pipeline/ui/*.png"] }    # each: alia_import.add_atlas, the files' names are the regions
    options = { colors = "palette", mipmaps = true }     # for every file of this pack; compress = "etc2": ETC2;
                                                         # max_size = 512: textures scaled down to fit
    [assets.pack.files."pipeline/textures/floor.png"]   # for one file
    wrap = "repeat"

    [assets.budget]                           # the defaults
    triangles = 3000                          # per mesh
    vertices = 60000                          # per mesh (65535 is the format's limit)
    texture_side = 1024                       # per texture, either side
    pack_texture_mb = 64                      # texture memory (RGBA8 or ETC2, with mips) of one pack
    texture_mb = 64                           # ... of all the packs together
"""

import argparse
import glob
import hashlib
import importlib.util
import json
import os
import struct
import sys
import tomllib

import alia_import
import alia_pack

VERSION = 1
STAMP = ".alia-assets.json"
GLB_OPTIONS = {"prefix", "merge", "colors", "shading", "scale", "filter", "mipmaps", "palette", "compress", "rig",
               "max_size"}
PNG_OPTIONS = {"name", "filter", "wrap", "mipmaps", "compress", "max_size"}
ATLAS_OPTIONS = {"filter", "mipmaps", "padding", "compress"}  # from the pack's options (and files.<atlas name>)
PACK_KEYS = {"out", "glb", "png", "atlas", "options", "files"}
ASSETS_KEYS = {"build", "plugins", "pack", "options", "budget"}
BUDGET = {"triangles": 3000, "vertices": 60000, "texture_side": 1024, "pack_texture_mb": 64, "texture_mb": 64}


class Fail(Exception):
    pass


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path):
    with open(path, "rb") as f:
        return f.read()


class Context:
    """What a builder gets (build(ctx)): where things are, the importers, and incremental writes.

    ctx.root      the project            ctx.sources   its pipeline/         ctx.out   its assets/
    ctx.options   alia.toml [assets.options]
    (a plugin's builder: ctx.sources is <plugin>/pipeline, ctx.out <plugin>/<package>/assets, ctx.options its
    plugin.toml [pipeline.options], ctx.plugin its directory; ctx.root is still the project)
    ctx.writer()  a new alia_pack.PackWriter; ctx.write_pack("x.apak", writer) writes it under ctx.out
    ctx.write("parts.json", data)          any other file under ctx.out (bytes or str)
    ctx.stale(inputs, outputs)             True when an output must be made again: missing, or its inputs (paths,
                                           relative to the project) changed since it was written; always True with
                                           --force and --check
    ctx.import_glb, ctx.add_png, ctx.add_atlas, ctx.read_png, ctx.read_glb      alia_import's functions
    ctx.warn(text)
    ctx.check     True under --check: writes are compared, not made (write only through ctx.write / write_pack)
    """

    import_glb = staticmethod(alia_import.import_glb)
    add_png = staticmethod(alia_import.add_png)
    add_atlas = staticmethod(alia_import.add_atlas)
    read_png = staticmethod(alia_import.read_png)
    read_glb = staticmethod(alia_import.read_glb)

    def __init__(self, builder, out=None, sources=None, options=None, builder_hash="", plugin=None):
        self._b = builder
        self.root, self.out = builder.root, out or builder.out
        self.sources = sources or os.path.join(builder.root, "pipeline")
        self.options = builder.config.get("options", {}) if options is None else options
        self.plugin = plugin
        self.check = builder.check
        self._pending = {}  # output (relative to the project) -> the key stale() computed for it
        self._extra = builder_hash + json.dumps(self.options, sort_keys=True)  # options changed: stale

    @staticmethod
    def writer():
        return alia_pack.PackWriter()

    def warn(self, text):
        self._b.warnings.append(text)

    def stale(self, inputs, outputs):
        key = self._b.key(list(inputs), extra=self._extra)
        any_stale = self._b.force or self._b.check
        for o in outputs:
            rel = self._b.rel(os.path.join(self.out, o))
            self._pending[rel] = key
            if not self._b.fresh(rel, key):
                any_stale = True
        return any_stale

    def write(self, relpath, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        rel = self._b.rel(os.path.join(self.out, relpath))
        self._b.output(rel, bytes(data), self._pending.get(rel))

    def write_pack(self, relpath, writer):
        self.write(relpath, writer.bytes())


class Builder:
    def __init__(self, root, check=False, force=False, out=None):
        self.root = os.path.abspath(root)
        with open(os.path.join(self.root, "alia.toml"), "rb") as f:
            doc = tomllib.load(f)
        self.config = doc.get("assets", {})
        unknown = set(self.config) - ASSETS_KEYS
        if unknown:
            raise Fail(f"[assets]: unknown keys {sorted(unknown)} ({', '.join(sorted(ASSETS_KEYS))})")
        bad = set(self.config.get("budget", {})) - set(BUDGET)
        if bad:
            raise Fail(f"[assets.budget]: unknown keys {sorted(bad)} ({', '.join(BUDGET)})")
        self.budget = {**BUDGET, **self.config.get("budget", {})}
        game = doc.get("game", {})
        self.out = os.path.join(self.root, out or game.get("assets", "assets"))
        self.check, self.force = check, force
        self.warnings, self.stale_outputs, self.report = [], [], []
        self.made = {}           # output (relative to the project) -> its bytes, this run (--check doesn't write)
        self.out_dirs = [self.out]  # where packs are looked for when counting the budget
        self.over = []           # what is over budget
        stamp = os.path.join(self.out, STAMP)
        try:
            self.stamp = json.loads(_read(stamp)).get("outputs", {}) if os.path.exists(stamp) else {}
        except (ValueError, OSError):
            self.stamp = {}

    # -- paths and stamps ---------------------------------------------------------------------------------------
    def rel(self, path):
        rel = os.path.relpath(os.path.abspath(path), self.root).replace(os.sep, "/")
        if rel.startswith("../"):
            raise Fail(f"{path}: outside the project")
        return rel

    def key(self, inputs, spec=None, extra=""):
        h = hashlib.sha256(json.dumps([VERSION, alia_import.VERSION, alia_pack.VERSION, spec, extra],
                                      sort_keys=True).encode())
        for path in sorted(set(inputs)):
            full = os.path.join(self.root, path)
            h.update(path.encode() + b"\0" + (_sha(_read(full)).encode() if os.path.isfile(full) else b"missing"))
        return h.hexdigest()

    def fresh(self, rel, key):
        s = self.stamp.get(rel)
        full = os.path.join(self.root, rel)
        return bool(s and key and s.get("key") == key and os.path.isfile(full) and _sha(_read(full)) == s.get("sha256"))

    def output(self, rel, data, key):
        """An output made: compared (--check) or written (only when its bytes changed), and stamped."""
        full = os.path.join(self.root, rel)
        old = _read(full) if os.path.isfile(full) else None
        self.made[rel] = data
        if self.check:
            if old != data:
                self.stale_outputs.append(rel)
            return
        if old != data:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
            self.report.append(f"built {rel} ({len(data) // 1024} KB)")
        else:
            self.report.append(f"same  {rel}")
        self.stamp[rel] = {"key": key, "sha256": _sha(data)}

    # -- packs -------------------------------------------------------------------------------------------------
    def files(self, patterns, what, out):
        found = []
        for p in ([patterns] if isinstance(patterns, str) else patterns):
            hits = sorted(glob.glob(os.path.join(self.root, p), recursive=True))
            if not hits:
                self.warnings.append(f"{out}: {what} {p!r} matches nothing")
            found += [self.rel(h) for h in hits if os.path.isfile(h)]
        return found

    @staticmethod
    def gltf_inputs(path):
        """A .gltf's own files (its .bin and images), so editing them rebuilds."""
        if not path.endswith(".gltf"):
            return []
        try:
            doc = json.loads(_read(path))
        except (OSError, ValueError):
            return []
        base = os.path.dirname(path)
        return [os.path.join(base, x["uri"].replace("%20", " ")) for x in doc.get("buffers", []) + doc.get("images", [])
                if "uri" in x and not x["uri"].startswith("data:")]

    def pack(self, spec):
        unknown = set(spec) - PACK_KEYS
        if unknown or "out" not in spec:
            raise Fail(f"[[assets.pack]]: needs out = \"assets/....apak\"; unknown keys {sorted(unknown)}")
        out = self.rel(os.path.join(self.root, spec["out"]))
        options, per_file = spec.get("options", {}), spec.get("files", {})
        known = GLB_OPTIONS | PNG_OPTIONS | ATLAS_OPTIONS
        bad = set(options) - known
        for f, o in per_file.items():
            bad |= set(o) - known
        if bad:
            raise Fail(f"{out}: unknown options {sorted(bad)} (glb: {sorted(GLB_OPTIONS)}; png: {sorted(PNG_OPTIONS)}; "
                       f"atlas: {sorted(ATLAS_OPTIONS)})")
        glbs, pngs = self.files(spec.get("glb", []), "glb", out), self.files(spec.get("png", []), "png", out)
        atlases = spec.get("atlas", {})
        if not isinstance(atlases, dict):
            raise Fail(f"{out}: atlas = {{ name = [\"pipeline/....png\", ...] }}")
        atlas_files = {name: self.files(p, f"atlas {name}", out) for name, p in sorted(atlases.items())}
        inputs = glbs + pngs + [f for fs in atlas_files.values() for f in fs]
        inputs += [self.rel(x) for g in glbs for x in self.gltf_inputs(os.path.join(self.root, g))]
        key = self.key(inputs, spec)
        if not self.force and not self.check and self.fresh(out, key):
            self.report.append(f"ok    {out}")
            return
        w = alia_pack.PackWriter()
        try:
            for g in glbs:
                o = {k: v for k, v in {**options, **per_file.get(g, {})}.items() if k in GLB_OPTIONS}
                alia_import.import_glb(w, os.path.join(self.root, g), warnings=self.warnings, **o)
            for p in pngs:
                o = {k: v for k, v in {**options, **per_file.get(p, {})}.items() if k in PNG_OPTIONS}
                alia_import.add_png(w, os.path.join(self.root, p), **o)
            for name, files in atlas_files.items():
                regions = {}
                for f in files:
                    region = os.path.splitext(os.path.basename(f))[0]
                    if region in regions:
                        raise Fail(f"{out}: atlas {name}: two files are region {region!r} ({regions[region]}, {f})")
                    regions[region] = f
                if not regions:
                    continue
                o = {k: v for k, v in {**options, **per_file.get(name, {})}.items() if k in ATLAS_OPTIONS}
                alia_import.add_atlas(w, name, {r: os.path.join(self.root, f) for r, f in regions.items()}, **o)
            data = w.bytes()
        except (alia_import.AssetError, alia_pack.PackError, OSError) as err:
            raise Fail(f"{out}: {err}") from None
        self.output(out, data, key)

    # -- builders: the game's and its plugins' -----------------------------------------------------------------
    def run_builder(self, ref, base=None, where="[assets] build", **ctx):
        path, _, func = ref.partition(":")
        full = os.path.join(base or self.root, path)
        if not func or not os.path.isfile(full):
            raise Fail(f"{where} = {ref!r}: \"path/to/file.py:function\" in the {'plugin' if base else 'project'}")
        sys.path.insert(0, os.path.dirname(full))
        spec = importlib.util.spec_from_file_location(f"alia_assets_builder_{len(self.out_dirs)}", full)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(os.path.dirname(full))
        if not callable(getattr(module, func, None)):
            raise Fail(f"{self.rel(full)}: no function {func}")
        getattr(module, func)(Context(self, builder_hash=_sha(_read(full)), **ctx))

    def plugin_dir(self, name):
        """A plugin this project makes the assets of: its directory in the project (plugins/<name>, or a path)."""
        for d in (os.path.join(self.root, name), os.path.join(self.root, "plugins", name)):
            if os.path.isfile(os.path.join(d, "plugin.toml")):
                self.rel(d)  # inside the project
                return os.path.abspath(d)
        raise Fail(f"[assets] plugins: {name!r} is not a plugin in this project (plugins/{name}/plugin.toml)")

    def run_plugin(self, name):
        d = self.plugin_dir(name)
        with open(os.path.join(d, "plugin.toml"), "rb") as f:
            doc = tomllib.load(f)
        package, pipeline = doc.get("plugin", {}).get("package"), doc.get("pipeline", {})
        if not package or not pipeline.get("build"):
            raise Fail(f"{self.rel(d)}/plugin.toml: [assets] plugins lists it, so it needs [plugin] package and "
                       f"[pipeline] build = \"pipeline/x.py:build\" (docs/import.md §4)")
        out = os.path.join(d, package, "assets")
        self.out_dirs.append(out)
        self.run_builder(pipeline["build"], base=d, where=f"{self.rel(d)}/plugin.toml [pipeline] build", out=out,
                         sources=os.path.join(d, "pipeline"), options=pipeline.get("options", {}), plugin=d)

    def run(self):
        for spec in self.config.get("pack", []):
            self.pack(spec)
        if self.config.get("build"):
            self.run_builder(self.config["build"])
        plugins = self.config.get("plugins", [])
        if isinstance(plugins, str) or not all(isinstance(p, str) for p in plugins):
            raise Fail('[assets] plugins = ["name", ...]')
        for name in plugins:
            self.run_plugin(name)
        self.count_budget()
        if not self.check:
            stamp = os.path.join(self.out, STAMP)
            data = json.dumps({"version": VERSION, "outputs": dict(sorted(self.stamp.items()))}, indent=1, sort_keys=True) + "\n"
            if not os.path.isfile(stamp) or _read(stamp) != data.encode():
                os.makedirs(self.out, exist_ok=True)
                with open(stamp, "w") as f:
                    f.write(data)
        return self


    # -- budgets --------------------------------------------------------------------------------------------------
    def packs(self):
        """{relative path: bytes} of every .apak in assets/ (and the plugins' assets/ this project makes): what this
        run made (also under --check, which doesn't write) or else what is on disk."""
        found = {rel: data for rel, data in self.made.items() if rel.endswith(".apak")}
        for d in self.out_dirs:
            for path in sorted(glob.glob(os.path.join(d, "**", "*.apak"), recursive=True)):
                rel = self.rel(path)
                if rel not in found:
                    found[rel] = _read(path)
        return dict(sorted(found.items()))

    def count_budget(self):
        b, total, self.budget_lines = self.budget, 0, []
        mb = lambda n: f"{n / 2**20:.1f} MB"
        for rel, data in self.packs().items():
            try:
                stats = pack_stats(data)
            except (alia_pack.PackError, struct.error) as err:
                self.warnings.append(f"{rel}: not a pack the budget can read ({err})")
                continue
            tex = sum(t["gpu_bytes"] for t in stats["textures"])
            total += tex
            most = max(stats["meshes"], key=lambda m: m["triangles"], default=None)
            line = f"{rel}: {len(stats['meshes'])} meshes"
            if most:
                line += f" (most triangles: {most['name']} {most['triangles']})"
            line += f", {len(stats['textures'])} textures {mb(tex)}"
            if stats["rigs"]:
                line += f", {stats['rigs']} rigs"
            self.budget_lines.append(line)
            for m in stats["meshes"]:
                if m["triangles"] > b["triangles"]:
                    self.over.append(f"{rel}: mesh {m['name']}: {m['triangles']} triangles (budget {b['triangles']})")
                if m["vertices"] > b["vertices"]:
                    self.over.append(f"{rel}: mesh {m['name']}: {m['vertices']} vertices (budget {b['vertices']}; "
                                     "65535 is the most a mesh can have)")
            for t in stats["textures"]:
                if max(t["width"], t["height"]) > b["texture_side"]:
                    self.over.append(f"{rel}: texture {t['name']}: {t['width']} x {t['height']} "
                                     f"(budget {b['texture_side']} a side)")
            if tex > b["pack_texture_mb"] * 2**20:
                self.over.append(f"{rel}: textures {mb(tex)} (budget {b['pack_texture_mb']} MB a pack)")
        self.budget_lines.append(f"texture memory, all packs: {mb(total)} of {b['texture_mb']} MB")
        if total > b["texture_mb"] * 2**20:
            self.over.append(f"all packs: textures {mb(total)} (budget {b['texture_mb']} MB)")


def pack_stats(data):
    """What the budget counts in one pack's bytes: {"meshes": [{name, vertices, triangles}], "textures": [{name,
    width, height, format, gpu_bytes}], "rigs": count}. gpu_bytes is what the engine's Texture.gpu_bytes gives once
    loaded: RGBA8 (with a third more for mipmaps), sides over 2048 shrunk as the engine does; ETC2 as stored."""
    meshes, textures, rigs = [], [], 0
    for (kind, name), payload in alia_pack.read(data).items():
        if kind == alia_pack.MESH:
            nv, nt, *_ = alia_pack._MESH.unpack_from(payload)
            meshes.append({"name": name, "vertices": nv, "triangles": nt})
        elif kind == alia_pack.TEXTURE:
            w, h, fmt, flags, _, size = alia_pack._TEXTURE.unpack_from(payload)
            if fmt == 0:
                k = 2048 / max(w, h, 2048)
                sw, sh = max(1, int(w * k)), max(1, int(h * k))
                gpu = sw * sh * 4 * (4 if flags & 4 else 3) // 3
            else:
                gpu, at = 0, alia_pack._TEXTURE.size + 1  # after the level count
                for _ in range(payload[alia_pack._TEXTURE.size]):
                    (n,) = struct.unpack_from("<I", payload, at)
                    gpu, at = gpu + n, at + 4 + n
            textures.append({"name": name, "width": w, "height": h, "format": ("png", "etc2", "etc2a")[min(fmt, 2)],
                             "gpu_bytes": gpu})
        elif kind == alia_pack.RIG:
            rigs += 1
    return {"meshes": meshes, "textures": textures, "rigs": rigs}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="alia assets", description="Build assets/ from pipeline/ (docs/import.md).")
    ap.add_argument("--root", default=".")
    ap.add_argument("--check", action="store_true", help="build in memory; fail when a committed output is stale")
    ap.add_argument("--force", action="store_true", help="build everything again")
    ap.add_argument("--strict", action="store_true", help="fail when something is over budget ([assets.budget])")
    a = ap.parse_args(argv)
    try:
        b = Builder(a.root, check=a.check, force=a.force)
        if not b.config:
            print("alia assets: nothing to build (no [assets] in alia.toml; docs/import.md)")
            return 0
        b.run()
    except Fail as err:
        print(f"alia assets: {err}", file=sys.stderr)
        return 1
    for line in b.report:
        print(line)
    for w in b.warnings:
        print(f"warning: {w}", file=sys.stderr)
    if b.check:
        for line in b.budget_lines:
            print(f"budget {line}")
    for o in b.over:
        print(f"{'over budget' if a.strict else 'warning: over budget'}: {o}", file=sys.stderr)
    code = 0
    if b.check:
        if b.stale_outputs:
            print("stale (run alia assets): " + ", ".join(b.stale_outputs), file=sys.stderr)
            code = 1
        else:
            print("assets up to date")
    if a.strict and b.over:
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
