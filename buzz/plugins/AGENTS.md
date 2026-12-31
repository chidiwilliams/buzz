# Buzz Plugin System — Guide for Agents

This document explains how the Buzz plugin system works and how to create new
plugins. Read it fully before adding or modifying a plugin.

## Overview

Plugins extend the transcription pipeline without modifying Buzz's core. A
plugin is a **folder** containing a `plugin.py` entry module that defines exactly
one subclass of `BuzzPlugin`. Plugins can:

- Process / replace the **source audio** before transcription.
- Modify or replace the **transcription result** (segments) after transcription.
- React when the user **closes the transcription viewer**, e.g. to export a
  transcript they edited.
- Run **custom code** and import parts of Buzz.
- Add **speech recognition engines** that users pick in the transcription
  dialogs, with their own models, languages and options (since 1.4.6, see
  "Transcription engines" below).
- Declare **pip dependencies** that get installed into the user cache when the
  plugin is enabled.
- Expose **configuration** fields (text, multi-line text, checkbox, password,
  choice, integer, decimal) shown in a generated settings dialog.
- Provide **localized** names/descriptions/labels.

### Where plugins live

- Bundled plugins ship in `buzz/plugins/<plugin_id>/` (this directory). They are
  copied into the user-writable folder on first launch — see
  `loader.BUNDLED_PLUGIN_IDS` and `loader.copy_bundled_plugins()`.
- Installed plugins live in `<user_cache_dir>/Buzz/plugins/<plugin_id>/`.
- Plugin dependencies install into `<user_cache_dir>/Buzz/plugins_deps/` which is
  added to `sys.path`.

Users manage plugins from **Help → Plugins**: add by URL (a `.zip`),
enable/disable, reorder execution, edit settings.

## Architecture (key files)

- `base.py` — the plugin contract: `BuzzPlugin`, `PluginMetadata`, `ConfigField`,
  `ConfigFieldType`, `PluginContext`, and `plugin_gettext` (localization).
- `loader.py` — discovery, zip download/extract, dynamic import, bundled-copy.
- `manager.py` — `PluginManager`: registry, enable/order/config persistence,
  dependency install, hook dispatch.
- `post_processing.py` — runs post-transcription hooks off the UI thread and
  marshals DB access back to the main thread.
- `engines.py` — registry of the transcription engines of enabled plugins, the
  remembered engine options, and building a `TranscriptionRequest`.
- `../transcriber/plugin_file_transcriber.py` — runs an engine's file
  transcription in the transcription queue.

## The plugin contract

A plugin subclasses `BuzzPlugin` and sets a `metadata` class attribute. All hooks
are optional; defaults are no-ops.

```python
from buzz.plugins.base import (
    BuzzPlugin, PluginMetadata, ConfigField, ConfigFieldType,
    PluginContext, plugin_gettext,
)

_ = plugin_gettext(__file__)  # localized strings, see "Localization" below


class MyPlugin(BuzzPlugin):
    metadata = PluginMetadata(
        id="my_plugin",                 # stable, unique; matches the folder name
        name=_("My Plugin"),
        description=_("What this plugin does."),
        version="1.0.0",
        icon="icon.png",                 # optional image in the plugin folder
        pip_dependencies=[],            # e.g. ["python-docx>=1.1"]
        config_fields=[
            ConfigField(key="api_key", label=_("API key"),
                        type=ConfigFieldType.PASSWORD),
            ConfigField(key="enabled_flag", label=_("Some flag"),
                        type=ConfigFieldType.BOOL, default=True),
        ],
    )

    def before_transcription(self, task, context: PluginContext):
        # Runs on the WORKER thread. May process the audio at task.file_path.
        # Return a new file path to use, or None to leave it unchanged.
        # Do NOT touch the database or Qt here.
        return None

    def after_transcription(self, task, segments, context: PluginContext):
        # Runs on a BACKGROUND thread. Return the (possibly modified) list of
        # Segment objects. Return `segments` unchanged to do nothing.
        return segments

    def on_complete(self, transcription_id, task, segments, context: PluginContext):
        # Runs on a BACKGROUND thread AFTER the transcription is saved.
        # Use for side effects keyed on the persisted transcription, e.g.
        # writing notes or exporting a file.
        return None

    def on_viewer_closed(self, transcription, modified, context: PluginContext):
        # Since Buzz 1.4.6. Runs on a BACKGROUND thread after the user closes
        # the transcription viewer. `modified` tells if the transcript changed
        # while it was open.
        return None
```

### Hooks and when they run

| Hook                   | Thread       | Purpose                                            |
|------------------------|--------------|----------------------------------------------------|
| `check_skip`           | worker       | Return `list[Segment]` to skip transcription entirely, or `None` to proceed. Runs after `before_transcription`. DB access via `context.transcription_service` is safe (marshaled to main thread). |
| `before_transcription` | worker       | Process/replace source audio; return new file path |
| `after_transcription`  | background   | Modify/replace result `Segment`s before save       |
| `on_complete`          | background   | Post-save side effects (notes, file export, upload)|
| `on_viewer_closed`     | background (main while quitting) | After the user closes a transcript's viewer: side effects of the user's edits, e.g. export. **Since 1.4.6.** |

Hooks run for **enabled** plugins in the user-defined **order**. Exceptions in a
hook are logged and never break the pipeline or other plugins.

### Hook availability

| Hook | Available since |
|------|-----------------|
| `check_skip`, `before_transcription`, `after_transcription`, `on_complete` | 1.4.5 |
| `on_viewer_closed` | 1.4.6 |
| `transcription_engines` (see "Transcription engines") | 1.4.6 |

Older Buzz versions never call a hook they don't know, so a plugin that
implements `on_viewer_closed` still loads on 1.4.5; the hook just doesn't run.
Don't rely on it for anything the plugin must do on every version.

### `on_viewer_closed`

**Available since Buzz 1.4.6.**

```python
def on_viewer_closed(self, transcription, modified, context):
    if not modified:
        return
    segments = context.transcription_service.get_transcription_segments(
        transcription.id_as_uuid
    )
    ...  # e.g. export the edited transcript
```

Called once each time a transcription viewer window closes, including the
viewers Buzz closes when it quits.

- `transcription` — the transcript's `Transcription` record
  (`buzz/db/entity/transcription.py`), read from the database after the viewer
  closed: `id` / `id_as_uuid`, `file`, `url`, `name`, `notes`, `language`,
  `task`, `model_type`, `export_formats` (comma-separated `OutputFormat`
  values chosen when the file was transcribed), `output_folder`, etc. It is not
  called if the transcript was deleted while the viewer was open.
- `modified` — `True` if the transcript was changed while the viewer was open:
  segment text, timestamps, speakers or translations edited in the viewer, or
  the resize or speaker identification tool saved its result **over** this
  transcript. A cell still being edited is saved before the hook runs. It can
  be `True` when an edit was confirmed without changing the value. Changes made
  outside the viewer (renaming or editing notes in the main table) don't count.
- When the resize or speaker identification tool saves its result as a **new**
  transcript, the hook gets the transcript the viewer showed, and `modified`
  only reflects changes to that one. The new copy is reported when its own
  viewer is closed.
- Read the segments with
  `context.transcription_service.get_transcription_segments(transcription.id_as_uuid)`
  rather than keeping them from earlier hooks; they reflect the user's edits.
- Runs on a background thread, so the window closes without waiting for the
  plugin. While Buzz quits it runs on the main thread instead, so the work is
  not cut short; keep it quick, Buzz waits for it before exiting.
- To write files in the user's export formats, reuse
  `buzz.transcriber.file_transcriber.write_output(path, segments, output_format)`
  (convert the database segments to `Segment(start_time, end_time, text,
  translation, speaker=speaker)`). Note that `get_output_file_path` uses the
  user's export file name template, which by default contains
  `{{ date_time }}`: every export would get a new file name. Pass your own
  `export_file_name_template` to overwrite a single file instead.
- The bundled `reexport_after_editing` plugin is a worked example: it re-exports
  a modified transcript in its `export_formats` to its `output_folder` (or next
  to the source file), and skips transcripts that were not exported.

### `PluginContext`

Passed to every hook. Fields:

- `context.config` — resolved config dict keyed by `ConfigField.key` (includes
  password values pulled from the keyring; missing values fall back to defaults).
- `context.transcription_service` — DB access. **Safe to call from background
  hooks**: calls are automatically marshaled to the main thread (the DB
  connection is thread-affine). Useful methods:
  `update_transcription_notes(id, text)`,
  `replace_transcription_segments(id, segments)`,
  `get_transcription_segments(transcription_id=id)`,
  `get_transcription(id)` (the `Transcription` record or `None`, since 1.4.6).
- `context.settings` — the Buzz `Settings` object.
- `context.log` — a `logging.Logger` namespaced to the plugin.

### Data types

- `task` is a `FileTranscriptionTask` (see `buzz/transcriber/transcriber.py`):
  `file_path`, `original_file_path`, `uid`, `transcription_options`, etc.
  For URL imports `display_name` is the media title and `media_id` the site's id
  of it, e.g. a YouTube video id (since 1.4.6). Both are `None` for local files.
- `transcription` (`on_viewer_closed`) is a `Transcription` database record
  (see `buzz/db/entity/transcription.py`).
- `segments` is a `list[Segment]`; `Segment(start, end, text, translation="")`
  with `start`/`end` in **milliseconds**.

### Naming the files a plugin writes

Don't name files after `task.file_path`: every URL import is downloaded as
`audio.wav`, so the second import would overwrite the file of the first one, and
with "Extract speech" it is the temporary `_buzz_speech.mp3`. Use the helpers in
`buzz.plugins.base` (**since Buzz 1.4.6**):

- `export_file_path(task, folder, ".docx")` — the path to write to. URL imports
  are named after their title, made safe for file systems and shortened. If that
  file already exists, the media id is added: `Title [id].docx`. Local files keep
  their own name and replace the earlier file.
- `export_title_and_stem(task)` — the title to show, e.g. as a heading, and the
  file name without extension.

The bundled `export_docx` plugin uses both.

### Segment metadata

Each `Segment` has a `metadata` list of `dict[str, str]`. In `after_transcription`,
append a dict to a segment's `metadata` to attach information to that row
without changing or deleting its text:

```python
segment.metadata.append({"review_reason": "Possible repetition loop", "confidence": "0.21"})
```

- It is saved as JSON in the `transcription_segment.metadata` column and read
  back by `get_transcription_segments`.
- The transcription viewer shows every key-value pair as a `key: value` line in
  the row's tooltip, so use keys and values a user can read.
- Use strings. Other values are shown with `str()`, and nested structures are
  not rendered in a useful way.
- Append, never replace the list: other plugins may have added entries to the
  same segment.
- Metadata only survives while the same `Segment` objects are passed along.
  Code that builds new `Segment(...)` objects (e.g. the Resize Transcript plugin,
  the viewer's resize tool, speaker identification) starts them with empty
  metadata. If your plugin regroups segments, copy the metadata across;
  if it reads other plugins' metadata, it must run after them in the plugin order.

## Metadata cache

Transcription engines and speaker identification produce more data than Buzz
saves as segments: token and word probabilities, `no_speech_prob`,
`avg_logprob`, detected language probabilities, diarization turns, and so on.
Buzz keeps that data per transcription in JSON files that plugins can read:

```
<user_cache_dir>/Buzz/metadata/<transcription id>/<name>.json
```

The transcription id is `task.uid` / the `transcription_id` passed to
`on_complete`. Use `buzz.metadata_cache` rather than building paths:

```python
from buzz import metadata_cache

def after_transcription(self, task, segments, context):
    result = metadata_cache.load_metadata(task.uid, metadata_cache.FASTER_WHISPER)
    if result is None:          # another engine, or the save failed
        return segments
    for whisper_segment in result["segments"]:
        if whisper_segment["no_speech_prob"] > 0.6:
            ...
    return segments
```

- `load_metadata(id, name)` returns the parsed JSON, or `None` if there is no
  such file. `list_metadata(id)` returns the names a transcription has.
  `metadata_path(id, name)` gives the file path.
- `detected_language(id)` returns the language code the engine detected, or `None`
  if the engine did not save one. Whisper.cpp, Faster Whisper, Whisper and Hugging
  Face Whisper models do.
- `save_metadata(id, name, data)` lets a plugin keep its own data next to Buzz's.
  Use a name prefixed with your plugin id (`my_plugin_scores`), so it never
  clashes with the names below. Names may contain letters, digits, `_`, `-`
  and `.`. It converts dataclasses, numpy values and similar to JSON; infinite
  and NaN floats become `null`. It logs and returns `None` on failure, never raises.
- The files are written by the transcriber, so they exist in
  `after_transcription` and `on_complete`, but **not** in
  `before_transcription` or `check_skip`.
- Only the file of the engine that ran is there. A transcription run before
  this feature, or a failed save, has no files. Always handle `None`.
- Times in engine files are the engine's own (mostly seconds), not the
  milliseconds of `Segment`. Engine files describe the raw transcription, so
  they don't reflect what `after_transcription` plugins or the user changed later.
- The folder is deleted with the transcription, cleared when it is restarted,
  and copied when a transcription is copied (e.g. Resize, Speaker
  Identification), so a copy can read the result of its source.

### Available metadata

| Name (`metadata_cache.*`)  | Written by | Content |
|----------------------------|------------|---------|
| `whisper_cpp` (`WHISPER_CPP`) | Whisper.cpp | The `--output-json-full` output of `whisper-cli`, byte for byte: `result.language`, `params`, and `transcription[]` with `offsets` (ms), `text` and `tokens[]` (`text`, `id`, `p` probability, `t_dtw`, `offsets`). See the note below. |
| `faster_whisper` (`FASTER_WHISPER`) | Faster Whisper | `{"info": {...}, "segments": [...]}`. `info` has `language`, `language_probability`, `duration`, `duration_after_vad`, `all_language_probs`, `transcription_options`, `vad_options`. Each segment has `id`, `seek`, `start`, `end` (s), `text`, `tokens`, `avg_logprob`, `compression_ratio`, `no_speech_prob`, `temperature`, and `words[]` (`start`, `end`, `word`, `probability`) when word-level timings are on. |
| `openai_whisper` (`OPENAI_WHISPER`) | Whisper | The result of `model.transcribe()`: `text`, `language`, `segments[]` with `id`, `seek`, `start`, `end` (s), `text`, `tokens`, `temperature`, `avg_logprob`, `compression_ratio`, `no_speech_prob`. With word-level timings it is stable-ts's `WhisperResult.to_dict()`, whose segments also have `words[]` with `probability`. |
| `hugging_face` (`HUGGING_FACE`) | Hugging Face | The result of Buzz's `TransformersTranscriber.transcribe()`: `text` and `segments[]` with `start`, `end` (s), `text`. Whisper models also have `language`, the chosen or detected code. Few models return more than that. |
| `openai_api` (`OPENAI_API`) | OpenAI API (and compatible servers) | `{"model": ..., "responses": [{"offset_ms": ..., "response": {...}}]}`, one response per uploaded chunk (files over 25 MB are split, and for `gpt-*transcribe` models every file is, at pauses). `offset_ms` is where the chunk starts in the file. A `verbose_json` response has `language`, `duration`, `segments[]` with `avg_logprob`, `compression_ratio`, `no_speech_prob`, `tokens`, and `words[]`; `gpt-*transcribe` models return only `text`, and `gpt-transcribe` also `languages[]` with the detected `code`. |
| `fonadalabs_kapture` (`FONADALABS`) | FonadaLabs Kapture 3.1 plugin | `{"model": "kapture_v3_1", "responses": [{"offset_ms": ..., "response": {...}}]}`, one response per bounded 60-second upload chunk. The response includes language metadata, chunk timestamps, and credits used. |
| `speaker_identification` (`SPEAKER_IDENTIFICATION`) | Speaker identification | See below. |

**whisper_cpp text encoding.** whisper-cli can split one multi-byte character
across tokens, so the file is not always valid UTF-8. Read it as Latin-1 and
recover the text of a field the way Buzz does:

```python
import json
with open(metadata_cache.metadata_path(task.uid, metadata_cache.WHISPER_CPP), encoding="latin-1") as f:
    result = json.load(f)
text = result["transcription"][0]["text"].encode("latin-1").decode("utf-8", errors="replace")
```

`load_metadata` reads files as UTF-8 and so raises `UnicodeDecodeError` on such
a file; use the snippet above for `whisper_cpp`.

**speaker_identification** is saved when speaker identification succeeds:
on the transcript it ran on when it runs in the viewer (and again as the user
renames speakers there), on the new transcript when the user saves the result,
or on the transcription itself for folder watch / CLI transcriptions with
"Identify speakers" on. The viewer shows the saved result when its speaker
identification dialog is opened again; a new run replaces it. It has:

- `diarizer` (`"msdd"` or `"sortformer"`), `num_speakers` (requested count or
  `null`), `language`.
- `speaker_turns[]` — `start_time`, `end_time` (ms), `speaker` (`"Speaker 0"`, ...):
  who speaks when, from the diarizer.
- `word_timestamps[]` — `text`, `start`, `end` (**seconds**), `score` (mean log
  probability of the word's letters in forced alignment; `null` for words that
  could not be aligned and were spread over their window), and
  `joins_previous` on pieces of a long word that was split for alignment.
- `word_speaker_mapping[]` — `word`, `start_time`, `end_time` (ms), `speaker`.
- `sentences[]` — `speaker`, `start_time`, `end_time` (ms), `text`: the result
  the segments are built from.
- `speaker_names` — the names the user gave in the viewer, e.g.
  `{"Speaker 0": "Alice", "Speaker 1": "Speaker 1"}` (`{}` for folder watch),
  and `merge_speaker_sentences`.

When adding a new engine or data source, save its data with
`metadata_cache.save_metadata(task.uid, ...)` in the transcriber, add a name
constant to `buzz/metadata_cache.py`, and document it in this table.

## Transcription engines

**Available since Buzz 1.4.6.** A plugin can add speech recognition engines.
The engines of **enabled** plugins appear by name in the **Model** drop-down
of the file import, folder watch and live recording dialogs, after Buzz's own
engines. Disabling or removing the plugin removes them; a dialog whose saved
choice was a missing engine falls back to a built-in model.

Return engine instances from `transcription_engines()` (return the same
instances each time; it is called whenever plugins are loaded, enabled or
disabled):

```python
from buzz.plugins.base import (
    BuzzPlugin, ConfigField, ConfigFieldType, EngineModel,
    LiveTranscriptionSession, PluginMetadata, TranscriptionEngine,
    TranscriptionRequest, import_plugin_module, plugin_gettext,
)
from buzz.transcriber.transcriber import Segment

_ = plugin_gettext(__file__)


class MyEngine(TranscriptionEngine):
    id = "my_engine"                 # unique within the plugin
    name = "My Engine"               # shown in the Model drop-down
    description = _("Tooltip text")
    supports_file_transcription = True
    supports_live_transcription = False
    supports_translation = False     # shows the Task drop-down
    supports_initial_prompt = False  # enables the initial prompt
    supports_word_level_timings = False
    supports_language_detection = True  # adds "Detect Language"

    def models(self, context):                 # [] hides the model choice
        return [EngineModel(id="base", name=_("Base (300 MB)"))]

    def languages(self, model_id, context):    # None hides the language choice
        return ["en", "de", ("xx", _("Some Language"))]

    def options(self, model_id, context):      # engine specific options
        return [ConfigField(key="beam_size", label=_("Beam size"),
                            type=ConfigFieldType.INTEGER, default=5,
                            minimum=1, maximum=10)]

    def model_path(self, model_id, context):   # None = needs download
        ...

    def download_model(self, model_id, context, progress, is_canceled):
        ...  # progress(done_bytes, total_bytes); return the path

    def transcribe_file(self, request: TranscriptionRequest, context):
        runtime = import_plugin_module(__file__, "runtime")  # heavy imports here
        ...
        return [Segment(start=0, end=1500, text="Hello")]  # milliseconds

    def start_live_session(self, request, context):
        return MySession(...)  # a LiveTranscriptionSession


class MyPlugin(BuzzPlugin):
    metadata = PluginMetadata(id="my_plugin", name=_("My Plugin"))

    def __init__(self):
        self._engines = [MyEngine()]

    def transcription_engines(self):
        return self._engines
```

### Engine methods and when Buzz calls them

| Method | Thread | Purpose |
|--------|--------|---------|
| `models(context)` | main* | Models shown in a drop-down under the Model row. Empty list: no model row; `request.model_id` is `""`. |
| `languages(model_id, context)` | main* | Language codes (or `(code, label)` pairs) of the model. Buzz labels the codes it knows (`buzz.transcriber.transcriber.LANGUAGES`). `None`: no language row; `request.language` is `None`. |
| `options(model_id, context)` | main* | `ConfigField`s shown as extra rows in the transcription dialog (all field types work; prefer not to use `PASSWORD` here, use plugin settings for secrets). |
| `model_path(model_id, context)` | main* | Path of the local model if it is ready, `None` if it must be downloaded, `""` (the default) if the engine needs no local model. **Must be fast**: called when the user clicks Run/Record and when a transcription is restarted. |
| `download_model(model_id, context, progress, is_canceled)` | background | Download the model, calling `progress(done, total)` (bytes) and returning early when `is_canceled()` is true. Return the model path; raise with a readable message on failure. Buzz shows the progress dialog and its Cancel button. |
| `transcribe_file(request, context)` | transcription worker | Transcribe `request.file_path`; return `list[Segment]` (times in ms). |
| `start_live_session(request, context)` | live recording worker | Load the model once and return a `LiveTranscriptionSession`. |
| `LiveTranscriptionSession.transcribe(samples, initial_prompt)` | live recording worker | Transcribe a few seconds of **mono float32 16 kHz** audio (Buzz resamples) and return the text. |
| `LiveTranscriptionSession.close()` | live recording worker | Free the model when recording stops. |

\* Mostly the main thread, while the user picks options, but also worker
threads: e.g. `options` when a transcription starts, `languages` from the
Enhanced Language Detection hook. Keep these methods cheap and thread-safe:
no network, no model loading, and no
heavy imports (import numpy, onnxruntime, torch, … inside `transcribe_file` /
`start_live_session`, or keep them in a helper module loaded with
`import_plugin_module`). Exceptions in `models`, `languages` and `options`
are logged and treated as "none", so a broken engine cannot break the dialog.
No engine method may touch Qt widgets or the database.

### `TranscriptionRequest`

Built by Buzz from the user's choices:

- `model_id`, `model_path` — the chosen model and what `model_path` /
  `download_model` returned.
- `language` — chosen code, or `None` for automatic detection.
- `task` — `"transcribe"`, or `"translate"` (to English) if
  `supports_translation`.
- `initial_prompt` — only filled if `supports_initial_prompt`. In live
  recording it is the previous chunk's text.
- `word_level_timings` — only `True` if `supports_word_level_timings` and the
  user asked for them; return one `Segment` per word then.
  Chinese, Japanese, Thai and other languages without spaces are joined as they
  come: put a space in a word's `text` only where the transcript has one.
- `options` — values of the engine's `options()`, keyed by `ConfigField.key`
  and converted to the field's type. Always contains every option of the model
  (missing values fall back to the remembered value, then the default).
- File transcription only: `file_path`, `transcription_id` (= `task.uid`, for
  `metadata_cache`), `task_info` (the `FileTranscriptionTask`),
  `progress(fraction)` (0.0–1.0) and `is_canceled()`.

### Cancellation and errors

Engines run inside Buzz's process (plugin code can't be sent to Buzz's model
subprocesses), so cancellation is cooperative: check `request.is_canceled()`
between chunks of work and return early. When the user cancels, Buzz marks
the transcription **Canceled** and moves on to the next one at once; the
engine's thread keeps running until `transcribe_file` returns, and its result
is discarded. Buzz never kills it, but while it runs it still uses CPU and
memory next to the next transcription, so check often. When Buzz quits it
waits up to 10 seconds for such a thread. Raise an exception with a
user-readable message on failure: it is shown as the transcription's error.

### What Buzz does around an engine

- **The other plugins' hooks run as for Buzz's own engines.** File
  transcriptions with a plugin engine go through the same queue: speech
  extraction, `before_transcription`, `check_skip`, the engine, speaker
  identification, export, `after_transcription`, save, `on_complete`. In those
  hooks `task.transcription_options.model.model_type` is `ModelType.PLUGIN`,
  `model.plugin_engine_id` is `"<plugin id>/<engine id>"` and
  `model.plugin_model_id` the engine's model id. Live recording runs no hooks,
  as with Buzz's own engines.
- Save the engine's raw output (probabilities, chunk boundaries, detected
  language, …) with `metadata_cache.save_metadata(request.transcription_id,
  "<plugin id>_...", data)` in `transcribe_file`, so other plugins can read it
  in `after_transcription` / `on_complete`. Document the format.
- **Selection and options are remembered.** The chosen engine and model are
  saved with the dialog's other preferences (file import, folder watch, live
  recording). The language and option values are remembered per engine, in the
  `plugins/engine_options/<plugin id>/<engine id>` settings key, shared by all
  dialogs. A transcription stores its engine, model and option values in the
  database, so restarting it uses the same settings.
- **When the plugin is disabled**, the dialogs show a built-in model instead,
  while folder watch keeps the plugin engine and its transcriptions fail with
  a message asking to enable the plugin (rather than silently switching to
  another model). Restarting such a transcription shows the same message.
- The bundled Enhanced Language Detection plugin only runs for plugin engines
  when the language is "Detect Language", and only applies a detected
  language the engine lists. Engines should still cope with an unexpected
  `request.language` set by another plugin, e.g. by detecting the language
  instead.
- **Settings vs. options.** Use `PluginMetadata.config_fields` (the Plugins
  dialog, read from `context.config`) for things that rarely change, such as
  API keys or CPU threads, and `options()` for per-transcription choices.
- In the export file name template, `{{ model_type }}` is `Plugin` and
  `{{ model_size }}` the engine's model id. Engines without translation
  support always get the task "transcribe"; the dialog resets a hidden
  "Translate" choice.
- The command line interface does not offer plugin engines.

### Reference: the `gigaam` plugin

`gigaam/` is the worked example: an ONNX speech recognizer with a pinned,
checksum-verified model download (`model.py`, streamed with byte progress and
cooperative cancel), its own language list, an `INTEGER` option (maximum
segment length), a plugin setting (CPU threads), file and live transcription,
and the `gigaam` metadata cache file:
`{"model", "revision", "language", "max_segment_seconds", "chunks": [{"chunk_start",
"chunk_end", "start", "end", "text"}]}` (seconds; `chunk_*` is the decoded
audio window, `start`/`end` the segment with silence trimmed).

## Configuration fields

Declare config via `ConfigField`. Types (`ConfigFieldType`):

- `TEXT` — single-line input.
- `TEXTAREA` — multi-line input.
- `BOOL` — checkbox.
- `PASSWORD` — masked input with a show/hide toggle. **Stored in the OS keyring**,
  never in plain settings.
- `CHOICE` — drop-down of `choices`, a list of `(value, label)` pairs; the value
  is stored. *(since 1.4.6)*
- `INTEGER` — whole number spin box, bounded by `minimum` / `maximum`, with
  `step`. *(since 1.4.6)*
- `FLOAT` — decimal spin box, also with `decimals`. *(since 1.4.6)*

Each field has `key`, `label`, optional `type`, `default`, `description`,
`placeholder`, `choices`, `minimum`, `maximum`, `step`, `decimals`. The
settings dialog is generated automatically from these. Read values from
`context.config[field.key]` in your hooks; `BOOL`, `CHOICE`, `INTEGER` and
`FLOAT` values are converted to their type (`ConfigField.coerce`). Older Buzz
versions don't know the 1.4.6 types; a plugin using them needs 1.4.6.

## Dependencies

List pip requirements in `metadata.pip_dependencies`. The manager installs them
into the shared `plugins_deps` cache folder (tracked so they are not reinstalled
unnecessarily) only for **enabled** plugins: when the user enables the plugin
(or adds it by URL), and on startup for enabled plugins whose dependencies are
not installed yet. Disabled plugins never trigger an install. If the install
fails on startup the plugin is disabled, so it is not retried on every launch;
re-enabling it retries the install. Prefer packages already bundled with Buzz (e.g.
`openai`) and declare nothing when possible — dependency install can fail
offline. See `buzz/pip_utils.py` for how pip is invoked across environments
(frozen builds, sandboxes).

## Localization

Plugins cannot use Buzz's compiled `.mo` catalogs. Instead, call
`plugin_gettext(__file__)` to get a translator (conventionally named `_`) and
wrap user-facing strings (`name`, `description`, field `label`s, messages).

Provide translations in JSON files in a `locale/` folder next to `plugin.py`,
named by locale (`locale/lv_LV.json`) with a language-only fallback
(`locale/lv.json`). Each file maps the **English source string** to its
translation:

```json
{
  "My Plugin": "Mans spraudnis",
  "API key": "API atslēga"
}
```

The JSON **key must match the English source string exactly** (including
punctuation, parentheses and whitespace) — it is matched verbatim against the
string you passed to `_()`. Multi-line source strings assembled via implicit
string concatenation in Python collapse into a single key, so the key has no
line breaks. Strings without a translation (or when no file matches the active
locale) fall through unchanged, so a plugin works with no locale files at all.
The active locale comes from Buzz's `UI_LOCALE` setting.

> **Critical:** Never use an empty string `""` as a translation value. The
> translator treats an empty value as "no translation" and falls back to the
> English source string, but only if the value is falsy. A locale file with
> `"My Plugin": ""` will cause the plugin name to appear blank in the UI.
> Either provide a real translation or omit the key entirely.

Bundled plugins ship a translation file for **every locale Buzz supports**. The
current set (keep it in sync across all bundled plugins) is:

```
ca_ES, da_DK, de_DE, es_ES, fr, it_IT, ja_JP, ko_KR, lv_LV, nl,
pl_PL, pt_BR, ru, tr_TR, uk_UA, zh_CN, zh_TW
```

When adding or changing a user-facing string in a bundled plugin, update the key
in **all** of these files. See `ai_summary/locale/` or
`enhanced_language_detection/locale/` for a complete worked example, and copy the
file set from an existing plugin so the locale list stays consistent.

> **Cache note:** Bundled plugins are copied to `~/.cache/Buzz/plugins/` on
> launch. `copy_bundled_plugins()` compares each bundled plugin against its
> cached copy and refreshes the cache whenever the bundle differs — a fixed
> `plugin.py`, or an added/updated/removed locale file. So editing a bundled
> plugin's code or locales and relaunching Buzz is enough; no manual sync is
> needed. (Build artifacts like `__pycache__`/`*.pyc` are ignored in the
> comparison.) User-installed plugins are never touched.

## Packaging & distribution

A distributable plugin is a `.zip` whose contents are the plugin folder. The
archive may have `plugin.py` at the root or inside a single wrapping directory
(GitHub-style zips work). Users install it via **Help → Plugins → Add by URL**.

Layout:

```
my_plugin/
  plugin.py            # required: defines one BuzzPlugin subclass
  runtime.py           # optional helper modules, loaded with import_plugin_module
  locale/              # optional: <locale>.json translation files
    lv_LV.json
```

`plugin.py` is imported on its own, not as a package, so it cannot `import`
its sibling files. Use `import_plugin_module(__file__, "runtime")` (since
1.4.6), ideally inside the function that needs it.

## Checklist for creating a plugin

1. Create `buzz/plugins/<plugin_id>/plugin.py` with one `BuzzPlugin` subclass.
2. Set `metadata` with a unique `id` (match the folder name), `name`,
   `description`, and any `config_fields`.
3. Implement only the hooks you need; respect the thread rules above.
4. Use `plugin_gettext(__file__)` for user-facing strings; add `locale/*.json`
   (for bundled plugins, provide all locales listed under **Localization** and
   keep the keys matching the English source strings exactly).
5. Keep `pip_dependencies` minimal; reuse bundled packages.
6. For a transcription engine, subclass `TranscriptionEngine`, return it from
   `transcription_engines()`, and follow the thread rules of "Transcription
   engines"; check `request.is_canceled()` regularly.
7. To ship it bundled: add the id to `loader.BUNDLED_PLUGIN_IDS` and add the
   folder to `Buzz.spec` `datas` (e.g. `("buzz/plugins/<id>", "plugins/<id>")`).
8. Add tests under `tests/plugins/` (see `plugin_system_test.py`).

To stop shipping a bundled plugin, remove its id from `BUNDLED_PLUGIN_IDS` and
add it to `loader.RETIRED_BUNDLED_PLUGIN_IDS`, so the copy already in users'
cache folders (and its saved settings) is removed on the next launch.

## Reference: the `ai_summary` plugin

`ai_summary/plugin.py` is the shipped reference plugin. It uses `on_complete` to
summarize the transcript via an OpenAI-compatible API and writes the result to
the Notes field and/or a file. It demonstrates password config, localization, and
reusing the bundled `openai` client (no extra dependencies).
