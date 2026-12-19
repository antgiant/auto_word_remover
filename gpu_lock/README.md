# gpu_lock

A tiny VRAM-aware gate for a machine that runs more than one GPU-hungry tool
and only has one GPU to share between them. Each tool declares how much VRAM
it needs; `gpu_lock.py` runs tools together whenever their VRAM adds up to what
the card has, and makes the rest wait their turn automatically and tells them
why. A tool that doesn't declare VRAM gets the whole GPU to itself, as before.

- No install needed: it's a single stdlib-only file, no dependencies.
- Default behavior is to queue (first come, first served): if there isn't
  enough free VRAM, whoever asks next just waits and prints who they're
  waiting behind and for how long.
- A tool that crashed or was killed without releasing the lock doesn't jam
  things up — the next waiter detects the dead process and reclaims it
  automatically.

This repo wires it into `voice_to_text` (only while actually running on the
GPU) and, through that, `profanity_filter` (which calls into `voice_to_text`
for transcription). See `AGENTS.md` for the mechanism and for wiring in your
own tools.
