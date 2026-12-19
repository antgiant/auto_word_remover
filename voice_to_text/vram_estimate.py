"""Rough VRAM estimates for WhisperX runs, declared to gpu_lock so it can let
jobs that fit together share the GPU. Stdlib only.

These are conservative planning numbers (weights + beam/batch workspace + CUDA
context, fp16), not measurements - nudge them if you measure a run with
`nvidia-smi` and find them off. Over-declaring just means less sharing;
under-declaring risks an out-of-memory crash when jobs overlap.
"""
from __future__ import annotations

_ASR_FP16_MB = {          # faster-whisper / CTranslate2, fp16, default batch
    "tiny": 1000, "base": 1000, "small": 1500, "medium": 3000,
    "large": 4500,        # large-v1/v2/v3
    "turbo": 2500,        # large-v3-turbo (pruned decoder)
}
ALIGN_MB = 1500           # wav2vec2 forced aligner (English LARGE LV-60k is the big one)
DIARIZE_MB = 1000         # pyannote segmentation + embedding


def whisper_vram_mb(model: str, compute_type: str = "float16",
                    align: bool = False, diarize: bool = False) -> int:
    name = (model or "").lower()
    if "turbo" in name:
        base = _ASR_FP16_MB["turbo"]
    elif "large" in name or "distil" in name:
        base = _ASR_FP16_MB["large"]
    else:
        base = next((v for k, v in _ASR_FP16_MB.items() if k in name), _ASR_FP16_MB["large"])
    if compute_type.startswith("int8"):
        base = int(base * 0.6)
    elif compute_type == "float32":
        base = int(base * 1.8)
    return base + (ALIGN_MB if align else 0) + (DIARIZE_MB if diarize else 0)
