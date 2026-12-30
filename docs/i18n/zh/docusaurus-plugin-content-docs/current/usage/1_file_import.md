---
title: 文件导入
---

**若要导入文件：**

- 点击“文件”菜单中的“导入媒体文件”（或者点击工具栏上的“+”图标，也可以使用快捷键 **Command/Ctrl + O**）。
- 选择一个音频或视频文件。
- 选择任务、语言和模型设置。
- 点击“运行”。
- 当转录状态显示为“已完成”时，双击该行（或者选中该行后点击“⤢”图标）即可打开转录内容。

**可用选项：**

为减少拼写错误，您可以在 `高级...` 按钮下的 `初始提示` 中填写一些常见的易拼错词汇。请参阅这份[提示指南](https://cookbook.openai.com/examples/whisper_prompting_guide#pass-names-in-the-prompt-to-prevent-misspellings)。


| 字段         | 选项                | 默认值 | 描述                                                                                                     |
| ------------ | ------------------- | ------ | -------------------------------------------------------------------------------------------------------- |
| 导出格式     | "TXT"、"SRT"、"VTT" | "TXT"  | 导出文件的格式                                                                                           |
| 单词级时间戳 | 关闭 / 开启         | 关闭   | 若勾选此项，转录内容将为音频中的每个单词生成单独的字幕行。之后可以使用[调整选项](https://chidiwilliams.github.io/buzz/zh/docs/usage/edit_and_resize)将单词合并成字幕。 |
| 提取语音     | 关闭 / 开启         | 关闭   | 若勾选此项，语音将被提取到单独的音轨中以提高准确性。                                                     |

（有关任务、语言和质量设置的更多信息，请参阅[实时录制部分](https://chidiwilliams.github.io/buzz/zh/docs/usage/live_recording)。）

[![Buzz 中的媒体文件导入](https://cdn.loom.com/sessions/thumbnails/cf263b099ac3481082bb56d19b7c87fe-with-play.gif)](https://www.loom.com/share/cf263b099ac3481082bb56d19b7c87fe "Buzz 中的媒体文件导入")

**💡 提示：** 建议始终手动选择要转录的语言，因为自动语言检测可能会产生意外结果。
