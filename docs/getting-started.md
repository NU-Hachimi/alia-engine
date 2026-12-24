# 开始做一个游戏

从零到一个能在 PC 上玩、能装到 Alia Pad 上的游戏。写游戏的接口看 `docs/api.md`，项目布局和 `alia` 的全部命令看 `docs/project.md`。

## 1. 准备（一次）

游戏、测试和工具都在 **Alia Pad 的运行时镜像**里运行：devkit 的 `acart` 在 Docker 里起一个和掌机一样的系统（同样的 Python 3.13、库、沙箱、手柄和平台规则），引擎随卡带装进去。所以电脑上只需要：

- **Docker**：Linux 上是 Docker Engine（或 Podman），Windows、macOS 上是 Docker Desktop。
- **Python 3.12 或更新**（只用来运行 `alia` 和 `acart` 这两个命令行工具；游戏、测试都不在它里面跑）。
- 要上板子的话：`adb`（Android platform-tools）。打包卡带也在运行时镜像里做，电脑上不用装别的。

```sh
python3 -m venv ~/.alia && . ~/.alia/bin/activate            # Windows：py -3.13 -m venv %USERPROFILE%\.alia，再 %USERPROFILE%\.alia\Scripts\activate
pip install https://github.com/NU-Hachimi/alia-engine/releases/download/v0.4.0/alia_engine-0.4.0-py3-none-any.whl
alia setup
```

`alia setup` 下载这个版本编好的引擎（给模拟器的；`alia setup --board` 连板子用的一起），并装上 Alia Pad devkit 的 `acart`（模拟器、打包、安装卡带的工具）。**不用编译任何东西。** 模拟器的镜像第一次 `alia run` 时自动拉取（约 300 MB）。

各个系统现在的情况：

| | `alia run`（模拟器） | `alia test`、`alia exec`（无头） | `alia cart`、上板子 |
|---|---|---|---|
| Linux | ✅ 有 Wayland 桌面时开窗口，否则在浏览器里 | ✅ | ✅ |
| Windows | 在浏览器里（Docker Desktop 没有 `/dev/uinput`，镜像在用户态模拟同一个手柄；还在真机上验证） | ✅ | ✅ |
| macOS | 在浏览器里，软件渲染（手柄同 Windows；还在真机上验证） | ✅（软件渲染） | ✅ |

要 Docker 的是 `alia run`、`test`、`exec`、卡带美术和打包（`alia cart`：每个系统都在镜像里打包，打出来的 `.acart` 一样）；`alia install`、`launch`、`logs` 只用 `adb`。在 Windows 上也可以全在 WSL2（Debian 13）里做，和 Linux 一样（USB 用 `usbipd-win` 接进 WSL）。

**板子**：刷好 Alia Pad 的开发镜像（v0.2.0-dev 或更新：引擎 0.4 的相机、体感、振动要用它的接口），开 adb，用 USB 连上电脑（`adb devices` 能看到它）。

## 2. 新项目

```sh
alia new mygame && cd mygame
alia run                  # 在模拟器里玩（键盘按 Alia Pad 平台的键位：devkit 的 docs/tools.md §2「键盘」）
alia test                 # 测试（pytest），在镜像里的无头引擎里跑
git init && git add -A && git commit -m "mygame"
```

`alia new` 生成推荐的布局（`docs/project.md` §1）和一个能跑的小游戏，`src/main.py` 就是 `docs/api.md` §0 的快速开始，从这里改起。

- **编辑器的补全和类型检查**：`alia new` 顺便写了 `pyrightconfig.json`，VS Code（Pylance）、pyright 这类编辑器读它，就认得 `alia_engine`（随引擎附带的 `alia_engine.pyi`：每个类、函数的参数和说明）、`alia_kit` 和你自己的模块。先 `alia setup --editor` 一次，让 `build/dev/` 有引擎（已有的项目也用它加上配置）。
- 改了 `src/` 的代码直接 `alia run`：每次都会把项目复制成 PC 版的卡带（`build/cart-pc/`）交给模拟器，没有编译这一步，很快。
- 美术工具做的模型和图片（glTF、PNG）用 `alia assets` 变成资源包（`docs/import.md`）。
- 项目自己的工具（截图、回归快照、生成资产……）用 `alia exec tools/x.py`：在同一个镜像里跑，能 `import` 游戏的模块和引擎，项目目录可写（镜像里是 `/work`）。镜像里有 pytest 和 pyflakes。
- 资产（`.apak` 资源包、`.wav`、`.json`）放 `assets/`，游戏从 `content/assets/` 读（`docs/project.md` §1）。资源包可以在代码里生成（`alia_pack`），也可以由项目的 `pipeline/` 做好提交进来。
- 用插件：在 `alia.toml` 的 `[engine] plugins` 里写上（`docs/plugins.md`）。

## 3. 上板子

```sh
alia cart                 # build/cart/ 和 build/mygame.acart（板子用的引擎第一次用时下载）
alia install              # 装到板子上
alia launch               # 在板子上启动（会停掉前台正在跑的卡带）
alia logs                 # 看它的输出；alia stop 停掉
```

- 卡带清单 `cart/cart.toml` 的格式（标题、操作、分辨率、图标和截图、存档配额）见 Alia Pad devkit 的卡带文档。
- 模拟器里跑的和板子上跑的是同一个卡带目录，只是引擎模块是电脑的架构（x86_64；ARM 的电脑上就是板子的 aarch64）。

## 4. 引擎的版本

`alia` 和它用的引擎是同一个版本（`alia --version`）。Python 的版本跟着 Alia Pad 的平台走：平台 1.x 是 3.13，以后换了 Python 平台会升到 2.0。换版本就装另一个版本的 wheel（`pip install` 那个版本的 URL），`alia setup` 再下载对应的引擎。项目的 `alia.toml` 写它支持哪些版本（`[engine] version = ">=0.3, <0.4"`：小版本可能改接口，上限写到下一个小版本，`docs/project.md`），不对时 `alia` 会直接说。每个版本改了什么在 GitHub 的 Releases 页面。

## 5. 改引擎、写原生代码的人

不用上面的 wheel，直接用引擎的源码：

```sh
git clone https://github.com/NU-Hachimi/alia-engine.git && cd alia-engine
python3 tools/alia.py setup       # 在 ~/.local/bin 放一个指向这个源码的 alia；之后项目里的 alia run / test 都从源码编译
```

- 编译要 CMake ≥ 3.24、clang、Ninja、SDL3、EGL 和 GLES 的开发包、Python 3.13（README 的"构建和运行"）。`alia run` 用的模块在 Debian 13 的容器里编（和发布的一样，`tools/release/Dockerfile`），所以还要 Docker。
- 板子的交叉编译要板子的 sysroot：devkit 的 `sysroot/fetch.sh` 生成（默认 `sysroot/out/aarch64`，约 580 MB），然后 `export ALIA_SYSROOT=<那个目录>`；引擎用自己的 `cmake/aarch64-board.cmake`，C/C++ 的卡带可以用 devkit 的 `sysroot/toolchain-aarch64.cmake`。
- 在板子上跑引擎自己的测试：`tools/board-deploy.sh`（`docs/architecture.md` §5.1）。
- 发布一个版本：`tools/release.sh`（两种平台的模块在 Debian 13 容器里编，`--publish` 建 GitHub release）。
