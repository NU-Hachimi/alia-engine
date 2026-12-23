# 游戏项目：目录布局和 `alia` 工具

一个用 alia-engine 做的游戏是一个独立的项目（自己的仓库），按下面的布局放文件，用引擎带的 `alia` 工具运行、测试、打卡带。游戏不需要 Makefile，也不需要知道引擎怎么编译。引擎仓库里的 `apps/sample/`（示例游戏）和 `apps/sandbox/` 就是这样的项目。

## 1. 布局

```
mygame/
  alia.toml        项目文件：引擎版本、用哪些插件（§2）
  cart/            cart.toml（卡带清单：标题、操作、分辨率，格式见 Alia Pad 的卡带文档（devkit）），以及要跟着清单走的固定文件
  src/             游戏代码：main.py 在顶层，其余是它的模块。只放手写的代码    → 卡带的 content/
  assets/          做好的资产：游戏运行时读的资源包（.apak）、音频（.wav）、数据（.json）  → content/assets/
  plugins/         项目自己的插件，或者带进来的第三方插件（每个一个目录，有 plugin.toml）；
                   用不用由 alia.toml 决定                                       → content/python/
  tests/           测试（pytest），在无头引擎里跑
  tools/           游戏自己的开发工具：回归快照、卡带美术……（不进卡带）
  pipeline/        资产生产线：源文件（建模、rig 的 JSON、MIDI……）和把它们变成 assets/ 的脚本（不进卡带）
  docs/            设计文档
  pyrightconfig.json  编辑器的配置（补全、类型检查：引擎的 .pyi 在 build/dev/content/python）；alia new 生成，alia setup --editor 补上
```

- **代码和资产分开**：`src/` 只有手写的代码，生成的东西一律不放进来。游戏在 `content/assets/` 找它的资产（`Path(__file__).parent / "assets"`），开发时和卡带里是同一个位置（§3）。
- **从美术工具到 `assets/`**：glTF（`.glb`）和 PNG 用 `alia assets` 构建（`alia.toml` 的 `[assets]`，`docs/import.md`），产物照样提交；
  特别的资产（MIDI、自己的格式）写进 `[assets] build` 的构建函数，或者继续用自己的脚本。
- **资产生产线是独立的**：`pipeline/` 有自己的依赖（Blender、fluidsynth、numpy……），自己的说明；它把产物写进 `assets/` 并提交。发布时资产已经定好了，所以卡带、游戏代码、引擎都不依赖它，打卡带也不跑它。只改代码的人不用装它的任何东西。
- 只有代码、没有资产和插件的小游戏，只要 `alia.toml`、`cart/cart.toml`、`src/main.py`。

## 2. `alia.toml`

```toml
[game]
name = "megalith"          # 卡带文件名（build/<name>.acart）；默认是目录名
# src = "src"  assets = "assets"  cart = "cart"  tests = "tests"     # 默认值，一般不用写
art = "tools/cart_art.py"  # 可选：打卡带前运行，参数是卡带目录（画图标、封面、截图）

[engine]
version = ">=0.3.2, <0.4"  # 支持的引擎版本，写法同插件（docs/plugins.md）；上限写到下一个小版本（见下面"引擎版本"）
plugins = ["tween"]        # 引擎自带的插件写名字；项目的插件写 plugins/ 下的目录名（或者相对路径）
```

## 3. `alia` 工具

`tools/alia.py`，在项目目录（或者它下面的任何目录）里运行：

```sh
alia new mygame            # 新项目：上面的布局，加一个能跑的小游戏和一个测试
alia run [--demo ...]      # 在 Alia Pad 模拟器里玩（devkit 的 acart run：和掌机一样的系统，Docker）；后面的参数交给游戏（--demo、--frames N、--stats……）
                           # 模拟器自己的选项交给它：--camera clip|scene|webcam|none、--camera-permission allow|ask|deny、--browser、--lang、--fresh……；-- 后面的全给游戏
alia test [-k name]        # 测试（pytest），在运行时镜像里的无头引擎里（devkit 的 acart exec）
alia exec tools/x.py ...   # 运行项目自己的工具，也在镜像里，游戏的模块和引擎都能 import（同 test 的 PYTHONPATH）
alia assets [--check]      # 从 pipeline/ 的源文件（glTF、PNG）构建 assets/：只构建变了的；--check 过时就失败（docs/import.md）
alia cart [--pc]           # 卡带：build/cart/（板子）并打包成 build/<name>.acart；--pc 只做模拟器的 build/cart-pc/（alia run 每次都做）
alia install | launch | stop | logs    # 板子上的卡带（用 Alia Pad devkit 的工具）
alia engine [pc|board]     # 只编译引擎模块（run、test、cart 需要时会自己做）
alia plugin check DIR      # 检查插件的 plugin.toml
```

- **引擎版本**：游戏留在做它时用的引擎版本上，升不升由游戏自己决定（卡带里带着自己的引擎，系统镜像里没有引擎，所以不同的
  游戏可以用不同的版本）。小版本（0.3 → 0.4）可能改接口，所以范围的上限写到下一个小版本（`<0.4`）。要锁住版本，用那个版本
  已发布的 wheel 里的 `alia`，不要用引擎源码：源码的版本号到发布时才改，可能已经含有下一个版本的改动。Megalith 就是这样留在
  0.3.2 上的（2026-12-23）。
- **引擎从哪来**：用 pip 装的 `alia`（`docs/getting-started.md`）用同版本编好的引擎，第一次用时从 GitHub release 下载到 `~/.cache/alia-engine/<版本>/`，不编译；从引擎源码运行的 `alia`（`tools/alia.py`）用那份源码编译，结果在源码的 `build/`（PC）和 `build-board/`（板子，交叉编译要板子的 sysroot：`ALIA_SYSROOT`），所有项目共用。`alia --version` 说是哪一种。
- **在哪里运行**：游戏、测试、工具和卡带美术的脚本都在 Alia Pad 的运行时镜像里（Docker），用掌机的 Python 3.13 和库，引擎是电脑的架构；电脑自己的 Python 只用来运行 `alia`。`test`、`exec` 和美术脚本把项目目录挂载成 `/work`（可写，是当前目录），所以给它们的路径要在项目里（比如 `/work/build/shot.png`）。
- **卡带的内容**（`alia cart`）：

  ```
  cart.toml + cart/ 里的其他文件
  content/             src/ 的内容（main.py 在这里）
  content/assets/      assets/
  content/python/      alia_engine（板子或 PC 的）、alia_kit、alia_pack、alia.toml 里的插件
  ```

  `main.py` 要把 `content/python` 放进 `sys.path`（`alia new` 生成的就有这一行）。
- **`run` 用卡带的布局**：每次把项目复制成 `build/cart-pc/`（引擎是电脑的架构），交给模拟器；模拟器只读地挂载这个目录，和板子上装好的卡带一样。
- **`test`、`exec` 用开发布局**：`build/dev/content/` 里，代码和资产是指向 `src/`、`assets/` 的相对链接（改了马上生效；建不了链接的系统上是复制），引擎和插件是复制的。测试的 `PYTHONPATH` 是 `content` 和 `content/python`，所以测试直接 `import` 游戏的模块。
- `art`：在镜像里无头运行，`PYTHONPATH` 同测试，参数是卡带目录（`/work/build/cart…`）；它把图写进去，`cart.toml` 的 `[art]` 引用它们。
