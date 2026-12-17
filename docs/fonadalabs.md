# FonadaLabs Kapture 3.1 transcription

Buzz includes an optional FonadaLabs transcription plugin for file import, folder watch, and live recording. The plugin sends the selected audio to the FonadaLabs cloud API. Recordings processed with local engines still stay local.

1. Get a FonadaLabs API key.
2. In Buzz, open **Help → Plugins**, enable **FonadaLabs speech recognition**, and enter the key in its settings. Buzz stores plugin password fields in the operating system keyring.
3. In a file import or live recording dialog, select **FonadaLabs Kapture 3.1** as the model, then choose the language and task options.

Kapture supports automatic language detection and Bengali, English, Gujarati, Hindi, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, and Telugu. The mode defaults to native script. Code-mix preserves English words in Latin script and works only with automatic detection, Hindi, Tamil, and Telugu. Hot words are comma-separated; write them in the script you expect in the transcript. Keep boost near its default of 3. Fallback language applies only to automatic detection.

File audio is decoded to 16 kHz mono and sent in sequential WAV uploads targeting 19 MiB to FonadaLabs' v3 ASR endpoint, safely below the 25 MiB request limit. The final upload can be smaller. Buzz retries transient connection failures, paces requests, and honors server retry intervals. Buzz shows the returned transcript chunks with their timestamps. The API does not return speaker diarization or word-level timestamps. Each request consumes FonadaLabs credits.

To test without private meeting content, import a short synthetic recording, then a recording over 25 MiB. Check the selected model, resulting language and text, timestamps across the 23 MiB upload boundaries, cancellation, and behavior when the key is missing or the network is unavailable. Never attach your key or private audio to a bug report.
