"""Pinned assets for Buzz's GigaAM Multilingual-v2 ONNX model."""

import hashlib
import os
import stat
from pathlib import Path

import huggingface_hub

GIGAAM_REPO_ID = "ai-babai/gigaam-multilingual-v2-onnx"
GIGAAM_REVISION = "2ba2f3882940b11703320abcbf3163b0247a57ef"
GIGAAM_MODEL_NAME = "GigaAM Multilingual-v2"
GIGAAM_MODEL_LABEL = f"{GIGAAM_MODEL_NAME} (ONNX INT8)"
GIGAAM_MODEL_SIZE_MB = 811

# SHA-256 values for the files at GIGAAM_REVISION. The model card's manifest
# covers the runtime assets. Pin the manifest and accompanying license files too.
GIGAAM_FILES = {
    "config.json": "a5d0b02874ba2956558a43a230b74faa71ae4dc491c26b68caf4f6c3cc862dda",
    "manifest.json": "2a0d9e9b270ad855be1488befd5afc3bded88cc15c6b593609d4402f1989de5b",
    "multilingual_v2_rnnt_advance.onnx": "7cba5f1245f9c14d2b9ec70c33d49b83babd864bb6753e8b6031dd4d7f1e80cc",
    "multilingual_v2_rnnt_e2e_tokenizer.model": "3b049685e51a893350452f31613b47f4bd7640857f53facdf32266de82df3c0a",
    "multilingual_v2_rnnt_encoder.int8.onnx": "0c460231ed0d57e2f6251601d5459dd05cf55ab6a50b55ae2de9333f5bf58d3d",
    "multilingual_v2_rnnt_mel.npz": "8c6fe983296b38324dc41bff809d65dd9199d064f7873936d0b9e71f2e53784d",
    "LICENSE": "d02ed0afc408cb4ed5eb34b233096ad8c3db8b6751cd9385276a6725dbf92925",
    "LICENSE-APACHE-2.0": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
    "NOTICE": "3c8a3a8477970a4306a9af076b85fd2f0064a3bb59466a3fe7f9114fbba7f412",
}
_VERIFIED_MARKER = ".buzz_verified"


def _snapshot(model_root: str) -> Path:
    return Path(model_root) / "gigaam" / GIGAAM_REVISION


def _file_signature(info: os.stat_result, digest: str) -> str:
    return f"{info.st_dev} {info.st_ino} {info.st_size} {info.st_mtime_ns} {info.st_ctime_ns} {digest}"


def _snapshot_signature(snapshot: Path) -> str:
    signatures = []
    for name, digest in GIGAAM_FILES.items():
        info = (snapshot / name).stat()
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"Expected a regular file: {name}")
        signatures.append(_file_signature(info, digest))
    return "\n".join(signatures)


def get_cached_gigaam_snapshot(model_root: str) -> str | None:
    snapshot = _snapshot(model_root)
    try:
        marker = (snapshot / _VERIFIED_MARKER).read_text(encoding="ascii")
        if marker == _snapshot_signature(snapshot):
            return str(snapshot)
    except (OSError, UnicodeError):
        pass
    return None


def _verified_signature(path: Path, digest: str) -> str | None:
    try:
        # Use path-based timestamps for both writing and checking the marker.
        # Windows can report different ctime values for stat() and fstat().
        info = path.stat()
        with path.open("rb") as file:
            if not os.path.samestat(info, os.fstat(file.fileno())):
                return None
            if hashlib.file_digest(file, "sha256").hexdigest() == digest:
                return _file_signature(info, digest)
    except FileNotFoundError:
        pass
    return None


def download_gigaam_snapshot(result_queue, model_root: str) -> None:
    """Download and verify in the model subprocess so Cancel interrupts either step."""
    try:
        snapshot = _snapshot(model_root)
        signatures = []
        for name, digest in GIGAAM_FILES.items():
            path = snapshot / name
            signature = _verified_signature(path, digest)
            if signature is None:
                huggingface_hub.hf_hub_download(
                    GIGAAM_REPO_ID,
                    name,
                    revision=GIGAAM_REVISION,
                    local_dir=snapshot,
                    force_download=path.is_file(),
                    token=False,
                )
                signature = _verified_signature(path, digest)
            if signature is None:
                raise ValueError(f"GigaAM model checksum does not match: {name}")
            signatures.append(signature)

        verified = "\n".join(signatures)
        if _snapshot_signature(snapshot) != verified:
            raise OSError("GigaAM model files changed during verification. Please retry.")
        # The reader requires an exact match for every file, so an interrupted
        # write cannot mark a partial snapshot as verified.
        (snapshot / _VERIFIED_MARKER).write_text(verified, encoding="ascii")
        result_queue.put(("ok", str(snapshot)))
    except Exception as exc:
        result_queue.put(("error", str(exc)))
