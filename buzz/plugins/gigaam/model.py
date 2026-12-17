"""Pinned, checksum-verified download of the GigaAM Multilingual-v2 ONNX model.

Adapted from https://github.com/chidiwilliams/buzz/pull/1725 (buzz/gigaam_model.py).
Files are streamed with byte progress and cooperative cancellation, because a
plugin's download runs on a background thread of Buzz's process.
"""

import hashlib
import os
import stat
import time
from pathlib import Path
from typing import Callable, Optional

REPO_ID = "ai-babai/gigaam-multilingual-v2-onnx"
REVISION = "2ba2f3882940b11703320abcbf3163b0247a57ef"
MODEL_ID = "multilingual-v2-int8"
SIZE_MB = 811

# SHA-256 and size of the files at REVISION. The model card's manifest covers
# the runtime assets; the manifest and license files are pinned too.
FILES = {
    "config.json": ("a5d0b02874ba2956558a43a230b74faa71ae4dc491c26b68caf4f6c3cc862dda", 3561),
    "manifest.json": ("2a0d9e9b270ad855be1488befd5afc3bded88cc15c6b593609d4402f1989de5b", 2713),
    "multilingual_v2_rnnt_advance.onnx": ("7cba5f1245f9c14d2b9ec70c33d49b83babd864bb6753e8b6031dd4d7f1e80cc", 23009508),
    "multilingual_v2_rnnt_e2e_tokenizer.model": ("3b049685e51a893350452f31613b47f4bd7640857f53facdf32266de82df3c0a", 54214),
    "multilingual_v2_rnnt_encoder.int8.onnx": ("0c460231ed0d57e2f6251601d5459dd05cf55ab6a50b55ae2de9333f5bf58d3d", 787823851),
    "multilingual_v2_rnnt_mel.npz": ("8c6fe983296b38324dc41bff809d65dd9199d064f7873936d0b9e71f2e53784d", 43014),
    "LICENSE": ("d02ed0afc408cb4ed5eb34b233096ad8c3db8b6751cd9385276a6725dbf92925", 1061),
    "LICENSE-APACHE-2.0": ("cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30", 11358),
    "NOTICE": ("3c8a3a8477970a4306a9af076b85fd2f0064a3bb59466a3fe7f9114fbba7f412", 208),
}
# Languages of the model's language conditioning (config.json at REVISION).
LANGUAGES = [
    "ru", "en", "kk", "ky", "uz", "be", "fr", "es", "ba", "ka", "hy",
    "ro", "tk", "az", "tg", "de", "it", "nl", "pl", "pt", "tt",
]
_VERIFIED_MARKER = ".buzz_verified"
_CHUNK_SIZE = 1024 * 1024
_ATTEMPTS = 3


class DownloadCanceled(Exception):
    pass


def snapshot_dir(model_root: str) -> Path:
    return Path(model_root) / "gigaam" / REVISION


def _file_signature(info: os.stat_result, digest: str) -> str:
    return f"{info.st_dev} {info.st_ino} {info.st_size} {info.st_mtime_ns} {info.st_ctime_ns} {digest}"


def _snapshot_signature(snapshot: Path) -> str:
    signatures = []
    for name, (digest, _size) in FILES.items():
        info = (snapshot / name).stat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"Expected a regular file: {name}")
        signatures.append(_file_signature(info, digest))
    return "\n".join(signatures)


def cached_snapshot(model_root: str) -> Optional[str]:
    """Return the snapshot folder if every file was verified and is unchanged.

    Only compares file metadata with the marker written after verification, so
    it is fast enough to call while the user picks options.
    """
    snapshot = snapshot_dir(model_root)
    try:
        marker = (snapshot / _VERIFIED_MARKER).read_text(encoding="ascii")
        if marker == _snapshot_signature(snapshot):
            return str(snapshot)
    except (OSError, UnicodeError):
        pass
    return None


def _hash_file(path: Path, is_canceled: Callable[[], bool], hasher=None):
    """SHA-256 a file in chunks, so a cancel interrupts it."""
    hasher = hasher or hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK_SIZE):
            if is_canceled():
                raise DownloadCanceled()
            hasher.update(chunk)
    return hasher


def _verified_signature(
    path: Path, digest: str, is_canceled: Callable[[], bool] = lambda: False
) -> Optional[str]:
    try:
        # Use path-based timestamps for both writing and checking the marker.
        # Windows can report different ctime values for stat() and fstat().
        info = path.stat()
        with path.open("rb") as file:
            if not os.path.samestat(info, os.fstat(file.fileno())):
                return None
        if _hash_file(path, is_canceled).hexdigest() == digest:
            if os.path.samestat(info, path.stat()):
                return _file_signature(info, digest)
    except FileNotFoundError:
        pass
    return None


def _download_file(
    session,
    name: str,
    path: Path,
    digest: str,
    on_file_bytes: Callable[[int], None],
    is_canceled: Callable[[], bool],
) -> str:
    """Stream one file to ``path`` through a ``.part`` file, resuming it if
    the server supports ranges. The SHA-256 is computed while downloading.

    ``on_file_bytes`` gets the number of bytes of this file on disk so far.
    Returns the file's verified signature.
    """
    from huggingface_hub import hf_hub_url

    url = hf_hub_url(REPO_ID, name, revision=REVISION)
    part = path.with_name(path.name + ".part")

    last_error: Optional[Exception] = None
    for attempt in range(_ATTEMPTS):
        if is_canceled():
            raise DownloadCanceled()
        offset = part.stat().st_size if part.is_file() else 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        try:
            with session.get(url, headers=headers, stream=True, timeout=60) as response:
                # Cancel may have been pressed while waiting for the response.
                if is_canceled():
                    raise DownloadCanceled()
                if offset and response.status_code == 416:  # .part already complete
                    hasher = _hash_file(part, is_canceled)
                    on_file_bytes(offset)
                else:
                    if offset and response.status_code == 206:
                        hasher = _hash_file(part, is_canceled)
                        mode = "ab"
                    else:
                        response.raise_for_status()
                        hasher = hashlib.sha256()
                        offset = 0
                        mode = "wb"
                    on_file_bytes(offset)
                    with part.open(mode) as file:
                        for chunk in response.iter_content(_CHUNK_SIZE):
                            if is_canceled():
                                raise DownloadCanceled()
                            file.write(chunk)
                            hasher.update(chunk)
                            offset += len(chunk)
                            on_file_bytes(offset)
        except DownloadCanceled:
            raise
        except Exception as exc:  # network errors: retry, keeping the .part
            last_error = exc
            time.sleep(min(2 ** attempt, 10))
            continue

        if hasher.hexdigest() != digest:
            part.unlink(missing_ok=True)
            last_error = ValueError(f"GigaAM model checksum does not match: {name}")
            continue
        os.replace(part, path)
        return _file_signature(path.stat(), digest)

    raise last_error or OSError(f"Failed to download {name}")


def download_snapshot(
    model_root: str,
    progress: Callable[[int, int], None],
    is_canceled: Callable[[], bool],
) -> Optional[str]:
    """Download and verify every file. Returns the snapshot folder, or None if
    the download was canceled."""
    import requests
    from huggingface_hub import constants

    snapshot = snapshot_dir(model_root)
    snapshot.mkdir(parents=True, exist_ok=True)

    total = sum(size for _digest, size in FILES.values())
    done = 0  # bytes of the files finished so far

    signatures = []
    try:
        with requests.Session() as session:
            for name, (digest, size) in FILES.items():
                path = snapshot / name
                signature = _verified_signature(path, digest, is_canceled)
                if signature is None:
                    if constants.HF_HUB_OFFLINE:
                        raise OSError(
                            "The GigaAM model is not downloaded and Hugging Face "
                            "offline mode (HF_HUB_OFFLINE) is on."
                        )
                    signature = _download_file(
                        session,
                        name,
                        path,
                        digest,
                        lambda count, done=done: progress(min(done + count, total), total),
                        is_canceled,
                    )
                done += size
                progress(min(done, total), total)
                signatures.append(signature)
    except DownloadCanceled:
        return None

    verified = "\n".join(signatures)
    if _snapshot_signature(snapshot) != verified:
        raise OSError("GigaAM model files changed during verification. Please retry.")
    # The reader requires an exact match for every file, so an interrupted
    # write cannot mark a partial snapshot as verified.
    (snapshot / _VERIFIED_MARKER).write_text(verified, encoding="ascii")
    return str(snapshot)
