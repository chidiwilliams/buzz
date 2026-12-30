---
title: 介绍
sidebar_position: 1
---

在您的个人电脑上离线转录和翻译音频。由 OpenAI 的 [Whisper](https://github.com/openai/whisper) 提供支持。

:::info
Buzz 是一款需要[安装到电脑上](installation.md)的桌面应用。
将音频或视频文件上传到 GitHub issue **不会**进行转录。
:::

![MIT License](https://img.shields.io/badge/license-MIT-green)
[![CI](https://github.com/chidiwilliams/buzz/actions/workflows/ci.yml/badge.svg)](https://github.com/chidiwilliams/buzz/actions/workflows/ci.yml)
[![codecov](https://codecov.io/github/chidiwilliams/buzz/branch/main/graph/badge.svg?token=YJSB8S2VEP)](https://codecov.io/github/chidiwilliams/buzz)
![GitHub release (latest by date)](https://img.shields.io/github/v/release/chidiwilliams/buzz)
[![Github all releases](https://img.shields.io/github/downloads/chidiwilliams/buzz/total.svg)](https://GitHub.com/chidiwilliams/buzz/releases/)

## 功能

- 导入音频和视频文件，并将转录内容导出为 TXT、SRT 和 VTT 格式（[演示](https://www.loom.com/share/cf263b099ac3481082bb56d19b7c87fe)）
- 从电脑麦克风转录和翻译为文本（资源密集型，可能无法实时完成，[演示](https://www.loom.com/share/564b753eb4d44b55b985b8abd26b55f7)）
  - 演示窗口，方便在活动和演讲中使用
  - 通过兼容 OpenAI API 的 AI 实现[实时翻译](https://chidiwilliams.github.io/buzz/zh/docs/usage/translations)
- [高级转录查看器](https://chidiwilliams.github.io/buzz/zh/docs/usage/transcription_viewer)，支持搜索、播放控制和速度调节
- **智能界面**：支持按条件显示并记住状态
- **专业控制**：包括循环片段、跟随音频和键盘快捷键
- 支持 [Whisper](https://github.com/openai/whisper#available-models-and-languages)、
  [Whisper.cpp](https://github.com/ggerganov/whisper.cpp)（支持 Vulkan GPU 加速）、[Faster Whisper](https://github.com/guillaumekln/faster-whisper)、
  [Whisper 兼容的 Hugging Face 模型](https://huggingface.co/models?other=whisper)、[Parakeet 模型](https://huggingface.co/models?sort=trending&search=parakeet)、[Qwen3-ASR 模型](https://huggingface.co/models?sort=trending&search=qwen+asr+hf)、[VibeVoice ASR 模型](https://huggingface.co/models?sort=trending&search=vibevoice+hf+)、[FunASR 模型](https://huggingface.co/models?sort=trending&search=fun-asr+hf) 以及
  [OpenAI Whisper API](https://platform.openai.com/docs/api-reference/introduction)
- [命令行界面](#命令行界面)
- 转录前语音分离，提升嘈杂音频的准确性
- 转录媒体中的[说话人识别](https://chidiwilliams.github.io/buzz/zh/docs/usage/speaker_identification)
- 支持 Mac、Windows 和 Linux
