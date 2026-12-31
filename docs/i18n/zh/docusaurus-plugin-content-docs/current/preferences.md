---
title: 偏好设置
sidebar_position: 4
---

从菜单栏打开偏好设置窗口，或点击 `Ctrl/Cmd + ,`。

## 常规偏好设置

### 系统托盘

启用 **最小化到系统托盘** 后，最小化 Buzz 主窗口时 Buzz 会继续在系统托盘中运行。启用 **关闭到系统托盘** 后，关闭主窗口时 Buzz 也会继续运行。窗口隐藏期间，文件夹监控和排队中的转录任务会继续进行。

点击 Buzz 托盘图标，或从其菜单中选择 **显示 Buzz**，即可恢复窗口。从托盘菜单中选择 **退出** 可停止 Buzz 并关闭其工作进程。

这两个选项默认均关闭，并且需要系统托盘可用。如果系统托盘不可用，Buzz 会使用通常的最小化和关闭行为。

**最小化到系统托盘** 在 Linux Wayland 会话中不可用，因为 Wayland 不允许应用程序检测其窗口何时被最小化。请改用 **关闭到系统托盘**。

此功能自 `1.4.6` 版本起可用。

### OpenAI API 偏好设置

**API 密钥** - 用于验证 OpenAI API 请求的密钥。要获取 OpenAI 的 API 密钥，请参阅[此文章](https://help.openai.com/en/articles/4936850-where-do-i-find-my-openai-api-key)。

**基础 URL** - 默认情况下，所有请求都会发送到 OpenAI 公司提供的 API。他们的 API URL 是 `https://api.openai.com/v1/`。其他公司也提供了兼容的 API。你可以在[讨论页面](https://github.com/chidiwilliams/buzz/discussions/827)找到可用的 API URL 和可自行运行的服务列表。

**减少 GPU 内存占用** - 对 Huggingface、Faster Whisper 和 Whisper.cpp 转录使用略微压缩的模型版本，以减少所需的 GPU 内存。与高级偏好设置 `BUZZ_REDUCE_GPU_MEMORY` 作用相同。

### 默认导出文件名

设置文件转录的默认导出文件名。例如，值为 `{{ input_file_name }} ({{ task }}d on {{ date_time }})` 时，TXT 导出文件将默认保存为 `Input Filename (transcribed on 19-Sep-2023 20-39-25).txt`（输入文件名 (转录于 19-Sep-2023 20-39-25).txt）。

可用变量：

| 键                | 描述                                  | 示例                                                       |
| ----------------- | ------------------------------------- | ---------------------------------------------------------- |
| `input_file_name` | 导入文件的文件名                      | `audio`（例如，如果导入的文件路径是 `/path/to/audio.wav`） |
| `task`            | 转录任务                              | `transcribe`, `translate`                                  |
| `language`        | 语言代码                              | `en`, `fr`, `yo` 等                                        |
| `model_type`      | 模型类型                              | `Whisper`, `Whisper.cpp`, `Faster Whisper` 等              |
| `model_size`      | 模型大小                              | `tiny`, `base`, `small`, `medium`, `large` 等              |
| `date_time`       | 导出时间（格式：`%d-%b-%Y %H-%M-%S`） | `19-Sep-2023 20-39-25`                                     |

### 实时识别导出

实时识别导出可用于将 Buzz 与其他应用程序（如 OBS Studio）集成。
启用后，实时文本识别将在生成和翻译时导出到文本文件。

如果为实时录音启用了 AI 翻译，翻译后的文本也将导出到文本文件。
翻译文本的文件名将以 `.translated.txt` 结尾。

### 实时识别模式

有三种识别模式可用：

**下方追加** - 新句子将在现有内容下方添加，并在它们之间留有空行。最后一句话将位于底部。

**上方追加** - 新句子将在现有内容上方添加，并在它们之间留有空行。最后一句话将位于顶部。

**追加并修正** - 新句子将在现有转录内容的末尾添加，中间不留空行。此模式还会尝试修正之前转录句子末尾的错误。此模式需要更多的处理能力和更强大的硬件支持。

## 模型偏好设置

此部分用于下载新的转录模型和删除不再使用的模型。

对于 Whisper.cpp，你还可以添加任意数量的自定义模型。输入名称，然后添加电脑上已有的模型文件，或从 URL 下载 `.bin` 模型文件（使用 Huggingface 上“下载”按钮的链接）。每个自定义模型都会按名称显示在模型列表中，便于在它们之间切换。详情请参阅[自定义 Whisper.cpp 模型](./custom_whisper_cpp_models.md)。此功能自 1.4.6 版本起可用。

为提高转录速度和降低内存占用，你可以选择某些较大模型的量化版本，例如 `q_5` 版本。不同量化版本的 Whisper.cpp base 模型可在[此处获取](https://huggingface.co/ggerganov/whisper.cpp/tree/main)。不同语言的自定义模型请参阅[自定义模型](https://github.com/chidiwilliams/buzz/discussions/866)讨论页面。

[![模型偏好设置](https://raw.githubusercontent.com/chidiwilliams/buzz/main/share/screenshots/buzz-3.2-model-preferences.png)](https://www.loom.com/share/cf263b099ac3481082bb56d19b7c87fe "模型偏好设置")

## 文件夹监控偏好设置

文件夹监控可让 Buzz 自动转录音频和视频文件。Buzz 运行时，会监控一个文件夹，并转录其中出现的每个新媒体文件。

**开启文件夹监控** - 开启或关闭文件夹监控。其他选项仅在开启后可用。
选择输入文件夹和输出文件夹后，即开始监控文件。

**输入文件夹** - 要监控新文件的文件夹。子文件夹也会被监控。隐藏文件和文件夹会被忽略。
Buzz 会等待文件约 30 秒不再变化后再开始转录，因此仍在复制的文件不会被过早转录。

**输出文件夹** - 保存转录内容的文件夹。转录完成后，原始文件也会被移动到这里，因此不会被再次转录。如果此处已存在同名文件，被移动的文件会加上编号，例如 `Recording (1).m4a`。输入文件夹的子文件夹结构会被保留。输出文件夹不能是输入文件夹或其子文件夹。

**删除已处理的文件** - 转录完成后删除原始文件，而不是将其移动到输出文件夹。这些转录将无法进行音频播放。

**转录选项** - 用于监控文件夹中找到的文件的模型、任务、语言和导出格式。它们的工作方式与普通文件转录相同。

**说话人识别** - 启用后，转录完成后会识别说话人，并在导出的转录内容中添加说话人标签。转录会花费更长时间。此选项自 `1.4.6` 版本起可用。

## 高级偏好设置

为了简化新用户的偏好设置部分，一些更高级的设置可以通过操作系统环境变量进行配置。在启动 Buzz 之前，请在操作系统中设置必要的环境变量，或创建一个脚本来设置它们。

在 MacOS 和 Linux 上，创建 `run_buzz.sh`，内容如下：

```bash
#!/bin/bash
export VARIABLE=value
export SOME_OTHER_VARIABLE=some_other_value
buzz
```

在 Windows 上，创建 `run_buzz.bat`，内容如下：

```bat
@echo off
set VARIABLE=value
set SOME_OTHER_VARIABLE=some_other_value
"C:\Program Files (x86)\Buzz\Buzz.exe"
```

或者，你可以在操作系统设置中设置环境变量。更多信息请参阅[此指南](https://phoenixnap.com/kb/windows-set-environment-variable#ftoc-heading-4)或[此视频](https://www.youtube.com/watch?v=bEroNNzqlF4)。

### 可用变量

**BUZZ_WHISPERCPP_N_THREADS** - Whisper.cpp 模型使用的线程数。默认为可用 CPU 核心数的一半。

在具有 16 线程的笔记本电脑上，设置 `BUZZ_WHISPERCPP_N_THREADS=8` 可以使转录时间加快约 15%。
进一步增加线程数会导致转录时间变慢，因为并行线程的结果需要合并以生成最终答案。

**BUZZ_TRANSLATION_API_BASE_URL** - 用于翻译的 OpenAI 兼容 API 的基础 URL。

**BUZZ_TRANSLATION_API_KEY** - 用于翻译的 OpenAI 兼容 API 的密钥。

**BUZZ_MODEL_ROOT** - 存储模型文件的根目录。你也可以将 `HF_HOME` 设为同一文件夹，因为 Buzz 中使用的某些库会独立下载其模型。
默认为 [user_cache_dir](https://pypi.org/project/platformdirs/)。

**BUZZ_FAVORITE_LANGUAGES** - 以逗号分隔的支持语言代码列表，显示在语言列表顶部。

**BUZZ_DOWNLOAD_COOKIEFILE** - 用于下载私有视频或绕过反机器人保护的 [cookiefile](https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp) 的位置。

**BUZZ_FORCE_CPU** - 强制 Buzz 使用 CPU 而不是 GPU，适用于旧 GPU 速度较慢或 GPU 有问题的配置。示例用法：`BUZZ_FORCE_CPU=true`。

**BUZZ_REDUCE_GPU_MEMORY** - 对 Huggingface、Faster Whisper 和 Whisper.cpp 转录使用 8 位量化，以减少所需的 GPU 内存。示例用法：`BUZZ_REDUCE_GPU_MEMORY=true`。自 `1.4.0` 版本起可用。

**BUZZ_MERGE_REGROUP_RULE** - 合并带有单词级时间戳的转录时使用的自定义重新分组规则。更多可用选项的信息请参阅 [stable-ts 仓库](https://github.com/jianfch/stable-ts?tab=readme-ov-file#regrouping-methods)。

**BUZZ_DISABLE_TELEMETRY** - Buzz 会收集基本的操作系统名称和架构使用统计，以便更好地确定开发方向。此变量可用于禁用这些统计的收集。示例用法：`BUZZ_DISABLE_TELEMETRY=true`。

**BUZZ_DISABLE_UPDATE_CHECK** - 禁用更新检查。示例用法：`BUZZ_DISABLE_UPDATE_CHECK=true`。自 `1.4.5` 版本起可用。

**BUZZ_UPLOAD_URL** - 实时录制的转录内容和翻译可以上传到服务器以在网页上显示。将此变量设置为所需的上传 URL。你可以使用 [buzz-transcription-server](https://github.com/raivisdejus/buzz-transcription-server) 作为服务器。Buzz 将通过 `POST` 请求上传以下 `json`：`{"kind": "transcript", "text": "Sample transcript"}` 或 `{"kind": "translation", "text": "Sample translation"}`。示例用法：`BUZZ_UPLOAD_URL=http://localhost:5000/upload`。

**HF_ENDPOINT** - 在中国可通过设置 `HF_ENDPOINT=https://hf-mirror.com` 加快下载速度

遥测收集的数据示例：
```
Buzz: 1.3.0, locale: ('lv_LV', 'UTF-8'), system: Linux, release: 6.14.0-27-generic, machine: x86_64, version: #27~24.04.1-Ubuntu SMP PREEMPT_DYNAMIC Tue Jul 22 17:38:49 UTC 2,
```
**BUZZ_PARAGRAPH_SPLIT_TIME** - 将转录内容导出为文本时，按静音时长（毫秒）拆分段落并添加两个换行符。默认为 `2000`，即 2 秒。
