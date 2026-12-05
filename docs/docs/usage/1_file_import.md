---
title: File Import
---

**To import a file:**

- Click Import Media File on the File menu (or the '+' icon on the toolbar, or **Command/Ctrl + O**).
- Choose an audio or video file.
- Select a task, language, and the model settings.
- Click Run.
- When the transcription status shows 'Completed', double-click on the row (or select the row and click the '⤢' icon) to
  open the transcription.

## GigaAM Multilingual-v2

Choose **GigaAM Multilingual-v2** for on-device file transcription on the CPU. Buzz downloads
and verifies the [ONNX INT8 model](https://huggingface.co/ai-babai/gigaam-multilingual-v2-onnx/tree/2ba2f3882940b11703320abcbf3163b0247a57ef)
on first use (~811 MB). You can also download or remove it in **Preferences → Models**.
After the download, transcription works offline.

Choose **Detect Language** to run without a language hint, or pick one of 21
supported languages. GigaAM supports TXT, SRT and VTT export. Segment times
are approximate. When speakers switch languages without a pause, check the
transcript against the recording.

For dense multilingual speech, try **Short segments** before clicking **Run**.
This option is off by default. When enabled, GigaAM splits audio into shorter
segments before recognition, which can change the recognized text.

To resize subtitles after transcription, open the transcript and choose **Resize**. Leave
**Create new transcript** checked to keep the original, set the desired
subtitle length, then click **Resize**. Check the new cue boundaries during
playback before exporting SRT or VTT.

Live recording, the **Translate to English** task and word-level
timings are unavailable with this model. The transcript viewer can still
translate the finished text using its own translation settings.

## Available options

To reduce misspellings you can pass some commonly misspelled words in an `Initial prompt` that is available under `Advanced...` button. See this [guide on prompting](https://cookbook.openai.com/examples/whisper_prompting_guide#pass-names-in-the-prompt-to-prevent-misspellings).  


| Field              | Options             | Default | Description                                                                                                                                                                                                                          |
| ------------------ | ------------------- | ------- |--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Export As          | "TXT", "SRT", "VTT" | "TXT"   | Export file format                                                                                                                                                                                                                   |
| Word-Level Timings | Off / On            | Off     | If checked, the transcription will generate a separate subtitle line for each word in the audio. Combine words into subtitles afterwards with the [resize option](https://chidiwilliams.github.io/buzz/docs/usage/edit_and_resize).  |
| Extract speech     | Off / On            | Off     | If checked, speech will be extracted to a separate audio tack to improve accuracy.                                                                                                                             |

(See the [Live Recording section](https://chidiwilliams.github.io/buzz/docs/usage/live_recording) for more information about the task, language, and quality settings.)

[![Media File Import on Buzz](https://cdn.loom.com/sessions/thumbnails/cf263b099ac3481082bb56d19b7c87fe-with-play.gif)](https://www.loom.com/share/cf263b099ac3481082bb56d19b7c87fe "Media File Import on Buzz")

**💡 Tip:** It is recommended to always select language to transcribe to as automatic language detection may result in unexpected results.
