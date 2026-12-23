# 纹理

> **规划定于 2026-11-04**（用户确认：按 T1 → T2 → T3 的顺序，默认 `nearest` 过滤；T3 再分成 a → b → c → d，读回材质、`load_assets`、
> 引擎自带 etcpak 也是那天定的）。**T1–T3 都做了**（main 上，还没发布）：T3d 在 2026-12-22 提到 T3c 前面，扩成公告板和
HD-2D 精灵，和 T3b 的图集一起测；T3c（ETC2）2026-12-23 做完。

引擎原来没有纹理：材质只有调色板色和顶点色，网格没有 UV，HUD 只能画矩形、文字和相机画面。下面把用到纹理的几件事放在一起规划：
图片（相册、照片、截图）、带纹理的材质、相机画面当纹理、HUD 里的图片和以后的精灵（E7）、公告板粒子。它们共用同一个"纹理"对象。

## 1. 纹理对象

```python
tex = e.load_texture("art/wood.png")             # 卡带 content/ 里的文件，或者 bytes（照片：ae.save.read(...)）
tex = e.load_texture(jpeg_bytes, max_size=1024, filter="linear")  # 大图按比例缩到最长边不超过 max_size（3280×2464 → 1024×769）
tex = e.load_texture_async(jpeg_bytes, max_size=1024)  # 在另一个线程解码：几帧以后 tex.done，然后 tex.ready 或 tex.error
tex = e.create_texture(w, h, rgba_bytes)         # 代码生成的（程序纹理、小图标）；tex.update(rgba_bytes) 换内容
tex = e.load_texture("art/floor.png", wrap="repeat", mipmaps=True)   # 平铺、远处缩小也不闪
tex.width, tex.height, tex.ready, tex.done, tex.error
tex.destroy()                                    # 不用了就放掉（显存）；之后再画它什么也不画
e.lens.texture                                 # 相机画面也是一个纹理（每来一帧更新），可以用在下面任何地方
e.stats["texture_kb"]                            # 所有纹理在 GPU 上占多少
```

- **格式**：PNG、JPEG（运行时用 stb_image 解码；引擎已经带了它，现在只开了 PNG）。GPU 上是 RGBA8。
- **过滤**：默认 `nearest`（掌机的像素感，和现在的画风一致），可选 `linear`（照片、相机画面）。
- **mipmap**：`mipmaps=True` 时生成一串缩小的版本（每次 `update` 后重新生成）：纹理在屏幕上比原图小很多时（远处平铺的地面、细格子）
  不闪烁、不出摩尔纹；多占三分之一的显存。放大时照样是 `nearest` 的硬边。默认关（Tomo 的脸、HUD 图标这种不会缩得很小的用不着）。
- **大小**：最长边最多 2048（更大的按 `max_size` 缩小，按面积平均）；解码一张 800 万像素的照片在板上估计要 1 秒左右（还没测），所以有异步版本 `load_texture_async`，相册用它。
  解码中间要整张图的内存（800 万像素约 32 MB），同时解码的大图别太多（相机测试卡带的相册一次两张）。
- **预算**：板上 3.6 GB 内存，GPU 和 CPU 共用；纹理加起来建议不超过 64 MB（`e.stats` 里给出当前用量）。

## 2. HUD 里的图片（T1，已做）

```python
e.hud_image(tex, x, y, w, h, fit=False, color=0xFFFFFFFF, src=None)   # src=(u0, v0, u1, v1)：只画一部分（图集、精灵）
```

默认裁掉多出的部分填满框，`fit=True` 完整显示、居中；`color` 乘在图上（含透明度）；PNG 的透明部分透出后面的东西。还没加载好的纹理不画。
`hud_lens(...)` 就是 `hud_image(e.lens.texture, ...)`（没有画面时画黑框）。相册、照片预览、UI 图标、简单的精灵都靠它。
例子：`apps/camera/src/album.py`（相机测试卡带的相册：缩略图、全屏看、删除）。测试：`tests/test_textures.py`。

## 3. 带纹理的材质（T2，已做）

- **网格加 UV**：`ae.Mesh(..., uv=array('f', ...).tobytes())`，每个顶点两个数，(0, 0) 是图的左上角；资源包的网格加一段 UV（`formats.md`：
  放在最后，旧引擎读新包时跳过它）。`alia_kit` 有带 UV 的 `quad`、`textured_box`，`plane(..., tiles=)`。
- **材质**：`ae.Material(color=ae.ColorSource.TEXTURE, texture=tex)`；颜色 = 纹理 × 光照（和调色板色一样受太阳、角色光、雾、淡出影响；
  光照还是按顶点算，纹理按像素乘上去）。`tint` 对纹理是乘一个调色板色（把一张灰度图染成不同颜色，省纹理）。
  `update_material` 换纹理对已经建好的网格也生效；纹理是 None、还没加载好或者已经 `destroy()`：画成品红色（"缺纹理"的颜色，和真的白色纹理分得开）；相机还没有画面时是黑色。
- **精灵表**：材质的 `uv_rect=(u0, v0, u1, v1)`（默认 `(0, 0, 1, 1)`，左上角起）：网格的 uv 0..1 落在纹理的这一块上。表情、眨眼、
  闪烁的屏幕：一张纹理放几帧，`update_material` 改 `uv_rect` 换帧，什么都不用上传（Tomo 的表情就这么做，2026-11-04）。
- **改一部分**：`tex.update(rgba, rect=(x, y, w, h))`，左上角起，`w * h * 4` 字节：画画工具、换一个部件时不用整张重传。
- **平铺**：纹理的 `wrap="repeat"`（`load_texture`、`create_texture`），UV 超过 0..1 就重复（地面、墙）；默认 `"clamp"`。
- **半透明**：`BLEND` 时纹理的 alpha 乘 `opacity`。
- **镂空**：`alpha_mode=CUTOUT`（纹理的 alpha 低于一半就不画）：树叶、栅栏、头发。不排序、照常合批，比 `BLEND` 便宜。
- **合批**：同一个网格、同一个材质（所以同一张纹理）的实例照常一次 instanced draw；纹理多了 draw 就多，图集（第三步）把小图合成一张。
- **相机画面贴在物体上**：材质的 `texture=e.lens.texture`（电视屏幕、魔镜）；合成照片（`lens.photo(scene=True)`）里换成那张全分辨率照片。
- **资源包**：材质可以是 `colour 2`（texture）、`alpha mode 2`（cutout），纹理也在包里、按名字引用（§4）。
- 例子：sandbox 的 TEXTURES 展台（箱子、染色、镂空的树丛、平铺的地面、每帧更新的屏幕）。测试：`tests/test_textured_materials.py`。

## 4. 资源包里的纹理（T3a，已做）

手绘的资产（贴图、精灵表）放进资源包，材质按名字引用，加载完就能用：

```python
# 打包（PC 上，游戏的构建脚本；tools/alia_pack.py）
w = PackWriter()
w.add_texture("crate", "art/crate.png")                                  # PNG 或 JPEG（路径或 bytes），原样放进包
w.add_texture("floor", "art/floor.png", wrap="repeat", mipmaps=True)
w.add_texture("face", "art/face_sheet.png")                              # 一张精灵表
w.add_material("crate", color="texture", texture="crate")
w.add_material("face", shading="smooth", color="texture", texture="face", alpha_mode="cutout",
               uv_rect=(0, 0, 1, 0.25))                                  # 第一帧
w.add_mesh("crate", positions, indices, uv=uv, submeshes=[(0, 12, "crate")])
w.write("content/gen/props.apak")

# 游戏里
assets = e.load_assets("gen/props.apak")       # .meshes / .materials：{名字: id}；.textures：{名字: Texture}；.rigs：{名字: Rig}
e.world.spawn(assets.meshes["crate"], position=(0, 0, 3))        # 材质已经带着纹理
m = e.material(assets.materials["face"])       # 读回材质，只改一个字段
m.uv_rect = (0, 0.25, 1, 0.5)                  # 换到第二帧
e.update_material(assets.materials["face"], m)
e.hud_image(assets.textures["crate"], 8, 8, 32, 32)              # 包里的纹理也是普通的 Texture
```

- **条目**：`formats.md` 类型 4。PNG / JPEG 原样放进包，加载时解码（一个包里的几张纹理在几个线程上同时解码），和 `load_texture` 一样上传成
  RGBA8；过滤、平铺、mipmap 写在纹理条目里。最长边超过 2048 的缩小。
- **材质按名字引用**：材质条目在第一版的字段后面加了纹理名和 `uv_rect`，旧引擎读到那里就停（读得了新包，只是没有纹理）；旧包的材质在新引擎上
  没有纹理（品红，和以前一样由游戏设）。名字只在同一个包里找；找不到：画品红色，日志里一条警告（打包工具直接拒绝）。
- **`load_assets(path 或 bytes)`**：包里的一切，一次加载（纹理 → 材质 → 网格 → rig）。出错时这个包的东西一个都不留。`load_pack` 照旧返回
  `(网格, 材质)`，纹理一样加载、接好，只是拿不到 Texture 对象；它不加载 rig（和以前一样，`load_rigs`）。
- **`e.material(id)`**：读回材质的一份拷贝（`texture` 读出来是纹理的 id，原样能再设回去），改字段后 `update_material`。
- **释放**：`tex.destroy()`、`e.destroy_material(id)`、`e.destroy_mesh(id)`，和代码里建的一样。
- 测试：`tests/test_pack_textures.py`。

## 5. 图集（T3b）、ETC2 压缩（T3c）、公告板和 HD-2D 精灵（T3d），都已做

- **图集（T3b，2026-12-22）**：打包时把小图拼成一张纹理，纹理条目后面带一张区域表（`formats.md` 类型 4）。
  ```python
  from alia_import import add_atlas
  uv = add_atlas(w, "ui", {"heart": "art/heart.png", "coin": "art/coin.png"})   # -> {区域: (u0, v0, u1, v1)}
  w.add_material("heart", color="texture", texture="ui/heart")                  # 一个区域的材质
  ```
  ```toml
  [[assets.pack]]                                  # alia assets 里一样（docs/import.md §1）
  out = "assets/ui.apak"
  atlas = { ui = ["pipeline/ui/*.png"] }           # 文件名就是区域名
  ```
  - **材质写 `texture="图集/区域"`**：打包工具（`PackWriter`）在写包时把它换成图集本身，`uv_rect` 换成区域（材质自己的 `uv_rect` 算在区域里面）。
    所以引擎读材质不用改，旧引擎读这样的包也对。名字本身就是一个纹理的（`import_glb` 的 `crate/wood`）还是那个纹理。
  - **游戏读区域**：`tex.regions` → `{名字: (u0, v0, u1, v1)}`（0..1，左上角原点），直接给 `hud_image(tex, ..., src=tex.regions["heart"])`
    或者材质的 `uv_rect`（换一帧：`m.uv_rect = tex.regions["walk2"]`，再 `update_material`）。没有区域的纹理是 `{}`。
  - **排法**：宽是 2 的幂、高是 4 的倍数（ETC2 的 4×4 块），按面积最小，最大 2048；每张小图四周重复自己边上的像素 `padding` 圈
    （默认 1，开 mipmap 时 4），线性过滤和小的 mip 级不会混进旁边的图。同样的输入总是同样的字节。
  - **图集的区域不能平铺**（`repeat` 平铺的是整张纹理）：要平铺的纹理单独放。
  - 和 E7 的 2D、精灵、九宫格一起用。测试：`tests/test_atlas.py`。
- **ETC2 压缩（T3c，2026-12-23）**：GLES 3.0 必有，板子不支持 BC。显存和带宽是 RGBA8 的 1/8（RGB，一个 4×4 块 8 字节）或 1/4
  （RGBA，alpha 用 EAC，16 字节）。打包时压缩，加载时原样上传（`glCompressedTexSubImage2D`），不用解码。
  ```toml
  [[assets.pack]]
  out = "assets/props.apak"
  glb = ["pipeline/models/*.glb"]
  options = { compress = "etc2", mipmaps = true }   # png、atlas、glb 的纹理都行（源图 PNG 或 JPEG；max_size 先缩小，import.md §2.1）
  ```
  ```python
  add_png(w, "pipeline/wood.png", compress="etc2")              # alia_import：add_png、add_atlas、import_glb 都有 compress
  fmt, levels = ae.encode_etc2(width, height, rgba, alpha=None, mipmaps=False)   # 编码器本身（打包工具调它）
  w.add_compressed_texture("wood", width, height, fmt, levels)  # PackWriter：已经压好的
  tex.format, tex.gpu_bytes                                     # 'rgba8' / 'etc2' / 'etc2a'；显存（含 mip）
  ```
  - **编码器**是 etcpak（BSD-3，只拿了它的块编码器，原样放在 `third_party/etcpak/`），编进引擎的 Python 模块（`ae.encode_etc2`）：
    `alia assets` 本来就在运行时镜像里、带着引擎模块跑，所以不用另编小程序，系统侧的镜像也不用改。编码在 C++ 里、不占 GIL，
    1024×1024 约 60 ms（mip 链再加 10 ms）。同样的图总是同样的字节。
  - **RGB 还是 RGBA** 自动看图里有没有不透明以外的像素；`CUTOUT` 和 `BLEND` 都能用 RGBA 的 alpha。
  - **mipmap 在打包时做好**（压缩纹理不能让 GPU 生成）：每级是上一级的 2×2 平均，按 alpha 加权（透明像素的颜色不会把镂空的边染黑）。
  - **存的时候已经是 GL 的行序**（最下面一行在前），引擎一个字节不改地上传；宽高不用是 4 的倍数（右边、上边不满的块补边上的像素）。
  - **压缩的图集**把每张小图连同 padding 对齐到整块（`add_atlas(..., compress=)` 自动）：一个块里不会有两张图，不会互相渗色。
  - 压缩的纹理不能 `update()`（ValueError），最大 2048。`load_texture` 的 PNG / JPEG 路径不变（游戏运行时加载的图不压缩）。
  - **什么时候用**：手绘、照片、glTF 模型的贴图几乎看不出区别（省 7/8 显存）。**像素画不要压**：ETC2 一个 4×4 块只有两种基色加亮度变化，
    块里有硬边和好几种颜色时会糊（沙盒的硬币描边会变色），所以默认不压，按包选。
  - 包格式：纹理条目的 format 1（RGB）/ 2（RGBA），后面是各级的块（`formats.md` 类型 4）。PC 上 GLES 3 的驱动都能读（测试、模拟器照常）。
    测试：`tests/test_etc2.py`（编码、方向、颜色、镂空、mip、不满的块、图集对齐、坏包、`alia assets`）。
- **公告板和 HD-2D 精灵（T3d，2026-12-22）**：像素画的精灵放在 3D 世界里（HD-2D），画的时候转向相机。原计划只做"公告板粒子"
  （方片 + 默认的软边圆，加法混合）；提前做时扩成任何实例都能当公告板，粒子只是其中一种。
  ```python
  tex = e.load_assets("assets/sprites.apak").textures["sprites"]       # 一张图集（T3b）：coin0 … coin11、spark
  mat = e.create_material(ae.Material(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex,
                                      alpha_mode=ae.AlphaMode.CUTOUT))
  coin = e.create_mesh(kit.sprite(1.0, 1.0, mat, pivot=(0.5, 0.5)))   # 朝 +Z 的方片，+X 在它右边
  node = w.spawn(coin, position=(x, 1, z), billboard="upright")
  spin = kit.Flipbook(kit.frames(tex.regions, "coin"), fps=12)
  spin.update(dt); node.uv_rect = spin.rect                            # 每个物体自己的一帧，材质不用变
  ```
  - **两种**：`upright` 只绕 +Y 转、保持竖直（人物、道具、树：HD-2D 的做法，相机往下看时会压扁，脚还在地上）；`full` 整个躺在视平面里，
    按物体的 `roll`（粒子按各自的旋转）在平面里转（火花、烟、光斑）。都按相机的**朝向**转，不是按到相机的连线，所以一排精灵是平行的，
    不会在画面边上扭过去。网格的 +Z 对着相机、+X 是屏幕右边，模型的缩放保留，位置不动。
  - **在哪转**：渲染器建好视锥以后、按网格分组以前，把实例的模型矩阵换掉（`HandheldPipeline::face_camera`），所以单个画和 instanced
    都一样，碰撞体、`world_position`、子物体不受影响（公告板物体的子物体还是按它没转时的变换挂着）。
  - **每个实例的 `uv_rect`**：`Node.uv_rect`、`draw(uv_rect=)`，`None` 用材质的。instanced 的纹理管线多一个实例属性（第 8 个，
    `kMaxAttribs` 从 8 变成 10），所以一排各放各帧的硬币还是一次 draw；只对纹理材质起作用。
  - **粒子**：`e.particles(..., billboard="full")`，网格用 `kit.sprite`、材质的 `uv_rect` 指着图集里的一块（`tex.regions["spark"]`）。
  - **加法混合和软边圆**（同一天补上，用户问"是混合属性还是素材"）：两件事，一起用。加法是材质的混合方式 `AlphaMode.ADD`
    （`formats.md` 的 alpha mode 3）：颜色 × alpha × `opacity` 加到后面，`glBlendFunc(SRC_ALPHA, ONE)`，测深度不写深度，两面都画；
    和顺序无关，所以不用像 `BLEND` 那样逐个排序，同一个模板的几百个粒子还是一次 instanced draw，放在半透明之后画。`fade` 和雾朝黑色走
    （什么都不加），不朝雾色（加雾色会让远处的光晕变成一团亮雾）。软边圆是素材：`kit.glow_texture(e)` 在代码里生成一张白点
    （中心不透明、边上透明，线性过滤、mipmap），颜色来自 tint。软边的图用 `BLEND` 要排序、用 `CUTOUT` 就没了软边，所以光晕要配 `ADD`；
    像素画的精灵（硬币）用 `CUTOUT`，两样都不要。沙盒：PARTICLES 旁边的 BILLBOARD + ADD 喷泉（球形网格粒子 48 个三角形，这里 2 个）。
  - **挂在灯上的光晕**（2026-12-23，用户在板上看到灯被切成白黄两半）：光晕的公告板穿过灯的中心，灯在它平面后面的部分被
    加亮、前面的部分没有，分界是一条直线。先试过把贴片沿视线轴往前挪（`kit.sprite(forward=)`），灯在画面边上时光晕就偏到外面去
    （沿视线轴挪不在灯到眼睛的那条线上）。最后做成材质的 `depth_offset`：顶点着色器里每个顶点沿它到眼睛的连线往前挪，画面上的
    位置不变，只有深度测试看到它更近；也在资源包里。纹理材质的颜色是纹理 × 实例的 `tint`，`palette_index` 不起作用，光晕的颜色给
    `tint`。测试：`tests/test_billboards.py`（方块里的贴片挪到前面、画面边上的像素不变、资源包）。
  - 沙盒的 SPRITES 一排：`pipeline/coin.py` 画 16×16 的硬币转一圈（12 帧）和火花，`alia assets` 拼成 `assets/sprites.apak`。
    测试：`tests/test_billboards.py`（各个 yaw 下的方向、往下看时两种的区别、spin、缩放、单个和 instanced 的 `uv_rect`、粒子）。

## 6. 也会用到纹理的

- **公告板粒子**（§5 T3d，`api.md` §6）：`billboard="full"` 的粒子 + 图集里的一块，或 `ADD` 材质 + `kit.glow_texture`。
- **字体**：中文字体是一张字形图集（E7）。
- **StellarAlia 导出**（E6）：底色贴图 → 纹理材质。

## 7. 顺序

| 步 | 内容 | 用它的 |
|---|---|---|
| T1 ✅ | 纹理对象（PNG / JPEG、`create_texture`、异步加载）、`hud_image`、`e.lens.texture` | 相机测试卡带的相册、照片预览、UI 图标 |
| T2 ✅ | 网格 UV、`TEXTURE` 材质、`CUTOUT`、平铺、相机画面贴在物体上 | 3D 游戏的贴图、树叶、电视屏幕 |
| T3a ✅ | 资源包里的纹理（`load_assets`）、材质按名字引用纹理、`e.material(id)`、mipmap | 手绘资产 |
| T3b ✅ | 图集（`add_atlas`、`atlas = {...}`、材质写 `图集/区域`、`tex.regions`） | UI、精灵、E7 的 2D |
| T3d ✅ | 公告板（`upright` / `full`）、每个实例的 `uv_rect`、`kit.sprite` / `frames` / `Flipbook`、公告板粒子、`AlphaMode.ADD`、`kit.glow_texture`（2026-12-22 提前） | HD-2D 精灵、火花、烟、光晕 |
| T3c ✅ | ETC2 压缩（`compress = "etc2"`、`ae.encode_etc2`、`add_compressed_texture`、`tex.format` / `gpu_bytes`） | 纹理多的正式游戏 |

每一步都在 main 上，只加不改；发布时（和其他库一起）写进 api.md。

导入外部美术（glTF、PNG、`alia assets`）是另一条线，见 `docs/import.md`：I1 已经做了，T3b 的图集和 T3c 的 ETC2 都接在它的
`alia assets` 上；I2（节点层级、插件构建、预算）排在最后、T3c 之后（2026-12-22 定），因为预算要按 ETC2 的真实大小算：`tex.gpu_bytes` 就是那个大小。I2 已经做了（2026-12-23，`import.md` §4），预算按的就是这个大小。
