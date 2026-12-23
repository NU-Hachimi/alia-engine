# 导入外部美术：glTF、PNG 和 `alia assets`

> **定于 2026-11-04**（Tomo 那边提的，用户确认，分两步）。**I1 和 I2 都做了**（main 上，还没发布；I2 在 2026-12-23）。
> 2026-12-22 改了顺序：I2 排在纹理 T3b–T3d 之后（§5）。

原则：开发时有原始美术（Blender 文件、导出的 glTF、PNG），卡带里只有做好的资产。这一条以前就成立：`alia cart` 只带 `assets/`，不带
`pipeline/`（`project.md` §1）。缺的是从美术工具的文件到 `assets/` 的通用一步，原来每个游戏都自己写（Megalith 用自己的 JSON 生成网格）。
现在引擎给这一步：导入库 `alia_import`，加上一个命令 `alia assets`。

不归引擎管的：一个部件是什么意思（插件的事，比如 Tomo 的脸部件），一个游戏要构建哪些源文件（游戏的事）。

## 1. 命令：`alia assets`

```sh
alia assets            # 只构建变了的（assets/.alia-assets.json 记着每个产物是从什么做的）
alia assets --force    # 全部重新构建
alia assets --check    # 在内存里构建、和提交的比：过时了就失败（CI 用）；顺便报告预算（§4.3）
alia assets --strict   # 超了预算也算失败（可以和 --check 一起用）
```

在运行时镜像里跑（和 `alia test`、`alia exec` 一样），美术不用装任何东西。导入工具拷进项目的 `build/tools/`，不进卡带。产物写进 `assets/`，
**提交进仓库**（和以前一样：发布时资产已经定好，打卡带不跑生产线）。同样的源文件总是得到同样的字节，所以 `--check` 能在 CI 里查"有没有忘了重新构建"。

`alia.toml`：

```toml
[assets]
build = "pipeline/build.py:build"         # 可选：游戏自己的构建函数 build(ctx)，在资源包之后跑（§3）
plugins = ["tomo"]                        # 可选：这个项目负责构建哪些插件的资产（§4.2）

[[assets.pack]]                           # 一个资源包；可以有好几个
out = "assets/props.apak"
glb = ["pipeline/models/*.glb"]           # 每个文件：import_glb，prefix = 文件名
png = ["pipeline/textures/*.png"]         # 每个文件：add_png，名字 = 文件名
atlas = { ui = ["pipeline/ui/*.png"] }    # 每组：add_atlas，拼成一张纹理 "ui"，文件名是区域名（docs/textures.md T3b）
options = { colors = "palette", mipmaps = true }      # 这个包里每个文件的选项（§2）
[assets.pack.files."pipeline/textures/floor.png"]    # 只给一个文件的
wrap = "repeat"
[assets.pack.files."pipeline/models/robot.glb"]
rig = "robot"                             # 节点层级当 rig（§4.1）

[assets.budget]                           # 可选：预算（§4.3），这里写的是默认值
triangles = 3000
```

- **增量**：每个产物的"钥匙"是它所有输入文件的内容、选项、导入器的版本（构建函数的产物：它自己的源文件和它的选项也算）；钥匙没变、产物也没被手改过，就跳过。`.gltf` 旁边的 `.bin` 和图片也算输入。
- **记录文件** `assets/.alia-assets.json`：提交进仓库（只有哈希，内容是确定的），不进卡带。
- 不认识的键（`[assets]`、`[[assets.pack]]`、`[assets.budget]` 里的）、匹配不到文件的通配符：报错或警告，不会悄悄忽略。

## 2. 导入库：`alia_import`

`tools/alia_import.py`，纯 Python、没有依赖。`alia assets` 用它，游戏或插件自己的构建脚本也可以直接用：

```python
from alia_pack import PackWriter
from alia_import import import_glb, add_png, add_atlas, read_png, read_glb, decode_image

w = PackWriter()
names = import_glb(w, "pipeline/models/crate.glb",
                   prefix="crate",        # 包里的名字：网格 "crate"，材质 "crate/<材质>"，纹理 "crate/<图片>"；默认是文件名
                   merge=True,            # True：整个场景合成一个网格、节点的变换烘焙进去（道具）；False：每个带网格的节点一个，"crate/<节点>"，世界坐标
                   colors="vertex",       # 或 "palette"：每个三角形取最近的调色板颜色（掌机的平面风格）；palette= 换一套调色板
                   shading="smooth",      # 或 "flat"、"unlit"
                   scale=1.0,             # 文件不是米的时候
                   filter=None,           # 纹理过滤；默认用文件里采样器的 magFilter，没有就 nearest
                   mipmaps=False,
                   compress=None,         # "etc2"：纹理压成 ETC2 存（PNG、JPEG 都行；docs/textures.md T3c）
                   max_size=None,         # 512 之类：长边超过它的纹理缩小（§2.1）
                   rig=None,              # "名字"（或 True：用 prefix）：节点层级当刚体 rig（§4.1）；这时不看 merge
                   warnings=[])           # 没带过来的东西（下表）记在这里
# -> {"meshes": [...], "materials": [...], "textures": [...], "rigs": [...]}
add_png(w, "pipeline/textures/wood.png", wrap="repeat")       # 一个纹理，名字是文件名（PackWriter.add_texture）；compress="etc2" 压缩，
                                                              # max_size= 缩小（PNG、JPEG）
add_atlas(w, "ui", {"heart": "pipeline/ui/heart.png"}, padding=None, filter="nearest", mipmaps=False)  # 图集（T3b）；compress 同上

width, height, rgba = read_png("pipeline/parts/eyes.png")     # 像素（RGBA，从上往下）：自己在 CPU 上合成的时候
width, height, rgba = decode_image("photo.jpg", max_size=512) # PNG 或 JPEG，可以顺便缩小（用引擎的解码器和缩小，§2.1）
scene = read_glb("pipeline/hair/bob.glb", merge=True, scale=1) # GlbScene：.meshes（数组）、.materials、.images
scene = read_glb("pipeline/robot.glb", rig=True)              # 再加 .nodes：GlbNode(name, parent, offset, mesh)，父节点在前
```

**坐标不用转**：glTF 和引擎都是右手系、+Y 向上、模型正面朝 +Z（`kit.aim` 让 +Z 指向目标），单位都是米。

**glTF 怎么对到引擎上**：

| glTF | 引擎 |
|---|---|
| `POSITION`、`indices`（没有就按顺序）、节点的 TRS 或矩阵 | 网格的顶点、三角形；镜像的变换（行列式为负）把绕序翻过来 |
| 法线 | 不读：引擎按材质的着色方式自己算（和所有网格一样） |
| 每个 primitive | 一段（submesh），用它的材质；所有 primitive 合进一个顶点缓冲，一个网格最多 65535 个顶点（超了报错、说是哪个） |
| `COLOR_0` × `baseColorFactor`（线性） | 顶点色（转成显示值：sRGB）；`colors="palette"` 时是最近的调色板颜色 |
| `baseColorTexture` + `TEXCOORD_0` | `TEXTURE` 材质；内嵌的 PNG / JPEG 原样进包；采样器的 wrap、magFilter 带过来 |
| `alphaMode` MASK / BLEND | `CUTOUT`（阈值固定 0.5）/ `BLEND`（不透明度 = 因子的 alpha） |
| `doubleSided`、`KHR_materials_unlit` | `double_sided`、`UNLIT` |
| 金属度、粗糙度、法线贴图、遮蔽 | 丢掉（掌机的着色模型，`api.md` §2） |
| 带纹理的材质上的自发光贴图（`emissiveTexture` × `emissiveFactor` × `KHR_materials_emissive_strength`） | 导入时加到底色纹理里（引擎没有自发光贴图，运行时仍然只有一张纹理）：发光的地方变亮，纹理名后面加 `+emissive`；仍然受光照明暗（2026-12-23） |
| 其他自发光（没有纹理的、只有因子的）、贴图上的颜色因子、`KHR_texture_transform`、镜像重复、蒙皮、变形目标 | 不带过来，记一条警告（蒙皮的模型按静止姿势导入） |
| 线、点；Draco / meshopt 压缩；稀疏访问器；不是 PNG / JPEG 的图片 | 报错（导出时关掉） |

### 2.1 纹理太大：`max_size`

外面来的模型常带 2048 甚至 4096 的贴图（Khronos 的示例模型都是 2048），掌机上没必要：内部分辨率 640×360，铺满全屏的贴图横着
也只显示 640 个纹素左右。`max_size=512`（`alia assets` 里是选项 `max_size = 512`）把长边超过它的纹理按比例缩小（按面积平均，
和引擎加载时缩小大图是同一个盒式滤波），再照常存：不压缩就存成缩小后的 PNG，`compress = "etc2"` 就压缩缩小后的像素。没超的原样
存（字节不变）。

JPEG 的解码、缩小都用引擎模块里的 C++（`ae.decode_image`、`ae.shrink_image`，和运行时加载纹理是同一套 stb 解码）；`alia assets`
在运行时镜像里跑，引擎一直在。PNG 不缩小、不压缩时导入器自己读（纯 Python）。所以 JPEG 现在也能压成 ETC2 了。

`.gltf`（JSON + 旁边的 `.bin` 和图片）和 `.glb` 都能读。从 Blender 导出：File → Export → glTF 2.0，格式 glb，不开压缩。

## 3. 游戏自己的构建函数

`[assets] build = "pipeline/build.py:build"`：`alia assets` 在资源包之后调用 `build(ctx)`：

```python
def build(ctx):
    src = "pipeline/parts/eyes.png"                       # 相对项目
    if ctx.stale([src], ["parts.bin"]):                   # 输出缺了、或者输入变了（--force、--check 时总是 True）
        w, h, rgba = ctx.read_png(f"{ctx.root}/{src}")
        ctx.write("parts.bin", bake(rgba))                # 相对 ctx.out（assets/），记进记录文件
    pack = ctx.writer()                                   # 一个 PackWriter
    ctx.import_glb(pack, f"{ctx.root}/pipeline/hair/bob.glb")
    ctx.write_pack("hair.apak", pack)
```

`ctx`：`root`、`sources`（`pipeline/`）、`out`（`assets/`）、`options`（`alia.toml` 的 `[assets.options]`）、`check`（`--check` 时为
True：写入只比较、不落盘；所以只通过 `ctx.write` / `write_pack` 写）、`writer()`、`write()`、`write_pack()`、`stale()`、`warn()`，
和导入库的四个函数。

## 4. I2：节点层级当 rig、插件的构建函数、预算

### 4.1 节点层级当刚体 rig

```python
names = import_glb(w, "pipeline/robot.glb", prefix="robot", rig="robot")
# names["rigs"] == ["robot"]；网格 "robot/<节点>"，每个带网格的节点一个
a = e.load_assets("assets/robot.apak")
bot = w.spawn_rig(a.rigs["robot"], position=(0, 0, 0))     # 静止时和 merge=True 导入的整块网格画出来一模一样
bot.bone("arm").yaw = 0.5                                  # 骨骼是普通物体；节点名就是骨骼名
```

- **每个节点一块骨骼**（默认场景里的全部节点，父节点在前），名字是节点名（没名字用网格名或 `node<k>`，重名的加 `.2`、`.3`）。没网格的
  节点（Blender 的空物体）也是骨骼：当转轴、当挂东西的位置（`bone("hand").world_position`）。
- **偏移**是节点的原点相对父节点原点的位置，在 rig 坐标系里。rig 格式（`formats.md` 类型 3）的骨骼没有静止旋转和缩放，所以**每个节点的
  旋转、缩放（连同父节点的）烘焙进它自己的网格**，绕节点原点。结果：每块骨骼静止时的轴就是 rig 的轴，动画的角度（Ry·Rx·Rz，度）
  绕节点原点、沿 rig 的轴转。在 Blender 里把转轴（物体原点）放在关节上。
- 不带过来：碰撞体、部件槽、挂点、动画（没有 glTF 动画，以后要的话重采样成固定帧率的角度）。要的时候自己从 `read_glb(rig=True).nodes`
  拼 `PackWriter.add_rig()` 的字典（和 Megalith 的 rig JSON 一样的结构），网格照样用 `import_glb` 导入。
- `alia assets` 里是选项 `rig = "名字"`（一般写在 `[assets.pack.files."<glb>"]` 里，给一个文件）。

### 4.2 插件的构建函数

插件带自己的原始美术和构建函数（Tomo 的脸部件、头发），产物预先做好、提交进插件的包里，跟着插件进卡带：

```toml
# plugins/tomo/plugin.toml
[pipeline]
build = "pipeline/parts_build.py:build"   # 插件目录里的路径；alia cart 只拷包，不拷 pipeline/
options = { size = 256 }                  # 可选：给 ctx.options

# 插件自己的项目（插件的仓库，比如 tomo-atelier）的 alia.toml
[assets]
plugins = ["tomo"]                        # plugins/tomo（或者项目里的一个路径）
```

- `alia assets` 在游戏自己的构建函数之后，按 `[assets] plugins` 的顺序跑每个插件的 `build(ctx)`。`ctx.out` 是插件包里的 `assets/`
  （`<插件目录>/<包>/assets`），`ctx.sources` 是 `<插件目录>/pipeline`，`ctx.options` 是 `[pipeline.options]`，`ctx.plugin` 是插件
  目录；`ctx.root` 还是项目（`stale()` 的输入按项目算），记录还在项目的 `assets/.alia-assets.json` 里。其余和 §3 一样。
- **用这个插件的游戏不写 `[assets] plugins`**，就不跑插件的构建函数，插件预先做好的资产照常跟着插件进卡带（游戏的机器上可能根本没有
  插件的源文件，或者有也不该重做）。这一点和原计划不同：原来想自动认出"插件自己的项目"，但插件可能是复制进来的、也可能是 git
  submodule，认不准，所以改成项目明说。
- 运行时插件从 `content/python/<包>/assets/` 读，比如 `e.load_assets("python/alia_tomo/assets/hair.apak")`（相对路径从卡带的
  `content/` 算）；包里的 `.py` 也可以用 `os.path.dirname(__file__)`。

### 4.3 预算

`alia assets` 最后把 `assets/` 和这个项目构建的插件 `assets/` 里所有 `.apak` 数一遍（`--check` 时数内存里做出来的）：

```
budget assets/robot.apak: 3 meshes (most triangles: robot/arm 12), 1 textures 0.0 MB, 1 rigs
budget texture memory, all packs: 0.0 MB of 64 MB
warning: over budget: assets/props.apak: mesh rock: 4100 triangles (budget 3000)
```

| `[assets.budget]` | 默认 | 数的是 |
|---|---|---|
| `triangles` | 3000 | 每个网格的三角形 |
| `vertices` | 60000 | 每个网格的顶点（格式的上限是 65535） |
| `texture_side` | 1024 | 每张纹理的长边 |
| `pack_texture_mb` | 64 | 一个包的纹理显存 |
| `texture_mb` | 64 | 所有包的纹理显存加起来 |

- 纹理显存和引擎加载后的 `Texture.gpu_bytes` 一样：PNG / JPEG 按 RGBA8 算（mipmap 多三分之一，长边超过 2048 先按引擎的缩小），
  ETC2 按存的块算（T3c）。`alia_assets.pack_stats(bytes)` 给一个包的数字（工具、测试用）。
- 每行报告在 `--check` 时打印；超了的每次都打印成警告；`--strict` 时超了算失败（CI 用 `alia assets --check --strict`）。
- 预算是提醒，不是引擎的限制：引擎照样加载超了的资产。

## 5. 顺序

| 步 | 内容 |
|---|---|
| I1 ✅ | `alia_import`（`read_png`、`read_glb`、`import_glb`、`add_png`）、`alia assets [--check|--force]`、游戏的构建函数 |
| 纹理 | T3b ✅（图集）、T3d ✅（公告板、HD-2D 精灵）、T3c ✅（ETC2，`alia assets` 的 `compress = "etc2"`），`docs/textures.md` |
| I2 ✅ | 节点层级当 rig（`import_glb(rig=)`）、插件的构建函数（`[pipeline] build`、`[assets] plugins`）、预算（`[assets.budget]`、`--strict`） |

导入和纹理是两条线：导入大部分是几何（三角形、变换、绕序、颜色、UV）和结构（节点层级 → rig），只有材质的那一块（glTF 的
baseColor、alpha、unlit、emissive → 引擎的材质）和纹理有关。I2 放在最后（2026-12-22 定）：它的三件事都不归纹理，图集和 ETC2 也
不需要它；预算检查要按 ETC2 的真实大小算显存，所以在 T3c 之后做。Tomo 要是先需要节点层级当 rig，这一项可以单独提前。

测试：`tests/test_import.py`。
