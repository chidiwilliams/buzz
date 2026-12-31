---
title: 常见问题（FAQ）
sidebar_position: 5
---

### 1. 模型存储在哪里？

模型存储在以下位置：

- Linux: `~/.cache/Buzz`
- Mac OS: `~/Library/Caches/Buzz`
- Windows: `%USERPROFILE%\AppData\Local\Buzz\Buzz\Cache`

将上述路径粘贴到文件管理器中即可访问模型，或者在下载某个模型后前往 `帮助 -> 偏好设置 -> 模型` 并点击 `显示文件位置` 按钮。

### 2. 如果转录速度太慢，我可以尝试什么？

语音识别需要大量计算资源，因此你可以尝试使用较小的 Whisper 模型，或者在你的电脑上使用 Whisper.cpp 模型运行语音识别。如果你的电脑配备了至少 6GB 显存的 GPU，可以尝试使用 Faster Whisper 模型。

Buzz 还支持使用 OpenAI API 在远程服务器上进行语音识别。要使用此功能，你需要在“偏好设置”中设置 OpenAI API 密钥。详情请参见[偏好设置](https://chidiwilliams.github.io/buzz/zh/docs/preferences)部分。

如果你使用的是 Buzz `1.4.6` 或更高版本，并且配有 Nvidia GPU，请前往 `帮助 -> 关于 Buzz` 安装 CUDA 加速。

### 3. 如何录制系统音频？

要转录系统音频，你需要配置虚拟音频设备，并将希望转录的应用程序输出连接到该虚拟扬声器。然后，你可以在 Buzz 中选择该设备作为音源。详情请参见[使用指南](https://chidiwilliams.github.io/buzz/zh/docs/usage/live_recording)部分。

相关工具：

- Mac OS - [BlackHole](https://github.com/ExistentialAudio/BlackHole)。
- Windows - [VB CABLE](https://vb-audio.com/Cable/)
- Linux - [PulseAudio Volume Control](https://wiki.ubuntu.com/record_system_sound)

### 4. 我应该使用哪个模型？

选择模型大小取决于你的硬件和使用场景。较小的模型运行速度更快，但准确性较低；较大的模型更准确，但需要更强的硬件或更长的转录时间。

在选择大模型时，请参考以下信息。“Large”是最早发布的较旧模型；“Large-V2”是后续改进版，准确性更高，对某些语言来说被认为最稳健可靠；“Large-V3”是最新的模型，在许多情况下准确性最佳，但有时会产生幻觉或编造音频中从未出现过的词；“Turbo”模型则在速度和准确性之间取得了良好的平衡。要确定哪个模型最适合你的需求，唯一可靠的方法是在你的语言上逐一测试。

除了选择合适的模型大小，你还可以选择 Whisper 类型。
- **Whisper** 是 OpenAI 最初的实现，准确但速度较慢，并且需要大量内存。
- **Faster Whisper** 是优化后的实现，比普通 Whisper 快几个数量级，而且需要更少的内存。如果你有至少 6GB 显存的 Nvidia GPU，请使用此选项。
- **Whisper.cpp** 是优化的 C++ 实现，速度较快、效率较高，并且可以使用任何品牌的 GPU。Whisper.cpp 即使在一台带集成显卡的现代笔记本电脑上也能进行实时转录，也可以仅使用 CPU 运行。如果你没有 Nvidia GPU，请使用此选项。这是在 Mac 上使用的最佳选择。
- **HuggingFace** 选项是 `Transformers` 的实现，它的优点是可以支持各种可能针对特定语言优化的自定义模型。
  - 自 `1.4.0` 版本起，此选项还支持 Meta AI 的 [MMS](https://ai.meta.com/blog/multilingual-model-speech-recognition/) 系列模型（支持超过 1000 种世界语言），以及对 Whisper 模型的 [PEFT](https://github.com/huggingface/peft) 调整。
  - 自 `1.4.5` 版本起，还支持 [Parakeet](https://huggingface.co/models?sort=trending&search=parakeet)、[Qwen3-ASR](https://huggingface.co/models?sort=trending&search=qwen+asr+hf) 和 [VibeVoice ASR](https://huggingface.co/models?sort=trending&search=vibevoice+hf+) 模型。
  - 使用 Qwen3-ASR 后端进行英语转录时，请选择 **HuggingFace**，输入 [`oruk/oruk-fourier-2b`](https://huggingface.co/oruk/oruk-fourier-2b) 作为模型 ID，并选择 **English**。其权重采用 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) 许可。
  - 自 `1.4.6` 版本起，[Orukeet](https://huggingface.co/oruk/orukeet) 是适用于 25 种语言的 Parakeet TDT 微调模型（CC BY-SA 4.0）。请使用 `oruk/orukeet` 作为模型 ID。
  - 自 `1.4.6` 版本起，还支持适用于中文、英语和日语的 [FunASR Nano](https://huggingface.co/FunAudioLLM/Fun-ASR-Nano-2512-hf) 模型。请使用 `FunAudioLLM/Fun-ASR-Nano-2512-hf` 作为模型 ID。

名称中包含 `.En` 的模型仅适用于英语，不能用于其他语言。

### 5. 如何使用 GPU 加速以提高转录速度？

在 Linux 上，Nvidia GPU 开箱即支持 GPU 加速。如果仍然遇到问题，请安装 [CUDA 12](https://developer.nvidia.com/cuda-downloads)、[cuBLASS](https://developer.nvidia.com/cublas) 和 [cuDNN](https://developer.nvidia.com/cudnn)。

在 Windows 上，GPU 支持已包含在安装程序 `.exe` 中。需要 CUDA 12，使用旧版 CUDA 的电脑将使用 CPU。请参阅[此说明](https://github.com/chidiwilliams/buzz/blob/main/CONTRIBUTING.md#gpu-support)了解如何启用 CUDA GPU 支持。

### 6. 如何修复 `Unanticipated host error[PaErrorCode-9999]`？

请检查是否有任何系统设置阻止应用访问麦克风。

在 Windows 上，请在“设置 -> 隐私 -> 麦克风”中检查 Buzz 是否有权使用麦克风。

请参考此视频中的方法 1：https://www.youtube.com/watch?v=eRcCYgOuSYQ

对于方法 2，无需卸载防病毒软件，但可以查看是否可以暂时禁用它，或者是否有相关设置可能阻止 Buzz 访问麦克风。

### 7. 可以在没有互联网的计算机上使用 Buzz 吗？

可以，只要你在另一台有网络的计算机上下载所需的模型，并手动将它们移到离线计算机上，Buzz 就可以在无网络连接的情况下使用。查找模型存储位置的最简单方法是前往 `帮助 -> 偏好设置 -> 模型`，然后下载某个模型并点击“显示文件位置”按钮。这会打开存储模型的文件夹。将模型文件夹复制到离线计算机上的相同位置即可。例如，在 Linux 上，它位于你主目录下的 `.cache/Buzz/models`。

另请查看 [`scripts/download-models.py`](https://github.com/chidiwilliams/buzz/blob/main/scripts/download-models.py)。这是一个可以帮助你为离线使用准备模型缓存的脚本。

### 8. Buzz 崩溃了，怎么办？

如果模型下载不完整或已损坏，Buzz 可能会崩溃。请尝试在 `帮助 -> 偏好设置 -> 模型` 中删除已下载的模型文件，然后重新下载。

如果这没有帮助，请检查日志文件中的错误并[报告问题](https://github.com/chidiwilliams/buzz/issues)，以便我们修复。如果可能，请在问题中附上日志文件。要进入日志文件夹，请前往 `帮助 -> 关于 Buzz` 并点击 `显示日志` 按钮。

另外请注意，Buzz 需要 CPU 支持 AVX2，非常老的电脑不受支持。

### 9. 哪里可以获取最新的开发版本？

最新的开发版本包含最新的错误修复和最新功能。如果你喜欢尝试新事物，建议尝试最新的开发版本，因为它们在发布给所有人之前需要经过一些测试。

- 请按以下步骤操作：
  1. 访问[构建页面](https://github.com/chidiwilliams/buzz/actions/workflows/ci.yml?query=branch%3Amain)
  2. 点击列表中最近一次成功构建的链接
  3. 在构建页面向下滚动到“Artifacts”部分
  4. 下载安装文件。请注意，你需要登录 GitHub 才能看到下载链接。
  ![最新构建示例](https://chidiwilliams.github.io/buzz/img/latest-development-build.jpeg "最新构建示例")

- **Linux** 用户可以按照上述说明获取最新的 AppImage 版本，或者运行此命令 `sudo snap install buzz --edge`

### 10. 为什么从 Flatpak 安装的 Buzz 没有应用我的系统主题？

对于 Gnome 环境下的深色主题，你可能需要安装 `gnome-themes-extra` 软件包并设置以下偏好：
```
gsettings set org.gnome.desktop.interface gtk-theme Adwaita-dark
gsettings set org.gnome.desktop.interface color-scheme prefer-dark
```

如果从 Flatpak Linux 应用商店安装的 Buzz 没有应用系统主题，请确保所需主题位于 `~/.themes` 文件夹中。

你可能需要将系统主题复制到此文件夹 `cp -r /usr/share/themes/ ~/.themes/`，并授予 Flatpak 访问此文件夹的权限 `flatpak override --user --filesystem=~/.themes`。

在 Fedora 上，运行以下命令安装必要的软件包：
`sudo dnf install gnome-themes-extra qadwaitadecorations-qt{5,6} qt{5,6}-qtwayland`

### 11. Buzz 内部使用了哪些库？

Buzz 内部使用了许多优秀的库和工具。以下是我们非常高兴能采用的几个：
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp)
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- [transformers](https://github.com/huggingface/transformers)
- [stable-ts](https://github.com/jianfch/stable-ts)
- [srt_equalizer](https://github.com/peterk/srt_equalizer)
- [whisper-diarization](https://github.com/MahmoudAshraf97/whisper-diarization)
