---
title: 命令行界面 (CLI)
sidebar_position: 5
---

## 命令

### `add`

启动一个新的转录任务。

```
Usage: buzz add [options] [file url file...]

Options:
  -t, --task <task>              The task to perform. Allowed: translate,
                                 transcribe. Default: transcribe.
  -m, --model-type <model-type>  Model type. Allowed: whisper, whispercpp,
                                 huggingface, fasterwhisper, openaiapi. Default:
                                 whisper.
  -s, --model-size <model-size>  Model size. Use only when --model-type is
                                 whisper, whispercpp, or fasterwhisper. Allowed:
                                 tiny, base, small, medium, large. Default:
                                 tiny.
  --hfid <id>                    Hugging Face model ID. Use only when
                                 --model-type is huggingface. Example:
                                 "openai/whisper-tiny"
  -l, --language <code>          Language code. Allowed: af (Afrikaans), am
                                 (Amharic), ar (Arabic), as (Assamese), az
                                 (Azerbaijani), ba (Bashkir), be (Belarusian),
                                 bg (Bulgarian), bn (Bengali), bo (Tibetan), br
                                 (Breton), bs (Bosnian), ca (Catalan), cs
                                 (Czech), cy (Welsh), da (Danish), de (German),
                                 el (Greek), en (English), es (Spanish), et
                                 (Estonian), eu (Basque), fa (Persian), fi
                                 (Finnish), fo (Faroese), fr (French), gl
                                 (Galician), gu (Gujarati), ha (Hausa), haw
                                 (Hawaiian), he (Hebrew), hi (Hindi), hr
                                 (Croatian), ht (Haitian Creole), hu
                                 (Hungarian), hy (Armenian), id (Indonesian), is
                                 (Icelandic), it (Italian), ja (Japanese), jw
                                 (Javanese), ka (Georgian), kk (Kazakh), km
                                 (Khmer), kn (Kannada), ko (Korean), la (Latin),
                                 lb (Luxembourgish), ln (Lingala), lo (Lao), lt
                                 (Lithuanian), lv (Latvian), mg (Malagasy), mi
                                 (Maori), mk (Macedonian), ml (Malayalam), mn
                                 (Mongolian), mr (Marathi), ms (Malay), mt
                                 (Maltese), my (Myanmar), ne (Nepali), nl
                                 (Dutch), nn (Nynorsk), no (Norwegian), oc
                                 (Occitan), pa (Punjabi), pl (Polish), ps
                                 (Pashto), pt (Portuguese), ro (Romanian), ru
                                 (Russian), sa (Sanskrit), sd (Sindhi), si
                                 (Sinhala), sk (Slovak), sl (Slovenian), sn
                                 (Shona), so (Somali), sq (Albanian), sr
                                 (Serbian), su (Sundanese), sv (Swedish), sw
                                 (Swahili), ta (Tamil), te (Telugu), tg (Tajik),
                                 th (Thai), tk (Turkmen), tl (Tagalog), tr
                                 (Turkish), tt (Tatar), uk (Ukrainian), ur
                                 (Urdu), uz (Uzbek), vi (Vietnamese), yi
                                 (Yiddish), yo (Yoruba), zh (Chinese). Leave
                                 empty to detect language.
  -p, --prompt <prompt>          Initial prompt.
  -w, --word-timestamps          Generate word-level timestamps.
  -e, --extract-speech           Extract speech from audio before transcribing.
  --identify-speakers            Identify speakers in the audio. Cli option available since version 1.4.6.
  --speaker-count <count>        Number of speakers in the audio. Implies
                                 --identify-speakers. Cli option available since version 1.4.6.
  --speaker-diarizer <diarizer>  Speaker diarizer algorithm. Allowed: msdd,
                                 sortformer. Default: msdd. Implies
                                 --identify-speakers. Cli option available since version 1.4.6.
  --openai-token <token>         OpenAI access token. Use only when
                                 --model-type is openaiapi. Defaults to your
                                 previously saved access token, if one exists.
  -d, --output-directory <directory>
                                 Output directory. Defaults to the directory of
                                 the input file.
  --srt                          Output result in an SRT file.
  --vtt                          Output result in a VTT file.
  --txt                          Output result in a TXT file.
  --hide-gui                     Hide the main application window.
  -h, --help                     Displays help on commandline options.
  --help-all                     Displays help including Qt specific options.
  -v, --version                  Displays version information.

Arguments:
  files or urls                  Input file paths or urls.
```

所有文件均转录成功时，退出状态码为 `0`；只要有一个文件未能转录，则为 `1`。
如果输出文件无法写入，只会记录到日志中，不会影响退出状态码。

**示例**：

```shell
# 转录单个文件，并将转录文本作为 TXT 文件保存在其旁边
buzz add --txt interview.mp3

# 一次转录多个文件，它们将依次处理。
# 自 1.4.6 版本起支持多个输入文件
buzz add --txt lecture-1.mp3 lecture-2.mp3 lecture-3.mp3

# 将整个文件夹的录音转录到单独的输出文件夹
buzz add --srt --output-directory ./subtitles recordings/*.mp4

# 使用 OpenAI API 将法语音频翻译为英语
buzz add --task translate --language fr --model-type openaiapi meeting-fr.mp3

# 使用 Whisper.cpp "small" 模型转录视频，并导出 SRT 和 VTT 字幕
buzz add --model-type whispercpp --model-size small --srt --vtt presentation.mp4

# 转录采访并在转录内容中标记每位说话人。
# 自 1.4.6 版本起提供说话人识别选项
buzz add --txt --identify-speakers interview.mp3

# 在已知说话人数量时识别说话人（隐含 --identify-speakers）
buzz add --srt --speaker-count 3 panel-discussion.mp4

# 使用 Sortformer 说话人分离算法识别说话人（隐含 --identify-speakers）
buzz add --txt --speaker-diarizer sortformer podcast.mp3

# 不打开程序窗口，转录 YouTube 视频
buzz add --txt --hide-gui https://www.youtube.com/watch?v=dQw4w9WgXcQ
```
