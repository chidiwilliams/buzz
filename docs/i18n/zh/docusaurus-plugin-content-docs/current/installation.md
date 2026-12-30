---
title: 安装
sidebar_position: 2
---

要安装 Buzz，请下载适用于您操作系统的最新版本。Buzz 支持 **Mac**、**Windows** 和 **Linux**。

### macOS

从 [SourceForge](https://sourceforge.net/projects/buzz-captions/files/) 下载 `.dmg` 文件。

> **Intel 芯片 Mac：** Buzz 现在需要 Apple 芯片。最后一个支持 Intel Mac 的版本是 **1.4.5**。

### Windows

从 [SourceForge](https://sourceforge.net/projects/buzz-captions/files/) 下载安装文件。

应用程序未获得签名，安装时会收到警告弹窗。选择 `更多信息` -> `仍然运行`。

## Linux

Buzz 可通过 [Flatpak](https://flathub.org/apps/io.github.chidiwilliams.Buzz) 或 [Snap](https://snapcraft.io/buzz) 安装。

安装 Flatpak：
```shell
flatpak install flathub io.github.chidiwilliams.Buzz
```

[![Download on Flathub](https://flathub.org/api/badge?svg&locale=en)](https://flathub.org/en/apps/io.github.chidiwilliams.Buzz)

安装 Snap：
```shell
sudo apt-get install libportaudio2 libcanberra-gtk-module libcanberra-gtk3-module
sudo snap install buzz
sudo snap connect buzz:password-manager-service
```

[![Get it from the Snap Store](https://snapcraft.io/static/images/badges/en/snap-store-black.svg)](https://snapcraft.io/buzz)

## PyPI

```shell
pip install buzz-captions
python -m buzz
```

在 Linux 上，请安装可能缺少的系统依赖：
```
sudo apt-get install --no-install-recommends libyaml-dev libtbb-dev libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-xinerama0 libxcb-shape0 libxcb-cursor0 libportaudio2 gettext libpulse0 ffmpeg
```
在 Ubuntu 24.04 之前的版本上，请安装 `sudo apt-get install --no-install-recommends libegl1-mesa`


## CUDA GPU 加速

从 `1.4.6` 版本起，Nvidia CUDA GPU 加速不再包含在 Buzz 的基础安装包中，在 Linux 和 Windows 上需要单独安装。如果检测到 Nvidia GPU，Buzz 会提示您安装；您也可以手动前往 `帮助 -> 关于 Buzz -> 安装 CUDA 加速` 安装 CUDA 支持。`whisper.cpp` 以及没有 Nvidia GPU 的用户无需安装 CUDA。
