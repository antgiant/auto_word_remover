# AGENTS.md — gpu_lock

One GPU, shared by multiple tools on the same machine — `gpu_lock.py` is the
VRAM-aware gate that lets jobs run **together when their declared VRAM fits**
and makes them take turns when it doesn't, instead of stepping on each other.

**Every caller must declare `vram_mb=`.** A caller that doesn't is treated as
*exclusive* (needs the whole GPU) — safe, but it blocks all sharing. Declared
VRAM is a promise, not a measurement: weights + activations/KV + ~300-500 MB
CUDA context, a little generous. Over-declaring costs sharing; under-declaring
risks OOM when jobs overlap.

## Keeping the README current

When you add or materially change a user-facing feature here, update the
root [`README.md`](../README.md) (and this project's own `README.md` if
relevant) to reflect it — the root README is the marketing/feature summary
for the whole toolkit and goes stale fast otherwise.

## Layout

| Path | What |
|---|---|
| `gpu_lock.py` | the whole thing — stdlib only, no install, no venv of its own |
| `vram_estimate.py` (in `voice_to_text/`) | WhisperX VRAM estimates by model/compute type/align/diarize |
| `gpu_holders/*.hold` | runtime state: one JSON file per current holder (pid/owner/reason/acquired/vram_mb, `null` = exclusive) — created and deleted by the lock itself, not source |
| `gpu_queue/*.ticket` | runtime FIFO queue |
| `gpu.admit` | runtime: millisecond guard around "does it fit? record me" |
| `gpu.lock` | legacy single-mutex file from pre-sharing versions; honoured as an exclusive holder if an old process still has one |

## How it works

- Capacity = the GPU's total VRAM (`nvidia-smi`; override `GPU_LOCK_TOTAL_MB`)
  minus a reserve for display/driver (default 512 MB; `GPU_LOCK_RESERVE_MB`).
  This machine: RTX 2060 SUPER, 8192 MB → 7680 MB budget. If the total can't
  be determined, everything is exclusive.
- Each holder writes `gpu_holders/<ts>_<pid>.hold` (atomically, via rename)
  with its declared `vram_mb`. A request is admitted when
  `sum(holders' vram_mb) + request <= budget`; otherwise it waits. A holder
  with no `vram_mb` (or one ≥ the budget) is exclusive: admitted only onto an
  empty GPU, and nothing else is admitted beside it.
- Strict FIFO: only the ticket at the front of `gpu_queue/` is considered, and
  it waits there until it fits, so a big job is never starved by small ones
  that keep fitting around it.
- `acquire(owner, reason, timeout=None, vram_mb=None)` blocks until admitted,
  printing who it's waiting behind and what it needs as soon as it has to
  wait, then a heartbeat every 20s. A script that appears to hang because
  another tool has the GPU should never look like it's just hung. It returns a
  `Lease`; `release(lease)` gives that slice back (bare `release()` releases
  this process's most recent lease).
- A holder left by a dead process (crash, kill, reboot) is detected via a
  Windows `OpenProcess` liveness check on the recorded PID and reclaimed
  automatically — no stale cleanup command to remember.
- `hold(owner, reason, vram_mb=...)` is the normal API: a context manager that
  acquires, announces, and always releases (including on exception).
- `can_fit(vram_mb)` / `free_vram_mb()` / `status()` are non-blocking
  inspection (fail-fast callers like the Ollama proxy use them). `status()`
  returns `"GPU free"` or `"GPU held by <holder>; <holder> ..."` (batch scripts
  string-match those two prefixes).
- VRAM used by programs that don't go through the lock (desktop apps, an
  Ollama model left resident) is invisible to it — raise `GPU_LOCK_RESERVE_MB`
  if something permanently takes a slice.
- Long-running servers (ComfyUI, the Ollama proxy) load this module once at
  start: **restart them** to pick up changes. Until then they still use the old
  single-lock protocol and can overlap with sharing holders.

## Wiring in this repo

Only the code that actually drives the GPU acquires the lock; CPU-only steps
(word-list scanning, mkvmerge remuxing, ffmpeg audio encoding, JSON/report
writing) never touch it, so they never wait on anything.

| Component | Hook point | Declared VRAM | How |
|---|---|---|---|
| `voice_to_text/transcribe.py` | WhisperX model load + transcription loop, only when `device == "cuda"` | `whisper_vram_mb(model, compute_type, align, diarize)` — default large-v3-turbo + align + diarize = 5000 MB | in-process `hold` |
| `voice_to_text/transcribe_clip_batch.py` | replace-candidate scoring | `whisper_vram_mb(model, …)` — default `small` = 1500 MB | in-process `hold` |
| `profanity_filter/clean.py` | `_run_separator()` (audio-separator stemmer) | `STEMMER_VRAM_MB` = 2500 | in-process `hold`, per invocation |
| `profanity_filter/word_replace.py` | vocals stem for voice-model training | `STEMMER_VRAM_MB` = 2500 | in-process `hold` |
| `profanity_filter/word_replace_tts_driver.py` | Piper TTS / RVC convert / RVC train | 700 / 2500 / 6000 | in-process `hold` |
| `profanity_filter/parakeet_transcribe.py` | Parakeet ASR | `PARAKEET_VRAM_MB` = 3000 | in-process `hold` |
| ComfyUI `execution.py` | per prompt | whole GPU by default (it grabs all free VRAM and keeps models resident); `GPU_LOCK_COMFYUI_MB` opts into sharing | in-process `hold` |
| Blender (`run_blender.ps1`, `illuminate/blender_render.py`) | the render | 4000 MB (`-VramMb` / `vram_mb=`) | `run` / `hold` |
| `illuminate/tts.py` | IndexTTS2 synth | 6000 MB (estimate) | in-process `hold` |
| `illuminate/ollama_proxy.py` | each chat/generate | the model's loaded `size_vram` (or on-disk size + 600 MB); a model over budget = whole GPU | `acquire`/`release(lease)` |
| `parler_tts_spike/test_*.py` | Parler TTS research | 4500 MB | in-process `hold` |
| `parler_tts_spike/calibrate_sentence_vram.py` | measures peak VRAM | exclusive on purpose | in-process `hold` |

Numbers marked estimates are planning figures, not measurements — measure with
`nvidia-smi` during a real run and adjust the constant. Together they are what
lets, e.g., a 5000 MB transcription and a 2500 MB stemming job (7500 ≤ 7680)
run at once on this card, where before one always waited for the other.

Transcription inside `profanity_filter` (`clean.py` / `_whisperx_check.py`)
shells out to `transcribe.py`, which declares its own VRAM — nothing extra to
wire.

Both import this file with
`sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gpu_lock"))`
since it isn't installed into any venv — it's meant to be reached by a
relative path to this sibling folder, not pip-installed.

## Wiring in your own tools

Two shapes, depending on whether the GPU work happens in your own Python
process or in an external program you launch:

**In-process** (most common — your own script loads a model and calls it):

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gpu_lock"))
import gpu_lock

with gpu_lock.hold("my-tool", f"processing {input_name}", vram_mb=4000):
    ...load model, run inference...   # omit vram_mb (or None) = exclusive, whole GPU
```

**Wrapping an external process** (e.g. a renderer or CLI tool you invoke as
its own executable, where you can't easily inject a Python context manager
into its code):

```powershell
python gpu_lock.py run --owner my-renderer --reason "scene.blend" --vram-mb 4000 -- `
    C:\Path\To\renderer.exe --some --flags
```

`run` acquires the declared VRAM (no `--vram-mb` = exclusive), runs the given command with its stdio inherited so
progress output still shows normally, releases the lock when it exits
(success or failure), and forwards its exit code.

Keep the `reason` short and specific (input filename, job id, scene name) —
it's the only thing another waiting process's user sees while queued.

## Manual recovery / inspection

```powershell
python gpu_lock.py status            # holders + their VRAM, free VRAM, queue length
python gpu_lock.py release --force   # drops EVERY holder; only if auto-repair somehow doesn't kick in
```

Any Python 3 interpreter works (stdlib only).

## A server process (long-running, handles jobs one at a time internally)

If the GPU-using thing is a persistent server (e.g. a job queue that already
serializes its own work), the lock only needs to wrap the actual
job-execution span, not the whole server lifetime — acquire (declaring the
job's VRAM) right before running a submitted job, release that lease right
after, so the server sits unlocked
while idle and other tools can use the GPU between jobs. A no-op fallback
(skip locking if the module can't be imported) is worth adding at that call
site so a missing/relocated `gpu_lock` folder degrades to "no queuing"
instead of crashing the server.
