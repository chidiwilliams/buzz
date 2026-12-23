---
title: Plugins
---

Plugins are available since Buzz version **1.4.5**.

Plugins extend Buzz's transcription pipeline without requiring changes to the core application. They can process audio before transcription, modify transcription results, and run custom actions after a transcription is saved (such as exporting to additional formats or generating summaries). Since Buzz **1.4.6** plugins can also add new speech recognition engines.

**To manage plugins:**

- Open **Help → Plugins**.
- Enable or disable individual plugins using the toggle next to each one.
- Drag plugins to change the order they run in.
- Click the settings icon next to a plugin to configure its options.
- Add a community plugin by clicking **Add by URL** and pasting a link to a `.zip` file.

## Built-in plugins

### AI Summary

Generates a summary of the transcript using an OpenAI-compatible API (e.g. OpenAI, Ollama) and saves it to the transcript's Notes field and/or a text file next to the source audio. Requires an API key and base URL.

### Enhanced Language Detection

Automatically detects the spoken language before transcription begins using a local Whisper model. Useful when transcribing files with unknown languages. Can optionally download the tiny Whisper model if no local model is available.

### GigaAM speech recognition

*Available since Buzz version **1.4.6**.*

Adds the **GigaAM** engine to the **Model** list of file import, folder watch and live recording. GigaAM Multilingual-v2 runs on the CPU and supports 21 languages, including Bashkir, Tatar and Kazakh, where it is often much more accurate than Whisper. The model (811 MB) is downloaded from Hugging Face the first time you use it.

When GigaAM is selected you can pick the language (or let it detect the language) and the maximum segment length. The number of CPU threads it uses is set in the plugin's settings.

### FonadaLabs Kapture 3.1

Adds a cloud transcription engine for Indian languages. Audio is sent to FonadaLabs only when this engine is selected. A FonadaLabs API key is required.

### Export to DOCX

Exports the completed transcript to a Microsoft Word `.docx` file. Timestamps can optionally be included. No extra dependencies required.

### Re-export after editing

*Available since Buzz version **1.4.6**.*

Exports a transcript again after you change it in the transcript viewer. When you close the viewer of a transcript you edited, it is exported in the same formats (TXT, SRT, VTT) and to the same folder you chose when transcribing it.

### Resize Transcript

Automatically regroups word-level transcript segments into subtitle-sized chunks after transcription. Supports merging by silence gaps, splitting on punctuation, and enforcing a maximum subtitle length. Requires word-level timings to be enabled on the transcription.

### Skip Already Transcribed

Skips transcription if results for the imported file have already been produced. Supports two detection methods (both can be enabled at the same time):

- **Check for existing result files** *(enabled by default)* — looks for a `.txt`, `.srt`, or `.vtt` file matching the audio filename in the same folder. If found, the existing transcript is imported and the file is marked as **Skipped** without re-running the model.
- **Check in transcription database** — checks whether this filename already has a completed transcription in Buzz's database. If found, the prior transcript segments are copied to the new entry and the file is marked as **Skipped**.

This is useful when re-importing a folder of files where some have already been transcribed, or when watching a folder automatically.

## Transcription engines from plugins

*Available since Buzz version **1.4.6**.*

A plugin can add speech recognition engines. Once the plugin is enabled, its engines are listed by name in the **Model** drop-down of the file import, folder watch and live recording windows, next to Whisper.cpp, Faster Whisper and the other built-in engines. Disabling the plugin removes them again.

Depending on what the engine offers, selecting it shows:

- a **model** choice; the model is downloaded with progress the first time it is used;
- a **language** choice, with **Detect Language** if the engine can detect it;
- the engine's own **options**, such as the segment length.

Buzz remembers the model, language and options you chose for each engine. Transcriptions made with a plugin engine go through the other plugins as usual, so e.g. Export to DOCX or AI Summary work with them too.

## Building your own plugin

The built-in plugins are a good starting point for writing a custom plugin. Browse the source code in [buzz/plugins](https://github.com/chidiwilliams/buzz/tree/main/buzz/plugins) to see how they are structured and which hooks they use. Alternatively point your AI coding agent to this folder and ask to crete the plugin you need.

### Plugin hooks

A plugin implements the hooks it needs. Each hook runs at a set point:

| Hook | When it runs | Available since |
|------|--------------|-----------------|
| `check_skip` | Before transcription. Can skip it and provide the result instead. | 1.4.5 |
| `before_transcription` | Before transcription. Can process or replace the audio. | 1.4.5 |
| `after_transcription` | After transcription, before the result is saved. Can change the result. | 1.4.5 |
| `on_complete` | After the result is saved. For actions such as exporting or summarizing. | 1.4.5 |
| `on_viewer_closed` | After the user closes a transcript's viewer window. Tells the plugin whether the transcript was changed while it was open, e.g. to export the edited transcript. | 1.4.6 |

To add a speech recognition engine, a plugin returns `TranscriptionEngine` objects from its `transcription_engines` method (since 1.4.6). An engine lists its models, languages and options, downloads its model and transcribes files and, optionally, live recordings. The bundled GigaAM plugin ([buzz/plugins/gigaam](https://github.com/chidiwilliams/buzz/tree/main/buzz/plugins/gigaam)) is a complete example, and [buzz/plugins/AGENTS.md](https://github.com/chidiwilliams/buzz/blob/main/buzz/plugins/AGENTS.md) documents the API.

If you build something useful, please share it with the Buzz community! Open a [GitHub Discussion](https://github.com/chidiwilliams/buzz/discussions) or submit a pull request to have your plugin considered for inclusion as a built-in.
