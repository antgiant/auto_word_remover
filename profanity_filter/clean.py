#!/usr/bin/env python
"""
Profanity_Filter - remove flagged profanity from a media file's audio.

End-to-end from a single media file:

  1. transcript  reuse "<name>.json" next to the input, else run Voice_to_Text
                 on the ORIGINAL audio - but only once it's actually known to
                 be needed (see get_transcript() in main()): deferred until
                 step 3's discovery chain either finds a subtitle to resync
                 against or runs out of methods, so a file with no subtitle
                 anywhere is detected BEFORE ever transcribing the original
                 mix, and goes straight to the vocals-stem transcript below
                 instead of transcribing twice.
  2. flag        flag_language.py (this folder) finds every hit + timestamp
  3. backfill    a text subtitle track is cross-checked for words the
                 transcript missed entirely; found ones are timed via the
                 transcript's own word timings where possible (see
                 flag_language.backfill_from_srt). Discovery order, first
                 usable one wins: an embedded text/CC608 track, then a
                 sidecar subtitle FILE next to the input (e.g. "Movie.srt"),
                 then OCR'd from an embedded PGS/VobSub bitmap track, then
                 (last resort) fetched from OpenSubtitles, then (if THAT
                 didn't pan out either - no key, no match, quota exhausted,
                 or a resync-validation rejection) SubDL, a second,
                 independent subtitle source (see subdl.py). A sidecar file
                 or either online source is treated the same way, not like
                 an embedded track: it did not necessarily come from THIS
                 exact cut of the file, so its own timestamps are never
                 trusted either - all are realigned to the transcript's own
                 word timings via flag_language.resync_units_to_transcript
                 before use. See AGENTS.md.

                 If EVERY method above comes up empty (see
                 Config.stem_retranscribe), the transcript from step 1 is the
                 only safety net left, so it's worth paying for a second,
                 better-odds attempt at it: the chosen audio track's vocals
                 are isolated with the stemmer (build_vocals_stem, the
                 "Vocals" stem rather than mute_fill's "Instrumental") and
                 re-transcribed into "<name>.vocals.json"
                 (ensure_vocals_transcript). If step 1 never ran at all (no
                 candidate was found anywhere, so get_transcript() was never
                 called), this vocals-stem transcript simply BECOMES step 1's
                 transcript - one Voice_to_Text call total, not two. Only
                 when a candidate WAS found but failed to resync does this
                 run as a genuine second pass, merging in whatever it catches
                 that the first pass missed entirely (scan_vocals_transcript /
                 _dedupe_vocals_hits). No-ops with a warning when no stemmer
                 is installed. On a <=2 channel track, the SAME separator
                 invocation also returns the whole-track Instrumental stem
                 for free (build_vocals_stem's also_instrumental) - step 4's
                 mute_fill="stems" reuses it instead of stemming the track
                 again (see mute_track's cached_whole_instrumental).
  4. remove      ffmpeg pulls ONE audio track out and removes each flagged span:
       method "mute"  (default) - every flagged span is stemmed (mute_fill =
                 "stems", the default): a high-quality stemmer (audio-separator,
                 see STEM_VENV) pulls the ambient noise/music out of just that
                 span (or the whole track once, whichever's cheaper - see
                 _predict_stem_seconds) and that plays through instead of dead
                 air, on every channel count including plain stereo. Set
                 mute_fill = "silence" for the old dead-air behaviour, or if no
                 stemmer is installed (it's the automatic fallback when
                 STEM_VENV isn't found). No automatic center-channel-only
                 muting - see "dialog" below for where that moved and why.
       method "bleep" - every channel is muted and a 1 kHz tone laid over it.
       method "cut"   - the flagged span is spliced out entirely, shortening
                 the file. AUDIO-ONLY INPUTS ONLY (e.g. audiobooks) - cutting
                 a video file's audio would desync it from the picture, so a
                 video track refuses this method. There is no "keep the
                 original as an alt track" for cut (the duration changed, so
                 that's not meaningful); the output is the cut file itself,
                 same container/codec as the input, no mkvmerge remux.
                 On an mp3 source this is genuinely LOSSLESS (mp3_splice_cut):
                 every kept region is a plain stream copy, bit-identical to
                 the source - nothing is decoded or re-encoded, only the
                 flagged spans disappear. Every other codec falls back to a
                 decode+re-encode pass (cut_track) since naive concatenation
                 glitches on codecs with inter-frame prediction (AAC, etc.).
                 ID3v2 tags (including cover art and nonstandard frames) are
                 copied from the source onto an mp3 output byte-for-byte via
                 mutagen, not ffmpeg's lossier -map_metadata.
       method "dialog" - a different job entirely: strip ALL dialogue from
                 the track (not just flagged words - the wordlists/transcript
                 aren't even consulted) into a new "(Wordless)" track, added
                 as a non-default alt track alongside the original (see
                 dialog_track_default to make it default instead). Always
                 stems dialogue out of every channel by default - same
                 channel count as the source wherever the stemmer can manage
                 it, becomes the whole output track. Center-channel-ONLY
                 muting (mute just the center channel for the whole runtime,
                 every other channel untouched) is available but never
                 inferred - it requires an explicit --center-mute per file
                 (same opt-in posture as --method bleep), and fails loudly if
                 the chosen track doesn't have a recognised center channel to
                 mute. Auto-detecting this used to be the default (compare
                 center-channel RMS against every other channel during the
                 file's dialogue moments); removed after it broke on a real
                 mixed-content film (some dialogue center-isolated, some not)
                 where no single whole-file aggregate reading could be right
                 - see dialog_remove_track / build_instrumental_stem and
                 AGENTS.md's "Center-channel-only removal" section.
  5. subs        (mute/bleep only) every cue that overlaps a removed span has
                 its profane words censored: "mute" removes them entirely
                 (the audio has no audible trace left either), "bleep"
                 replaces them with *** (subs_mask), matching the audible
                 tone. "dialog" leaves subtitles completely alone (there's
                 nothing left to censor, and the removed dialogue may still
                 be worth reading).
  6. remux       (mute/bleep/dialog) mkvmerge muxes the cleaned audio (+
                 cleaned subtitle, mute/bleep only) back in. mute/bleep add it
                 as a new DEFAULT track named "<original label> (Cleaned)";
                 dialog adds "<original label> (Wordless)" as a non-default
                 track by default. Video and all other tracks are copied
                 bit-for-bit.
  7. replace     the source file is REPLACED IN PLACE: once the build above
                 succeeds, the pre-clean original is moved to the Windows
                 Recycle Bin (recoverable, never a hard delete - see
                 send_to_recycle_bin) and the newly built file takes its
                 place at the same path (same folder/stem; the extension
                 changes only for mute/bleep/dialog on a non-.mkv source,
                 since mkvmerge always writes .mkv). Nothing is touched on
                 disk until the build finishes successfully.

Usage:
  clean.py "Movie (2002).mkv"
  clean.py "Movie.mkv" --method bleep --beep-gain-db -8
  clean.py "Audiobook.m4b" --method cut
  clean.py "Movie.mkv" --method dialog
  clean.py "Movie.mkv" --dry-run
  clean.py "Movie.mkv" --force  # rebuild even if a rerun finds the same words already covered
  clean.py "Movie.mkv" --stt-only --transcript-formats all --diarize-transcript
      # pre-warm the transcript + local-subtitle backfill only - writes <name>.flags.json,
      # never touches audio or replaces the source (see "stt" step below)

The stemmer (mute_fill="stems", and --method dialog by default) needs a
one-time setup - see README.md - and both features degrade automatically
(to plain silence / a clear error) when it isn't installed.

--stt-only runs steps 1-3 below (transcript, flag, backfill - OpenSubtitles
forced off, so only subtitles already local to the file are used: embedded
text/CC608, a sidecar file, or an OCR'd PGS/VobSub bitmap track) and writes
"<name>.flags.json" instead of continuing to step 4 (remove)/5 (subs)/6
(remux)/7 (replace) - the source is never touched. A later plain
`clean.py <file>` run on the same file reuses the cached "<name>.json"
transcript automatically (ensure_transcript() - see its own docstring for
the alignment check that guards this reuse) instead of re-running
Voice_to_Text, so the (GPU-heavy) transcription cost is paid at most once no
matter which mode ran first. Note the report filename is deliberately NOT
"<name>.bleeps.json" - that name is a "fully processed, nothing left to do"
sentinel some batch drivers key off of (see AGENTS.md), and an --stt-only
pass is explicitly not a real clean.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
VOICE_TO_TEXT = HERE.parent / "voice_to_text"
GPU_LOCK_DIR = HERE.parent / "gpu_lock"

# Set once near the top of main() to "<media.name> [<cfg.method>]" - read by
# _invoke_separator() so the shared gpu_lock's reason string names the real
# movie/file being processed, not just a temp intermediate wav's filename
# (e.g. "ch0_stereo.wav", which says nothing about which of dozens of
# concurrently-queued files it belongs to). One process only ever handles
# one input file, so a plain module global is safe here - no threading.
_CURRENT_JOB = ""

# Empirically calibrated audio-separator per-invocation cost model, used by
# mute_track() to predict per-span vs. whole-track total wall-clock time and
# pick whichever is actually faster on this machine's GPU, instead of a
# rough word-count proxy. cost(duration) = STEM_STARTUP_S + STEM_RATE *
# duration: STEM_STARTUP_S is the fixed per-invocation cost (ONNX model
# load + CUDA context init + the surrounding ffmpeg channel-extract/fold
# calls) that dominates for short clips; STEM_RATE is the actual chunk-
# processing throughput once past startup, which dominates for long
# (whole-track) inputs. Measured during this rollout: STEM_STARTUP_S=9.0
# from ~9.3s/channel-invocation across dozens of real ~4-5s per-span clips
# from a real movie's per-span run; STEM_RATE=0.10 by holding that same
# startup fixed and solving against three other real whole-track movie runs,
# which independently agreed to within about 10% of each other (0.111, 0.096,
# 0.094). Re-measure both constants if the GPU or stemmer model changes.
STEM_STARTUP_S = 9.0
STEM_RATE = 0.10

# A same-day attempt to also fold a flat per-invocation gpu_lock queueing
# penalty into this model (STEM_LOCK_OVERHEAD_S) was reverted: that
# conflated real GPU compute time with a guessed, flat contention assumption
# that would cost genuine extra compute (whole-track over a long file is
# MORE actual separator work than a handful of short per-span clips, not
# less) even when the GPU is idle and no such queueing exists. Starvation
# under real contention is gpu_lock's own FIFO queue's job to prevent (see
# gpu_lock.py's ticket queue, fixed the same day) - every waiter now gets a
# bounded, fair turn regardless of how many acquisitions a file needs, so
# this model is free to stay what it was always meant to be: a pure
# compute-time prediction, uncontaminated by guesses about what else
# happens to be sharing the GPU at the time.
SPLICE_CONTEXT_S = 3.0  # real audio padding added on each side of a span before stemming - see
#   splice_stemmed_spans. Raised from 2.0 (2026-11-19) when splice_stemmed_spans switched from one
#   separator invocation per span to concatenating every pending span's padded clip into ONE file
#   and stemming it once (see that function's docstring): the padding now does double duty as the
#   buffer between adjacent clips in the concatenated file, not just extra material for the
#   separator to work with. Sized to exceed roughly half the default MDX-Net overlap-blend zone
#   (hop_length=1024, segment_size=256, overlap=0.25 -> ~5.9s analysis chunks, ~1.5s overlap
#   region between consecutive chunks at 44.1kHz) on EACH side of a splice point, so that blend
#   zone - wherever it happens to land relative to the splice - stays inside the discarded padding
#   instead of bleeding into the kept span. Deliberately real audio from the span's own
#   neighborhood, not synthetic silence or noise: a hard drop to a synthetic signal is a shape
#   real film audio never produces and the model has no clean prior for, which risks relocating a
#   boundary artifact rather than removing it, whereas two real (if unrelated) clips glued
#   together are still in-distribution for a model trained on real audio.

CODEC_EXT = {"flac": ".mka", "ac3": ".ac3", "eac3": ".eac3", "aac": ".m4a"}

# "cut" method: re-encode with whatever the source audio codec already is (the
# output KEEPS the source file's own extension/container - an audiobook.m4b
# comes back as audiobook (Cleaned).m4b, just shorter).
# {ffprobe codec_name: (ffmpeg encoder, lossless?)}
CUT_CODEC_MAP = {
    "mp3": ("libmp3lame", False), "aac": ("aac", False),
    "vorbis": ("libvorbis", False), "opus": ("libopus", False),
    "flac": ("flac", True), "alac": ("alac", True),
    "ac3": ("ac3", False), "eac3": ("eac3", False),
    "pcm_s16le": ("pcm_s16le", True), "pcm_s24le": ("pcm_s24le", True),
    "pcm_f32le": ("pcm_f32le", True),
}
CUT_FALLBACK_CODEC = ("libmp3lame", False)  # unrecognised source codec

# ffmpeg's standard channel layouts (`ffmpeg -layouts`) that occur in real
# movie audio, channel order as ffmpeg defines it. Used to locate the center
# (dialogue) channel by name rather than guessing an index from a bare count.
CHANNEL_LAYOUTS = {
    "mono": ["FC"], "stereo": ["FL", "FR"], "2.1": ["FL", "FR", "LFE"],
    "3.0": ["FL", "FR", "FC"], "3.0(back)": ["FL", "FR", "BC"],
    "4.0": ["FL", "FR", "FC", "BC"],
    "quad": ["FL", "FR", "BL", "BR"], "quad(side)": ["FL", "FR", "SL", "SR"],
    "3.1": ["FL", "FR", "FC", "LFE"],
    "5.0": ["FL", "FR", "FC", "BL", "BR"], "5.0(side)": ["FL", "FR", "FC", "SL", "SR"],
    "4.1": ["FL", "FR", "FC", "LFE", "BC"],
    "5.1": ["FL", "FR", "FC", "LFE", "BL", "BR"],
    "5.1(side)": ["FL", "FR", "FC", "LFE", "SL", "SR"],
    "6.0": ["FL", "FR", "FC", "BC", "SL", "SR"],
    "6.0(front)": ["FL", "FR", "FLC", "FRC", "SL", "SR"],
    "6.1": ["FL", "FR", "FC", "LFE", "BC", "SL", "SR"],
    "6.1(back)": ["FL", "FR", "FC", "LFE", "BL", "BR", "BC"],
    "6.1(front)": ["FL", "FR", "LFE", "FLC", "FRC", "SL", "SR"],
    "7.0": ["FL", "FR", "FC", "BL", "BR", "SL", "SR"],
    "7.0(front)": ["FL", "FR", "FC", "FLC", "FRC", "SL", "SR"],
    "7.1": ["FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR"],
    "7.1(wide)": ["FL", "FR", "FC", "LFE", "BL", "BR", "FLC", "FRC"],
    "7.1(wide-side)": ["FL", "FR", "FC", "LFE", "FLC", "FRC", "SL", "SR"],
}

OPENSUBS_TRACK_SUFFIX = " (OpenSubtitles)"  # the extra uncensored track remux() adds for an
#                                             OpenSubtitles-sourced subtitle (see main()) - not a
#                                             Config field since, unlike track_name_suffix, it's not
#                                             meant to be user-tunable, just recognised on rerun
#                                             (is_own_output_track) so it's replaced, not duplicated
SIDECAR_TRACK_SUFFIX = " (Sidecar)"  # same idea as OPENSUBS_TRACK_SUFFIX, for a sidecar subtitle
#                                       file next to the input - see find_sidecar_subtitle/main()
SUBDL_TRACK_SUFFIX = " (SubDL)"  # same idea as OPENSUBS_TRACK_SUFFIX, for a subdl.com-sourced
#                                   subtitle - see subdl.py/main()

SIDECAR_SUB_EXTS = (".srt", ".vtt", ".ass", ".ssa")  # ffmpeg converts .ass/.ssa to plain SRT text
#                                                        before resyncing; .srt/.vtt parse as-is
#                                                        (flag_language.parse_srt's timestamp regex
#                                                        already accepts either decimal separator).
#                                                        Listed in the order preferred when two
#                                                        otherwise-tied sidecar candidates are found.

LANG_NAMES = {
    "eng": "English", "spa": "Spanish", "fre": "French", "fra": "French",
    "ger": "German", "deu": "German", "ita": "Italian", "jpn": "Japanese",
    "por": "Portuguese", "rus": "Russian", "chi": "Chinese", "zho": "Chinese",
    "kor": "Korean", "dut": "Dutch", "nld": "Dutch", "und": "",
}

# 2-letter -> 3-letter, for matching a sidecar subtitle's "<stem>.<lang>.srt"
# tag (commonly 2-letter) against a track's 3-letter language property -
# same pairs as opensubtitles.py's LANG_2TO3 (kept separate: this module
# doesn't otherwise depend on opensubtitles.py, and the OCR/sidecar/audio
# paths all key on the 3-letter form already).
LANG_2TO3 = {
    "en": "eng", "es": "spa", "fr": "fre", "de": "ger", "it": "ita",
    "ja": "jpn", "pt": "por", "ru": "rus", "zh": "chi", "ko": "kor", "nl": "dut",
}

try:
    import tomllib  # py3.11+
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as tomllib  # py3.10 and earlier: pip install tomli
    except ModuleNotFoundError:
        tomllib = None


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class Config:
    method: str = "mute"               # "mute" (stems each flagged span) | "bleep" | "cut" | "dialog"
    categories: list = dataclasses.field(default_factory=lambda: ["profanity"])
    pad_start: float = 0.10
    pad_end: float = 0.10
    merge_gap: float = 0.20
    beep_hz: int = 1000
    beep_gain_db: float = -6.0         # tone peak level, dBFS ("bleep" only)
    clean_codec: str = "ac3"           # ac3 | eac3 | aac | flac (lossless)
    clean_bitrate: str = "224k"        # lossy codecs only, for a <=2ch source
    clean_bitrate_surround: str = "448k"  # lossy codecs only, for a >2ch source (unless --clean-bitrate given)
    center_mute: bool = False          # "dialog" only: mute just the center channel for the
    #                                    whole runtime instead of stemming dialogue out of every
    #                                    channel - never inferred, opt-in per file only (same as
    #                                    --method bleep); fails loudly if the chosen track has no
    #                                    recognised center channel
    source_track: str = "default"      # "default" | index | 3-letter language | "commentary" |
    #                                    "descriptive" ("audio-description"/"ad" alias) - see
    #                                    choose_audio()/is_commentary_or_descriptive_track()
    track_name_suffix: str = " (Cleaned)"
    faith_track_suffix: str = " (Cleaned - Christian Edition)"  # used instead of
    #                                    track_name_suffix when faith_detection (below) swaps in
    #                                    the *_strict wordlists - see resolve_categories() - so a
    #                                    faith-based title's cleaned track/filename is never
    #                                    mistaken for (or silently overwritten by) a normal-rules
    #                                    "(Cleaned)" one, and the two are distinguishable at a
    #                                    glance. Not used for cfg.method == "dialog" (that method
    #                                    never calls resolve_categories - see main()).
    sync_ms: int = 0                   # mkvmerge --sync for the clean track

    mute_fill: str = "stems"           # "mute" only: "stems" (default) plays the stemmed-out
    #                                    ambient noise/music through the muted span instead of dead
    #                                    air; "silence" is the old behaviour.
    stem_model: str = "UVR-MDX-NET-Inst_HQ_3.onnx"  # audio-separator model, Vocals/Instrumental stems

    dialog_track_suffix: str = " (Wordless)"
    dialog_track_default: bool = False  # "dialog": make the new (Wordless) track the default audio

    cut_bitrate: str = "96k"           # "cut" only, lossy source codecs (audiobooks are low-bitrate speech)

    subs_track: str = "default"        # SubRip track to clean: "default"|index|lang|"none"
    subs_mask: str = "***"             # what bleeped words become in the subtitle
    subs_pad: float = 0.15            # s of slack when matching cues to bleep spans
    srt_backfill: bool = True          # also cross-check the embedded SRT for missed words

    sidecar_subs: bool = True          # when there's no usable embedded text/CC608 track, look for
    #                                    an external subtitle FILE sitting next to the input (e.g.
    #                                    "Movie.srt", "Movie.en.srt") before falling back to OCR'ing
    #                                    an embedded bitmap track. Unlike an embedded track, a
    #                                    sidecar isn't assumed to already match this exact file's
    #                                    cut - it's treated exactly like an OpenSubtitles download
    #                                    (resynced against the transcript's own word timings via
    #                                    flag_language.resync_units_to_transcript, added as its own
    #                                    extra "(Sidecar)" track - see find_sidecar_subtitle/main()).
    sidecar_lang: str = ""             # 2- or 3-letter language to prefer when more than one sidecar
    #                                    file exists ("" = derive from the chosen audio track's own
    #                                    language)

    pgs_ocr: bool = True               # when there's no text/sidecar subtitle but there IS a PGS
    #                                    (Blu-ray bitmap) one, OCR it into a real SRT (see pgs_ocr.py)
    #                                    and use that for srt_backfill/censoring instead of skipping
    #                                    subtitles entirely. Needs Tesseract - see locate_tesseract().
    pgs_ocr_lang: str = ""             # Tesseract language code, "" = derive from the track's own
    #                                    3-letter language tag (falls back to "eng" if unrecognised)

    vobsub_ocr: bool = True            # same idea as pgs_ocr, for VobSub (DVD bitmap) tracks - only
    #                                    tried when there's no text/sidecar track AND no PGS track
    #                                    either (see vobsub_ocr.py; main()'s subtitle-discovery order)
    vobsub_ocr_lang: str = ""          # Tesseract language code, "" = derive from the track's own
    #                                    3-letter language tag (falls back to "eng" if unrecognised)

    opensubtitles: bool = True         # last resort in the subtitle-discovery chain, tried only when
    #                                    there's no usable text/CC608/sidecar/PGS/VobSub subtitle at
    #                                    all (the common case for a TV recording). Needs an API key -
    #                                    opensubtitles.py's docstring / README "OpenSubtitles setup".
    #                                    The fetched file's own timestamps are NEVER trusted - see
    #                                    flag_language.resync_units_to_transcript(). On success, adds
    #                                    TWO new subtitle tracks (unlike every other source above,
    #                                    which already has an "original" passing through untouched):
    #                                    "<lang> (OpenSubtitles)" (uncensored, non-default) and
    #                                    "<lang> (OpenSubtitles) (Cleaned)" (censored, default).
    opensubtitles_lang: str = "en"     # 2-letter language to search/download ("" = derive from the
    #                                    chosen audio track's own language)
    opensubtitles_query: str = ""      # override the title auto-guessed from the filename
    opensubtitles_id: str = ""         # exact OpenSubtitles file_id to download - bypasses search

    subdl: bool = True                 # SECOND, independent subtitle source (subdl.com, see
    #                                    subdl.py) - tried whenever OpenSubtitles didn't produce a
    #                                    usable result (no key, no match, quota exhausted, or its
    #                                    own resync validation rejected a wrong-film match), not
    #                                    only when OpenSubtitles is unconfigured. Needs its own
    #                                    free API key - subdl.py's docstring / sign up at
    #                                    https://subdl.com. Same "never trust its own timestamps"
    #                                    posture as opensubtitles above.
    subdl_lang: str = "en"             # 2-letter language to search/download ("" = fall back to
    #                                    opensubtitles_lang, then the chosen audio track's language)
    subdl_query: str = ""              # override the title auto-guessed from the filename

    faith_detection: bool = True        # TMDB keyword/genre lookup (tmdb.py) to detect an overtly
    #                                    Christian / faith-based film (movie OR TV) - when found,
    #                                    swaps "irreverence"/"profanity" for the stricter
    #                                    "irreverence_strict"/"profanity_strict" wordlists in
    #                                    resolve_categories() (FAITH_CATEGORY_SWAP). irreverence.txt's
    #                                    exclamation patterns ("sweet Jesus", "my Lord", "God
    #                                    willing", ...) and profanity.txt's bare "hell"/"ass"/"whore"/
    #                                    "prick" are overwhelmingly SINCERE prayer/worship or literal
    #                                    scripture in that genre, not profanity - muting them would be
    #                                    the opposite of this tool's purpose. Needs a free TMDB API
    #                                    key (see tmdb.py docstring); degrades gracefully (a warning,
    #                                    the normal wordlists are used) without one, or when neither
    #                                    category is even in --categories to begin with.
    tmdb_query: str = ""                # override the title auto-guessed from the filename for the
    #                                    TMDB faith-based lookup above (same idea as opensubtitles_query)

    stem_retranscribe: bool = True     # absolute last resort, tried only when the ENTIRE subtitle-
    #                                    discovery chain above (embedded/sidecar/PGS/VobSub/
    #                                    OpenSubtitles) came up with nothing at all - meaning the
    #                                    transcript is the only detection safety net this file has.
    #                                    Isolates vocals out of the chosen audio track (the stemmer's
    #                                    "Vocals" stem, not "Instrumental" - see build_vocals_stem)
    #                                    and re-transcribes just that, cached as "<name>.vocals.json"
    #                                    next to the input. Measured (voice_to_text/AGENTS.md,
    #                                    "Reducing the Whisper miss rate") to recover real misses -
    #                                    dialogue masked by music/effects that Whisper never decodes
    #                                    from the original mixed track at all - worth the extra
    #                                    transcription pass specifically here, where any independent
    #                                    catch matters most, even though it's too costly to run as a
    #                                    library-wide default. No-ops (with a warning) when no
    #                                    stemmer is installed - see locate_stem_tool().
    stem_retranscribe_min_gain_s: float = 1.0  # a vocals-stem hit within this many seconds of an
    #                                    already-found hit (same word) is treated as the same
    #                                    occurrence, not a new catch - see _dedupe_vocals_hits()

    output_dir: str = "out"             # scratch dir for temp files + --keep-temp debug artifacts only -
    #                                    the cleaned result itself replaces the source in place (see
    #                                    send_to_recycle_bin); this is NOT where it ends up
    retranscribe: bool = False
    overwrite: bool = False

    stt_only: bool = False              # detect-and-report only: run transcript + the local-only
    #                                    subtitle-discovery/backfill chain (OpenSubtitles forced off -
    #                                    see main()) and write "<name>.flags.json", but never touch
    #                                    audio/mux/replace the source. Meant for a sweep that wants the
    #                                    (expensive, GPU-bound) transcript - and the (cheap) local-
    #                                    subtitle backfill - cached ahead of time without actually
    #                                    cleaning the file yet. Deliberately writes a DIFFERENT report
    #                                    name than --record-clean's "<name>.bleeps.json": that filename
    #                                    is the "<name>.bleeps.json" ? fully processed, skip forever"
    #                                    sentinel a batch driver like _batch_movies_full.py's
    #                                    discover_new() keys off of - an stt-only pass must never look
    #                                    like a real clean to that logic.
    transcript_formats: str = "json"    # forwarded to voice_to_text's own --formats - "json" (default,
    #                                    the only format clean.py's own detection needs) or "all"/a
    #                                    comma list for a sweep that wants the full output set (srt/
    #                                    vtt/txt/tsv/speakers.txt/words.json) cached for other uses too
    transcript_diarize: bool = False    # forwarded as --diarize/--no-diarize to voice_to_text - off by
    #                                    default (clean.py's own detection never needs speaker labels,
    #                                    and diarization is a real extra GPU cost); a caller building a
    #                                    generally-useful transcript library (e.g. the --stt-only sweep)
    #                                    can turn it on. --method replace forces this on regardless -
    #                                    see main().
    replace_num_speakers: int | None = None     # "replace" only: hint the exact speaker count to
    #                                    voice_to_text's diarization (forced on for this method -
    #                                    see main()) when you already know it; None = auto-detect
    replace_min_speakers: int | None = None     # "replace" only: same idea, a lower bound
    replace_max_speakers: int | None = None     # "replace" only: same idea, an upper bound

    # "replace" only: swap a flagged word/phrase for a different, non-profane
    # one instead of removing it - see wordlists/replacements.txt and
    # word_replace.py. Falls back to the normal mute behaviour, per flagged
    # occurrence, whenever a step below can't produce a confident result.
    replace_wordlist: str = str(HERE / "wordlists" / "replacements.txt")  # hand-authored word -> replacement(s) map
    replace_pool: str | None = None        # path to a FLAT replacement pool (one word/phrase per
    #                                    line, no "=>" mapping) - when set, overrides replace_wordlist
    #                                    entirely and switches to pool mode: every flagged occurrence,
    #                                    regardless of which word it actually was, gets a few candidates
    #                                    drawn RANDOMLY (deterministically per hit, not per mapped word)
    #                                    from this one shared bucket. Exists so a listener can't infer
    #                                    anything about the original word from the replacement - mapped
    #                                    mode (replace_wordlist) always has SOME fixed word->word
    #                                    correspondence even if you pick silly replacements, since the
    #                                    same source word always draws from the same candidate list.
    #                                    See wordlists/blue(y)_pool.txt and AGENTS.md.
    replace_max_word_candidates: int = 2   # try at most this many replacement words per flagged
    #                                    occurrence (in replacements.txt's own priority order) before
    #                                    giving up and muting it
    replace_min_donor_isolation_s: float = 0.12   # a candidate donor clip (a real recorded instance
    #                                    of the replacement word elsewhere in this same file) shorter
    #                                    than this is too likely to be alignment noise to trust
    replace_donor_search_window_s: float = 0.0    # restrict donor search to within this many seconds
    #                                    of the flagged occurrence; 0 (default) searches the whole file
    replace_min_speaker_audio_s: float = 30.0     # need at least this much isolated vocal audio for
    #                                    a given speaker before attempting to train a voice-conversion
    #                                    model for them - below this, synthesis is skipped for that
    #                                    speaker's hits (falls back to donor-only / mute)
    replace_prosody: bool = True          # transplant the original word's pitch/energy contour onto
    #                                    the replacement audio so emotional delivery isn't flattened -
    #                                    a human opt-out (like center_mute), not an automatic fallback
    replace_scene_blend: bool = True      # loudness/EQ-match the replacement audio to its neighbours
    #                                    and apply a rough reverb-decay approximation so it doesn't
    #                                    sit dry against the scene's own ambience
    replace_score_model: str = "small"    # WhisperX model size used to re-transcribe and score each
    #                                    rendered candidate - deliberately smaller/cheaper than the
    #                                    main transcript's own model, this only needs rough
    #                                    intelligibility, not production accuracy
    replace_quality_threshold: float = 0.55   # a candidate scoring below this (0-1, intelligibility +
    #                                    duration fit) is rejected; if every candidate for a flagged
    #                                    occurrence is rejected, that occurrence is muted instead
    retrain_voice_model: bool = False     # force-retrain a speaker's cached voice-conversion model
    #                                    even if a cached one already exists - separate from
    #                                    --retranscribe since training cost is a different thing to
    #                                    force


def load_config(path: Path) -> Config:
    cfg = Config()
    if path.is_file() and tomllib is not None:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in dataclasses.fields(Config)}
        for key, val in data.items():
            if key in known:
                setattr(cfg, key, val)
            else:
                print(f"[config] ignoring unknown key: {key}", file=sys.stderr)
    return cfg


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
def _find(name: str, extra_dirs=()) -> str | None:
    for d in extra_dirs:
        for cand in (Path(d) / f"{name}.exe", Path(d) / name):
            if cand.is_file():
                return str(cand)
    return shutil.which(name)


# A dedicated venv for the stemmer (audio-separator, which pulls in torch/
# onnxruntime) so its dependency pins never touch the venv clean.py itself
# runs under, or any other tool's torch build. Not auto-installed; see
# README for the one-time setup command. Used by `mute_fill = "stems"` and
# `--method dialog`; both degrade gracefully (silence / a hard error,
# respectively) when it's missing.
STEM_VENV = HERE / ".venv-stem"


def locate_stem_tool() -> str | None:
    exe = STEM_VENV / "Scripts" / "audio-separator.exe"
    return str(exe) if exe.is_file() else None


PARAKEET_VENV = HERE / ".venv-parakeet"
#   Separate from STEM_VENV/VOICE_TO_TEXT's own venv on purpose - see parakeet_transcribe.py's
#   own docstring for why (needs a newer transformers than the main WhisperX/pyannote stack is
#   pinned to). Optional, same degrade-gracefully posture as the stemmer/OpenSubtitles/TMDB/
#   Tesseract integrations: locate_parakeet_tool() returning None just means
#   parakeet_second_opinion_rescue()'s bare-word-hallucination-candidate population falls back
#   to being left alone (never excluded on unconfirmed candidate status alone), not a hard
#   failure anywhere in the pipeline.


def locate_parakeet_tool() -> str | None:
    exe = PARAKEET_VENV / "Scripts" / "python.exe"
    script = HERE / "parakeet_transcribe.py"
    return str(exe) if exe.is_file() and script.is_file() else None


def locate_tesseract() -> str | None:
    """Tesseract OCR binary for pgs_ocr.py (PGS bitmap-subtitle OCR fallback -
    see Config.pgs_ocr). Checked at fixed install locations first, not just
    PATH: a winget install updates the registry-level user PATH, which an
    already-running shell/process won't see until it restarts - shutil.which
    is still tried last as a fallback for a PATH-based install."""
    for cand in (HERE / "bin" / "tesseract.exe",
                Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
                Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR" / "tesseract.exe"):
        if cand.is_file():
            return str(cand)
    return shutil.which("tesseract")


def locate_tools() -> dict:
    bins = [HERE / "bin", HERE / "bin" / "mkvtoolnix"]
    mkv_dirs = bins + [Path(r"C:\Program Files\MKVToolNix"),
                       Path(r"C:\Program Files (x86)\MKVToolNix")]
    tools = {
        "ffmpeg": _find("ffmpeg", bins),
        "ffprobe": _find("ffprobe", bins),
        "mkvmerge": _find("mkvmerge", mkv_dirs),
        "mkvextract": _find("mkvextract", mkv_dirs),
    }
    missing = [n for n, v in tools.items() if not v]
    if missing:
        raise SystemExit(
            f"[error] tool(s) not found: {', '.join(missing)}\n"
            f"        install MKVToolNix / ffmpeg on PATH, or drop the .exe(s) "
            f"in {HERE / 'bin'}")
    return tools


def _q(s) -> str:
    s = str(s)
    return f'"{s}"' if (" " in s or not s) else s


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    print("  $ " + " ".join(_q(c) for c in cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def run_mkvmerge(cmd: list) -> None:
    # mkvmerge's own exit codes: 0 = success, 1 = success but warnings were
    # issued, 2 = real error. Treating 1 as fatal (like a generic check=True
    # run() call would) causes false failures on multiplexes that actually
    # completed fine - this bit us repeatedly on real movies.
    print("  $ " + " ".join(_q(c) for c in cmd), flush=True)
    result = subprocess.run(cmd)
    if result.returncode == 1:
        print("  [warn] mkvmerge exited 1 (warnings only, multiplexing completed) - continuing",
              file=sys.stderr)
    elif result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd)


def run_json(cmd: list) -> dict:
    out = subprocess.run(cmd, check=True, capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stdout
    return json.loads(out)


def send_to_recycle_bin(path: Path) -> None:
    """Move `path` to the Windows Recycle Bin (recoverable) instead of
    permanently deleting it, via the shell32 SHFileOperationW API. Kept in
    ctypes/stdlib rather than adding a `send2trash` dependency, matching this
    project's no-pip-install-needed design. Windows-only, same as the rest of
    this toolkit."""
    import ctypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("wFunc", ctypes.c_uint),
            ("pFrom", ctypes.c_wchar_p),
            ("pTo", ctypes.c_wchar_p),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", ctypes.c_int),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.c_wchar_p),
        ]

    FO_DELETE = 0x0003
    FOF_ALLOWUNDO = 0x0040       # send to Recycle Bin instead of a hard delete
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    FOF_NOERRORUI = 0x0400

    # pFrom must be double-null-terminated for SHFileOperationW; ctypes'
    # c_wchar_p marshalling appends its own trailing null on top of the one
    # embedded here, satisfying that even for a single path.
    op = SHFILEOPSTRUCTW(
        hwnd=None, wFunc=FO_DELETE, pFrom=str(path) + "\0", pTo=None,
        fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI,
        fAnyOperationsAborted=0, hNameMappings=None, lpszProgressTitle=None,
    )
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted:
        raise OSError(f"could not move {path} to the Recycle Bin "
                     f"(SHFileOperationW code {result})")


def probe_streams(ffprobe: str, media: Path) -> list[dict]:
    return run_json([ffprobe, "-v", "error", "-show_streams", "-of", "json", str(media)])["streams"]


def has_video_track(streams: list[dict]) -> bool:
    """A real video stream - not just embedded cover art (attached_pic), which
    mp3/m4a/m4b audiobooks routinely carry and which is not a reason to treat
    the file as video."""
    return any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
              for s in streams)


def has_audio_track(streams: list[dict]) -> bool:
    """True when the media has at least one real audio stream."""
    return any(s.get("codec_type") == "audio" for s in streams)


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------
def _transcript_is_aligned(js: Path) -> bool:
    """True only if `js` was produced by a WhisperX run where forced
    alignment actually SUCCEEDED (transcribe.py's result["_meta"]["aligned"]
    - see its own docstring/comment, fixed alongside this to reflect real
    success rather than just whether alignment was requested). Without
    forced alignment, per-word timing is only whole-segment granularity,
    which is too coarse to safely drive span removal - a transcript that
    predates _meta (or had alignment fail/get skipped) must never be
    silently trusted as if it were a normal word-accurate cache hit. Used
    by ensure_transcript()/ensure_vocals_transcript() to gate reuse of any
    pre-existing "<name>.json" - including one dropped next to a file by an
    external sweep (e.g. a Voice_to_Text-only batch run over a library this
    tool hasn't cleaned yet), not just one this tool produced itself."""
    try:
        data = json.loads(js.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool((data.get("_meta") or {}).get("aligned"))


def _transcript_has_speakers(js: Path) -> bool:
    """True only if `js` carries real diarized speaker labels on at least
    one segment - parallel to _transcript_is_aligned(), same reasoning: a
    cached "<name>.json" can be perfectly aligned but have been produced by
    an earlier, non-diarized run (the common case before --method replace
    existed), and silently reusing it would skip speaker labeling entirely
    for donor-word matching / per-speaker voice models (see word_replace.py).
    Used by ensure_transcript()/ensure_vocals_transcript() to gate cache
    reuse specifically when cfg.transcript_diarize is True (forced on for
    --method replace - see main())."""
    try:
        data = json.loads(js.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return any(seg.get("speaker") for seg in (data.get("segments") or []))


def ensure_transcript(media: Path, cfg: Config, formats: str = "json",
                      diarize: bool = False) -> Path:
    js = media.with_suffix(".json")
    if js.is_file() and not cfg.retranscribe:
        if _transcript_is_aligned(js) and (not diarize or _transcript_has_speakers(js)):
            print(f"  transcript: {js.name} (reusing)")
            return js
        if _transcript_is_aligned(js):
            print(f"  [warn] {js.name} exists and is aligned, but carries no diarized speaker "
                  f"labels and diarization is required this run - re-transcribing with "
                  f"--diarize instead of reusing it", file=sys.stderr)
        else:
            print(f"  [warn] {js.name} exists but isn't a forced-aligned transcript "
                  f"(_meta.aligned missing/false) - word timings would be too coarse to trust; "
                  f"re-transcribing instead of reusing it", file=sys.stderr)
    py = VOICE_TO_TEXT / ".venv" / "Scripts" / "python.exe"
    script = VOICE_TO_TEXT / "transcribe.py"
    if not py.is_file() or not script.is_file():
        raise SystemExit(f"[error] no usable '{js.name}' next to the input and "
                         f"Voice_to_Text not found at {VOICE_TO_TEXT}")
    print(f"  transcript: running Voice_to_Text on {media.name} ...")
    # --overwrite always passed: this call only ever happens when a fresh run is actually
    # wanted (js absent, cfg.retranscribe, or the reuse-rejection above) - without it,
    # transcribe.py's own "<name>.json exists -> skip" check would silently hand back
    # whatever stale/unaligned file is already sitting there instead of redoing the work.
    cmd = [str(py), "-X", "utf8", str(script), str(media), "--formats", formats, "--overwrite"]
    cmd.append("--diarize" if diarize else "--no-diarize")
    if diarize:
        if cfg.replace_num_speakers is not None:
            cmd += ["--num-speakers", str(cfg.replace_num_speakers)]
        if cfg.replace_min_speakers is not None:
            cmd += ["--min-speakers", str(cfg.replace_min_speakers)]
        if cfg.replace_max_speakers is not None:
            cmd += ["--max-speakers", str(cfg.replace_max_speakers)]
    run(cmd, cwd=str(VOICE_TO_TEXT))
    if not js.is_file():
        raise SystemExit("[error] transcription produced no .json")
    if not _transcript_is_aligned(js):
        print(f"  [warn] {js.name}: alignment did not succeed even on this fresh pass - "
              f"word timings fall back to coarser segment-level times", file=sys.stderr)
    if diarize and not _transcript_has_speakers(js):
        print(f"  [warn] {js.name}: diarization produced no speaker labels on this pass - "
              f"donor/voice-model speaker matching will fall back to its undiarized heuristic",
              file=sys.stderr)
    return js


def load_matchers(cfg: Config) -> dict:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import flag_language  # lives in this folder
    return flag_language.load_matchers(only=set(cfg.categories))


FAITH_CATEGORY_SWAP = {"irreverence": "irreverence_strict", "profanity": "profanity_strict"}


def resolve_categories(cfg: Config, media: Path) -> list[str]:
    """Swap "irreverence"/"profanity" for the stricter "irreverence_strict"/
    "profanity_strict" wordlists (see wordlists/*_strict.txt) when `media` is
    detected as an overtly Christian / faith-based film via tmdb.py -
    irreverence.txt's exclamation patterns ("sweet Jesus", "my Lord", "oh my
    God", ...) and profanity.txt's bare "hell"/"ass"/"whore"/"prick" are
    overwhelmingly sincere prayer/worship or literal scripture in that genre,
    not profanity, so removing them would undo exactly what this tool is
    for. See AGENTS.md ("Faith-based detection"). No-op (returns
    cfg.categories unchanged) when neither category is in play,
    faith_detection is off, or detection can't tell either way (no API key,
    no match, network error).

    Also swaps cfg.track_name_suffix to cfg.faith_track_suffix as a side
    effect when the swap fires, so the cleaned track/filename this run
    produces is distinguishable from a normal-rules "(Cleaned)" one - every
    later consumer of cfg.track_name_suffix (is_own_output_track, remux,
    clean_label, the --keep-temp debug copies) runs after this call in
    main() and reads cfg.track_name_suffix fresh, so the swap just works."""
    cats = list(cfg.categories)
    if not (set(cats) & FAITH_CATEGORY_SWAP.keys()) or not cfg.faith_detection:
        return cats
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import tmdb
    try:
        faith = tmdb.check_faith_based(media, cfg, force=cfg.retranscribe)
    except Exception as exc:
        print(f"  [warn] faith-based detection failed ({exc!r}) - using the normal "
              f"profanity/irreverence wordlists", file=sys.stderr)
        return cats
    if not faith:
        return cats
    cfg.track_name_suffix = cfg.faith_track_suffix
    return [FAITH_CATEGORY_SWAP.get(c, c) for c in cats]


def load_extra_spans(path: Path) -> list[dict]:
    """Hand-reviewed spans that no wordlist can safely catch (e.g. sexual
    content using otherwise-ordinary words) - a JSON list of
    {"start": seconds, "end": seconds, "label": "...", "category": "..."}
    in the TARGET FILE's own local timeline. Turned into hit-shaped dicts so
    they flow through the exact same padding/merge/report path as a real
    wordlist hit; unlike wordlist hits they're never filtered by
    --categories, since picking one by hand already *is* the categorisation."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    hits = []
    for e in data:
        label = e.get("label") or e.get("text") or "manual"
        hits.append({
            "time": float(e["start"]), "end": float(e.get("end", e["start"] + 0.6)),
            "categories": [e.get("category", "manual")], "match": label,
            "context": e.get("text", label), "speaker": None,
            "locator": "manual", "source": "manual",
        })
    return hits


def _dedupe_vocals_hits(primary_hits: list[dict], vocals_hits: list[dict],
                        window: float) -> list[dict]:
    """Keep only vocals-stem hits (see scan_vocals_transcript) that don't
    already have a same-word hit in `primary_hits` within `window` seconds -
    the point of the vocals-stem rescan is to catch words the ORIGINAL
    (mixed-audio) transcript - and any srt backfill already merged into
    `primary_hits` - missed entirely, not to duplicate what's already
    found."""
    kept = []
    for vh in vocals_hits:
        vt = vh["time"]
        if vt is None:
            continue
        dup = any(ph["time"] is not None and abs(ph["time"] - vt) <= window
                  and ph["match"].lower() == vh["match"].lower() for ph in primary_hits)
        if not dup:
            kept.append(vh)
    return kept


_SIBLING_VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".avi")


def find_sibling_edition_cc(media: Path, js: Path, tools: dict, tmp: Path):
    """Looks for ANOTHER edition/cut of the same title in `media`'s own directory (Plex-style
    "{edition-X}" naming is common in this library, but this only relies on having its OWN
    cached transcript next to it, not on parsing the naming convention) that (a) shares a
    text-AND-timing-identical PREFIX with this file's own transcript (see
    find_shared_prefix_cutoff) and (b) has a full SDH-style CC track of its own (see
    flag_language._is_full_cc) that THIS file lacks.

    Confirmed 2026-11-18: Elemental (2023) {edition-Wooley Cut} has no usable CC of its own
    (its only subtitle is a dialogue-only, fan-resynced OpenSubtitles track), but shares an
    exact prefix with the main cut through t=633s (the entire Disney+Pixar logo sequence and
    the film's first ~10.5 minutes) - the main cut's own official CC track, confirmed full-SDH,
    is just as valid evidence for the Wooley Cut edition's own hits in that same range.

    Returns (sibling_sub_units, cutoff_s, own_segs, sibling_segs) for the first sibling found
    that qualifies, or (None, None, None, None) if no sibling helps. `own_segs`/`sibling_segs`
    are returned alongside so a caller can ALSO try flag_language.find_local_alignment_offset
    per-hit for anything past cutoff_s, where the two cuts have diverged but short stretches
    may still be genuinely unedited, just shifted - see that function's own docstring for why
    this needs the full segment lists, not just the cutoff. Only ever used to ADD corroborating
    absence-of-coverage evidence (see flag_language.exclude_via_cc_absence /
    exclude_via_cc_word_absence) - never to protect/confirm a hit."""
    import flag_language
    try:
        own_segs = json.loads(js.read_text(encoding="utf-8-sig")).get("segments")
    except (OSError, json.JSONDecodeError):
        return None, None, None, None
    if not own_segs:
        return None, None, None, None

    for cand_json in media.parent.glob("*.json"):
        if cand_json == js or cand_json.name.endswith((".words.json", ".speakers.json", ".vocals.json")):
            continue
        cand_media = next((cand_json.with_suffix(ext) for ext in _SIBLING_VIDEO_EXTS
                           if cand_json.with_suffix(ext).is_file()), None)
        if cand_media is None:
            continue
        try:
            cand_segs = json.loads(cand_json.read_text(encoding="utf-8-sig")).get("segments")
        except (OSError, json.JSONDecodeError):
            continue
        if not cand_segs:
            continue
        cutoff = flag_language.find_shared_prefix_cutoff(own_segs, cand_segs) or 0.0
        if cutoff < 5.0 and not flag_language.has_substantial_overlap(own_segs, cand_segs):
            # No leading-prefix match AND no substantial overlap anywhere else either - not
            # worth the OCR cost below on what's probably an unrelated file that just happens
            # to share this directory. A real prefix match (cutoff >= 5.0) always proceeds
            # even with 0 further overlap; a sibling that's merely SHIFTED throughout (two
            # independent rips/encodes of the same film, not a true shared-master re-edit -
            # confirmed 2026-11-18 on Apollo 13 (1995) vs. Apollo 13 (1995) (HD), whose very
            # first segments don't even line up by list index) still needs this overlap check
            # to pass, since cutoff alone would be 0 for it.
            continue
        sub_units, source_desc = _find_usable_sub_units(cand_media, tools, tmp)
        if sub_units is None:
            continue
        if flag_language._is_full_cc(sub_units) or flag_language._is_substantial_dialogue_track(sub_units):
            print(f"  [note] borrowing {cand_media.name!r}'s {source_desc} as a cross-reference "
                  f"for the t<={cutoff:.0f}s window this file's own transcript matches it "
                  f"exactly - see flag_language.find_shared_prefix_cutoff")
            return sub_units, cutoff, own_segs, cand_segs
    return None, None, None, None


def _find_usable_sub_units(cand_media: Path, tools: dict, tmp: Path):
    """The first usable (full-CC or substantial-dialogue - see flag_language._is_full_cc /
    _is_substantial_dialogue_track) English subtitle source for `cand_media`, trying plain
    text (SubRip) first, then falling back to OCR'ing a PGS (Blu-ray) or VobSub (DVD) bitmap
    track with Tesseract - the same pgs_ocr.py/vobsub_ocr.py machinery main() already uses for
    a file's OWN subtitle discovery (see Config.pgs_ocr/vobsub_ocr), just reused here for a
    SIBLING edition's track instead. Confirmed needed, not hypothetical: Apollo 13 (1995)
    (HD).mkv's only subtitle track is already "(Cleaned)" with no original anywhere on the
    file itself, but its own sibling rip, "Apollo 13 (1995).mkv", carries an uncleaned English
    PGS track - OCR is the only way to use it.

    OCR output is cached next to `cand_media` (same naming convention as main()'s own OCR
    calls) so repeated probes - e.g. from several different sibling editions pointing back at
    the same candidate - don't pay to re-OCR it each time.

    Returns (sub_units, description) or (None, None) if nothing usable is found. Never raises -
    a missing Tesseract install, a corrupt bitmap track, or any other failure in this OPTIONAL
    cross-reference path just means "nothing found", not a crashed clean.py run."""
    import flag_language
    try:
        tracks_all = run_json([tools["mkvmerge"], "-J", str(cand_media)])["tracks"]
    except Exception:
        return None, None

    sub_track = next((t for t in tracks_all if t["type"] == "subtitles"
                      and t["codec"] == "SubRip/SRT"
                      and "cleaned" not in (t["properties"].get("track_name") or "").lower()
                      and (t["properties"].get("language") or "").lower() in ("eng", "en", "")),
                     None)
    if sub_track is not None:
        cand_srt = tmp / "sibling_cc.srt"
        try:
            run([tools["mkvextract"], "tracks", str(cand_media), f"{sub_track['id']}:{cand_srt}"],
                capture_output=True, text=True)
            if cand_srt.is_file():
                return flag_language.parse_srt(cand_srt), "text subtitle"
        except Exception:
            pass

    tesseract_cmd = locate_tesseract()
    if tesseract_cmd is None:
        return None, None

    pgs_track = next((t for t in tracks_all if t["type"] == "subtitles"
                      and (t["properties"].get("codec_id") or "").upper() == "S_HDMV/PGS"
                      and "cleaned" not in (t["properties"].get("track_name") or "").lower()
                      and (t["properties"].get("language") or "").lower() in ("eng", "en", "")),
                     None)
    if pgs_track is not None:
        try:
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import pgs_ocr
            cache_base = cand_media.with_name(f"{cand_media.stem}.eng.pgsocr")
            stats = pgs_ocr.analyze_pgs_track(tools["mkvextract"], cand_media, pgs_track["id"],
                                              cache_base, lang="eng", tesseract_cmd=tesseract_cmd)
            if srt_text_len(stats["srt_path"]) >= _MIN_USABLE_SRT_CHARS:
                return flag_language.parse_srt(stats["srt_path"]), "PGS-OCR'd subtitle"
        except Exception:
            pass

    vobsub_track = next((t for t in tracks_all if t["type"] == "subtitles"
                         and (t["properties"].get("codec_id") or "").upper() == "S_VOBSUB"
                         and "cleaned" not in (t["properties"].get("track_name") or "").lower()
                         and (t["properties"].get("language") or "").lower() in ("eng", "en", "")),
                        None)
    if vobsub_track is not None:
        try:
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import vobsub_ocr
            cache_base = cand_media.with_name(f"{cand_media.stem}.eng.vobsubocr")
            stats = vobsub_ocr.analyze_vobsub_track(tools["mkvextract"], cand_media, vobsub_track["id"],
                                                     cache_base, lang="eng", tesseract_cmd=tesseract_cmd)
            if srt_text_len(stats["srt_path"]) >= _MIN_USABLE_SRT_CHARS:
                return flag_language.parse_srt(stats["srt_path"]), "VobSub-OCR'd subtitle"
        except Exception:
            pass

    return None, None


_SECOND_OPINION_MODEL = "large-v2"   # confirmed 2026-11-17 already cached locally alongside the
#   primary large-v3-turbo checkpoint used for the real transcript - no download needed. A
#   deliberately DIFFERENT trained checkpoint, not a re-run of the same one, so a hallucination
#   pattern baked into one checkpoint's weights has a real chance of not reproducing in the
#   other. Validated against 10 ground-truth cases (7 confirmed-fake repeated-phrase
#   hallucinations across Elemental (2023)'s two editions, 1 confirmed-real "fuck" in Big
#   (1988), 1 confirmed-fake "fuck" in the same file, 1 confirmed-fake "fuck" in Balto (1995)):
#   large-v2 failed to reproduce the matched word for every one of the 8 fake cases but one, and
#   DID reproduce it for the one real case. The one exception - Balto's "Fuck! Holy shit.",
#   independently reproduced by BOTH checkpoints during a wordless drowning-rescue scene with no
#   corresponding line in that film's own OpenSubtitles track - shows the two checkpoints are NOT
#   fully independent for screamed/non-verbal exclamations specifically (Whisper's architecture-
#   wide bias toward decoding intense wordless vocalizations as shock profanity shows up in both
#   checkpoints, not just one). That failure mode only ever pushes this function toward NOT
#   rescuing (leaving a hit muted) when it's wrong about there being a real line there - the safe
#   direction per this project's own priority that missing real profanity is worse than an
#   unnecessary mute. It was never observed, across any of the 10 cases, to wrongly suppress a
#   genuinely real word.
_SECOND_OPINION_WINDOW_S = 60.0   # wide enough for the second pass to have real context - an
#   earlier attempt used a 5s VOCAL-ISOLATED clip and failed (too short, separator artifacts
#   mangled the audio). This re-transcribes a wide window of the RAW MIXED track instead,
#   specifically to avoid stacking a second source of artifacts on top of a second model.


def _second_opinion_batch_transcribe(py: Path, script: Path, clips: list[Path],
                                      out_dir: Path) -> dict[Path, list[str] | None]:
    """Runs transcribe.py ONCE over every clip in `clips` with _SECOND_OPINION_MODEL - its own
    main() loads the ASR model before looping over `inputs`, confirmed - instead of once per
    clip. Mirrors _parakeet_batch_transcribe's reasoning below; added 2026-11-22 after the
    original per-hit-subprocess shape here (fresh ffmpeg extract + fresh model load per hit) was
    found to be the likely cause of both multi-hour timeouts on hit-heavy no-subtitle files
    (Blind Side, Hamilton) and incomplete rescue passes on files like Apollo 13 (1995), where
    several hits that should have been rescued by this exact check never were - see this
    project's own session notes for that investigation. Returns {clip: tokens}; a clip missing
    from the result (the whole batch call failed outright, or transcribe.py produced no output
    file for it) maps to None - a caller must never treat None as a confirmed absence of the
    word, only as "couldn't check"."""
    result: dict[Path, list[str] | None] = {c: None for c in clips}
    if not clips:
        return result
    out_dir.mkdir(parents=True, exist_ok=True)
    import flag_language
    try:
        run([str(py), "-X", "utf8", str(script), *[str(c) for c in clips],
             "--model", _SECOND_OPINION_MODEL, "--no-diarize", "--formats", "json",
             "--output-dir", str(out_dir), "--overwrite", "--quiet"],
            cwd=str(VOICE_TO_TEXT), capture_output=True, text=True,
            encoding="utf-8", errors="replace")
    except Exception as exc:
        print(f"  [warn] second-opinion batch transcription failed outright ({exc!r}) - every "
              f"clip in this batch stays unrescued", file=sys.stderr)
        return result
    for c in clips:
        out_json = out_dir / f"{c.stem}.json"
        if not out_json.is_file():
            continue
        try:
            data = json.loads(out_json.read_text(encoding="utf-8"))
            result[c] = [flag_language._norm_tok(tok)
                        for seg in data.get("segments", []) for tok in seg["text"].split()]
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    return result


def second_opinion_rescue(hits: list[dict], media: Path, tools: dict, tmp: Path) -> None:
    """Mutates `hits` in place. For each still-suspected-hallucination hit, re-transcribes a
    wide raw-mixed-audio window around its own timestamp with a DIFFERENT WhisperX checkpoint
    (_SECOND_OPINION_MODEL) and rescues it - same rescued_by_subtitle flag rescue_via_subtitle
    uses, since find_spans treats them identically for reporting/filtering purposes - if that
    independent pass still contains the matched word.

find_spans() calls this for two kinds of hit, confirmed 2026-11-19: (a) the "true gap"
    population - a file with no usable subtitle of its own, no sibling edition with a CC track,
    and (by the time a caller reaches this) no OpenSubtitles/SubDL match either, where a hit was
    previously excluded purely on detect_repeated_segments' own say-so with no corroboration of
    any kind; and (b) a CC-word-absence exclusion specifically, even on a file that otherwise
    HAS a usable subtitle - that evidence is weaker than CC-absence (one subtitle author's cue
    not containing a word isn't the same as proof nothing was said at all). See
    _SECOND_OPINION_MODEL's comment above for the validation data and its one known blind spot
    (screamed/non-verbal exclamations), which only ever errs toward leaving a hit muted, never
    toward wrongly unmuting a real one.

    Batched 2026-11-22 (see _second_opinion_batch_transcribe) - every candidate's clip is
    extracted up front, then checked in ONE transcribe.py call instead of one fresh model load
    per hit."""
    if not hits:
        return
    ffmpeg = tools.get("ffmpeg")
    mkvmerge = tools.get("mkvmerge")
    if not ffmpeg or not mkvmerge:
        return
    try:
        tracks_all = run_json([mkvmerge, "-J", str(media)])["tracks"]
        chosen, _ = choose_audio(tracks_all, "default")
        audio = [t for t in tracks_all if t["type"] == "audio"]
        audio_pos = audio.index(chosen)
    except Exception as exc:
        print(f"  [warn] second-opinion rescue: couldn't pick an audio track ({exc!r}) - "
              f"skipping", file=sys.stderr)
        return
    py = VOICE_TO_TEXT / ".venv" / "Scripts" / "python.exe"
    script = VOICE_TO_TEXT / "transcribe.py"
    if not py.is_file() or not script.is_file():
        return

    import flag_language
    # Pass 1: extract every candidate's clip up front (cheap, ffmpeg-only) so pass 2 can check
    # them ALL in one batched transcribe.py call instead of one subprocess per hit.
    pending = []  # (h, word, clip)
    for h in hits:
        t = h.get("time")
        if t is None:
            continue
        word = flag_language._norm_tok(h["match"].split()[-1])
        if not word:
            continue
        start = max(0.0, t - _SECOND_OPINION_WINDOW_S / 2)
        clip = tmp / f"second_opinion_{id(h)}.wav"
        try:
            run([ffmpeg, "-hide_banner", "-y", "-i", str(media), "-ss", f"{start:.3f}",
                 "-t", f"{_SECOND_OPINION_WINDOW_S:.3f}", "-map", f"0:a:{audio_pos}",
                 "-ar", "16000", "-ac", "1", str(clip)], capture_output=True)
            pending.append((h, word, clip))
        except Exception as exc:
            print(f"  [warn] second-opinion rescue: couldn't extract a clip for "
                  f"{h.get('time_hms')} ({exc!r}) - leaving it excluded", file=sys.stderr)

    clip_out = tmp / "second_opinion_batch_out"
    tokens_by_clip = _second_opinion_batch_transcribe(py, script, [c for _, _, c in pending],
                                                       clip_out)

    rescued = []
    for h, word, clip in pending:
        tokens = tokens_by_clip.get(clip)
        clip.unlink(missing_ok=True)
        if tokens is None:
            continue  # couldn't check this clip - leave the hit excluded, same fallback the
            #   original per-hit try/except used on any failure
        if word in tokens:
            h["suspected_hallucination"]["rescued_by_subtitle"] = True
            h["suspected_hallucination"]["rescued_by_second_opinion"] = True
            rescued.append(h)
    shutil.rmtree(clip_out, ignore_errors=True)
    if rescued:
        print(f"  [note] {len(rescued)} hit(s) RESCUED by an independent second-ASR-checkpoint "
              f"pass ({_SECOND_OPINION_MODEL}) over a wider raw-audio window - that pass still "
              f"found the matched word with no subtitle of any kind available to check it "
              f"against (see second_opinion_rescue):")
        for h in rescued:
            print(f"    {h['time_hms']} {h['match']!r}")


def _parakeet_batch_transcribe(py: str, clips: list[Path], out_dir: Path) -> dict[Path, str | None]:
    """Runs parakeet_transcribe.py ONCE over every clip in `clips` - the model loads once
    regardless of how many clips are passed (see that script's own docstring, ~2-3s either way,
    confirmed) - instead of once per clip. Added 2026-11-22: auditing the full ~343-file
    hallucination-fix backlog with the original one-subprocess-per-hit shape would have spent
    many hours on pure model-reload overhead alone. Returns {clip: text}; a clip missing from
    the result (this whole batch call failed, or Parakeet silently produced no output file for
    it) maps to None - a caller must never treat None as a confirmed absence of the word."""
    script = HERE / "parakeet_transcribe.py"
    result: dict[Path, str | None] = {c: None for c in clips}
    if not clips:
        return result
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        run([py, str(script), *[str(c) for c in clips], "--formats", "json",
             "--output-dir", str(out_dir), "--quiet"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
    except Exception as exc:
        print(f"  [warn] Parakeet batch transcription failed outright ({exc!r}) - every clip "
              f"in this batch stays unconfirmed", file=sys.stderr)
        return result
    for c in clips:
        out_json = out_dir / f"{c.stem}.json"
        if not out_json.is_file():
            continue
        try:
            data = json.loads(out_json.read_text(encoding="utf-8"))
            result[c] = data.get("text") or ""
        except (OSError, json.JSONDecodeError):
            pass
    return result


def parakeet_second_opinion_rescue(hits: list[dict], media: Path, tools: dict, tmp: Path) -> None:
    """Mutates `hits` in place. For each still-UNCONFIRMED bare-hallucination-word CANDIDATE
    (h["bare_word_candidate"], see flag_language.detect_bare_hallucination_word_candidates -
    these are NOT yet suspected_hallucination, just candidates), re-transcribes a wide
    raw-mixed-audio window with Parakeet (parakeet_transcribe.py, NVIDIA's FastConformer-TDT -
    a structurally different ASR architecture, not Whisper-derived) and CONFIRMS the exclusion
    (promotes it to a real h["suspected_hallucination"]) only if that independent pass does NOT
    hear the matched word either. If Parakeet DOES hear it, the candidate is cleared and the hit
    stays a normal, counted hit - same conservative direction second_opinion_rescue() already
    takes, just inverted (that function CONFIRMS a rescue on presence; this one CONFIRMS an
    exclusion on absence, since a bare word was never excluded in the first place without this
    check - see that function's own docstring for why a bare word can't be trusted on confidence
    alone the way the compound phrases it rescues can).

    Built 2026-11-20 after confirming second_opinion_rescue()'s own cross-WhisperX-checkpoint
    design doesn't help for this specific failure mode: re-transcribing the SAME raw-mix window,
    and separately an ISOLATED VOCALS stem of it, with a different WhisperX checkpoint
    (_SECOND_OPINION_MODEL) reproduced the IDENTICAL hallucinated text in every case tested
    across God of Wonders (2008), Disneynature's Wings of Life (2011), and Of Penguins and Men
    (2005) - two Whisper checkpoints share the same decoder bias on this content, vocals-isolated
    or not. Parakeet, tested against the exact same clips, correctly returned EMPTY output for
    every one of those same hallucinated windows while still correctly transcribing real
    narration elsewhere in the same files - see parakeet_transcribe.py's own docstring for the
    full validation writeup. No equivalent "known blind spot" has been found for Parakeet yet the
    way second_opinion_rescue() documents one for the cross-checkpoint approach (screamed/
    non-verbal exclamations) - revisit this docstring if one turns up."""
    if not hits:
        return
    ffmpeg = tools.get("ffmpeg")
    mkvmerge = tools.get("mkvmerge")
    if not ffmpeg or not mkvmerge:
        return
    py = locate_parakeet_tool()
    if py is None:
        return  # not installed - every candidate here just stays an unconfirmed, uncounted
        #   candidate forever (never excluded on its own say-so - see that key's docstring)
    try:
        tracks_all = run_json([mkvmerge, "-J", str(media)])["tracks"]
        chosen, _ = choose_audio(tracks_all, "default")
        audio = [t for t in tracks_all if t["type"] == "audio"]
        audio_pos = audio.index(chosen)
    except Exception as exc:
        print(f"  [warn] Parakeet corroboration: couldn't pick an audio track ({exc!r}) - "
              f"skipping", file=sys.stderr)
        return

    import flag_language
    # Pass 1: extract every candidate's clip up front (cheap, ffmpeg-only) so pass 2 can check
    # them ALL in one batched Parakeet call instead of one subprocess per hit - see
    # _parakeet_batch_transcribe's own docstring for why that matters at scale.
    pending = []  # (h, word, clip)
    for h in hits:
        t = h.get("time")
        if t is None:
            continue
        word = flag_language._norm_tok(h["match"].split()[-1])
        if not word:
            continue
        start = max(0.0, t - _SECOND_OPINION_WINDOW_S / 2)
        clip = tmp / f"parakeet_{id(h)}.wav"
        try:
            run([ffmpeg, "-hide_banner", "-y", "-i", str(media), "-ss", f"{start:.3f}",
                 "-t", f"{_SECOND_OPINION_WINDOW_S:.3f}", "-map", f"0:a:{audio_pos}",
                 "-ar", "16000", "-ac", "1", str(clip)], capture_output=True)
            pending.append((h, word, clip))
        except Exception as exc:
            print(f"  [warn] Parakeet corroboration: couldn't extract a clip for "
                  f"{h.get('time_hms')} ({exc!r}) - skipping", file=sys.stderr)

    clip_out = tmp / "parakeet_rescue_batch_out"
    texts = _parakeet_batch_transcribe(py, [c for _, _, c in pending], clip_out)

    confirmed = []
    for h, word, clip in pending:
        text = texts.get(clip)
        clip.unlink(missing_ok=True)
        if text is None:
            continue  # Parakeet failed for this clip - don't exclude on an absence we can't trust
        tokens = [flag_language._norm_tok(tok) for tok in text.split()]
        if word not in tokens:
            h["suspected_hallucination"] = h.pop("bare_word_candidate")
            h["suspected_hallucination"]["confirmed_by_parakeet"] = True
            confirmed.append(h)
        else:
            h.pop("bare_word_candidate", None)
    shutil.rmtree(clip_out, ignore_errors=True)
    if confirmed:
        print(f"  [note] {len(confirmed)} additional hit(s) excluded - a bare word from the "
              f"known cross-film decoder-bias set (hell/shit/dick/bastard/ass/damn), scored "
              f"well below this file's own confidence, confirmed as a hallucination by an "
              f"independent Parakeet (non-Whisper) re-transcription that heard nothing there "
              f"either (see parakeet_second_opinion_rescue):")
        for h in confirmed:
            print(f"    {h['time_hms']} {h['match']!r}")


def parakeet_audit_combined_mutes(hits: list[dict], media: Path, tools: dict, tmp: Path,
                                  sub_units) -> dict:
    """Runs over the FULL set of hits about to be combined into the final muted output - every
    hit not already excluded by an earlier check, regardless of which word it is - broader than
    parakeet_second_opinion_rescue()'s narrow bare-word-set population. Added 2026-11-21 at the
    user's explicit request for comprehensive coverage of "the combined mute file", with one
    hard rule: a hit an independent subtitle/CC cue confirms
    (flag_language.is_cc_confirmed) is NEVER excluded here no matter what Parakeet says - CC
    evidence always outranks an ASR cross-check, this project's own included. Parakeet is only
    trusted to actually REMOVE a mute for a hit with NO independent confirmation either way.

    Mutates `hits` in place (sets suspected_hallucination on newly-caught, CC-less hits only)
    and returns a report dict:
      cc_checked / cc_disagreed       - CC-confirmed hits checked, and how many of those
                                         Parakeet did NOT hear (kept muted regardless - this is
                                         the "CC-verified words Parakeet couldn't find" false-
                                         negative rate: how often Parakeet's own blind spot
                                         would be wrong if it were ever trusted alone on a
                                         CC-confirmed case).
      unverified_checked / unverified_excluded - hits with no CC backing checked, and how many
                                         got newly excluded because Parakeet ALSO heard nothing
                                         there - the false-positive rate: how often a hit this
                                         file was about to mute with no independent confirmation
                                         at all turns out to not hold up under an independent
                                         cross-check.
    Prints both rates directly (see main()'s own call site) so they land in every run's log,
    not just where a caller bothers to inspect the return value."""
    report = {"cc_checked": 0, "cc_disagreed": 0, "unverified_checked": 0, "unverified_excluded": 0}
    py = locate_parakeet_tool()
    if py is None or not hits:
        return report
    ffmpeg = tools.get("ffmpeg")
    mkvmerge = tools.get("mkvmerge")
    if not ffmpeg or not mkvmerge:
        return report
    try:
        tracks_all = run_json([mkvmerge, "-J", str(media)])["tracks"]
        chosen, _ = choose_audio(tracks_all, "default")
        audio = [t for t in tracks_all if t["type"] == "audio"]
        audio_pos = audio.index(chosen)
    except Exception as exc:
        print(f"  [warn] Parakeet combined-mute audit: couldn't pick an audio track ({exc!r}) - "
              f"skipping", file=sys.stderr)
        return report

    import flag_language
    # Pass 1: figure out which hits need checking and extract every clip up front, so pass 2
    # can check them ALL in one batched Parakeet call - see _parakeet_batch_transcribe's own
    # docstring for why that matters at scale (this is the audit that runs across the WHOLE
    # backlog, not just one file, so the per-hit-subprocess cost multiplies hard here).
    pending = []  # (h, word, cc_verified, clip)
    for h in hits:
        if h.get("suspected_hallucination"):
            continue  # already excluded by an earlier, cheaper check - no need to spend a
            #   Parakeet call confirming something that's already decided
        t = h.get("time")
        if t is None:
            continue
        word = flag_language._norm_tok(h["match"].split()[-1])
        if not word:
            continue
        cc_verified = sub_units is not None and flag_language.is_cc_confirmed(h, sub_units)
        start = max(0.0, t - _SECOND_OPINION_WINDOW_S / 2)
        clip = tmp / f"parakeet_audit_{id(h)}.wav"
        try:
            run([ffmpeg, "-hide_banner", "-y", "-i", str(media), "-ss", f"{start:.3f}",
                 "-t", f"{_SECOND_OPINION_WINDOW_S:.3f}", "-map", f"0:a:{audio_pos}",
                 "-ar", "16000", "-ac", "1", str(clip)], capture_output=True)
            pending.append((h, word, cc_verified, clip))
        except Exception as exc:
            print(f"  [warn] Parakeet combined-mute audit: couldn't extract a clip for "
                  f"{h.get('time_hms')} ({exc!r}) - skipping", file=sys.stderr)

    clip_out = tmp / "parakeet_audit_batch_out"
    texts = _parakeet_batch_transcribe(py, [c for _, _, _, c in pending], clip_out)

    newly_excluded = []
    cc_disagreements = []
    for h, word, cc_verified, clip in pending:
        text = texts.get(clip)
        clip.unlink(missing_ok=True)
        if text is None:
            continue  # Parakeet failed for this clip - don't exclude (or count) on an absence
            #   we can't actually trust
        heard = word in [flag_language._norm_tok(tok) for tok in text.split()]

        if cc_verified:
            report["cc_checked"] += 1
            if not heard:
                report["cc_disagreed"] += 1
                cc_disagreements.append(h)
            # NEVER excluded past this point, regardless of `heard` - CC evidence always wins
        else:
            report["unverified_checked"] += 1
            if not heard:
                report["unverified_excluded"] += 1
                h["suspected_hallucination"] = {
                    "reason": "parakeet-combined-mute-audit", "matched_locator": None,
                    "gap_s": None, "avg_logprob": None, "median_avg_logprob": None,
                    "confirmed_by_parakeet": True,
                }
                newly_excluded.append(h)
    shutil.rmtree(clip_out, ignore_errors=True)

    if newly_excluded:
        print(f"  [note] {len(newly_excluded)} additional hit(s) excluded by the combined-mute "
              f"Parakeet audit - no independent CC confirmation, and Parakeet heard nothing "
              f"there either (see parakeet_audit_combined_mutes):")
        for h in newly_excluded:
            print(f"    {h['time_hms']} {h['match']!r}")
    if cc_disagreements:
        print(f"  [note] {len(cc_disagreements)} CC-CONFIRMED hit(s) Parakeet did NOT hear - "
              f"kept muted regardless (CC evidence always outranks an ASR cross-check), logged "
              f"as a Parakeet false negative:")
        for h in cc_disagreements:
            print(f"    {h['time_hms']} {h['match']!r}")

    fn_rate = (f"{report['cc_disagreed'] / report['cc_checked'] * 100:.1f}%"
              if report["cc_checked"] else "n/a (no CC-verified hits to check)")
    fp_rate = (f"{report['unverified_excluded'] / report['unverified_checked'] * 100:.1f}%"
              if report["unverified_checked"] else "n/a (no unverified hits to check)")
    print(f"  [note] Parakeet combined-mute audit: {report['cc_checked']} CC-verified hit(s) "
          f"checked, false-negative rate (CC-verified words Parakeet couldn't find) = {fn_rate}; "
          f"{report['unverified_checked']} unverified hit(s) checked, false-positive rate "
          f"(unverified hits newly excluded as hallucinations) = {fp_rate}")
    return report


def find_spans(js: Path, cfg: Config, matchers: dict, srt_path: Path | None = None,
               extra_hits: list[dict] | None = None, vocals_hits: list[dict] | None = None,
               media: Path | None = None, tools: dict | None = None, tmp: Path | None = None):
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import flag_language

    cats = set(cfg.categories)
    hits, _fmt = flag_language.scan_file(js, matchers)

    sub_units = None
    if srt_path is not None and srt_path.is_file():
        try:
            sub_units = flag_language.parse_srt(srt_path)
        except Exception as exc:
            print(f"  [warn] subtitle/CC parse failed ({exc!r}) - skipping both the "
                  f"hallucination-rescue and no-coverage checks", file=sys.stderr)

    hallucinated = [h for h in hits if h.get("suspected_hallucination")]
    if hallucinated and sub_units is not None:
        try:
            hallucinated = flag_language.rescue_via_subtitle(hallucinated, sub_units)
        except Exception as exc:
            print(f"  [warn] hallucination-rescue subtitle check failed ({exc!r}) - "
                  f"keeping every suspected hit excluded rather than risk trusting an "
                  f"unparsed source", file=sys.stderr)

    if sub_units is not None:
        try:
            not_yet_flagged = [h for h in hits if not h.get("suspected_hallucination")]
            flag_language.exclude_via_cc_absence(not_yet_flagged, sub_units)
            flag_language.exclude_via_cc_word_absence(not_yet_flagged, sub_units)
            new_cc_excluded = [h for h in not_yet_flagged if h.get("suspected_hallucination")]
            if new_cc_excluded:
                print(f"  [note] {len(new_cc_excluded)} additional hit(s) excluded - a full "
                      f"SDH-style CC track has no cue, or no cue containing the matched word, "
                      f"near the timestamp (see flag_language.exclude_via_cc_absence / "
                      f"exclude_via_cc_word_absence):")
                for h in new_cc_excluded:
                    print(f"    {h['time_hms']} {h['match']!r} "
                          f"({h['suspected_hallucination']['reason']})")
                hallucinated = hallucinated + new_cc_excluded
        except Exception as exc:
            print(f"  [warn] no-cc-coverage check failed ({exc!r})", file=sys.stderr)

    own_cc_is_full = sub_units is not None and flag_language._is_full_cc(sub_units)
    sibling_sub_units = None
    if not own_cc_is_full and media is not None and tools is not None and tmp is not None:
        try:
            sibling_sub_units, cutoff, own_segs, sibling_segs = find_sibling_edition_cc(media, js, tools, tmp)
            if sibling_sub_units is not None:
                # A sibling edition's CC track has, until now, only ever been used to find MORE
                # hallucinations (exclude_via_cc_absence/_word_absence below) - never to RESCUE a
                # hit detect_repeated_segments already flagged, even though it's exactly the same
                # kind of independent, non-ASR-generated evidence rescue_via_subtitle already
                # trusts for an OWN subtitle. A file with no usable subtitle of its own (sub_units
                # is None, so rescue_via_subtitle up top never ran at all) but WITH a sibling
                # edition is exactly the gap that leaves a real repeated line at risk of being
                # wrongly excluded with zero corroboration. Confirmed 2026-11-18: this costs
                # nothing extra since find_sibling_edition_cc was already being called.
                not_yet_rescued = [h for h in hallucinated
                                   if not h["suspected_hallucination"].get("rescued_by_subtitle")]
                rescue_in_prefix = [h for h in not_yet_rescued
                                   if h.get("time") is not None and h["time"] <= cutoff]
                flag_language.rescue_via_subtitle(rescue_in_prefix, sibling_sub_units)
                rescue_past_prefix = [h for h in not_yet_rescued
                                      if h.get("time") is not None and h["time"] > cutoff
                                      and isinstance(h.get("locator"), str)
                                      and h["locator"].startswith("segment ")]
                for h in rescue_past_prefix:
                    target_idx = int(h["locator"].split()[1])
                    offset = flag_language.find_local_alignment_offset(
                        sibling_segs, own_segs, target_idx)
                    if offset is None:
                        continue
                    shifted = dict(h, time=h["time"] + offset,
                                  suspected_hallucination=dict(h["suspected_hallucination"]))
                    flag_language.rescue_via_subtitle([shifted], sibling_sub_units)
                    if shifted["suspected_hallucination"].get("rescued_by_subtitle"):
                        h["suspected_hallucination"]["rescued_by_subtitle"] = True
                hallucinated = [h for h in hallucinated
                               if not h["suspected_hallucination"].get("rescued_by_subtitle")]

                new_sibling_excluded = []

                in_prefix = [h for h in hits
                            if not h.get("suspected_hallucination")
                            and h.get("time") is not None and h["time"] <= cutoff]
                flag_language.exclude_via_cc_absence(in_prefix, sibling_sub_units,
                                                     reason="no-cc-coverage-via-sibling-edition")
                flag_language.exclude_via_cc_word_absence(in_prefix, sibling_sub_units,
                                                          reason="no-cc-word-match-via-sibling-edition")
                new_sibling_excluded += [h for h in in_prefix if h.get("suspected_hallucination")]

                # Past the confirmed-identical prefix, the two cuts have diverged, but short
                # stretches between edits may still be genuinely unedited - just shifted. Try a
                # PER-HIT local alignment (see find_local_alignment_offset) for each remaining
                # hit instead of assuming one global offset applies.
                past_prefix = [h for h in hits
                              if not h.get("suspected_hallucination")
                              and h.get("time") is not None and h["time"] > cutoff
                              and isinstance(h.get("locator"), str)
                              and h["locator"].startswith("segment ")]
                for h in past_prefix:
                    target_idx = int(h["locator"].split()[1])
                    offset = flag_language.find_local_alignment_offset(
                        sibling_segs, own_segs, target_idx)
                    if offset is None:
                        continue
                    shifted = dict(h, time=h["time"] + offset)
                    flag_language.exclude_via_cc_absence(
                        [shifted], sibling_sub_units, reason="no-cc-coverage-via-sibling-edition")
                    flag_language.exclude_via_cc_word_absence(
                        [shifted], sibling_sub_units, reason="no-cc-word-match-via-sibling-edition")
                    if shifted.get("suspected_hallucination"):
                        h["suspected_hallucination"] = shifted["suspected_hallucination"]
                        new_sibling_excluded.append(h)

                if new_sibling_excluded:
                    print(f"  [note] {len(new_sibling_excluded)} additional hit(s) excluded via "
                          f"a SIBLING edition's CC track (see find_sibling_edition_cc / "
                          f"find_local_alignment_offset):")
                    for h in new_sibling_excluded:
                        print(f"    {h['time_hms']} {h['match']!r} "
                              f"({h['suspected_hallucination']['reason']})")
                    hallucinated = hallucinated + new_sibling_excluded
        except Exception as exc:
            print(f"  [warn] sibling-edition CC check failed ({exc!r})", file=sys.stderr)

    # Second-ASR-checkpoint cross-check (see second_opinion_rescue). Two trigger conditions,
    # confirmed 2026-11-19:
    # (a) a file with NO corroborating evidence at all - no own subtitle, no sibling edition's
    #     CC - where every remaining hit is excluded purely on detect_repeated_segments' own
    #     say-so (repetition + a confidence gap against this SAME ASR run), with nothing
    #     independent checking it;
    # (b) a CC-WORD-absence exclusion specifically (own-file or via a sibling edition),
    #     REGARDLESS of whether (a) applies - that evidence is structurally weaker than
    #     CC-absence ("nothing happened here at all"): it only means ONE subtitle author's cue
    #     near the hit didn't happen to contain this exact word, a single, sometimes-incomplete
    #     source (subtitles routinely omit or paraphrase incidental swearing), not independent
    #     proof nothing was said.
    # _KNOWN_HALLUCINATION_PHRASES hits are deliberately NOT widened the same way - that
    # population already has its own extensive cross-library validation (zero counter-examples
    # found across a full-library sweep), so a mandatory extra ASR pass there would mostly just
    # add GPU cost for very little marginal safety gain.
    _weak_cc_reasons = ("no-cc-word-match", "no-cc-word-match-via-sibling-edition")
    second_opinion_candidates = [h for h in hallucinated
                                 if not h["suspected_hallucination"].get("rescued_by_subtitle")
                                 and (h["suspected_hallucination"]["reason"] in _weak_cc_reasons
                                      or (sub_units is None and sibling_sub_units is None))]
    if second_opinion_candidates and media is not None and tools is not None and tmp is not None:
        try:
            second_opinion_rescue(second_opinion_candidates, media, tools, tmp)
            hallucinated = [h for h in hallucinated
                           if not h["suspected_hallucination"].get("rescued_by_subtitle")]
        except Exception as exc:
            print(f"  [warn] second-opinion rescue check failed ({exc!r})", file=sys.stderr)

    # Bare-hallucination-word candidates (see flag_language.detect_bare_hallucination_word_
    # candidates) are a separate population from `hallucinated` above - they were never
    # suspected_hallucination in the first place (a bare word alone isn't trusted on confidence
    # alone), so they need their OWN corroboration pass rather than reusing second_opinion_rescue's
    # candidate list.
    bare_word_population = [h for h in hits
                            if h.get("bare_word_candidate") and not h.get("suspected_hallucination")]
    if bare_word_population and media is not None and tools is not None and tmp is not None:
        try:
            parakeet_second_opinion_rescue(bare_word_population, media, tools, tmp)
            new_bare_word_excluded = [h for h in bare_word_population
                                      if h.get("suspected_hallucination")]
            hallucinated = hallucinated + new_bare_word_excluded
        except Exception as exc:
            print(f"  [warn] Parakeet bare-word corroboration check failed ({exc!r})",
                  file=sys.stderr)

    if hallucinated:
        rescued = [h for h in hits if h.get("suspected_hallucination", {}).get("rescued_by_subtitle")]
        still_bad_ids = {id(h) for h in hallucinated}
        hits = [h for h in hits if id(h) not in still_bad_ids]
        rescued_cc = [h for h in rescued
                     if not h["suspected_hallucination"].get("rescued_by_second_opinion")]
        rescued_second_opinion = [h for h in rescued
                                  if h["suspected_hallucination"].get("rescued_by_second_opinion")]
        if rescued_cc:
            print(f"  [note] {len(rescued_cc)} suspected-hallucination hit(s) RESCUED - an "
                  f"independent subtitle/CC cue confirms the word was actually said near that "
                  f"timestamp, overriding the repetition/confidence suspicion:")
            for h in rescued_cc:
                print(f"    {h['time_hms']} {h['match']!r}")
        if rescued_second_opinion:
            print(f"  [note] {len(rescued_second_opinion)} suspected-hallucination hit(s) "
                  f"RESCUED by an independent second-ASR-checkpoint pass (see "
                  f"second_opinion_rescue) - no subtitle was available at all, but a different "
                  f"WhisperX checkpoint still heard the matched word in a wide raw-audio window:")
            for h in rescued_second_opinion:
                print(f"    {h['time_hms']} {h['match']!r}")
        _cc_reasons = ("no-cc-coverage", "no-cc-coverage-via-sibling-edition",
                      "no-cc-word-match", "no-cc-word-match-via-sibling-edition")
        repetition_based = [h for h in hallucinated
                            if h["suspected_hallucination"]["reason"] not in _cc_reasons
                            and h["suspected_hallucination"]["reason"] != "known-hallucination-phrase"]
        if repetition_based:
            print(f"  [note] {len(repetition_based)} hit(s) excluded as suspected transcription "
                  f"hallucination(s) - a near-verbatim repeat of an earlier line, scored well "
                  f"below this file's own confidence, during a stretch with no matching real "
                  f"speech (see flag_language.detect_repeated_segments):")
            for h in repetition_based:
                info = h["suspected_hallucination"]
                if info["matched_locator"] is not None:
                    reason = f"repeats {info['matched_locator']} from {info['gap_s']:.0f}s earlier"
                else:
                    reason = "part of a contiguous low-confidence run next to a repeated line"
                print(f"    {h['time_hms']} {h['match']!r} - {reason} "
                      f"(avg_logprob {info['avg_logprob']:.2f} vs file median "
                      f"{info['median_avg_logprob']:.2f})")

        phrase_based = [h for h in hallucinated
                       if h["suspected_hallucination"]["reason"] == "known-hallucination-phrase"]
        if phrase_based:
            print(f"  [note] {len(phrase_based)} hit(s) excluded - text matches a known "
                  f"decoder-hallucination phrase confirmed recurring across multiple unrelated "
                  f"films (see flag_language._KNOWN_HALLUCINATION_PHRASES), scored well below "
                  f"this file's own confidence:")
            for h in phrase_based:
                info = h["suspected_hallucination"]
                print(f"    {h['time_hms']} {h['match']!r} "
                      f"(avg_logprob {info['avg_logprob']:.2f} vs file median "
                      f"{info['median_avg_logprob']:.2f})")

    # Vocals-stem rescan hits are a FRESH ASR re-transcription (of the isolated vocals stem),
    # not subtitle/CC-backed text - exactly the same hallucination risk profile as the primary
    # transcript's own hits (confirmed 2026-11-25: on a near-silent-film/music-heavy file with no
    # real vocals, the isolated "vocals" stem is mostly score/ambience, and WhisperX hallucinates
    # against it just as readily as it does the raw mix - see The General (1926), 291/291 of its
    # flagged hits from this exact path, and God of Wonders (2008)/Disneynature: Wings of Life
    # (2011) - two of the ORIGINAL four films that started this whole hallucination
    # investigation, still broken via this separate code path after every other fix). Merged in
    # BEFORE parakeet_audit_combined_mutes() (moved down from its old spot after that audit, plus
    # after srt_backfill) specifically so these hits get the exact same independent Parakeet
    # cross-check every other still-standing hit already gets - that audit re-transcribes a clip
    # from the ORIGINAL media around each hit's own timestamp, so it works identically regardless
    # of which transcript (primary or vocals-stem) a hit came from. srt_backfill hits are
    # deliberately NOT subject to this reordering - those are already subtitle-text-confirmed by
    # construction, nothing to cross-check them against.
    if vocals_hits:
        new_from_vocals = _dedupe_vocals_hits(hits, vocals_hits, cfg.stem_retranscribe_min_gain_s)
        if new_from_vocals:
            hits = hits + new_from_vocals
            print(f"  vocals-stem rescan: +{len(new_from_vocals)} word(s) the original transcript "
                  f"missed entirely (isolated-vocals re-transcription)")
        else:
            print("  vocals-stem rescan: found nothing the original transcript hadn't already caught")

    # Comprehensive combined-mute-file audit (2026-11-21, user-requested) - covers every hit
    # about to be muted, not just the narrow bare-word-set population above. mute-only: this
    # is specifically about auditing what mute_track() is about to combine into the final
    # output; bleep/cut/replace never asked for this broader (and more expensive - one
    # Parakeet call per still-standing hit) pass.
    if cfg.method == "mute" and media is not None and tools is not None and tmp is not None:
        try:
            parakeet_audit_combined_mutes(hits, media, tools, tmp, sub_units)
            hits = [h for h in hits if not h.get("suspected_hallucination")]
        except Exception as exc:
            print(f"  [warn] Parakeet combined-mute audit failed ({exc!r})", file=sys.stderr)

    if cfg.srt_backfill and srt_path is not None and srt_path.is_file():
        try:
            words = flag_language.load_word_timeline(js)
            extra = flag_language.backfill_from_srt(srt_path, matchers, words)
            n_before = len(hits)
            hits = hits + extra
            if extra:
                print(f"  srt backfill: +{len(extra)} word(s) the transcript missed entirely "
                      f"({n_before} -> {len(hits)})")
        except Exception as exc:
            print(f"  [warn] srt backfill failed ({exc!r})", file=sys.stderr)

    extra_hits = extra_hits or []
    if extra_hits:
        print(f"  extra spans: +{len(extra_hits)} hand-reviewed span(s) not from a wordlist")
    all_hits = hits + extra_hits

    raw = []
    for h in hits:                        # wordlist-driven hits respect --categories
        if not set(h["categories"]) & cats:
            continue
        st = h["time"]
        if st is None:
            continue
        en = h["end"] if h["end"] is not None else st + 0.6
        raw.append([max(0.0, st - cfg.pad_start), en + cfg.pad_end, [h]])
    for h in extra_hits:                  # hand-reviewed: always included
        st = h["time"]
        en = h["end"] if h["end"] is not None else st + 0.6
        raw.append([max(0.0, st - cfg.pad_start), en + cfg.pad_end, [h]])
    raw.sort(key=lambda r: (r[0], r[1]))

    merged: list[list] = []
    for s, e, hs in raw:
        if merged and s - merged[-1][1] <= cfg.merge_gap:
            merged[-1][1] = max(merged[-1][1], e)
            merged[-1][2] += hs
        else:
            merged.append([s, e, list(hs)])
    return merged, all_hits


def _pick(pool: list, want: str, label: str):
    """Pick one track from `pool` by 'default' / index / language."""
    if want == "default":
        return next((t for t in pool if t["properties"].get("default_track")), pool[0])
    if str(want).isdigit():
        i = int(want)
        if i >= len(pool):
            raise SystemExit(f"[error] {label} track {i} out of range (0..{len(pool) - 1})")
        return pool[i]
    t = next((t for t in pool
              if (t["properties"].get("language", "") or "").lower() == want.lower()), None)
    if not t:
        raise SystemExit(f"[error] no {label} track with language '{want}'")
    return t


def choose_audio(tracks: list, want: str):
    audio = [t for t in tracks if t["type"] == "audio"]
    if not audio:
        return None, None
    # Never treat a "(No Narration)"/"(Wordless)" alt track as the thing to
    # detect profanity in or default to - even if IT'S the one flagged
    # default in the container, or explicitly requested by index/language
    # (see no_narration_batch.py) - prefer a real narrated track when one
    # exists alongside it. Applies to every selection mode, not just
    # "default": a no-narration track is never a valid cleaning source.
    narrated = [t for t in audio if not is_no_narration_track(t)]
    candidates = narrated or audio   # only a file that's ENTIRELY no-narration tracks falls back
    if want == "default":
        # Commentary/descriptive-audio tracks are never a valid DEFAULT/auto cleaning source -
        # same spirit as the no-narration exclusion above - but explicit selection below (by
        # index, language, or the "commentary"/"descriptive" keyword forms of `want`) can still
        # reach one on purpose. Only a file that's entirely commentary/descriptive falls back to
        # the full pool, same fallback shape as `narrated` above.
        non_commentary = [t for t in candidates if not is_commentary_or_descriptive_track(t)]
        pool = non_commentary or candidates
        # Don't just trust the container's default-track flag - a rip's default
        # is often an arbitrary/compatibility stereo track sitting next to a
        # real 5.1+ track of the same language that never gets touched. Prefer
        # the highest-channel-count track among whatever language the default
        # pick would have used.
        default_t = next((t for t in pool if t["properties"].get("default_track")), pool[0])
        lang = (default_t["properties"].get("language") or "").lower()
        same_lang = [t for t in pool
                     if (t["properties"].get("language") or "").lower() == lang] if lang else pool
        t = max(same_lang, key=lambda x: x["properties"].get("audio_channels") or 0)
        if (t["properties"].get("audio_channels") or 0) > (default_t["properties"].get("audio_channels") or 0):
            print(f"  [note] source_track=default: using the "
                  f"{t['properties'].get('audio_channels')}ch track (id {t['id']}) instead of the "
                  f"{default_t['properties'].get('audio_channels')}ch one flagged default (id {default_t['id']}) "
                  f"- preferring higher channel count")
    elif str(want).lower() in ("commentary", "descriptive", "descriptive-audio", "audio-description", "ad"):
        kind = str(want).lower()
        is_commentary_kind = kind == "commentary"
        matcher = COMMENTARY_NAME_RE if is_commentary_kind else DESCRIPTIVE_AUDIO_NAME_RE
        def _matches(tr: dict) -> bool:
            p = tr["properties"]
            if matcher.search(p.get("track_name") or ""):
                return True
            return bool(p.get("flag_commentary")) if is_commentary_kind else bool(
                p.get("flag_visual_impaired") or p.get("flag_text_descriptions"))
        matches = [tr for tr in candidates if _matches(tr)]
        if not matches:
            names = ", ".join(repr(tr["properties"].get("track_name") or f"audio track {tr['id']}")
                              for tr in candidates)
            raise SystemExit(f"[error] no audio track name-matched source_track={want!r} - "
                             f"tracks available: {names}")
        if len(matches) > 1:
            print(f"  [note] source_track={want!r}: {len(matches)} matching track(s) found - "
                  f"using the first (id {matches[0]['id']}); pass a numeric --source-track index "
                  f"instead to pick a different one")
        t = matches[0]
    else:
        t = _pick(candidates, want, "audio")
    return t, audio.index(t)


def choose_subs(tracks: list, want: str, prefer_lang: str = ""):
    """The text subtitle track to clean, or (None, None) to skip. Accepts
    Matroska SubRip tracks (extracted via mkvextract) and MP4 "Timed Text"/
    tx3g/mov_text tracks (extracted via ffmpeg's built-in mov_text->srt
    conversion) - see extract_subs_srt(). Image-based subtitle formats
    (PGS/VobSub) aren't text, so there's nothing to censor - excluded."""
    if str(want).lower() in ("none", "skip", "off", ""):
        return None, None
    srt = [t for t in tracks if t["type"] == "subtitles"
           and ((t["properties"].get("codec_id") or "").upper().startswith("S_TEXT/UTF8")
                or (t.get("codec") or "").lower() == "timed text")]
    if not srt:
        return None, None
    if want == "default":
        # Don't just trust the container's default-track flag (or, failing
        # that, whichever track happens to sit first) - a disc/rip's default
        # subtitle flag reflects the AUTHORING STUDIO's own pick (routinely a
        # French/dub-market default even on an English-audio release), not
        # the language actually being cleaned. Mirrors choose_audio()'s same
        # non-trust of the raw default flag. Prefer a track whose language
        # matches the audio track already chosen for cleaning; only fall
        # back to the raw default-flag/first-track pick when nothing matches.
        lang = (prefer_lang or "").lower()
        same_lang = [t for t in srt if (t["properties"].get("language", "") or "").lower() == lang] if lang else []
        pool = same_lang or srt
        t = next((x for x in pool if x["properties"].get("default_track")), pool[0])
    else:
        t = _pick(srt, want, "subtitle")
    return t, t["id"]


def choose_pgs(tracks: list, want: str, prefer_lang: str = ""):
    """The image-based (PGS/Blu-ray) subtitle track to feed pgs_ocr.py, or
    (None, None) if there isn't one - see Config.pgs_ocr. `prefer_lang` (the
    already-chosen audio track's own language) disambiguates "default" when
    more than one PGS track exists and none is flagged default by the
    container - mirrors choose_subs()'s own same non-trust of the raw
    default flag, for the same reason (a disc's default-subtitle flag
    reflects the authoring studio's pick, routinely a dub-market language,
    not necessarily the language actually being cleaned). Confirmed
    2026-11-19 this was missing entirely: without it, "default" mode falls
    through _pick() to whichever track happens to sit FIRST in the
    container, with no language preference of any kind - previously
    harmless by luck whenever the first track happened to already be the
    right language, but a real risk whenever it isn't."""
    if str(want).lower() in ("none", "skip", "off", ""):
        return None, None
    pgs = [t for t in tracks if t["type"] == "subtitles"
           and (t["properties"].get("codec_id") or "").upper() == "S_HDMV/PGS"]
    if not pgs:
        return None, None
    if want == "default" and prefer_lang:
        same_lang = [t for t in pgs
                    if (t["properties"].get("language", "") or "").lower() == prefer_lang.lower()]
        pgs = same_lang or pgs
    t = _pick(pgs, want, "subtitle")
    return t, t["id"]


def choose_vobsub(tracks: list, want: str, prefer_lang: str = ""):
    """The image-based (VobSub/DVD) subtitle track to feed vobsub_ocr.py, or
    (None, None) if there isn't one - see Config.vobsub_ocr. Checked only
    after choose_pgs finds nothing (see main()'s subtitle-discovery order) -
    PGS is the newer, higher-resolution format, so it wins when a source
    somehow has both. `prefer_lang` - see choose_pgs()'s own docstring for
    why this exists; same reasoning applies here."""
    if str(want).lower() in ("none", "skip", "off", ""):
        return None, None
    vobsub = [t for t in tracks if t["type"] == "subtitles"
             and (t["properties"].get("codec_id") or "").upper() == "S_VOBSUB"]
    if not vobsub:
        return None, None
    if want == "default" and prefer_lang:
        same_lang = [t for t in vobsub
                    if (t["properties"].get("language", "") or "").lower() == prefer_lang.lower()]
        vobsub = same_lang or vobsub
    t = _pick(vobsub, want, "subtitle")
    return t, t["id"]


_SKIP_IMAGE_SUB_NAME_RE = re.compile(r"commentary|karaoke", re.IGNORECASE)
#   a track NAME that means "not a dialogue track at all, don't even try OCR'ing it" - a
#   commentary track's subtitle (when a disc has one) captions the commentary audio, not the
#   film's own dialogue; a karaoke track is sing-along lyrics, not speech. Checked before
#   ranking (see _rank_image_sub_candidates) since no amount of OCR coverage makes either one
#   the right choice - these are excluded outright, not just deprioritized.
_SDH_NAME_RE = re.compile(r"\bsdh\b|hearing.?impaired", re.IGNORECASE)
#   a track labelled for the deaf/hard-of-hearing is usually the FULLEST one available
#   (dialogue + sound-effect descriptions) - same reason flag_language._is_full_cc prefers a
#   true SDH text track - so prefer it first among same-language image-subtitle candidates too.
_FORCED_IMAGE_SUB_NAME_RE = re.compile(r"\bforced\b|\bsigns?\b", re.IGNORECASE)
#   a forced/signs-only track deliberately captions ONLY on-screen text (street signs, letters)
#   during otherwise-untranslated foreign dialogue - genuinely thin by design, not broken, but
#   never the first choice when a fuller same-language candidate exists; pushed to the end of
#   the trial order rather than excluded outright, since it's still better than nothing.


def _rank_image_sub_candidates(tracks: list, codec_id: str, prefer_lang: str) -> list[dict]:
    """Every subtitle track of `codec_id` ("S_HDMV/PGS" or "S_VOBSUB"), minus any whose own
    track NAME marks it as definitely not a dialogue track (see _SKIP_IMAGE_SUB_NAME_RE),
    ordered best-candidate-first: same language as the already-chosen audio, the container's
    own default flag, an SDH-labelled track, then everything else, with a forced/signs-labelled
    track pushed to the very end. A caller (see main()'s PGS/VobSub discovery blocks) tries
    each of these in turn via OCR and keeps the first with good-enough coverage, rather than
    trusting a single "default" pick the way choose_pgs()/choose_vobsub() do.

    Confirmed needed 2026-11-19: Arthur Christmas (2011) has two unflagged English VobSub
    tracks and no track-name signal distinguishing them at all - OCR coverage itself (see
    clean.py's caller) is the only way to tell them apart, since even the track's own alpha/
    contrast values looked fine on the one that OCR'd to near-total garbage."""
    cands = [t for t in tracks if t["type"] == "subtitles"
            and (t["properties"].get("codec_id") or "").upper() == codec_id]
    cands = [t for t in cands
            if not _SKIP_IMAGE_SUB_NAME_RE.search(t["properties"].get("track_name") or "")]

    def rank(t: dict) -> tuple:
        p = t["properties"]
        name = p.get("track_name") or ""
        lang = (p.get("language") or "").lower()
        is_pref_lang = 0 if (not prefer_lang or lang == prefer_lang.lower()) else 1
        is_default = 0 if p.get("default_track") else 1
        is_sdh = 0 if _SDH_NAME_RE.search(name) else 1
        is_forced = 1 if _FORCED_IMAGE_SUB_NAME_RE.search(name) else 0
        return (is_pref_lang, is_default, is_sdh, is_forced)

    return sorted(cands, key=rank)


def _ocr_coverage_is_good(srt_path: Path) -> bool:
    """True if the OCR'd `srt_path` has enough real cues to trust as a working subtitle source
    for detection purposes - the SAME bar flag_language already uses elsewhere to decide a
    subtitle track is usable (_is_full_cc / _is_substantial_dialogue_track), reused here so
    "good enough to stop trying other candidate tracks" means the same thing as "good enough to
    actually use" everywhere else in this pipeline, rather than a second, looser definition.

    Confirmed needed 2026-11-19: the plain character-count check
    (srt_text_len(...) >= _MIN_USABLE_SRT_CHARS) this call site used before was too weak to
    catch a track that OCR'd almost entirely to garbage - Arthur Christmas (2011)'s bad VobSub
    track still produced 60 short junk lines ("i eee", "=", "Si", ...) that likely would have
    cleared a raw character-count bar despite being useless, while cleanly failing a cue-count-
    based "is this a substantial dialogue track" check the way a genuinely thin forced/signs
    track correctly does too."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import flag_language
    try:
        units = flag_language.parse_srt(srt_path)
    except Exception:
        return False
    return flag_language._is_full_cc(units) or flag_language._is_substantial_dialogue_track(units)


def find_cc608_track(ffprobe: str, media: Path, want_lang: str | None) -> dict | None:
    """mkvmerge silently drops MP4 CEA-608 closed-caption tracks (codec
    eia_608/c608) from its track list entirely - some rips (e.g. iTunes
    purchases) only carry real dialogue there, with any mov_text track
    present being just a near-empty "forced" placeholder (confirmed on a
    real iTunes movie rip). Probe with ffprobe instead and
    return a synthetic track dict flagged with '_cc608_pos', the ffmpeg
    subtitle-stream position needed to extract it - or None if there isn't
    one."""
    streams = probe_streams(ffprobe, media)
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    candidates = [(i, s) for i, s in enumerate(subs)
                 if "608" in (s.get("codec_name") or "").lower()]
    if not candidates:
        return None
    if want_lang:
        by_lang = [(i, s) for i, s in candidates
                  if (s.get("tags", {}).get("language") or "").lower() == want_lang.lower()]
        if by_lang:
            candidates = by_lang
    i, s = candidates[0]
    lang = s.get("tags", {}).get("language") or "und"
    return {"id": None, "type": "subtitles", "codec": "EIA-608",
            "properties": {"language": lang, "track_name": None},
            "_cc608_pos": i}


def find_sidecar_subtitle(media: Path, want_lang: str) -> tuple[Path, str] | None:
    """An external subtitle FILE sitting next to `media` (same stem) - e.g.
    "Movie.srt" or "Movie.en.srt" - the sidecar rung of the subtitle-
    discovery chain (see Config.sidecar_subs / main()'s discovery order):
    tried after an embedded text/CC608 track and before falling back to
    OCR'ing an embedded bitmap (PGS/VobSub) track.

    Only two naming patterns are recognised: "<stem><ext>" (no language
    tag) and "<stem>.<lang><ext>" for a bare 2- or 3-letter language code
    (e.g. "Movie.en.srt", "Movie.eng.srt"). `ext` must be one of
    SIDECAR_SUB_EXTS. Returns (path, 3-letter language - "und" if
    untagged) for whichever candidate ranks best, or None if there's no
    sidecar at all. Ranking: a language tag matching `want_lang` first,
    then an untagged file, then any other language; ties beyond that
    resolve by extension preference (SIDECAR_SUB_EXTS order) then name.

    Note that finding a sidecar here says nothing about whether it's
    trustworthy for THIS file's exact cut/timing - see the resync step in
    main() and SIDECAR_TRACK_SUFFIX."""
    stem = media.stem
    try:
        entries = list(media.parent.iterdir())
    except OSError:
        return None

    candidates: list[tuple[Path, str]] = []  # (path, 3-letter lang or "und")
    for p in entries:
        if p == media or not p.is_file():
            continue
        suf = p.suffix.lower()
        if suf not in SIDECAR_SUB_EXTS:
            continue
        name_no_ext = p.name[:-len(suf)]
        if name_no_ext == stem:
            candidates.append((p, "und"))
        elif name_no_ext.startswith(stem + "."):
            tag = name_no_ext[len(stem) + 1:].lower()
            if re.fullmatch(r"[a-z]{2,3}", tag):
                lang3 = tag if len(tag) == 3 else LANG_2TO3.get(tag, tag)
                candidates.append((p, lang3))
    if not candidates:
        return None

    want3 = (LANG_2TO3.get(want_lang.lower(), want_lang.lower()) if len(want_lang) == 2
             else want_lang.lower()) if want_lang else ""
    ext_rank = {ext: i for i, ext in enumerate(SIDECAR_SUB_EXTS)}

    def score(c: tuple[Path, str]):
        p, lang3 = c
        lang_rank = 0 if (want3 and lang3 == want3) else (1 if lang3 == "und" else 2)
        return (lang_rank, ext_rank.get(p.suffix.lower(), 9), p.name)

    candidates.sort(key=score)
    return candidates[0]


_MIN_USABLE_SRT_CHARS = 200  # below this, treat an extraction as an empty/placeholder track


def srt_text_len(srt_path: Path) -> int:
    """Rough count of actual dialogue characters in an SRT, ignoring cue
    numbers, timestamps, and markup - the only way to tell a real subtitle
    track apart from a near-empty placeholder is by what's actually in it,
    which is only known after extraction (see find_cc608_track's
    docstring)."""
    text = srt_path.read_text(encoding="utf-8-sig", errors="replace")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\{[^}]*\}", "", text)
    lines = [ln for ln in text.splitlines()
            if ln.strip() and "-->" not in ln and not ln.strip().isdigit()]
    return sum(len(ln.strip()) for ln in lines)


def extract_subs_srt(ffmpeg: str, mkvextract: str, media: Path, tracks: list,
                     chosen_subs: dict, subs_tid: int, out_srt: Path) -> None:
    """Matroska SubRip tracks extract directly with mkvextract; MP4 "Timed
    Text"/tx3g tracks and CEA-608 closed-caption tracks aren't Matroska SRT,
    so mkvextract can't pull them - use ffmpeg's built-in conversion
    instead, mapping by the track's position among subtitle streams
    (ffmpeg's -map indexes per stream type, not by mkvmerge's global track
    id - and CEA-608 tracks aren't in mkvmerge's list at all, see
    find_cc608_track)."""
    if "_cc608_pos" in chosen_subs:
        run([ffmpeg, "-hide_banner", "-y", "-i", str(media),
             "-map", f"0:s:{chosen_subs['_cc608_pos']}", str(out_srt)])
        return
    codec_id = (chosen_subs["properties"].get("codec_id") or "").upper()
    if codec_id.startswith("S_TEXT/UTF8"):
        run([mkvextract, "tracks", str(media), f"{subs_tid}:{out_srt}"])
    else:
        subs = [t for t in tracks if t["type"] == "subtitles"]
        subs_pos = subs.index(chosen_subs)
        run([ffmpeg, "-hide_banner", "-y", "-i", str(media),
             "-map", f"0:s:{subs_pos}", str(out_srt)])


def stage_sidecar_srt(ffmpeg: str, sidecar: Path, tmp: Path) -> Path:
    """Normalise a sidecar subtitle file to plain "-->"-cue SRT text so
    flag_language.resync_units_to_transcript (which parses with parse_srt)
    can read it. .srt/.vtt already parse as-is (parse_srt's timestamp regex
    accepts either decimal separator) - copied into `tmp` anyway so callers
    always get a fresh, disposable path. .ass/.ssa use a completely
    different cue syntax, so those go through ffmpeg's built-in conversion
    first, same idea as extract_subs_srt's embedded-track conversion."""
    out = tmp / f"sidecar_raw{sidecar.suffix.lower()}.srt"
    if sidecar.suffix.lower() in (".srt", ".vtt"):
        shutil.copy2(sidecar, out)
    else:
        run([ffmpeg, "-hide_banner", "-y", "-i", str(sidecar), str(out)])
    return out


_MIN_RESYNC_MATCH_FRACTION = 0.25   # minimum share of the external subtitle's OWN cues that
#   must land a trustworthy anchor (see flag_language.resync_units_to_transcript) before using
#   it at all. Confirmed 2026-11-19 this is a real, not hypothetical, gap: OpenSubtitles' search
#   can return a WRONG film outright for an obscure/ambiguous title - "Dr. Dolittle 2 (2001)"
#   matched to "Rush Hour 2"'s subtitle, "VeggieTales Minnesota Cuke..." matched to "The Princess
#   and the Frog"'s - and the old length-only check (_MIN_USABLE_SRT_CHARS) was nowhere near
#   enough to catch either: coincidental short common-phrase matches between any two
#   sufficiently long English films accumulate well past 200 characters on their own (Rush
#   Hour 2's wrongly-matched text alone produced 1942 characters, all genuinely from Rush Hour
#   2, not Dr. Dolittle 2 - clean.py would have happily used Chris Tucker's dialogue as
#   corroborating evidence for a children's movie). The match FRACTION is what actually
#   separates real from wrong, with a huge margin either way: a confirmed-correct match (Back
#   to the Future (1985)) resynced 94.1% of its own cues; the two wrong-film cases above landed
#   at 4.1% and 1.8%.


def resync_external_srt(raw_srt_path: Path, js: Path, lang3: str, track_suffix: str,
                        synced_path: Path, log_label: str) -> tuple[Path, str] | None:
    """Realign an externally-sourced subtitle - an OpenSubtitles download or
    a sidecar file next to the input (see Config.sidecar_subs) - against the
    transcript's own word timings via flag_language.resync_units_to_
    transcript(), since neither source is guaranteed to already match THIS
    file's exact cut/timing the way an embedded track is. Writes the
    resynced cues to `synced_path` and returns (synced_path, track_name) if
    enough of the source's OWN cues matched (see _MIN_RESYNC_MATCH_FRACTION)
    AND there's enough usable text left afterwards, else None (a warning is
    printed either way, distinguishing "nothing lined up", "wrong film
    entirely", and "too little text").
    """
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import flag_language
    try:
        total_units = len(flag_language.strip_ad_units(flag_language.parse_srt(Path(raw_srt_path))))
    except (OSError, ValueError):
        total_units = 0
    cues = flag_language.resync_units_to_transcript(raw_srt_path, flag_language.load_word_timeline(js))
    if not cues:
        print(f"  [warn] {log_label}: nothing in the subtitle lined up with this recording's "
              f"transcript - discarding", file=sys.stderr)
        return None
    if total_units and len(cues) / total_units < _MIN_RESYNC_MATCH_FRACTION:
        print(f"  [warn] {log_label}: only {len(cues)}/{total_units} cues "
              f"({100 * len(cues) / total_units:.0f}%) lined up with this recording's "
              f"transcript - too little to trust as the same film/cut (likely a wrong search "
              f"match), discarding", file=sys.stderr)
        return None
    flag_language.write_srt_cues(cues, synced_path)
    if srt_text_len(synced_path) < _MIN_USABLE_SRT_CHARS:
        print(f"  [warn] {log_label}: resync produced too little usable text - discarding",
              file=sys.stderr)
        return None
    track_name = f"{LANG_NAMES.get(lang3, lang3) or lang3}{track_suffix}".strip()
    print(f"  {log_label}: resynced {len(cues)} cue(s) to this recording's own timeline")
    return synced_path, track_name


def _own_output_base_name(source_track: dict) -> str:
    """The name portion clean_label() builds a fresh output track's name from, for this SOURCE
    track - reused in reverse by _stale_track_base_name() to recognize which PREVIOUS
    own-output track (if any) was built from this same source lineage, as opposed to a
    different source track in the same file (e.g. a commentary or descriptive-audio track
    cleaned in a separate run - see "Cleaning more than one audio track in the same file" in
    AGENTS.md). "" means clean_label() would fall back to a bare suffix (no name, no recognized
    language on the source track)."""
    p = source_track["properties"]
    name = p.get("track_name") or ""
    if name:
        return name
    lang = p.get("language") or "und"
    return LANG_NAMES.get(lang) or ""


def _stale_track_base_name(t: dict, suffixes: tuple[str, ...]) -> str | None:
    """If `t`'s track_name matches one of `suffixes` (bare, or appended to a base name - see
    clean_label()), return the base name with that suffix stripped ("" for the bare case).
    `None` if none of `suffixes` match at all - `t` isn't recognized as this kind of own-output
    track. Compare the result against _own_output_base_name(this_run's_chosen_source_track) to
    tell "this IS the previous output for the exact track I'm about to clean again" apart from
    "this is a DIFFERENT source track's own-output, leave it alone"."""
    name = t.get("properties", {}).get("track_name") or ""
    for suffix in suffixes:
        if name == suffix.strip():
            return ""
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return None


def clean_label(track: dict, suffix: str) -> str:
    base = _own_output_base_name(track)
    return base + suffix if base else suffix.strip()


def _filename_slug(text: str) -> str:
    """Filesystem-safe tag for a non-default --source-track's own .bleeps.json sidecar (see
    main()'s report_tag) - strip characters Windows paths reject and collapse whitespace."""
    return re.sub(r"\s+", "_", re.sub(r'[\\/:*?"<>|]', "", text)).strip("_") or "track"


NO_NARRATION_NAME_MARKERS = ("no narration", "wordless")  # matched case-insensitively against a
#                                                              track's name to recognize the "dialog"
#                                                              method's own narration-free alt track,
#                                                              under either the default "(Wordless)"
#                                                              suffix or a project-specific override
#                                                              (e.g. "(No Narration)" - see
#                                                              no_narration_batch.py). Name substring
#                                                              rather than cfg.dialog_track_suffix so
#                                                              it's recognized regardless of which
#                                                              config produced it.


def is_no_narration_track(t: dict) -> bool:
    name = (t.get("properties", {}) or {}).get("track_name") or ""
    nl = name.lower()
    return any(m in nl for m in NO_NARRATION_NAME_MARKERS)


COMMENTARY_NAME_RE = re.compile(r"\bcommentary\b", re.IGNORECASE)
#   director's/cast commentary track - same term _SKIP_IMAGE_SUB_NAME_RE already excludes a
#   commentary track's OWN subtitle on (that's a separate, subtitle-side definition; this one is
#   audio-side, used by choose_audio() below).
DESCRIPTIVE_AUDIO_NAME_RE = re.compile(r"descriptive|audio.?description|described.?video", re.IGNORECASE)
#   "Descriptive Audio"/"Audio Description"/"Described Video" are the common real-world track
#   names for a narrated-for-the-blind track. Deliberately NOT matching a bare "AD"/"DVS"/"SAP" -
#   too easy to false-positive on an unrelated track name (SAP in particular is ambiguous: on an
#   older rip it often means a Spanish-dub secondary audio program, not descriptive audio at
#   all). --source-track still accepts "ad" as a typed keyword (see choose_audio) - that's a
#   deliberate, unambiguous user choice, nothing like matching "ad" as a name substring.


def is_commentary_or_descriptive_track(t: dict) -> bool:
    """True for a commentary or descriptive-audio (narrated-for-the-blind) track - matched by
    name, the same way is_no_narration_track() is, since this project's mkvmerge version (and
    most real-world rips) doesn't reliably set the formal Matroska FlagCommentary/
    FlagVisualImpaired/FlagTextDescriptions elements; checked too, when present, as a free extra
    signal mkvmerge -J would expose as flag_commentary/flag_visual_impaired/
    flag_text_descriptions. Used by choose_audio() to keep "default" mode from ever silently
    picking one of these as the thing to clean - same spirit as is_no_narration_track - and to
    recognize the "commentary"/"descriptive" keyword forms of --source-track (see below)."""
    p = (t.get("properties", {}) or {})
    name = p.get("track_name") or ""
    return bool(COMMENTARY_NAME_RE.search(name) or DESCRIPTIVE_AUDIO_NAME_RE.search(name)
                or p.get("flag_commentary") or p.get("flag_visual_impaired")
                or p.get("flag_text_descriptions"))


def is_own_output_track(t: dict, cfg: Config) -> bool:
    """True for an audio/subtitle track this tool itself added on a PREVIOUS
    run of THIS SAME method - its track_name ends with the suffix
    clean_label() gives new tracks for cfg.method ("(Cleaned)" for mute/
    bleed/cut, "(No Narration)"/"(Wordless)" for dialog). Used by main() to
    always re-detect from the true original source on a rerun (never
    re-clean an already-cleaned track) and to replace, rather than pile up
    alongside, a stale one - see "Re-running on an already-cleaned file" in
    AGENTS.md.

    Only the audio suffix that matches cfg.method is checked - a mute/bleed
    run must never treat an existing "(No Narration)" track (built by a
    SEPARATE dialog run, e.g. the no-narration sweep) as its own stale output:
    that used to make stale_ids/exclude_audio_ids drop the no-narration track
    from the rebuilt file entirely. It's a different track type, produced by
    a different method - left alone here, and never chosen as cleaning
    source either (see choose_audio's is_no_narration_track exclusion). The
    subtitle suffixes stay method-independent - opensubtitles/sidecar
    passthrough tracks aren't tied to which audio method is active.

    A suffix is matched either appended to a base name (the common case,
    e.g. "Surround 7.1 (Cleaned)") or standing alone (clean_label()'s
    fallback when the source track had no name AND no recognized/
    determined language to build a base name from - e.g. a plain
    "(Cleaned)", with no leading space since there was nothing to append
    to). Checking only name.endswith(suffix) - which includes that leading
    space - misses the bare-suffix case entirely: found live on a
    Deepwater Horizon (2016) rerun 2026-09-30, where an "und"-language
    source subtitle track had produced a subtitle track named exactly
    "(Cleaned)" that then survived every subsequent rerun's stale-track
    filtering, got treated as a real independent subtitle to backfill
    against, and silently blocked the no-usable-subtitle stem_retranscribe
    fallback from ever running on the file."""
    name = t.get("properties", {}).get("track_name") or ""
    # mute/bleed/cut has TWO possible suffixes a prior run could have used -
    # cfg.track_name_suffix (normal) or cfg.faith_track_suffix (Christian/
    # faith-based swap, see resolve_categories()) - and this run's OWN
    # categories/detection result doesn't tell you which one a PAST run
    # picked. Checking only whichever suffix happens to be active THIS run
    # missed the other one entirely: a track named "... (Cleaned - Christian
    # Edition)" wasn't recognized as this tool's own output by a run whose
    # cfg.track_name_suffix was still the plain "(Cleaned)" (e.g. faith
    # detection off/bypassed this time, or just not re-triggered), so it fell
    # through as an ordinary audio track - and since it's the one flagged
    # default (the newly-cleaned track always is), choose_audio() picked it
    # straight back up as the source to clean AGAIN. Checking both suffixes
    # regardless of which is active now fixes that.
    audio_suffixes = ((cfg.dialog_track_suffix,) if cfg.method == "dialog"
                      else (cfg.track_name_suffix, cfg.faith_track_suffix))

    def _matches(suffix: str) -> bool:
        return name == suffix.strip() or name.endswith(suffix)

    return (any(_matches(s) for s in audio_suffixes)
            or _matches(OPENSUBS_TRACK_SUFFIX) or _matches(SIDECAR_TRACK_SUFFIX)
            or _matches(SUBDL_TRACK_SUFFIX))


DIALOG_LINEAGE_SUFFIXES = (" (Wordless)", " (No Narration)")
#   Both known real-world suffixes a PAST --method dialog run's own no-narration track can carry
#   - the default (cfg.dialog_track_suffix) plus no_narration_batch.py's project-specific
#   override - checked together (regardless of which config actually built the track) so
#   _existing_wordless_track() below recognizes either one. Same reasoning as
#   is_own_output_track's identical double-suffix check for mute/faith tracks.


def _existing_wordless_track(tracks_all: list[dict], chosen: dict, cfg: Config) -> dict | None:
    """If `tracks_all` already carries a "(Wordless)"/"(No Narration)" track built by a PAST
    --method dialog run on this exact source lineage (same base name/language as `chosen` - see
    _own_output_base_name/_stale_track_base_name, the same lineage match is_own_output_track
    uses), return it; None otherwise. Used by the mute path (see
    _reuse_existing_wordless_instrumental) to splice flagged spans straight out of that track's
    own audio instead of paying for a fresh separator pass."""
    source_base = _own_output_base_name(chosen)
    suffixes = (cfg.dialog_track_suffix,) + DIALOG_LINEAGE_SUFFIXES
    for t in tracks_all:
        if (t["type"] == "audio" and t["id"] != chosen["id"] and is_no_narration_track(t)
                and _stale_track_base_name(t, suffixes) == source_base):
            return t
    return None


def _reuse_existing_wordless_instrumental(ffmpeg: str, media: Path, tracks_all: list[dict],
                                          chosen: dict, cp: dict, cfg: Config,
                                          tmp: Path) -> Path | None:
    """mute_fill="stems" normally pays for a fresh vocal-separator pass to build the fill audio
    for every flagged span (splice_stemmed_spans) or the whole track (splice_whole_track_stem) -
    but if a PAST --method dialog run already built a whole-track, vocals-free "(Wordless)" track
    for this exact source (see _existing_wordless_track), that work is already done and sitting
    right there in the same container: decode it straight out of `media` and hand it to
    mute_track() as `cached_whole_instrumental` instead, skipping the separator entirely - added
    2026-11-19 after noticing a file like Monkey Kingdom, cleaned once with --method dialog and
    made primary, paid for a second full separator pass from scratch the moment a normal
    --method mute run was asked for too, even though the exact instrumental it needed already
    existed on disk.

    Returns None (falls back to the normal cost-model stemming) when no matching track exists,
    or when one does but its channel count doesn't match the track actually being cleaned (e.g.
    the stemmer could only manage a smaller output layout for it when the dialog track was
    built - see --method dialog's own docstring) - reusing a mismatched channel count would
    silently up/downmix the wrong thing into the fill audio rather than fail loudly, so it's
    refused instead and the normal re-stem path is used."""
    existing = _existing_wordless_track(tracks_all, chosen, cfg)
    if existing is None:
        return None
    w_props = existing["properties"]
    w_name = w_props.get("track_name") or "(Wordless)"
    w_ch = int(w_props.get("audio_channels") or 0)
    n_ch = int(cp.get("audio_channels") or 2)
    if w_ch != n_ch:
        print(f"  [note] found an existing {w_name!r} track (id {existing['id']}) for this "
              f"source, but its channel count ({w_ch}) doesn't match the track being cleaned "
              f"({n_ch}) - re-stemming instead of reusing it")
        return None
    w_pos = [t["id"] for t in tracks_all if t["type"] == "audio"].index(existing["id"])
    print(f"  fill: found an existing {w_name!r} track (id {existing['id']}) built from this "
          f"same source - reusing it as the whole-track instrumental instead of stemming the "
          f"track again")
    out = tmp / "existing_wordless_instrumental.wav"
    run([ffmpeg, "-hide_banner", "-y", "-i", str(media), "-map", f"0:a:{w_pos}", str(out)])
    return out


def _span_expr(spans) -> str:
    return "+".join(f"between(t,{s:.3f},{e:.3f})" for s, e, _ in spans)


def build_bleep_filter(spans, cfg: Config, n_channels: int, sample_rate: int, audio_pos: int) -> str:
    expr = _span_expr(spans)
    layout = {1: "mono", 2: "stereo", 3: "2.1", 4: "quad", 6: "5.1", 8: "7.1"}.get(
        n_channels, f"{n_channels}c")
    pan = "|".join([f"pan={layout}"] + [f"c{i}=c0" for i in range(n_channels)])
    af = f"aformat=sample_fmts=fltp:sample_rates={sample_rate}"
    amp = 10.0 ** (cfg.beep_gain_db / 20.0)  # beep_gain_db is target peak dBFS
    tone = f"aevalsrc=exprs='{amp:.4f}*sin(2*PI*{cfg.beep_hz}*t)':sample_rate={sample_rate}"
    return (
        f"[0:a:{audio_pos}]volume=0:enable='{expr}',{af}[main];\n"
        f"{tone},{pan},volume=0:enable='not({expr})',{af}[beep];\n"
        f"[main][beep]amix=inputs=2:normalize=0:duration=first[out]"
    )


def build_mute_filter(spans, audio_pos: int, n_channels: int,
                      center_idx: int | None, layout_name: str | None) -> str:
    """Silence `spans`. If `center_idx` is given (a recognised named layout
    with a center channel), only that channel is muted - every other channel
    passes through untouched, sample for sample. Otherwise the whole track
    is muted."""
    expr = _span_expr(spans)
    if center_idx is None:
        return f"[0:a:{audio_pos}]volume=0:enable='{expr}'[out]"

    names = CHANNEL_LAYOUTS[layout_name]
    pads = "".join(f"[cs{i}]" for i in range(n_channels))
    lines = [f"[0:a:{audio_pos}]channelsplit=channel_layout={layout_name}{pads};"]
    for i in range(n_channels):
        if i == center_idx:
            lines.append(f"[cs{i}]volume=0:enable='{expr}'[cm{i}];")
        else:
            lines.append(f"[cs{i}]anull[cm{i}];")
    joins = "".join(f"[cm{i}]" for i in range(n_channels))
    chan_map = "|".join(f"{i}.0-{names[i]}" for i in range(n_channels))
    lines.append(f"{joins}join=inputs={n_channels}:channel_layout={layout_name}:map={chan_map}[out]")
    return "\n".join(lines)


def _encode_track(ffmpeg: str, media: Path, graph: str, n_channels: int, cfg: Config, tmp: Path,
                  extra_inputs: list[Path] | None = None) -> Path:
    (tmp / "filter.txt").write_text(graph, encoding="utf-8")  # kept for --keep-temp / debugging
    bitrate = cfg.clean_bitrate if n_channels <= 2 else cfg.clean_bitrate_surround
    codec_args = {
        "flac": ["-c:a", "flac", "-compression_level", "5"],
        "ac3": ["-c:a", "ac3", "-b:a", bitrate],
        "eac3": ["-c:a", "eac3", "-b:a", bitrate],
        "aac": ["-c:a", "aac", "-b:a", bitrate],
    }[cfg.clean_codec]
    out = tmp / f"clean{CODEC_EXT[cfg.clean_codec]}"
    extra: list[str] = []
    for p in (extra_inputs or []):
        extra += ["-i", str(p)]
    run([ffmpeg, "-hide_banner", "-y", "-i", str(media), *extra,
         "-filter_complex", graph,
         "-map", "[out]", "-map_metadata", "-1", *codec_args, str(out)])
    return out


def _encode_track_from_wav(ffmpeg: str, wav_path: Path, n_channels: int, cfg: Config, tmp: Path) -> Path:
    """Same codec/bitrate selection as _encode_track, but for an already-
    finished audio file (e.g. splice_stemmed_spans's output) instead of a
    filter graph applied to the source media."""
    bitrate = cfg.clean_bitrate if n_channels <= 2 else cfg.clean_bitrate_surround
    codec_args = {
        "flac": ["-c:a", "flac", "-compression_level", "5"],
        "ac3": ["-c:a", "ac3", "-b:a", bitrate],
        "eac3": ["-c:a", "eac3", "-b:a", bitrate],
        "aac": ["-c:a", "aac", "-b:a", bitrate],
    }[cfg.clean_codec]
    out = tmp / f"clean{CODEC_EXT[cfg.clean_codec]}"
    run([ffmpeg, "-hide_banner", "-y", "-i", str(wav_path), *codec_args, str(out)])
    return out


def bleep_track(ffmpeg: str, media: Path, audio_pos: int, spans, cfg: Config,
                chosen: dict, tmp: Path) -> Path:
    props = chosen["properties"]
    n_ch = int(props.get("audio_channels") or 2)
    sr = int(props.get("audio_sampling_frequency") or 48000)
    graph = build_bleep_filter(spans, cfg, n_ch, sr, audio_pos)
    return _encode_track(ffmpeg, media, graph, n_ch, cfg, tmp)


def stem_clip_all_channels(ffmpeg: str, stem_tool: str, clip_wav: Path, n_ch: int,
                           sample_rate: int, tmp: Path, cfg: Config,
                           layout_name: str | None) -> Path:
    """Same idea as build_instrumental_stem, but for an already-extracted
    clip file instead of the whole media file - see splice_stemmed_spans,
    which is what actually calls this (as of 2026-11-19, on ONE concatenated
    file covering every pending span's padded clip at once, not a short
    single-span clip - nothing here assumes a particular duration)."""
    if n_ch <= 2:
        if n_ch == 1:
            fake = tmp / "clip_stereo.wav"
            _mono_to_fake_stereo(ffmpeg, clip_wav, fake)
            inst = _run_separator(stem_tool, fake, tmp / "clip_out", cfg)
            mono_out = tmp / "clip_instrumental.wav"
            _stereo_instrumental_to_mono(ffmpeg, inst, mono_out)
            return mono_out
        return _run_separator(stem_tool, clip_wav, tmp / "clip_out", cfg)

    ch_dir = tmp / "clip_channels"
    ch_dir.mkdir(exist_ok=True)
    inst_paths = []
    for i in range(n_ch):
        mono = ch_dir / f"ch{i}.wav"
        run([ffmpeg, "-hide_banner", "-y", "-i", str(clip_wav),
             "-af", f"pan=mono|c0=c{i}", str(mono)])
        fake = ch_dir / f"ch{i}_stereo.wav"
        _mono_to_fake_stereo(ffmpeg, mono, fake)
        inst = _run_separator(stem_tool, fake, ch_dir / f"out{i}", cfg)
        mono_inst = ch_dir / f"ch{i}_inst.wav"
        _stereo_instrumental_to_mono(ffmpeg, inst, mono_inst)
        inst_paths.append(mono_inst)

    layout = layout_name if layout_name in CHANNEL_LAYOUTS else f"{n_ch}c"
    merged = tmp / "clip_instrumental.wav"
    inputs = [a for p in inst_paths for a in ("-i", str(p))]
    pads = "".join(f"[{i}:a]" for i in range(n_ch))
    graph = f"{pads}join=inputs={n_ch}:channel_layout={layout}[out]"
    run([ffmpeg, "-hide_banner", "-y", *inputs,
         "-filter_complex", graph, "-map", "[out]", "-ar", str(sample_rate), str(merged)])
    return merged


def _run_to_final(cmd: list[str], final_path: Path) -> Path:
    """Run an ffmpeg command whose last argument is its output path, but write to a `.part`
    sibling first and only rename into place once the process exits 0. Used for every
    checkpointed artifact under a mute_track() ckpt_dir (see _mute_checkpoint_dir) so a killed
    or crashed run never leaves a half-written file at the final name for the next resume
    attempt to mistake as complete - existence of the final-named file is the resume check.

    The `.part` marker goes BEFORE the real suffix (foo.part.wav, never foo.wav.part) -
    ffmpeg picks its output muxer from the trailing extension with no `-f` given, so a
    `.wav.part` name makes it fail outright ("Unable to choose an output format"). Caught
    2026-11-19 validating the concat-stem rework against real Apollo 13 (1995) data - this path
    had never actually been exercised by a completed production run yet (the one real run since
    it was added used an older in-memory copy of this file, predating it)."""
    part = final_path.with_name(final_path.stem + ".part" + final_path.suffix)
    cmd = [*cmd[:-1], str(part)]
    run(cmd)
    os.replace(part, final_path)
    return final_path


def _mute_checkpoint_dir(out_dir: Path, media: Path, audio_pos: int, spans, cfg: Config) -> tuple[Path, bool]:
    """Stable, content-addressed scratch dir for mute_track()'s per-span stemming work -
    separate from the per-run tempfile.TemporaryDirectory (which is always deleted on a clean
    exit, exception included, so it can never survive to be resumed). Naming it after a hash of
    (media, flagged spans, mute_fill, stem_model) means any change to what would actually get
    produced - a different hallucination-sweep result, --force after a wordlist edit, a
    different mute_fill/stem_model - lands in a fresh directory automatically; no separate
    invalidation check is needed. An old directory left behind by a killed/crashed run that
    never gets revisited just ages out via _sweep_stale_temp_dirs like any other orphaned pf_*
    scratch dir (it already globs "pf_*", which this prefix matches too).

    Returns (dir, already_had_content) - the second value is just for a one-line log note so a
    resumed run is visibly distinguishable from a fresh one."""
    sig = json.dumps({
        "media": str(media), "audio_pos": audio_pos,
        "spans": [[round(s, 3), round(e, 3), hs] for s, e, hs in spans],
        "mute_fill": cfg.mute_fill, "stem_model": cfg.stem_model,
    }, sort_keys=True, default=str)
    digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
    d = out_dir / f"pf_ckpt_{digest}"
    already_had_content = d.is_dir() and any(d.iterdir())
    d.mkdir(parents=True, exist_ok=True)
    return d, already_had_content


def _decode_full_track(ffmpeg: str, media: Path, audio_pos: int, fmt_args: list[str],
                       out_path: Path) -> Path:
    """Decode the chosen audio track to one lossless intermediate WAV, start to finish, in a
    single continuous pass - verified exact (two independent seek methods reproduce a long AAC
    track byte-for-byte with zero internal drift at any point). Every extract_original()
    bridging-segment slice (splice_stemmed_spans/splice_whole_track_stem) is taken from THIS
    file via a second, cheap seek, rather than re-seeking the ORIGINAL COMPRESSED media fresh
    for every gap between flagged spans - doing that (one independent decode-from-scratch per
    gap, at arbitrary sub-second timestamps, found 2026-11-17 on two real AAC-sourced movies
    with dozens of flagged spans each) silently lost anywhere from a few ms to several hundred
    ms per cut, with no self-cancellation between adjacent segments since each is a brand-new
    decode rather than a trimmed continuation of the one before it - accumulating into tens to
    hundreds of ms of one-directional, ever-growing desync between the rebuilt "(Cleaned)" track
    and the real original by the end of a movie. Slicing from an already-decoded PCM file is
    exact no matter how many times it's resliced - there's no compressed-codec frame boundary
    left to round to.

    Skipped entirely when out_path already exists non-empty - harmless when out_path is a
    fresh per-run tmp dir (never pre-exists), and is what lets a checkpoint-dir resume reuse a
    previous attempt's full decode instead of redoing it."""
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path
    _run_to_final([ffmpeg, "-hide_banner", "-y", "-i", str(media),
                   "-map", f"0:a:{audio_pos}", *fmt_args, str(out_path)], out_path)
    return out_path


def splice_stemmed_spans(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int, spans, n_ch: int,
                         sample_rate: int, layout_name: str | None, stem_tool: str, cfg: Config,
                         tmp: Path, context: float = SPLICE_CONTEXT_S,
                         ckpt_dir: Path | None = None) -> Path:
    """Replace every flagged span with a freshly-stemmed (vocals removed,
    ambient/music kept - never dead silence) version of just that short clip;
    everything outside the flagged spans is the untouched original, byte for
    byte. Built by splicing many short, independently-seeked segments rather
    than applying one volume=0:enable='between(...)' filter across the whole
    file: that mechanism was found to NOT achieve true silence/precision when
    evaluated from the start of a long file - confirmed reproducible even
    with a single span and with lossless FLAC (rules out both the ~100-term
    expression limit and codec artifacts as the cause). The identical filter
    on a pre-seeked short clip is exact, so every extraction here is done
    that way - short, independently seeked, never touching the whole-file
    timeline in one filter pass.

    Every pending (not-yet-checkpointed) span's padded clip gets concatenated into ONE file and
    stemmed with a SINGLE separator invocation per channel, instead of one invocation per span -
    added 2026-11-19 after the per-span version's real cost (39 spans x 6 channels on Apollo 13
    (1995), ~2h18m end to end) turned out to be dominated by paying the separator's fixed
    per-invocation startup cost (STEM_STARTUP_S) hundreds of times over. Concatenating pays that
    cost once per channel while still only processing the flagged spans' own (padded) duration,
    not the whole film - strictly cheaper than the old per-span loop for any span count above 1,
    and cheaper than whole-track stemming unless flagged content covers nearly the entire file;
    see _predict_stem_seconds. `context` (SPLICE_CONTEXT_S) now does double duty as the buffer
    between adjacent clips in the concatenated file - see that constant's own comment for why
    it's real neighboring audio, not synthetic silence or noise, and how it's sized against the
    separator's actual analysis-chunk geometry.

    Checkpointing (ckpt_dir) is coarser than before as a result: a kill mid-stem now loses
    progress on every STILL-PENDING span at once (they're one inference call now, not many), not
    just the one span that happened to be running - a real tradeoff for a much shorter window to
    be killed during in the first place. The already-finished concatenated stem result itself
    (concat_instrumental.wav) is still checkpointed, guarded by a manifest of exactly which span
    indices it was built from (concat_manifest.json) - a resume whose pending set has shifted
    since (some spans finished splitting out before the kill) rebuilds from scratch rather than
    risk misaligned offsets into a concat file that doesn't match the current pending list."""
    total_dur = probe_duration(ffprobe, media)
    seg_dir = ckpt_dir if ckpt_dir is not None else tmp / "splice_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    fmt_args = ["-ar", str(sample_rate), "-ac", str(n_ch)]
    full_orig = _decode_full_track(ffmpeg, media, audio_pos, fmt_args, seg_dir / "full_orig.wav")
    segments: list[Path] = []
    cursor = 0.0

    def extract_original(s: float, e: float) -> Path:
        out = seg_dir / f"orig_{len(segments)}.wav"
        if not (out.is_file() and out.stat().st_size > 0):
            _run_to_final([ffmpeg, "-hide_banner", "-y", "-ss", f"{s:.6f}", "-to", f"{e:.6f}",
                          "-i", str(full_orig), *fmt_args, str(out)], out)
        return out

    # Pass 1: which spans still need stemming (checkpoint resume - a span whose trimmed.wav
    # already exists is done, skip it entirely), and extract each one's padded (span +/- context)
    # clip from the pristine full_orig decode.
    pending: list[tuple[int, float, float, float, Path]] = []  # (i, s, e, clip_s, raw_clip)
    for i, (s, e, hits) in enumerate(spans):
        trimmed = seg_dir / f"span{i}_trimmed.wav"
        if trimmed.is_file() and trimmed.stat().st_size > 0:
            continue
        clip_s = max(0.0, s - context)
        clip_e = min(total_dur, e + context)
        raw_clip = seg_dir / f"span{i}_raw.wav"
        if not (raw_clip.is_file() and raw_clip.stat().st_size > 0):
            _run_to_final([ffmpeg, "-hide_banner", "-y", "-ss", f"{clip_s:.6f}", "-to", f"{clip_e:.6f}",
                          "-i", str(full_orig), *fmt_args, str(raw_clip)], raw_clip)
        pending.append((i, s, e, clip_s, raw_clip))

    if ckpt_dir is not None and len(pending) < len(spans):
        print(f"  resume: reused {len(spans) - len(pending)}/{len(spans)} already-stemmed "
              f"span(s) from a previous interrupted attempt ({seg_dir.name})")

    # Pass 2: stem every pending span in ONE pass - concatenate their padded clips back to back
    # (no gap/buffer file needed; `context` padding on each clip already serves that role) and
    # run the separator once per channel over the whole concatenated file.
    if pending:
        concat_dir = seg_dir / "concat_stem"
        concat_dir.mkdir(exist_ok=True)
        pending_indices = [i for i, s, e, clip_s, raw_clip in pending]
        manifest_path = seg_dir / "concat_manifest.json"
        concat_inst = seg_dir / "concat_instrumental.wav"
        cached_manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                           if manifest_path.is_file() else None)
        have_cached_inst = (concat_inst.is_file() and concat_inst.stat().st_size > 0
                           and cached_manifest == pending_indices)
        if not have_cached_inst:
            list_file = concat_dir / "concat_list.txt"
            list_file.write_text(
                "\n".join(f"file '{raw_clip.resolve().as_posix()}'"
                         for i, s, e, clip_s, raw_clip in pending), encoding="utf-8")
            concat_raw = concat_dir / "concat_raw.wav"
            run([ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0",
                 "-i", str(list_file), *fmt_args, str(concat_raw)])
            inst = stem_clip_all_channels(ffmpeg, stem_tool, concat_raw, n_ch, sample_rate,
                                          concat_dir, cfg, layout_name)
            # inst is already a complete file (stem_clip_all_channels only returns after every
            # ffmpeg/separator step inside it has finished) - a plain same-filesystem rename is
            # enough, same as build_instrumental_stem's identical adopt-the-result-as-checkpoint
            # step.
            os.replace(inst, concat_inst)
            manifest_path.write_text(json.dumps(pending_indices), encoding="utf-8")

        # offsets within the concatenated file are deterministic from each clip's own duration -
        # safe to (re)compute fresh every time, whether or not concat_inst was just rebuilt
        cursor_t = 0.0
        for i, s, e, clip_s, raw_clip in pending:
            dur = probe_duration(ffprobe, raw_clip)
            trimmed = seg_dir / f"span{i}_trimmed.wav"
            if not (trimmed.is_file() and trimmed.stat().st_size > 0):
                abs_s = cursor_t + (s - clip_s)
                abs_e = cursor_t + (e - clip_s)
                _run_to_final([ffmpeg, "-hide_banner", "-y", "-ss", f"{abs_s:.6f}",
                              "-to", f"{abs_e:.6f}", "-i", str(concat_inst), *fmt_args,
                              str(trimmed)], trimmed)
            cursor_t += dur

    for i, (s, e, hits) in enumerate(spans):
        if s > cursor:
            segments.append(extract_original(cursor, s))
        segments.append(seg_dir / f"span{i}_trimmed.wav")
        cursor = e

    if cursor < total_dur:
        segments.append(extract_original(cursor, total_dur))

    list_file = seg_dir / "concat_list.txt"
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in segments), encoding="utf-8")
    spliced = tmp / "spliced.wav"
    run([ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         *fmt_args, str(spliced)])
    return spliced


def splice_whole_track_stem(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int, spans, n_ch: int,
                            sample_rate: int, layout_name: str | None, stem_tool: str, cfg: Config,
                            tmp: Path, whole_inst: Path | None = None,
                            ckpt_dir: Path | None = None) -> Path:
    """Same precise seek-and-concat splicing as splice_stemmed_spans (never
    the buggy whole-file volume=0:enable='between(...)' filter) - but for
    movies with a lot of flagged spans, where paying a fresh separator
    invocation's model-load overhead per span (splice_stemmed_spans) adds up
    past a certain point: stem the WHOLE track's vocals out ONCE
    (build_instrumental_stem - a fixed cost regardless of span count) and
    slice the flagged spans out of that instead. See _predict_stem_seconds
    for the time-cost model mute_track() uses to pick between the two.

    `whole_inst`, when given, is an ALREADY-STEMMED whole-track Instrumental
    wav to splice from directly instead of stemming the track again - see
    mute_track's cached_whole_instrumental (reusing the stem already
    produced for Config.stem_retranscribe's vocals pass on a <=2ch track, via
    build_vocals_stem's `also_instrumental`)."""
    total_dur = probe_duration(ffprobe, media)
    if whole_inst is None:
        print(f"  stemming the whole track once (~{total_dur / 60:.0f} min, {n_ch}ch)...")
        whole_inst = build_instrumental_stem(ffmpeg, stem_tool, media, audio_pos, n_ch, sample_rate,
                                             tmp, cfg, layout_name, ckpt_dir=ckpt_dir)

    seg_dir = ckpt_dir if ckpt_dir is not None else tmp / "splice_segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    fmt_args = ["-ar", str(sample_rate), "-ac", str(n_ch)]
    full_orig = _decode_full_track(ffmpeg, media, audio_pos, fmt_args, seg_dir / "full_orig.wav")
    segments: list[Path] = []
    cursor = 0.0

    def extract_original(s: float, e: float) -> Path:
        out = seg_dir / f"orig_{len(segments)}.wav"
        if not (out.is_file() and out.stat().st_size > 0):
            _run_to_final([ffmpeg, "-hide_banner", "-y", "-ss", f"{s:.6f}", "-to", f"{e:.6f}",
                          "-i", str(full_orig), *fmt_args, str(out)], out)
        return out

    def extract_instrumental(s: float, e: float) -> Path:
        out = seg_dir / f"inst_{len(segments)}.wav"
        if not (out.is_file() and out.stat().st_size > 0):
            _run_to_final([ffmpeg, "-hide_banner", "-y", "-ss", f"{s:.6f}", "-to", f"{e:.6f}",
                          "-i", str(whole_inst), *fmt_args, str(out)], out)
        return out

    for s, e, hits in spans:
        if s > cursor:
            segments.append(extract_original(cursor, s))
        segments.append(extract_instrumental(s, e))
        cursor = e

    if cursor < total_dur:
        segments.append(extract_original(cursor, total_dur))

    list_file = seg_dir / "concat_list.txt"
    list_file.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in segments), encoding="utf-8")
    spliced = tmp / "spliced.wav"
    run([ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
         *fmt_args, str(spliced)])
    return spliced


def _predict_stem_seconds(n_ch: int, spans, total_dur: float) -> tuple[float, float]:
    """Predict total separator wall-clock time for the concatenated-spans approach
    (splice_stemmed_spans: n_ch invocations TOTAL, one per channel, over every pending span's
    padded clip concatenated into one file) vs. the whole-track approach
    (splice_whole_track_stem: also n_ch invocations total, but covering the whole file) using the
    STEM_STARTUP_S/STEM_RATE cost model. mute_track() picks whichever comes out lower - see that
    model's derivation above. Both options now pay the fixed per-invocation startup cost exactly
    once per channel - the old per-span version of this model (one invocation per span per
    channel) was replaced 2026-11-19 once splice_stemmed_spans stopped doing that; concatenating
    is strictly cheaper than the old per-span loop ever was for any span count above 1, so this
    model's only real remaining choice is concat vs. whole-track, by total duration processed."""
    concat_span_dur = sum(min(total_dur, e + SPLICE_CONTEXT_S) - max(0.0, s - SPLICE_CONTEXT_S)
                          for s, e, _ in spans)
    concat_s = n_ch * (STEM_STARTUP_S + STEM_RATE * concat_span_dur)
    whole_track = n_ch * (STEM_STARTUP_S + STEM_RATE * total_dur)
    return concat_s, whole_track


def mute_track(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int, spans, cfg: Config,
              chosen: dict, tmp: Path, stem_tool: str | None = None,
              cached_whole_instrumental: Path | None = None,
              ckpt_dir: Path | None = None) -> tuple[Path, bool]:
    """Never leaves dead air and never mutes a channel that doesn't need it:
    every flagged span gets vocals stemmed out of EVERY channel for just that
    short clip (ambient noise/music keeps playing, exactly like the
    stems-fill fallback always did) and gets spliced back in; everything
    else is the untouched original. See splice_stemmed_spans for why this
    replaced the old whole-file volume=0:enable=... approach entirely (center
    -channel-only muting included) - that mechanism doesn't reach true
    silence when evaluated across a long file, discovered on a real 5.1
    movie track. Returns (path, False) - the bool is a holdover
    for the report's used_center_channel_trick field, permanently False now
    that mute never does the center-only trick.

    `cached_whole_instrumental`: an already-stemmed whole-track Instrumental
    wav to splice straight from - see main()'s cached_instrumental, produced
    "for free" alongside a Config.stem_retranscribe vocals pass on a <=2ch
    track (build_vocals_stem's `also_instrumental`). When set, this always
    wins over the normal per-span-vs-whole-track cost comparison below: the
    whole-track cost is already sunk, so splicing from it is now strictly
    cheaper than either option that cost model was ever choosing between."""
    props = chosen["properties"]
    n_ch = int(props.get("audio_channels") or 2)
    sr = int(props.get("audio_sampling_frequency") or 48000)

    if cfg.mute_fill == "stems":
        if cached_whole_instrumental is not None:
            print("  fill: reusing the whole-track instrumental stem already produced for the "
                  "vocals-stem re-transcription pass (Config.stem_retranscribe) - no need to stem "
                  "the track a second time")
            spliced = splice_whole_track_stem(ffmpeg, ffprobe, media, audio_pos, spans, n_ch, sr,
                                              None, stem_tool, cfg, tmp,
                                              whole_inst=cached_whole_instrumental,
                                              ckpt_dir=ckpt_dir)
            return _encode_track_from_wav(ffmpeg, spliced, n_ch, cfg, tmp), False
        if stem_tool is not None:
            layout_name = None
            if n_ch > 2:
                raw = subprocess.run(
                    [ffprobe, "-v", "error", "-select_streams", f"a:{audio_pos}",
                     "-show_entries", "stream=channel_layout", "-of", "csv=p=0", str(media)],
                    capture_output=True, text=True, check=True).stdout.strip()
                names = CHANNEL_LAYOUTS.get(raw)
                layout_name = raw if names and len(names) == n_ch else None
            total_dur = probe_duration(ffprobe, media)
            concat_s, whole_track_s = _predict_stem_seconds(n_ch, spans, total_dur)
            if whole_track_s < concat_s:
                print(f"  fill: predicted {whole_track_s / 60:.1f} min whole-track vs "
                      f"{concat_s / 60:.1f} min concatenated-spans ({len(spans)} span(s)) - "
                      f"stemming the whole track once (mute_fill=stems, model={cfg.stem_model})")
                spliced = splice_whole_track_stem(ffmpeg, ffprobe, media, audio_pos, spans, n_ch, sr,
                                                  layout_name, stem_tool, cfg, tmp,
                                                  ckpt_dir=ckpt_dir)
            else:
                print(f"  fill: predicted {concat_s / 60:.1f} min concatenated-spans vs "
                      f"{whole_track_s / 60:.1f} min whole-track - concatenating the "
                      f"{len(spans)} flagged span(s) into one clip and stemming every channel "
                      f"once (mute_fill=stems, model={cfg.stem_model}) - ambient noise/music "
                      f"keeps playing throughout, nothing is ever fully silenced")
                spliced = splice_stemmed_spans(ffmpeg, ffprobe, media, audio_pos, spans, n_ch, sr,
                                               layout_name, stem_tool, cfg, tmp,
                                               ckpt_dir=ckpt_dir)
            return _encode_track_from_wav(ffmpeg, spliced, n_ch, cfg, tmp), False
        print(f"  [note] mute_fill=stems but no stemmer found at {STEM_VENV} - falling back to "
              f"silence (see README for one-time setup)", file=sys.stderr)

    graph = build_mute_filter(spans, audio_pos, n_ch, None, None)
    return _encode_track(ffmpeg, media, graph, n_ch, cfg, tmp), False


# ---------------------------------------------------------------------------
# stemming: separate dialogue from "everything else" (music/effects/ambience)
# via audio-separator (see STEM_VENV / locate_stem_tool). Used by
# mute_track()'s mute_fill="stems" and by --method dialog.
# ---------------------------------------------------------------------------
# Declared VRAM for gpu_lock (estimate: audio-separator UVR-MDX-NET onnx model
# + CUDA context + activations). Keep in sync with word_replace.py's value.
STEMMER_VRAM_MB = 2500
STEM_RETRY_ATTEMPTS = 3   # a movie with many flagged spans makes hundreds of these
STEM_RETRY_DELAY_S = 5.0  # calls in a row; a rare transient one shouldn't sink the whole run


def _invoke_separator(stem_tool: str, wav_in: Path, out_dir: Path, cfg: Config,
                      single_stem: str | None) -> None:
    """Run audio-separator on a (fake-)stereo wav, writing into `out_dir`.
    `single_stem` ("Instrumental"/"Vocals") asks for just that one output;
    None omits --single_stem entirely so BOTH stems get written from the
    SAME inference pass - the model estimates one and derives the other by
    subtraction internally regardless of what's asked for, so this costs no
    more GPU time than requesting a single stem. See _run_separator /
    _run_separator_pair for the two shapes callers actually want, and
    build_vocals_stem's `also_instrumental` for why getting both matters.

    Holds the shared GPU lock (../gpu_lock, if present) for the duration -
    audio-separator uses CUDA the same as anything else that might be
    sharing the GPU, and running it with no coordination can crash outright
    under contention (a real access-violation crash was hit this way), not
    just run slowly.

    Retries a few times on failure: a movie with many flagged spans calls
    this hundreds of times in a row (once per channel per span), and a rare
    transient failure deep into that sequence shouldn't sink the entire run
    (observed once as a spurious "invalid audio data" error on an input that,
    re-run by hand afterward, turned out to be completely valid). A real,
    reproducible bad input still fails after retrying."""
    if str(GPU_LOCK_DIR) not in sys.path:
        sys.path.insert(0, str(GPU_LOCK_DIR))
    try:
        import gpu_lock
    except ImportError:
        gpu_lock = None
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [stem_tool, str(wav_in), "-m", cfg.stem_model,
           "--output_dir", str(out_dir), "--output_format", "WAV"]
    if single_stem is not None:
        cmd += ["--single_stem", single_stem]
    # audio-separator's pydub backend writes its WAV output via
    # tempfile.NamedTemporaryFile() with no dir= (see pydub's
    # AudioSegment.export, taken whenever a codec is passed - which the
    # "WAV" --output_format always does), so it lands in the OS default
    # temp dir (%TEMP%/%TMP%) rather than --output_dir. On this machine
    # that's the system drive, which runs much tighter on free space than
    # the drive this scratch tree lives on - a multi-GB whole-track
    # extraction landing there intermittently exhausts it with a
    # "No space left on device" that has nothing to do with how much room
    # is actually left under out_dir. Pointing TEMP/TMP at out_dir itself
    # keeps the stemmer's temp files on the same (spacious) drive/tree as
    # everything else this job already writes, and lets the existing
    # stale-scratch-dir sweep clean them up same as any other leftover.
    env = dict(os.environ, TEMP=str(out_dir), TMP=str(out_dir))
    for attempt in range(1, STEM_RETRY_ATTEMPTS + 1):
        try:
            job = f"{_CURRENT_JOB} - " if _CURRENT_JOB else ""
            gpu_ctx = (gpu_lock.hold("Profanity_Filter", f"stemming {job}{wav_in.name}",
                                     vram_mb=STEMMER_VRAM_MB)
                      if gpu_lock else contextlib.nullcontext())
            with gpu_ctx:
                run(cmd, env=env)
            return
        except subprocess.CalledProcessError:
            if attempt == STEM_RETRY_ATTEMPTS:
                raise
            print(f"  [warn] stemmer failed on {wav_in.name} (attempt {attempt}/"
                  f"{STEM_RETRY_ATTEMPTS}) - retrying in {STEM_RETRY_DELAY_S:.0f}s",
                  file=sys.stderr)
            time.sleep(STEM_RETRY_DELAY_S)


def _find_stem_output(out_dir: Path, stem: str, cfg: Config) -> Path:
    matches = sorted(out_dir.glob(f"*{stem}*.wav"))
    if not matches:
        raise SystemExit(f"[error] stemmer produced no {stem} output in {out_dir} - "
                         f"check that model {cfg.stem_model!r} labels its stems Vocals/Instrumental")
    return matches[0]


def _run_separator(stem_tool: str, wav_in: Path, out_dir: Path, cfg: Config,
                   stem: str = "Instrumental") -> Path:
    """Run the stemmer on a (fake-)stereo wav, asking for only the named
    `stem` ("Instrumental" for mute_fill/dialog removal, "Vocals" for
    build_vocals_stem's re-transcription use), and return its output path."""
    _invoke_separator(stem_tool, wav_in, out_dir, cfg, single_stem=stem)
    return _find_stem_output(out_dir, stem, cfg)


def _run_separator_pair(stem_tool: str, wav_in: Path, out_dir: Path, cfg: Config) -> tuple[Path, Path]:
    """Like _run_separator, but returns BOTH the Vocals and Instrumental
    stems from a single invocation - see _invoke_separator's docstring for
    why that's not twice the GPU cost of asking for one. Used when a caller
    needs both from the same source audio (build_vocals_stem's
    `also_instrumental`) instead of paying for two separate separator runs."""
    _invoke_separator(stem_tool, wav_in, out_dir, cfg, single_stem=None)
    return _find_stem_output(out_dir, "Vocals", cfg), _find_stem_output(out_dir, "Instrumental", cfg)


def _mono_to_fake_stereo(ffmpeg: str, mono_wav: Path, out_wav: Path) -> None:
    """Duplicate a mono channel to L=R - most separator models are trained on
    stereo and refuse (or do badly on) a true mono input."""
    run([ffmpeg, "-hide_banner", "-y", "-i", str(mono_wav),
         "-af", "pan=stereo|c0=c0|c1=c0", str(out_wav)])


def _stereo_instrumental_to_mono(ffmpeg: str, stereo_wav: Path, out_wav: Path) -> None:
    """Fold a fake-stereo separator output back down to the single real
    channel it came from."""
    run([ffmpeg, "-hide_banner", "-y", "-i", str(stereo_wav),
         "-af", "pan=mono|c0=0.5*c0+0.5*c1", str(out_wav)])


def build_instrumental_stem(ffmpeg: str, stem_tool: str, media: Path, audio_pos: int, n_ch: int,
                            sample_rate: int, tmp: Path, cfg: Config,
                            layout_name: str | None, ckpt_dir: Path | None = None) -> Path:
    """A wav with the SAME channel count as the source audio track, holding
    only its non-dialogue content ("everything else" - music/effects/room
    tone) with the dialogue stemmed out.

    <=2 channels: the track goes through the separator as-is (mono is faked
    up to stereo first, then folded back down - see above).

    >2 channels: the separator model only knows stereo, so there's no single
    call that preserves a 5.1/7.1 layout. Instead each channel is split out,
    faked up to stereo, stemmed, and folded back to mono ON ITS OWN - then all
    of them are rejoined into one file with the original layout. Slower (one
    separator pass per channel) but it's the only way to keep the channel
    count the caller asked for.

    `ckpt_dir`, when given (splice_whole_track_stem's own ckpt_dir - the same
    one splice_stemmed_spans checkpoints into, see _mute_checkpoint_dir),
    makes each channel's separator pass individually resumable: this is the
    single most expensive GPU step on the whole-track path (one full-length
    separator invocation per channel, picked by _predict_stem_seconds()
    specifically because per-channel beats per-span on a heavily-flagged
    file) - losing it whole to a kill was the main gap left after the
    per-span checkpoint work (2026-11-19)."""
    work_dir = ckpt_dir if ckpt_dir is not None else tmp
    if n_ch <= 2:
        final = work_dir / "instrumental.wav"
        if final.is_file() and final.stat().st_size > 0:
            return final
        src_wav = work_dir / "stem_src.wav"
        run([ffmpeg, "-hide_banner", "-y", "-i", str(media),
             "-map", f"0:a:{audio_pos}", str(src_wav)])
        if n_ch == 1:
            fake = work_dir / "stem_src_stereo.wav"
            _mono_to_fake_stereo(ffmpeg, src_wav, fake)
            inst = _run_separator(stem_tool, fake, work_dir / "stem_out", cfg)
            # .part goes before the suffix (foo.part.wav) - ffmpeg infers its output muxer from
            # the trailing extension with no -f given, so foo.wav.part fails outright. See
            # _run_to_final's docstring for the same fix/story, found the same day.
            part = final.with_name(final.stem + ".part" + final.suffix)
            _stereo_instrumental_to_mono(ffmpeg, inst, part)
            os.replace(part, final)
            return final
        inst = _run_separator(stem_tool, src_wav, work_dir / "stem_out", cfg)
        os.replace(inst, final)
        return final

    ch_dir = work_dir / "stem_channels"
    ch_dir.mkdir(exist_ok=True)
    inst_paths = []
    resumed_channels = 0
    for i in range(n_ch):
        mono_inst = ch_dir / f"ch{i}_inst.wav"
        if mono_inst.is_file() and mono_inst.stat().st_size > 0:
            inst_paths.append(mono_inst)
            resumed_channels += 1
            continue
        mono = ch_dir / f"ch{i}.wav"
        run([ffmpeg, "-hide_banner", "-y", "-i", str(media),
             "-map", f"0:a:{audio_pos}", "-af", f"pan=mono|c0=c{i}", str(mono)])
        fake = ch_dir / f"ch{i}_stereo.wav"
        _mono_to_fake_stereo(ffmpeg, mono, fake)
        inst = _run_separator(stem_tool, fake, ch_dir / f"out{i}", cfg)
        part = mono_inst.with_name(mono_inst.stem + ".part" + mono_inst.suffix)
        _stereo_instrumental_to_mono(ffmpeg, inst, part)
        os.replace(part, mono_inst)
        inst_paths.append(mono_inst)

    if ckpt_dir is not None and resumed_channels:
        print(f"  resume: reused {resumed_channels}/{n_ch} already-stemmed channel(s) from a "
              f"previous interrupted attempt ({ch_dir.name})")

    layout = layout_name if layout_name in CHANNEL_LAYOUTS else f"{n_ch}c"
    merged = work_dir / "instrumental.wav"
    if not (merged.is_file() and merged.stat().st_size > 0):
        inputs = [a for p in inst_paths for a in ("-i", str(p))]
        pads = "".join(f"[{i}:a]" for i in range(n_ch))
        graph = f"{pads}join=inputs={n_ch}:channel_layout={layout}[out]"
        run([ffmpeg, "-hide_banner", "-y", *inputs,
             "-filter_complex", graph, "-map", "[out]", "-ar", str(sample_rate), str(merged)])
    return merged


def build_vocals_stem(ffmpeg: str, stem_tool: str, media: Path, audio_pos: int, tmp: Path,
                      cfg: Config, also_instrumental: bool = False) -> tuple[Path, Path | None]:
    """A vocals-only wav of the chosen audio track, for feeding a SECOND
    transcription pass (see Config.stem_retranscribe) - not for final output
    on its own; that's normally build_instrumental_stem/mute_track's job.
    Channel count doesn't matter for the vocals half (transcription
    downmixes to mono 16kHz internally regardless), so this always downmixes
    straight to plain stereo before stemming - one separator call, not one
    per channel.

    `also_instrumental=True` gets the whole-track Instrumental stem back too
    (second element), from the very SAME separator invocation - no extra GPU
    cost, see _run_separator_pair. Only pass this when the source track
    itself has <=2 channels: that's the only case where this stereo downmix
    IS exactly what mute_track's own whole-track stemming
    (build_instrumental_stem) would otherwise separately produce, so a file
    that already had to pay for vocal isolation to get a transcript (no
    subtitle safety net at all) can reuse this SAME pass for muting too
    instead of stemming the whole track twice - see main()'s
    cached_instrumental / mute_track's cached_whole_instrumental. For a >2ch
    track, a stereo downmix can't stand in for a real per-channel surround
    stem, so leave this False and mute_track will stem it separately as
    before.

    Measured (voice_to_text/AGENTS.md, "Reducing the Whisper miss rate") to
    recover real dialogue that Whisper never decodes at all from the original
    mixed track - masked by music/effects loud enough to fail VAD - which is
    exactly the class of miss worth paying for specifically when a file has
    no subtitle safety net left at all (Config.stem_retranscribe's only
    trigger)."""
    src_wav = tmp / "vocals_src.wav"
    run([ffmpeg, "-hide_banner", "-y", "-i", str(media),
         "-map", f"0:a:{audio_pos}", "-ac", "2", str(src_wav)])
    out_dir = tmp / "vocals_out"
    if also_instrumental:
        return _run_separator_pair(stem_tool, src_wav, out_dir, cfg)
    return _run_separator(stem_tool, src_wav, out_dir, cfg, stem="Vocals"), None


def ensure_vocals_transcript(media: Path, vocals_wav: Path, tmp: Path, cfg: Config) -> Path:
    """Transcribe `vocals_wav` (see build_vocals_stem) into its own sibling
    "<name>.vocals.json" - cached like the PGS/VobSub OCR outputs, so a rerun
    on the same file doesn't re-stem/re-transcribe unless --retranscribe.
    Mirrors ensure_transcript() but writes to a different name (never
    overwrites the primary "<name>.json") and via a staged copy, since
    Voice_to_Text names its output after ITS input's stem, not the original
    media's."""
    js = media.with_name(f"{media.stem}.vocals.json")
    diarize = cfg.transcript_diarize
    if js.is_file() and not cfg.retranscribe:
        if _transcript_is_aligned(js) and (not diarize or _transcript_has_speakers(js)):
            print(f"  transcript (vocals stem): {js.name} (reusing)")
            return js
        print(f"  [warn] {js.name} exists but isn't a forced-aligned transcript, or lacks the "
              f"diarized speaker labels this run requires - "
              f"re-transcribing the vocals stem instead of reusing it", file=sys.stderr)
    py = VOICE_TO_TEXT / ".venv" / "Scripts" / "python.exe"
    script = VOICE_TO_TEXT / "transcribe.py"
    if not py.is_file() or not script.is_file():
        raise SystemExit(f"[error] no '{js.name}' next to the input and "
                         f"Voice_to_Text not found at {VOICE_TO_TEXT}")
    staged = tmp / f"{media.stem}.wav"
    shutil.copy2(vocals_wav, staged)
    print(f"  transcript (vocals stem): running Voice_to_Text on the isolated vocal track...")
    cmd = [str(py), "-X", "utf8", str(script), str(staged),
          "--formats", "json", "--diarize" if diarize else "--no-diarize",
          "--output-dir", str(tmp)]
    if diarize:
        if cfg.replace_num_speakers is not None:
            cmd += ["--num-speakers", str(cfg.replace_num_speakers)]
        if cfg.replace_min_speakers is not None:
            cmd += ["--min-speakers", str(cfg.replace_min_speakers)]
        if cfg.replace_max_speakers is not None:
            cmd += ["--max-speakers", str(cfg.replace_max_speakers)]
    run(cmd, cwd=str(VOICE_TO_TEXT))
    produced = tmp / f"{media.stem}.json"
    if not produced.is_file():
        raise SystemExit("[error] vocals-stem transcription produced no .json")
    shutil.copy2(produced, js)
    return js


def scan_vocals_transcript(js: Path, matchers: dict) -> list[dict]:
    """Same wordlist scan ensure_transcript's own .json gets (flag_language.
    scan_file), tagged "vocals-stem" so callers can tell these hits apart
    from the primary transcript's own - see _dedupe_vocals_hits()."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import flag_language
    hits, _fmt = flag_language.scan_file(js, matchers)
    for h in hits:
        h["source"] = "vocals-stem"
    return hits


# subtitle codec IDs (mkvmerge's -J naming) that carry exact per-cue start/end
# timing as text - vs. image-based formats (PGS/VobSub) that only give a
# presentation start per cue, so an end has to be estimated (see _pgs_cue_starts).
_TEXT_SUB_CODECS = {"S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA", "S_TEXT/USF"}
_IMAGE_SUB_CODECS = {"S_HDMV/PGS", "S_VOBSUB"}


def _pick_dialogue_subs_track(tracks: list) -> dict | None:
    """The best subtitle track in `tracks` for deriving dialogue timing (see
    subtitle_dialogue_spans) - a text track over an image-based one (exact
    cue end times vs. an estimate), the default/English one when there's a
    choice. None if the file has no subtitle track at all."""
    subs = [t for t in tracks if t["type"] == "subtitles"]
    if not subs:
        return None

    def rank(t: dict) -> tuple[int, int, int]:
        p = t["properties"]
        is_text = (p.get("codec_id") or "").upper() in _TEXT_SUB_CODECS
        is_default = bool(p.get("default_track"))
        is_eng = (p.get("language") or "").lower() in ("eng", "en")
        return (0 if is_text else 1, 0 if is_default else 1, 0 if is_eng else 1)

    return sorted(subs, key=rank)[0]


def _pgs_cue_starts(ffprobe: str, sup_path: Path) -> list[float]:
    """Distinct subtitle-presentation start times (s) in a PGS/VobSub .sup -
    each on-screen cue shows up as several packets sharing one PTS (its
    separate PCS/WDS/PDS/ODS segments), so this only needs the packet
    timestamps, not their (image) content."""
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "s", "-show_entries", "packet=pts_time",
         "-of", "csv=p=0", str(sup_path)],
        capture_output=True, text=True, check=True).stdout
    return sorted(set(round(float(x), 3) for x in out.split() if x.strip()))


def subtitle_dialogue_spans(mkvextract: str, ffprobe: str, media: Path, track: dict, tmp: Path,
                            merge_gap: float = 1.5, max_cue_dur: float = 4.0) -> list[tuple]:
    """[(start, end, None), ...] for every dialogue moment in subtitle
    `track` of `media`, nearby cues merged into one span (gap <= `merge_gap`)
    - used by _whisperx_check.py to pick real dialogue windows to validate
    an explicit --center-mute run against (clean.py itself no longer uses
    this for any automatic center-channel decision - see
    dialog_remove_track). A text track (SRT/ASS/...) gives exact cue end
    times via flag_language.parse_srt; an image-based one (PGS/VobSub) only
    carries a presentation start per cue, so its end is estimated as either
    `max_cue_dur` later or the next cue's start, whichever comes first. Can
    run into the hundreds of spans for a full episode."""
    codec = (track["properties"].get("codec_id") or "").upper()
    if codec in _TEXT_SUB_CODECS:
        srt_path = tmp / "dialogue_subs.srt"
        run([mkvextract, "tracks", str(media), f"{track['id']}:{srt_path}"])
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import flag_language  # lives in this folder
        starts_ends = [(u.start, u.end) for u in flag_language.parse_srt(srt_path)
                       if u.start is not None and u.end is not None]
    else:
        sup_path = tmp / "dialogue_subs.sup"
        run([mkvextract, "tracks", str(media), f"{track['id']}:{sup_path}"])
        starts = _pgs_cue_starts(ffprobe, sup_path)
        starts_ends = []
        for i, s in enumerate(starts):
            nxt = starts[i + 1] if i + 1 < len(starts) else s + max_cue_dur
            e = min(s + max_cue_dur, nxt)
            if e > s:
                starts_ends.append((s, e))

    starts_ends.sort()
    merged: list[list[float]] = []
    for s, e in starts_ends:
        if merged and s - merged[-1][1] <= merge_gap:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e, None) for s, e in merged]


def dialog_remove_track(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int,
                        cfg: Config, chosen: dict, tmp: Path,
                        stem_tool: str | None) -> tuple[Path, bool]:
    """--method dialog: strip ALL dialogue from the track (not just flagged
    words). Returns (clean_audio_path, used_center_trick).

    Always stems dialogue out of every channel (build_instrumental_stem) -
    same "always-stem" default as mute_track() - UNLESS the caller
    explicitly asks for center-channel-only muting via cfg.center_mute
    (--center-mute), the same opt-in-only posture as --method bleep. There
    is no automatic center-channel dominance detection anymore: it worked
    for a source where dialogue is ~100% center-isolated (a nature
    documentary's narration), but broke on a real film mix (The Emperor's
    New Groove) where dialogue is only SOMETIMES center-isolated - songs,
    panned lines, and effects sharing the channel - and a single aggregate
    test across the whole file can't represent that; see AGENTS.md's
    "Center-channel-only removal" section for the history.

    When cfg.center_mute is set: the chosen track needs >2 channels and a
    recognised channel_layout (CHANNEL_LAYOUTS) with an FC (center)
    position, or this fails loudly (SystemExit) rather than silently
    falling back to stemming - asking explicitly means the caller is
    trusted to already know the source qualifies, so a silent fallback
    would hide a real mistake instead of surfacing it."""
    props = chosen["properties"]
    n_ch = int(props.get("audio_channels") or 2)
    sr = int(props.get("audio_sampling_frequency") or 48000)

    center_idx = layout_name = None
    if cfg.center_mute:
        if n_ch <= 2:
            raise SystemExit(
                f"[error] --center-mute requested but the chosen track has only {n_ch} channel(s) "
                f"- no center channel is possible")
        raw = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", f"a:{audio_pos}",
             "-show_entries", "stream=channel_layout", "-of", "csv=p=0", str(media)],
            capture_output=True, text=True, check=True).stdout.strip()
        names = CHANNEL_LAYOUTS.get(raw)
        if not (names and len(names) == n_ch and "FC" in names):
            raise SystemExit(
                f"[error] --center-mute requested but the track's channel layout "
                f"({raw or 'unknown'}) has no recognised center (FC) channel")
        center_idx = names.index("FC")
        layout_name = raw
        print(f"  channels: {layout_name}, center=FC(#{center_idx}) - muting center channel only "
              f"for the whole file (explicitly requested, no dominance check)")

    if center_idx is not None:
        duration = probe_duration(ffprobe, media)
        whole_span = [(0.0, duration, None)]
        graph = build_mute_filter(whole_span, audio_pos, n_ch, center_idx, layout_name)
        return _encode_track(ffmpeg, media, graph, n_ch, cfg, tmp), True

    if stem_tool is None:
        raise SystemExit(
            f"[error] --method dialog needs the stemmer for this source but none was found at "
            f"{STEM_VENV} - see README for one-time setup (or pass --center-mute if this source "
            f"has a known-clean center channel)")
    inst_wav = build_instrumental_stem(ffmpeg, stem_tool, media, audio_pos, n_ch, sr, tmp, cfg,
                                       layout_name)
    bitrate = cfg.clean_bitrate if n_ch <= 2 else cfg.clean_bitrate_surround
    codec_args = {
        "flac": ["-c:a", "flac", "-compression_level", "5"],
        "ac3": ["-c:a", "ac3", "-b:a", bitrate],
        "eac3": ["-c:a", "eac3", "-b:a", bitrate],
        "aac": ["-c:a", "aac", "-b:a", bitrate],
    }[cfg.clean_codec]
    out = tmp / f"clean{CODEC_EXT[cfg.clean_codec]}"
    run([ffmpeg, "-hide_banner", "-y", "-i", str(inst_wav), *codec_args, str(out)])
    return out, False


def build_cut_filter(spans, audio_pos: int) -> str:
    """Splice the flagged spans out entirely and close the resulting gaps -
    the standard ffmpeg aselect+asetpts idiom."""
    expr = _span_expr(spans)
    return f"[0:a:{audio_pos}]aselect='not({expr})',asetpts=N/SR/TB[out]"


def remap_time(t: float, spans) -> float:
    """Where original timestamp `t` lands on the post-cut timeline: shifted
    left by the total duration of every cut span before it. A `t` that falls
    inside a cut span collapses to that span's (already-remapped) start,
    matching where aselect+asetpts actually puts the surrounding audio."""
    cut = sum(max(0.0, min(t, e) - s) for s, e, _ in spans)
    return max(0.0, t - cut)


def build_remapped_chapters(chapters: list[dict], spans) -> tuple[str | None, int]:
    """FFMETADATA1 text with every chapter's start/end shifted onto the
    post-cut timeline. A chapter entirely swallowed by cut span(s) - its
    remapped start >= end - is dropped. Returns (text_or_None, kept_count)."""
    lines = [";FFMETADATA1", ""]
    kept = 0
    for i, ch in enumerate(chapters):
        start = remap_time(float(ch["start_time"]), spans)
        end = remap_time(float(ch["end_time"]), spans)
        if end <= start:
            continue
        title = (ch.get("tags") or {}).get("title") or f"Chapter {i + 1}"
        lines += ["[CHAPTER]", "TIMEBASE=1/1000",
                  f"START={round(start * 1000)}", f"END={round(end * 1000)}",
                  f"title={title}", ""]
        kept += 1
    return ("\n".join(lines) if kept else None), kept


def cut_track(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int, spans, cfg: Config,
             tmp: Path) -> tuple[Path, str]:
    """Cut the flagged spans out of the audio. Returns (file, output extension)
    - the output keeps the source file's own container/extension, re-encoded
    with a matching codec (cutting requires a decode, so a bit-exact stream
    copy isn't possible)."""
    streams = probe_streams(ffprobe, media)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    src = audio_streams[audio_pos] if audio_pos < len(audio_streams) else {}
    encoder, lossless = CUT_CODEC_MAP.get(src.get("codec_name", ""), CUT_FALLBACK_CODEC)
    if src.get("codec_name") not in CUT_CODEC_MAP:
        print(f"  [note] unrecognised source codec {src.get('codec_name')!r} - "
              f"cutting to mp3 instead of matching it")

    graph = build_cut_filter(spans, audio_pos)
    (tmp / "filter.txt").write_text(graph, encoding="utf-8")

    # chapters: remap every mark onto the post-cut timeline rather than drop
    # them - cutting shifts every timestamp after the first cut, so they'd
    # otherwise silently go out of sync with the (now shorter) audio.
    chapters = run_json([ffprobe, "-v", "error", "-show_chapters", "-of", "json",
                         str(media)]).get("chapters", [])
    extra_inputs: list[str] = []
    chapter_args = ["-map_chapters", "-1"]
    if chapters:
        meta_text, kept = build_remapped_chapters(chapters, spans)
        if meta_text:
            meta_path = tmp / "chapters.ffmeta"
            meta_path.write_text(meta_text, encoding="utf-8")
            extra_inputs = ["-i", str(meta_path)]
            chapter_args = ["-map_chapters", "1"]
            dropped = len(chapters) - kept
            note = f" ({dropped} dropped - entirely inside a cut span)" if dropped else ""
            print(f"  chapters: remapped {kept}/{len(chapters)} through the cut{note}")
        else:
            print(f"  chapters: all {len(chapters)} chapter(s) were entirely inside cut "
                  f"spans - none carried over")

    ext = media.suffix if src.get("codec_name") in CUT_CODEC_MAP else ".mp3"
    codec_args = ["-c:a", encoder] if lossless else ["-c:a", encoder, "-b:a", cfg.cut_bitrate]
    out = tmp / f"cut{ext}"
    run([ffmpeg, "-hide_banner", "-y", "-i", str(media), *extra_inputs,
         "-filter_complex", graph, "-map", "[out]",
         "-map_metadata", "0", *chapter_args, *codec_args, str(out)])
    return out, ext


# ---------------------------------------------------------------------------
# "cut" on an mp3 source: genuinely lossless splice
# ---------------------------------------------------------------------------
# MP3 is one of the few codecs where cutting doesn't have to mean decoding:
# every KEPT region can be a plain stream copy (bit-identical to the source,
# snapped to the nearest frame boundary) and only the flagged spans actually
# disappear - nothing is ever decoded or re-encoded. cut_track() above still
# exists as the general fallback for every other codec (AAC/Opus/etc. don't
# splice cleanly - inter-frame prediction/priming makes a naive concat click
# or glitch at the seams - so they go through the old decode+re-encode path).
def probe_duration(ffprobe: str, media: Path) -> float:
    d = run_json([ffprobe, "-v", "error", "-show_format", "-of", "json", str(media)])
    return float(d["format"]["duration"])


def build_keep_regions(spans, duration: float, min_len: float = 0.05) -> list[tuple[float, float]]:
    """The complement of the flagged spans within [0, duration] - the audio
    that survives. A sliver shorter than `min_len` (back-to-back cuts, or a
    cut flush against either end of the file) is dropped rather than kept as
    a near-zero-length segment."""
    regions: list[tuple[float, float]] = []
    cursor = 0.0
    for s, e, _ in spans:
        s, e = max(0.0, s), min(duration, e)
        if s > cursor + min_len:
            regions.append((cursor, s))
        cursor = max(cursor, e)
    if duration - cursor > min_len:
        regions.append((cursor, duration))
    return regions


def mp3_splice_cut(ffmpeg: str, ffprobe: str, media: Path, audio_pos: int,
                   spans, tmp: Path) -> tuple[Path, float, float]:
    """Remove `spans` from an mp3 with no re-encoding at all. Returns
    (spliced_file, source_duration, new_duration).

    Each kept region is extracted with `-c copy` (output-side -ss/-to, which
    for a stream copy just picks the first/last whole MP3 frame in range -
    exact even on a VBR source, unlike input-side seeking which trusts a
    possibly-stale Xing TOC). The regions are then joined with ffmpeg's
    concat demuxer, still `-c copy` - MP3 frames are independently decodable,
    so a frame-aligned concat plays back seamlessly.

    Known imperfection: the source's Xing/LAME VBR header (a fake first
    frame carrying the original total frame/byte count for fast duration
    display and gapless-playback trimming) is dropped rather than
    regenerated - regenerating it correctly requires re-encoding, which
    would defeat the point. Every player this was tested with falls back to
    scanning frame headers - ffprobe's own reported duration on the spliced
    file matches the sum of the kept regions exactly - but a strict/old
    player that trusts a Xing TOC without a sanity check could show a wrong
    duration or seek slightly off. Gapless-playback padding metadata (LAME's
    encoder delay/padding) is also lost for the same reason.
    """
    duration = probe_duration(ffprobe, media)
    regions = build_keep_regions(spans, duration)
    if not regions:
        raise SystemExit("[error] every second of the file is flagged - nothing would remain")

    seg_paths = []
    for i, (s, e) in enumerate(regions):
        seg = tmp / f"keep_{i:04d}.mp3"
        run([ffmpeg, "-hide_banner", "-y", "-i", str(media), "-map", f"0:a:{audio_pos}",
             "-ss", f"{s:.3f}", "-to", f"{e:.3f}", "-c:a", "copy", "-map_metadata", "-1", str(seg)])
        seg_paths.append(seg)

    list_path = tmp / "concat_list.txt"
    list_path.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in seg_paths) + "\n", encoding="utf-8")
    spliced = tmp / "spliced.mp3"
    run([ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
         "-c", "copy", "-map_metadata", "-1", str(spliced)])

    new_duration = probe_duration(ffprobe, spliced)
    return spliced, duration, new_duration


def preserve_id3_tags(source: Path, dest: Path, spans=None) -> dict:
    """Copy every ID3v2 frame from `source` onto `dest` byte-for-byte via
    mutagen - title/artist/album/track/genre/comment, cover art (APIC),
    nonstandard frames (Audible rips carry WOAS/UFID/NARRATEDBY, etc.), the
    lot. ffmpeg's -map_metadata only round-trips the text frames it
    recognises and drops attached pictures entirely, which is exactly the
    "careful not to lose metadata" failure mode this avoids.

    If `spans` (the removed audio spans) is given and the source has ID3v2
    chapter frames (CHAP/CTOC - rare for a book already split one-file-per-
    chapter, but common for a single-file audiobook), each CHAP's start/end
    is remapped onto the post-cut timeline with the same remap_time() used
    for ffprobe chapters elsewhere in this file; a chapter entirely swallowed
    by a cut span is dropped. Byte offsets in remapped CHAP frames (an
    optional, rarely-used alternative to time offsets) are set to the ID3
    "not used" sentinel (0xFFFFFFFF) since splicing invalidates them."""
    try:
        from mutagen.id3 import ID3, CHAP
    except ImportError:
        return {"copied": False, "reason": "mutagen not installed"}

    try:
        src_id3 = ID3(source)
    except Exception as exc:
        return {"copied": False, "reason": f"source has no readable ID3 tag ({exc!r})"}

    n_chapters = 0
    if spans:
        for key in list(src_id3.keys()):
            frame = src_id3[key]
            if not isinstance(frame, CHAP):
                continue
            new_start = round(remap_time(frame.start_time / 1000.0, spans) * 1000)
            new_end = round(remap_time(frame.end_time / 1000.0, spans) * 1000)
            if new_end <= new_start:
                del src_id3[key]
                continue
            frame.start_time, frame.end_time = new_start, new_end
            frame.start_offset = frame.end_offset = 0xFFFFFFFF
            n_chapters += 1

    src_id3.save(dest, v2_version=3)
    return {"copied": True, "frames": len(src_id3.keys()), "chapters_remapped": n_chapters}


_SRT_TIME = re.compile(r"(\d{1,3}):([0-5]?\d):([0-5]?\d)[,.](\d{1,3})")


def _srt_sec(m) -> float:
    h, mm, ss, ms = m
    return int(h) * 3600 + int(mm) * 60 + int(ss) + int(ms.ljust(3, "0")) / 1000.0


def censor_srt(text: str, spans, matchers: dict, mask: str, pad: float):
    """Replace matcher hits with `mask` in every cue that overlaps a bleep
    span. mask="" (used for method="mute" - see main()) deletes the flagged
    word entirely rather than visibly marking where it was, matching audio
    that's been stemmed/silenced rather than replaced with an audible tone -
    the leftover double space/edge space from the deletion is collapsed."""
    ivals = [(s - pad, e + pad) for s, e, _ in spans]
    blocks = re.split(r"\r?\n\r?\n", text.lstrip("﻿").strip())
    out, cues_hit, words = [], 0, 0
    for block in blocks:
        lines = [ln.rstrip("\r") for ln in block.split("\n")]
        ti = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        times = _SRT_TIME.findall(lines[ti]) if ti is not None else []
        if ti is None or len(times) < 2:
            out.append(block)
            continue
        cs, ce = _srt_sec(times[0]), _srt_sec(times[1])
        if not any(cs < ie and lo < ce for lo, ie in ivals):
            out.append(block)
            continue
        body = lines[ti + 1:]
        new_body = []
        for ln in body:
            for rx in matchers.values():
                if rx is not None:
                    ln, n = rx.subn(mask, ln)
                    words += n
            if mask == "":
                ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
            new_body.append(ln)
        if new_body != body:
            cues_hit += 1
        out.append("\n".join(lines[:ti + 1] + new_body))
    return "\n\n".join(out) + "\n", cues_hit, words


def remux(mkvmerge: str, media: Path, tracks: list, cfg: Config, out_mkv: Path,
          clean_audio: Path, chosen_audio: dict,
          clean_srt: Path | None, chosen_subs: dict | None,
          audio_suffix: str | None = None, audio_default: bool = True,
          exclude_audio_ids=(), exclude_subs_ids=(),
          extra_srt: tuple[Path, dict] | None = None,
          place_before_source: bool = False) -> None:
    """`tracks` must already have any stale own-output track (see
    is_own_output_track) filtered OUT - it drives both the default-flag
    loop below and --track-order, so a stale track left in would still get
    an order/flag entry for a track this call is about to drop entirely.
    `exclude_audio_ids`/`exclude_subs_ids` (from main()'s `tracks_all`,
    where those ids still exist) are what actually drop them from `media`'s
    import via mkvmerge's `!id,id` negation syntax - a rerun's fresh
    (Cleaned)/(Wordless) track REPLACES the stale one instead of piling up
    alongside it.

    `extra_srt` is an extra, always-non-default subtitle track added as-is
    (no censoring) alongside `clean_srt`/`chosen_subs` - `(path, {"language":
    ..., "track_name": ...})`. Used only for a resynced external source -
    OpenSubtitles or a sidecar file (see resync_external_srt): unlike every
    other subtitle source in main() (an embedded/OCR'd track whose original
    already passes through the container untouched), neither of those exists
    as a track in the source file at all, so their "original" (uncensored,
    resynced) counterpart has to be muxed in as a new track too, not just
    its "(Cleaned)" one.

    `place_before_source`, when `audio_default` is False, puts the new track
    immediately before `chosen_audio`'s own position in the track order
    instead of the pre-existing "(Secondary Audio)" no-narration-variant's
    fixed second-slot placement below - see main()'s call site: set when
    `chosen_audio` ISN'T the file's primary/default source track (a
    commentary or descriptive-audio clean, say), so the new track lands
    logically next to the thing it was cleaned FROM rather than at the front
    of the whole audio stack (misleadingly presenting it as if it were the
    primary audio) or wherever the no-narration-variant's own placement rule
    would otherwise put it."""
    suffix = cfg.track_name_suffix if audio_suffix is None else audio_suffix
    a_lang = chosen_audio["properties"].get("language") or "und"
    a_name = clean_label(chosen_audio, suffix)

    # If the file already carries a "(No Narration)"/"(Wordless)" alt track
    # and this call isn't itself adding another one (i.e. this is a normal
    # profanity-cleaning run landing on a file the no-narration batch already
    # touched), its CURRENT disposition decides where the new cleaned track
    # lands - never chosen as the cleaning source either way (see
    # is_no_narration_track/choose_audio):
    #   - already the default (container) track -> stays default/first; the
    #     new cleaned track is added right after it as a non-default alt.
    #   - not the default (some other track, usually the original mix, is)
    #     -> the new cleaned track BECOMES the default/first audio track
    #     instead, with the no-narration track staying right after it -
    #     "cleaned, no narration, original, others".
    existing_no_narr = [t for t in tracks if t["type"] == "audio" and is_no_narration_track(t)]
    adding_no_narration_track = any(m in suffix.lower() for m in NO_NARRATION_NAME_MARKERS)
    no_narr_is_default = bool(existing_no_narr and existing_no_narr[0]["properties"].get("default_track"))
    keep_no_narration_primary = bool(
        audio_default and existing_no_narr and not adding_no_narration_track and no_narr_is_default)
    no_narr_becomes_second = bool(
        audio_default and existing_no_narr and not adding_no_narration_track and not no_narr_is_default)
    if keep_no_narration_primary:
        print(f'  [note] existing No Narration/Wordless track (id {existing_no_narr[0]["id"]}) '
              f'kept primary - new "{a_name}" track added as alt, not default')
        audio_default = False
    elif no_narr_becomes_second:
        print(f'  [note] existing No Narration/Wordless track (id {existing_no_narr[0]["id"]}) '
              f'was not the container default - new "{a_name}" track becomes the new default, '
              f'No Narration moved to second')

    args = [mkvmerge, "-o", str(out_mkv)]
    if audio_default:                                   # clear default on the track(s) it replaces
        for t in tracks:
            if t["type"] == "audio":
                args += ["--default-track-flag", f"{t['id']}:0"]
    # Always explicitly set every passthrough subtitle track's default flag
    # rather than leaving it for mkvmerge to guess - some containers (e.g.
    # MP4) don't carry default-track info the same way Matroska does, and
    # letting mkvmerge infer it here has been observed to mark EVERY
    # subtitle track as default. If we're adding a new cleaned subtitle
    # track it becomes the sole default; otherwise each original track keeps
    # exactly the default state it already had.
    for t in tracks:
        if t["type"] == "subtitles":
            keep = 0 if clean_srt else (1 if t["properties"].get("default_track") else 0)
            args += ["--default-track-flag", f"{t['id']}:{keep}"]
    if exclude_audio_ids:
        args += ["--audio-tracks", "!" + ",".join(str(i) for i in exclude_audio_ids)]
    if exclude_subs_ids:
        args += ["--subtitle-tracks", "!" + ",".join(str(i) for i in exclude_subs_ids)]
    args += [str(media)]

    # Every new file appended to `args` below becomes the next mkvmerge input
    # index after `media` (input 0) - tracked explicitly rather than
    # hard-coded (1, 2, ...) since extra_srt makes the new-input count
    # variable now.
    next_input = 1

    args += ["--language", f"0:{a_lang}", "--track-name", f"0:{a_name}",
             "--default-track-flag", f"0:{1 if audio_default else 0}",
             "--sync", f"0:{cfg.sync_ms}", str(clean_audio)]
    audio_ref = f"{next_input}:0"
    next_input += 1
    print(f'  new audio track: "{a_name}"  [{a_lang}]  {"default" if audio_default else "alt (non-default)"}')

    subs_ref = None
    if clean_srt and chosen_subs is not None:
        s_lang = chosen_subs["properties"].get("language") or "und"
        s_name = clean_label(chosen_subs, cfg.track_name_suffix)
        args += ["--language", f"0:{s_lang}", "--track-name", f"0:{s_name}",
                 "--default-track-flag", "0:1", str(clean_srt)]
        subs_ref = f"{next_input}:0"
        next_input += 1
        print(f'  new subtitle track: "{s_name}"  [{s_lang}]  default')

    extra_subs_ref = None
    if extra_srt is not None:
        e_path, e_meta = extra_srt
        e_lang = e_meta.get("language") or "und"
        e_name = e_meta.get("track_name") or "extra"
        args += ["--language", f"0:{e_lang}", "--track-name", f"0:{e_name}",
                 "--default-track-flag", "0:0", str(e_path)]
        extra_subs_ref = f"{next_input}:0"
        next_input += 1
        print(f'  new subtitle track: "{e_name}"  [{e_lang}]  alt (non-default)')

    order = [f"0:{t['id']}" for t in tracks if t["type"] == "video"]
    orig_audio = [t for t in tracks if t["type"] == "audio"]
    if keep_no_narration_primary:
        no_narr_ids = {t["id"] for t in existing_no_narr}
        order += [f"0:{t['id']}" for t in orig_audio if t["id"] in no_narr_ids]
        order += [audio_ref]
        order += [f"0:{t['id']}" for t in orig_audio if t["id"] not in no_narr_ids]
    elif no_narr_becomes_second:
        no_narr_ids = {t["id"] for t in existing_no_narr}
        order += [audio_ref]
        order += [f"0:{t['id']}" for t in orig_audio if t["id"] in no_narr_ids]
        order += [f"0:{t['id']}" for t in orig_audio if t["id"] not in no_narr_ids]
    elif audio_default:
        order += [audio_ref] + [f"0:{t['id']}" for t in orig_audio]
    elif place_before_source and any(t["id"] == chosen_audio["id"] for t in orig_audio):
        # a non-default new track for a source track that ISN'T the file's primary/default audio
        # (a commentary or descriptive-audio clean, say) - slot it in immediately BEFORE the
        # original source track it was built from, so it reads as "the cleaned version of THIS
        # track" in a player's track list, not as if it were the primary audio (which putting it
        # first, like the audio_default branch above, would imply) and not at the no-narration
        # variant's own fixed second-slot position below (which doesn't apply here - see
        # place_before_source's docstring).
        for t in orig_audio:
            if t["id"] == chosen_audio["id"]:
                order.append(audio_ref)
            order.append(f"0:{t['id']}")
    elif orig_audio:
        # non-default new track (the "(Secondary Audio)" no-narration variant,
        # its first build) - whatever's currently the first audio track (the
        # true original if this is the file's first ever audio addition, or an
        # already-first "(Cleaned)" track from an earlier separate clean.py
        # run) stays first, and the new track slots in right after it as the
        # second audio stream - every other original track keeps its relative
        # order after that.
        order += [f"0:{orig_audio[0]['id']}", audio_ref]
        order += [f"0:{t['id']}" for t in orig_audio[1:]]
    else:
        order += [audio_ref]
    if subs_ref:
        order.append(subs_ref)
    if extra_subs_ref:
        order.append(extra_subs_ref)
    order += [f"0:{t['id']}" for t in tracks if t["type"] == "subtitles"]
    order += [f"0:{t['id']}" for t in tracks
             if t["type"] not in ("video", "audio", "subtitles")]
    args += ["--track-order", ",".join(order)]

    run_mkvmerge(args)


def _load_prev_flagged_words(report_path: Path) -> list[str] | None:
    """Sorted, lowercased list of every word matched across `report_path`'s
    spans (a prior run's own .bleeps.json) - or None if it doesn't exist or
    can't be parsed as one. Used by main() to compare a fresh detection
    pass's word set against what the current (Cleaned) track already
    covers, so a rerun only rebuilds when that set actually changed - see
    is_own_output_track."""
    if not report_path.is_file():
        return None
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    spans = data.get("spans")
    if not isinstance(spans, list):
        return None
    return sorted({str(m).lower() for span in spans for m in span.get("matches", [])})


# ---------------------------------------------------------------------------
def fmt_hms(t: float) -> str:
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}"


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="clean.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("input", help="media file (mkv recommended)")
    p.add_argument("--method", choices=["mute", "bleep", "cut", "dialog", "replace"],
                   help="removal method: 'mute' (default, each flagged span stemmed), "
                        "'bleep', 'cut' (splice out entirely - audio-only inputs only), "
                        "'dialog' (strip ALL dialogue - not just flagged words - into a new "
                        "(Wordless) track; ignores the wordlists/--categories entirely), or "
                        "'replace' (swap the flagged word for a different, non-profane one, "
                        "spoken in a voice matching the speaker, falling back to 'mute' per "
                        "occurrence when that can't be done confidently - see "
                        "wordlists/replacements.txt and AGENTS.md)")
    p.add_argument("--categories", help="comma list: profanity,irreverence")
    p.add_argument("--extra-spans", dest="extra_spans",
                   help="JSON file of hand-reviewed [{start,end,label,category}] spans (input's "
                        "own local timeline) to remove in addition to whatever the wordlists find "
                        "- e.g. sexual content that can't be safely regex-matched. Always included, "
                        "regardless of --categories.")
    p.add_argument("--pad", type=float, help="shortcut: set --pad-start and --pad-end")
    p.add_argument("--pad-start", dest="pad_start", type=float)
    p.add_argument("--pad-end", dest="pad_end", type=float)
    p.add_argument("--merge-gap", dest="merge_gap", type=float)
    p.add_argument("--beep-hz", dest="beep_hz", type=int, help="'bleep' only")
    p.add_argument("--beep-gain-db", dest="beep_gain_db", type=float, help="'bleep' only")
    p.add_argument("--center-mute", dest="center_mute", action="store_true", default=None,
                   help="'dialog' only: mute just the center channel for the whole file instead of "
                        "stemming dialogue out of every channel - opt-in per file only, never "
                        "inferred; fails loudly if the chosen track has no recognised center channel")
    p.add_argument("--mute-fill", dest="mute_fill", choices=["stems", "silence"],
                   help="'mute' only: what plays during a muted span - the stemmed-out ambient "
                        "noise/music (default) or dead silence (old behaviour)")
    p.add_argument("--stem-model", dest="stem_model",
                   help="audio-separator model filename used for stemming (mute_fill=stems, and "
                        "--method dialog unless --center-mute is given)")
    p.add_argument("--dialog-default", dest="dialog_track_default", action="store_true", default=None,
                   help="'dialog' only: make the new (Wordless) track the default audio track "
                        "instead of adding it as a non-default alt track")
    p.add_argument("--clean-codec", dest="clean_codec", choices=["flac", "ac3", "eac3", "aac"],
                   help="'mute'/'bleep' only")
    p.add_argument("--clean-bitrate", dest="clean_bitrate", help="'mute'/'bleep' only, for a <=2ch source")
    p.add_argument("--clean-bitrate-surround", dest="clean_bitrate_surround",
                   help="'mute'/'bleep' only, for a >2ch source")
    p.add_argument("--cut-bitrate", dest="cut_bitrate", help="'cut' only, for a lossy source codec")
    p.add_argument("--source-track", dest="source_track",
                   help='"default", an audio index (0,1,...), a language (eng), or '
                        '"commentary"/"descriptive" (also "audio-description"/"ad") to '
                        'name-match a commentary or descriptive-audio track instead - picks the '
                        'first match if more than one exists (see Config.source_track / '
                        'choose_audio). "default" mode never picks a commentary/descriptive '
                        'track on its own, same as it never picks a (No Narration) one.')
    p.add_argument("--sync-ms", dest="sync_ms", type=int, help="delay the clean track by N ms")
    p.add_argument("--subs-track", dest="subs_track",
                   help='SubRip track to clean: "default", index, language, or "none"')
    p.add_argument("--no-subs", dest="subs_track", action="store_const", const="none",
                   help="do not touch subtitles")
    p.add_argument("--no-srt-backfill", dest="srt_backfill", action="store_false", default=None,
                   help="don't cross-check the embedded SRT for words the transcript missed")
    p.add_argument("--no-sidecar-subs", dest="sidecar_subs", action="store_false", default=None,
                   help="don't look for a sidecar subtitle file (e.g. \"Movie.srt\") next to the "
                        "input when there's no usable embedded text/CC608 track to use for "
                        "srt_backfill/censoring")
    p.add_argument("--sidecar-lang", dest="sidecar_lang",
                   help="2- or 3-letter language to prefer when more than one sidecar file exists "
                        "(default: derive from the chosen audio track's own language)")
    p.add_argument("--no-pgs-ocr", dest="pgs_ocr", action="store_false", default=None,
                   help="don't OCR a PGS (Blu-ray bitmap) subtitle track when there's no text/"
                        "sidecar track to use for srt_backfill/censoring")
    p.add_argument("--pgs-ocr-lang", dest="pgs_ocr_lang",
                   help="Tesseract language code for PGS OCR (default: eng)")
    p.add_argument("--no-vobsub-ocr", dest="vobsub_ocr", action="store_false", default=None,
                   help="don't OCR a VobSub (DVD bitmap) subtitle track when there's no text/"
                        "sidecar or PGS track to use for srt_backfill/censoring")
    p.add_argument("--vobsub-ocr-lang", dest="vobsub_ocr_lang",
                   help="Tesseract language code for VobSub OCR (default: eng)")
    p.add_argument("--no-opensubtitles", dest="opensubtitles", action="store_false", default=None,
                   help="don't fall back to OpenSubtitles when there's no local text/sidecar/PGS/"
                        "VobSub subtitle to backfill/censor from (needs an API key - see "
                        "opensubtitles.py)")
    p.add_argument("--opensubtitles-lang", dest="opensubtitles_lang",
                   help='2-letter language to search/download (default "en")')
    p.add_argument("--opensubtitles-query", dest="opensubtitles_query",
                   help="override the OpenSubtitles search title auto-guessed from the filename")
    p.add_argument("--opensubtitles-id", dest="opensubtitles_id",
                   help="exact OpenSubtitles file_id to download - bypasses search entirely")
    p.add_argument("--no-subdl", dest="subdl", action="store_false", default=None,
                   help="don't fall back to SubDL (subdl.com) when OpenSubtitles didn't produce "
                        "a usable result either - needs its own free API key, see subdl.py")
    p.add_argument("--subdl-lang", dest="subdl_lang",
                   help='2-letter language to search/download (default "en")')
    p.add_argument("--subdl-query", dest="subdl_query",
                   help="override the SubDL search title auto-guessed from the filename")
    p.add_argument("--no-faith-detection", dest="faith_detection", action="store_false", default=None,
                   help="don't look up TMDB to detect an overtly Christian/faith-based film (see "
                        "tmdb.py) - always use the normal irreverence wordlist instead of the "
                        "stricter irreverence_strict one")
    p.add_argument("--tmdb-query", dest="tmdb_query",
                   help="override the title auto-guessed from the filename for the TMDB "
                        "faith-based-detection lookup")
    p.add_argument("--no-stem-retranscribe", dest="stem_retranscribe", action="store_false",
                   default=None,
                   help="don't isolate vocals and re-transcribe as an absolute last resort when "
                        "the entire subtitle-discovery chain above found nothing at all (needs the "
                        "stemmer - see README)")
    p.add_argument("--output-dir", dest="output_dir",
                   help="scratch dir for temp files + --keep-temp debug artifacts (default 'out') - "
                        "the cleaned result itself replaces the source file in place, it is never "
                        "written here")
    p.add_argument("--retranscribe", action="store_true", default=None)
    p.add_argument("--overwrite", action="store_true", default=None,
                   help="allow clobbering a leftover file at the destination path from an earlier "
                        "run where the extension changed (e.g. a non-.mkv source under mute/bleep/"
                        "dialog); irrelevant when the destination IS the source's own path, since "
                        "that's always replaced")
    p.add_argument("--keep-temp", action="store_true", help="copy the bleeped track + filter graph to output-dir")
    p.add_argument("--dry-run", action="store_true", help="print the spans and stop before ffmpeg/mkvmerge")
    p.add_argument("--force", action="store_true",
                   help="rebuild and replace the existing (Cleaned)/(Wordless) track even if a "
                        "fresh detection pass would flag the exact same set of words - by default "
                        "a rerun on an already-cleaned file skips the rebuild in that case ('mute'/"
                        "'bleep' only; 'cut'/'dialog' always rerun, no word-set to compare)")
    p.add_argument("--record-clean", action="store_true",
                   help="when a fresh (non-already-cleaned) file has nothing flagged, still write "
                        "a <name>.bleeps.json with hits:0/spans:[] instead of writing nothing - "
                        "lets a caller that only checks for that file's existence (e.g. a batch "
                        "driver deciding what's already been checked) tell 'checked, genuinely "
                        "clean' apart from 'never checked' without separate bookkeeping of its "
                        "own. Off by default so a plain interactive run's silence keeps meaning "
                        "'nothing happened here'")
    p.add_argument("--stt-only", dest="stt_only", action="store_true", default=None,
                   help="detect-and-report only: run the transcript + local-subtitle-only "
                        "backfill chain (no OpenSubtitles) and write <name>.flags.json, but "
                        "never touch audio or replace the source - for pre-warming the "
                        "(expensive) transcript + backfill ahead of a real clean. Not valid "
                        "with --method dialog (no wordlist scan happens there)")
    p.add_argument("--transcript-formats", dest="transcript_formats",
                   help="voice_to_text --formats to request when a transcript has to be run "
                        "(default 'json' - all clean.py's own detection needs); 'all' or a "
                        "comma list for a sweep that wants the full output set cached too")
    p.add_argument("--diarize-transcript", dest="transcript_diarize", action="store_true",
                   default=None,
                   help="request speaker diarization when a transcript has to be run (off by "
                        "default - clean.py's own detection never needs speaker labels, and "
                        "it's a real extra GPU cost; --method replace forces this on regardless)")
    p.add_argument("--replace-wordlist", dest="replace_wordlist",
                   help="'replace' only: path to the word -> replacement-word(s) map "
                        "(default wordlists/replacements.txt) - ignored if --replace-pool is set")
    p.add_argument("--replace-pool", dest="replace_pool",
                   help="'replace' only: path to a flat replacement pool (one word/phrase per "
                        "line, no mapping) - switches to pool mode: every flagged occurrence gets "
                        "candidates drawn randomly from this one shared bucket instead of a "
                        "fixed per-word mapping, so a listener can't infer the original word from "
                        "the replacement. Overrides --replace-wordlist when set. See "
                        "wordlists/blue(y)_pool.txt for the starter pool.")
    p.add_argument("--replace-max-candidates", dest="replace_max_word_candidates", type=int,
                   help="'replace' only: try at most this many replacement words per flagged "
                        "occurrence (in replacements.txt's own priority order) before muting it")
    p.add_argument("--replace-donor-window", dest="replace_donor_search_window_s", type=float,
                   help="'replace' only: restrict donor-word search to within this many seconds "
                        "of the flagged occurrence (default 0 = search the whole file)")
    p.add_argument("--replace-min-speaker-audio", dest="replace_min_speaker_audio_s", type=float,
                   help="'replace' only: minimum seconds of a speaker's isolated vocal audio "
                        "needed before attempting to train a voice-conversion model for them")
    p.add_argument("--no-replace-prosody", dest="replace_prosody", action="store_false",
                   default=None,
                   help="'replace' only: don't transplant the original word's pitch/energy "
                        "contour onto the replacement audio")
    p.add_argument("--no-replace-scene-blend", dest="replace_scene_blend", action="store_false",
                   default=None,
                   help="'replace' only: don't loudness/EQ/reverb-match the replacement audio "
                        "to its surrounding scene")
    p.add_argument("--replace-quality-threshold", dest="replace_quality_threshold", type=float,
                   help="'replace' only: minimum candidate score (0-1) to accept instead of "
                        "muting the occurrence (default 0.55)")
    p.add_argument("--replace-num-speakers", dest="replace_num_speakers", type=int,
                   help="'replace' only: hint the exact speaker count for diarization")
    p.add_argument("--replace-min-speakers", dest="replace_min_speakers", type=int,
                   help="'replace' only: hint a lower-bound speaker count for diarization")
    p.add_argument("--replace-max-speakers", dest="replace_max_speakers", type=int,
                   help="'replace' only: hint an upper-bound speaker count for diarization")
    p.add_argument("--retrain-voice-model", dest="retrain_voice_model", action="store_true",
                   default=None,
                   help="'replace' only: force-retrain a speaker's cached voice-conversion "
                        "model even if a cached one already exists")
    p.add_argument("--config", default=str(HERE / "config.toml"))
    return p


STALE_TEMP_DIR_MAX_AGE_S = 24 * 3600  # 24h - was 12h; raised after a real near-miss the same
#   day this was added: a manual cleanup pass (same idea, done by hand) removed an
#   8.5-hour-idle-looking dir that turned out to still belong to a live Doctor Dolittle
#   (1967) run, 47 spans in, quietly waiting out heavy GPU queue contention between spans
#   rather than actually dead - crashed it, losing ~9.8h of real progress. 12h would not
#   have caught this particular case (it was well under that), but the margin was clearly
#   thinner than assumed for a machine this contended; doubling it costs nothing but a
#   slightly longer window before a genuinely-dead dir gets reclaimed.


def _dir_last_activity(d: Path) -> float:
    """Most recent mtime of anything under d, recursively - a directory's
    OWN mtime only bumps when a DIRECT child is added/removed, not when a
    file several levels deep (e.g. splice_segments/span12_stem/clip_out/...)
    gets written to, so checking just d.stat().st_mtime would call an
    actively-growing tree stale far too early."""
    latest = d.stat().st_mtime
    for p in d.rglob("*"):
        try:
            latest = max(latest, p.stat().st_mtime)
        except OSError:
            continue
    return latest


def _sweep_stale_temp_dirs(out_dir: Path) -> None:
    """Remove any leftover "pf_*" scratch dir idle for longer than any real single-file run has
    ever taken. Covers two kinds of dir, both prefixed "pf_":
      - main()'s own tempfile.TemporaryDirectory(prefix="pf_", dir=out_dir): a normal run -
        success or a plain Python exception - always cleans this up via the context manager's
        __exit__; one only survives a forceful taskkill/process-manager stop, or the real
        access-violation crash this file's docstrings mention as an observed audio-separator
        failure mode under GPU contention.
      - a mute_track() checkpoint dir (prefix "pf_ckpt_", see _mute_checkpoint_dir): deliberately
        NOT inside that TemporaryDirectory, so it survives a kill/crash on purpose - the next
        attempt at the same file resumes from it. It's removed explicitly on a successful run
        (see main()'s cleanup right before the final "wrote:" line); one only survives when no
        later attempt ever finished successfully.
    Found accumulating silently back to 2026-09-24, discovered and first swept 2026-10-01 - 12+
    scratch dirs' worth of leftover audio, never cleaned up on its own because nothing ever
    looked. The age threshold is well past every real single-file processing time observed even
    under heavy multi-process GPU contention, so anything idle that long is safe to treat as
    orphaned rather than still legitimately owned by a slow sibling run or a backlog that just
    hasn't gotten back around to retrying this file yet."""
    now = time.time()
    for d in out_dir.glob("pf_*"):
        if not d.is_dir():
            continue
        try:
            age = now - _dir_last_activity(d)
        except OSError:
            continue
        if age > STALE_TEMP_DIR_MAX_AGE_S:
            try:
                shutil.rmtree(d)
                print(f"  [note] swept stale temp dir from an earlier crashed/killed run: "
                      f"{d.name} (idle {age / 3600:.1f}h)", file=sys.stderr)
            except OSError as exc:
                print(f"  [warn] couldn't remove stale temp dir {d.name}: {exc!r}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    args = build_arg_parser().parse_args(argv)
    cfg = load_config(Path(args.config))

    if args.pad is not None:
        cfg.pad_start = cfg.pad_end = args.pad
    for name in ["method", "pad_start", "pad_end", "merge_gap", "beep_hz",
                 "beep_gain_db", "center_mute", "mute_fill", "stem_model",
                 "dialog_track_default", "clean_codec", "clean_bitrate",
                 "clean_bitrate_surround", "cut_bitrate", "source_track",
                 "sync_ms", "subs_track", "srt_backfill", "sidecar_subs", "sidecar_lang",
                 "pgs_ocr", "pgs_ocr_lang", "vobsub_ocr", "vobsub_ocr_lang", "opensubtitles",
                 "opensubtitles_lang", "opensubtitles_query", "opensubtitles_id",
                 "subdl", "subdl_lang", "subdl_query",
                 "faith_detection", "tmdb_query",
                 "stem_retranscribe", "output_dir", "retranscribe", "overwrite",
                 "stt_only", "transcript_formats", "transcript_diarize",
                 "replace_wordlist", "replace_pool", "replace_max_word_candidates", "replace_donor_search_window_s",
                 "replace_min_speaker_audio_s", "replace_prosody", "replace_scene_blend",
                 "replace_quality_threshold", "replace_num_speakers", "replace_min_speakers",
                 "replace_max_speakers", "retrain_voice_model"]:
        val = getattr(args, name, None)
        if val is not None:
            setattr(cfg, name, val)
    if args.categories:
        cfg.categories = [c.strip() for c in args.categories.split(",") if c.strip()]

    if cfg.method == "replace":
        # Donor-word matching and per-speaker voice-conversion models (see
        # word_replace.py) are only meaningful with real speaker labels -
        # without them, donor search degrades to a time-proximity guess and
        # voice-model training collapses everyone in the file into one
        # bucket. Forced unconditionally rather than left as a config toggle
        # a user could forget to set - same posture as --stt-only forcing
        # cfg.opensubtitles off below.
        cfg.transcript_diarize = True
        print("  replace: diarization forced on (needed to match donor words "
              "and voice models to the correct speaker)")

    if cfg.stt_only:
        if cfg.method == "dialog":
            raise SystemExit("[error] --stt-only doesn't apply to --method dialog - dialog "
                             "strips all dialogue without ever scanning the wordlists, so "
                             "there's no detection pass to report")
        cfg.opensubtitles = False   # stt-only is for pre-warming local-only detection - never
        #   spend an OpenSubtitles download/quota on a file that isn't being cleaned yet
        cfg.subdl = False           # same reasoning, same posture, for the second subtitle source

    tools = locate_tools()
    ffmpeg, ffprobe = tools["ffmpeg"], tools["ffprobe"]
    mkvmerge, mkvextract = tools["mkvmerge"], tools["mkvextract"]

    media = Path(args.input).expanduser().resolve()
    if not media.is_file():
        raise SystemExit(f"[error] not found: {media}")
    global _CURRENT_JOB
    _CURRENT_JOB = f"{media.name} [{cfg.method}]"

    streams = probe_streams(ffprobe, media)
    if not has_audio_track(streams):
        print(f"  [warn] {media.name} has no audio track - skipping clean")
        return 0

    is_video = has_video_track(streams)
    if cfg.method == "cut":
        if is_video:
            raise SystemExit(
                f"[error] --method cut only supports audio-only input (e.g. audiobooks) - "
                f"{media.name} has a video track, and cutting audio out of a video would "
                f"desync it from the picture. Use --method mute or --method bleep instead.")
        out_ext = media.suffix or ".mp3"
    else:
        if media.suffix.lower() != ".mkv":
            print(f"  [note] input is {media.suffix}, not .mkv - mkvmerge will still "
                  f"try to read it; output is always .mkv")
        out_ext = ".mkv"

    out_dir = Path(cfg.output_dir)
    if not out_dir.is_absolute():
        out_dir = HERE / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    _sweep_stale_temp_dirs(out_dir)
    ckpt_dir: Path | None = None  # set just before mute_track(), see _mute_checkpoint_dir;
    #   stays None for every other method - only "mute" gets checkpointed resume (see clean.py's
    #   docstring discussion / the per-span checkpoint work added 2026-11-19)
    name_suffix = cfg.dialog_track_suffix if cfg.method == "dialog" else cfg.track_name_suffix
    # The cleaned result replaces the source in place - same folder, same
    # stem. Only the extension can change (mkvmerge always writes .mkv), so
    # final_dest usually IS media's own path. out_dir is scratch space only
    # now (temp files during the run, plus --keep-temp debug artifacts) -
    # the source is never overwritten while still being read from; a build
    # is finished in a temp dir first, then the original is moved to the
    # Recycle Bin and the build takes its place (see the end of this
    # function / send_to_recycle_bin).
    final_dest = media.with_name(f"{media.stem}{out_ext}")
    if final_dest != media and final_dest.exists() and not cfg.overwrite:
        raise SystemExit(f"[error] {final_dest} exists (use --overwrite)")

    print(f"== {media.name} ==")
    matchers, js = {}, None
    if cfg.method != "dialog":                    # 'dialog' strips ALL dialogue - no wordlists needed
        cfg.categories = resolve_categories(cfg, media)
        matchers = load_matchers(cfg)

    def get_transcript() -> Path:
        """Lazily transcribes the ORIGINAL (mixed) audio, memoized - deferred
        until something below actually needs it (a sidecar/OpenSubtitles
        resync, or confirming a subtitle was found after all) so a file with
        no subtitle candidate anywhere never pays for this AND a second,
        vocals-stem transcription (see Config.stem_retranscribe below): if
        nothing below ever calls this, `js` staying None is exactly the
        signal used to skip straight to stemming instead of transcribing
        twice."""
        nonlocal js
        if js is None:
            js = ensure_transcript(media, cfg, formats=cfg.transcript_formats,
                                   diarize=cfg.transcript_diarize)
        return js

    tracks_all = run_json([mkvmerge, "-J", str(media)])["tracks"]
    stale_ids = {t["id"] for t in tracks_all
                if t["type"] in ("audio", "subtitles") and is_own_output_track(t, cfg)}
    already_cleaned = bool(stale_ids)
    # Every track-selection function below gets the STALE-FILTERED list, so a
    # rerun always re-detects from the true original source - never treats a
    # previous run's own (Cleaned)/(Wordless) track as if it were the thing
    # to clean (or, for subtitles, as a real text/PGS track to re-censor).
    # tracks_all (with the stale ids still in it) is kept around for remux()'s
    # exclude_audio_ids/exclude_subs_ids, so a fresh rebuild REPLACES the
    # stale track instead of piling up another one alongside it.
    tracks = [t for t in tracks_all if t["id"] not in stale_ids]
    if already_cleaned:
        print(f"  [note] {len(stale_ids)} pre-existing (Cleaned)/(Wordless) track(s) found - "
              f"re-detecting from the original source; a fresh build only replaces the one(s) "
              f"built from the SAME source track as this run, and only if the flagged words "
              f"differ (--force to always replace). A previously-cleaned DIFFERENT source track "
              f"(e.g. a commentary or descriptive-audio track cleaned in an earlier --source-track "
              f"run) is left alone entirely - see _own_output_base_name/_stale_track_base_name.")
    chosen, _filtered_audio_pos = choose_audio(tracks, cfg.source_track)
    if chosen is None:
        print(f"  [warn] {media.name} has no audio track - skipping clean")
        return 0
    # Stale-track exclusion is scoped to THIS run's chosen source track's own lineage (matched by
    # base name - see _own_output_base_name/_stale_track_base_name) rather than every own-output
    # track in the file: a file can legitimately carry more than one simultaneous (Cleaned) track
    # (main dialogue, a commentary track, a descriptive-audio track, each cleaned via its own
    # --source-track run) and a rebuild of one must never drop the others.
    audio_suffixes = ((cfg.dialog_track_suffix,) if cfg.method == "dialog"
                      else (cfg.track_name_suffix, cfg.faith_track_suffix))
    this_audio_base = _own_output_base_name(chosen)
    stale_audio_ids = [t["id"] for t in tracks_all if t["id"] in stale_ids and t["type"] == "audio"
                       and _stale_track_base_name(t, audio_suffixes) == this_audio_base]
    # choose_audio()'s own index is computed within the STALE-FILTERED
    # `tracks` list, which is correct for picking WHICH track but wrong for
    # -map 0:a:{audio_pos}: every caller maps that number against the real,
    # unfiltered file (ffmpeg has no notion of "stale" tracks), so on a
    # rerun where a stale (Cleaned)/(Wordless) track sits BEFORE the real
    # one in the container's own track order, the filtered-list index
    # under-counts and silently points at the wrong physical audio stream -
    # confirmed live 2026-10-21 (a --force rerun on a once-cleaned file fed
    # the stemmer/transcript pipeline the stale track's own audio instead of
    # the original, producing a bogus detection at an unrelated timestamp
    # while leaving the real flagged word completely untouched). Recompute
    # against tracks_all (every audio track, stale ones included) instead.
    audio_pos = [t["id"] for t in tracks_all if t["type"] == "audio"].index(chosen["id"])
    cp = chosen["properties"]
    print(f"  cleaning audio #{audio_pos}: "
          f"{cp.get('language', 'und')} / {cp.get('track_name') or '<no name>'} / "
          f"{cp.get('audio_channels', '?')}ch {cp.get('codec_id', '')}")

    # The .bleeps.json sidecar report is keyed by filename alone (media.with_name(stem +
    # ".bleeps.json")) everywhere else in this project (every batch script, the hallucination-fix
    # backlog, etc.) - that convention MUST stay untouched for the default/primary audio track, or
    # every existing tool that reads it by that exact path breaks. Only a run explicitly cleaning
    # a DIFFERENT (non-default) source track - a commentary or descriptive-audio track alongside
    # an already-cleaned primary one - gets a distinct, track-tagged sidecar name instead, so its
    # own "no change since last run"/"(Cleaned) track" comparison reads the right prior report
    # instead of colliding with (and overwriting) the primary track's.
    default_chosen, _ = choose_audio(tracks, "default")
    is_primary_audio = default_chosen is not None and chosen["id"] == default_chosen["id"]
    report_tag = "" if is_primary_audio else f".{_filename_slug(this_audio_base or f'track{audio_pos}')}"

    subs_enabled = cfg.method not in ("cut", "dialog") and str(cfg.subs_track).lower() not in ("none", "skip", "off", "")
    chosen_subs, subs_tid = (None, None)
    if subs_enabled:
        chosen_subs, subs_tid = choose_subs(tracks, cfg.subs_track, prefer_lang=cp.get("language", ""))

    stem_tool = locate_stem_tool()
    subs_stats = None
    with tempfile.TemporaryDirectory(prefix="pf_", dir=out_dir) as td:
        tmp = Path(td)
        build_path = tmp / f"build{out_ext}"

        raw_srt = None
        resynced_extra_srt = None   # set below only when a sidecar file or OpenSubtitles supplied
        #                             the subtitle source - the resynced-but-UNCENSORED copy, muxed
        #                             in as its own extra non-default track alongside the usual
        #                             (Cleaned) one (see remux()'s extra_srt param)
        if chosen_subs is not None:
            raw_srt = tmp / "orig.srt"
            extract_subs_srt(ffmpeg, mkvextract, media, tracks, chosen_subs, subs_tid, raw_srt)
            if srt_text_len(raw_srt) < _MIN_USABLE_SRT_CHARS:
                print(f"  subtitles: track id {chosen_subs['id']} looks like an empty/placeholder "
                      f"track - trying embedded closed captions instead")
                chosen_subs, subs_tid, raw_srt = None, None, None

        if subs_enabled and chosen_subs is None:
            want_lang = cp.get("language") if cfg.subs_track == "default" else str(cfg.subs_track)
            cc = find_cc608_track(ffprobe, media, want_lang)
            if cc is not None:
                raw_srt = tmp / "orig.srt"
                extract_subs_srt(ffmpeg, mkvextract, media, tracks, cc, None, raw_srt)
                if srt_text_len(raw_srt) >= _MIN_USABLE_SRT_CHARS:
                    chosen_subs, subs_tid = cc, None
                    print(f"  subtitles: using embedded CEA-608 closed captions "
                          f"[{cc['properties']['language']}] (mkvmerge doesn't list this track type)")
                else:
                    raw_srt = None

        if subs_enabled and chosen_subs is None and cfg.sidecar_subs:
            want_lang = cfg.sidecar_lang or cp.get("language") or ""
            found = find_sidecar_subtitle(media, want_lang)
            if found is not None:
                sidecar_path, lang3 = found
                print(f"  subtitles: found sidecar file {sidecar_path.name} [{lang3}] - treating "
                      f"it like an OpenSubtitles download (its timestamps aren't assumed to match "
                      f"this exact file, so it's resynced to the transcript instead of used as-is)")
                raw_for_resync = stage_sidecar_srt(ffmpeg, sidecar_path, tmp)
                synced_path = media.with_name(f"{media.stem}.{lang3}.sidecar.srt")
                result = resync_external_srt(raw_for_resync, get_transcript(), lang3, SIDECAR_TRACK_SUFFIX,
                                             synced_path, f"sidecar ({sidecar_path.name})")
                if result is not None:
                    synced_path, sc_name = result
                    raw_srt = synced_path
                    chosen_subs = {"id": None, "type": "subtitles",
                                  "properties": {"language": lang3, "track_name": sc_name}}
                    subs_tid = None
                    resynced_extra_srt = (synced_path, {"language": lang3, "track_name": sc_name})

        pgs_source_track = None  # set below when a PGS track is what raw_srt/chosen_subs came from -
        #                          censor_pgs_track() (later) needs its cached .sup/.words.json, not clean_srt
        pgs_cache = None  # {"sup_path", "json_path"} from analyze_pgs_track(), for the same reason
        if subs_enabled and chosen_subs is None and cfg.pgs_ocr:
            pgs_candidates = _rank_image_sub_candidates(tracks, "S_HDMV/PGS", cp.get("language", ""))
            if pgs_candidates:
                tesseract_cmd = locate_tesseract()
                if tesseract_cmd is None:
                    print("  [warn] a PGS (Blu-ray bitmap) subtitle track exists but Tesseract "
                          "OCR isn't installed - skipping the OCR fallback "
                          "(winget install --id UB-Mannheim.TesseractOCR)", file=sys.stderr)
                else:
                    if str(HERE) not in sys.path:
                        sys.path.insert(0, str(HERE))
                    import pgs_ocr
                    best = None  # (stats, track, lang3) - whichever candidate tried so far OCR'd
                    #               the most text_cues, kept in case NONE clears _ocr_coverage_is_good
                    for i, cand in enumerate(pgs_candidates):
                        lang3 = cand["properties"].get("language") or "und"
                        ocr_lang = cfg.pgs_ocr_lang or "eng"
                        # Only the FIRST (best-ranked) candidate reuses the plain per-language cache
                        # name every prior run already used - a file with just one PGS track (the
                        # overwhelming majority) never pays to re-OCR something already cached under
                        # the old naming. A fallback candidate gets its own track-id-qualified cache
                        # instead of overwriting that one.
                        cache_base = media.with_name(
                            f"{media.stem}.{lang3}.pgsocr" if i == 0
                            else f"{media.stem}.{lang3}.t{cand['id']}.pgsocr")
                        label = cand["properties"].get("track_name") or ""
                        print(f"  subtitles: no text/sidecar track - OCR'ing PGS track id "
                              f"{cand['id']} [{lang3}]{f' {label!r}' if label else ''} with "
                              f"Tesseract (this can take a while on a full film; cached for "
                              f"reruns)...")
                        stats = pgs_ocr.analyze_pgs_track(
                            mkvextract, media, cand["id"], cache_base,
                            lang=ocr_lang, tesseract_cmd=tesseract_cmd, force=cfg.retranscribe)
                        action = "reusing cached" if stats["cached"] else "OCR'd"
                        print(f"  subtitles: {action} {stats['text_cues']}/{stats['image_cues']} "
                              f"image cue(s) to text ({stats['display_sets']} display sets)")
                        if best is None or stats["text_cues"] > best[0]["text_cues"]:
                            best = (stats, cand, lang3)
                        if _ocr_coverage_is_good(stats["srt_path"]):
                            break
                        elif i + 1 < len(pgs_candidates):
                            print(f"  [note] coverage looks too sparse to trust ({stats['text_cues']}/"
                                  f"{stats['image_cues']} cues) - trying another candidate PGS track",
                                  file=sys.stderr)
                    stats, pgs_track, lang3 = best
                    if srt_text_len(stats["srt_path"]) >= _MIN_USABLE_SRT_CHARS \
                            and _ocr_coverage_is_good(stats["srt_path"]):
                        raw_srt = stats["srt_path"]
                        chosen_subs = {"id": None, "type": "subtitles",
                                      "properties": {"language": lang3,
                                                     "track_name": LANG_NAMES.get(lang3, lang3) or lang3}}
                        subs_tid = None
                        pgs_source_track = pgs_track
                        pgs_cache = {"sup_path": stats["sup_path"], "json_path": stats["json_path"]}
                        print("  [note] this subtitle track was OCR'd from bitmap images for srt "
                              "backfill purposes only - the actual (Cleaned) subtitle track will be "
                              "the ORIGINAL bitmap with flagged words redacted in the image itself, "
                              "not a text conversion; expect occasional misreads/missed redactions")
                    else:
                        print(f"  [warn] PGS OCR produced too little usable text across "
                              f"{len(pgs_candidates)} candidate track(s) - discarding", file=sys.stderr)

        vobsub_source_track = None  # set below when a VobSub track is what raw_srt/chosen_subs came
        #                             from - censor_vobsub_track() (later) needs its cached
        #                             .idx/.sub/.words.json, not clean_srt
        vobsub_cache = None  # {"idx_path", "sub_path", "json_path"} from analyze_vobsub_track()
        if subs_enabled and chosen_subs is None and cfg.vobsub_ocr:
            vobsub_candidates = _rank_image_sub_candidates(tracks, "S_VOBSUB", cp.get("language", ""))
            if vobsub_candidates:
                tesseract_cmd = locate_tesseract()
                if tesseract_cmd is None:
                    print("  [warn] a VobSub (DVD bitmap) subtitle track exists but Tesseract "
                          "OCR isn't installed - skipping the OCR fallback "
                          "(winget install --id UB-Mannheim.TesseractOCR)", file=sys.stderr)
                else:
                    if str(HERE) not in sys.path:
                        sys.path.insert(0, str(HERE))
                    import vobsub_ocr
                    best = None  # (stats, track, lang3) - see the PGS block above for why
                    for i, cand in enumerate(vobsub_candidates):
                        lang3 = cand["properties"].get("language") or "und"
                        ocr_lang = cfg.vobsub_ocr_lang or "eng"
                        cache_base = media.with_name(
                            f"{media.stem}.{lang3}.vobsubocr" if i == 0
                            else f"{media.stem}.{lang3}.t{cand['id']}.vobsubocr")
                        label = cand["properties"].get("track_name") or ""
                        print(f"  subtitles: no text/sidecar/PGS track - OCR'ing VobSub track id "
                              f"{cand['id']} [{lang3}]{f' {label!r}' if label else ''} with "
                              f"Tesseract (this can take a while on a full film; cached for "
                              f"reruns)...")
                        stats = vobsub_ocr.analyze_vobsub_track(
                            mkvextract, media, cand["id"], cache_base,
                            lang=ocr_lang, tesseract_cmd=tesseract_cmd, force=cfg.retranscribe)
                        action = "reusing cached" if stats["cached"] else "OCR'd"
                        print(f"  subtitles: {action} {stats['text_cues']}/{stats['image_cues']} "
                              f"image cue(s) to text ({stats['entries']} entries)")
                        if best is None or stats["text_cues"] > best[0]["text_cues"]:
                            best = (stats, cand, lang3)
                        if _ocr_coverage_is_good(stats["srt_path"]):
                            break
                        elif i + 1 < len(vobsub_candidates):
                            print(f"  [note] coverage looks too sparse to trust ({stats['text_cues']}/"
                                  f"{stats['image_cues']} cues) - trying another candidate VobSub "
                                  f"track", file=sys.stderr)
                    stats, vobsub_track, lang3 = best
                    if srt_text_len(stats["srt_path"]) >= _MIN_USABLE_SRT_CHARS \
                            and _ocr_coverage_is_good(stats["srt_path"]):
                        raw_srt = stats["srt_path"]
                        chosen_subs = {"id": None, "type": "subtitles",
                                      "properties": {"language": lang3,
                                                     "track_name": LANG_NAMES.get(lang3, lang3) or lang3}}
                        subs_tid = None
                        vobsub_source_track = vobsub_track
                        vobsub_cache = {"idx_path": stats["idx_path"], "sub_path": stats["sub_path"],
                                       "json_path": stats["json_path"]}
                        print("  [note] this subtitle track was OCR'd from bitmap images for srt "
                              "backfill purposes only - the actual (Cleaned) subtitle track will be "
                              "the ORIGINAL bitmap with flagged words redacted in the image itself, "
                              "not a text conversion; expect occasional misreads/missed redactions")
                    else:
                        print(f"  [warn] VobSub OCR produced too little usable text across "
                              f"{len(vobsub_candidates)} candidate track(s) - discarding", file=sys.stderr)

        if subs_enabled and chosen_subs is None and cfg.opensubtitles:
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import opensubtitles
            lang2 = (cfg.opensubtitles_lang or "").lower() or opensubtitles.LANG_3TO2.get(
                (cp.get("language") or "").lower(), "en")
            print(f"  subtitles: no local text/sidecar/PGS/VobSub track - trying OpenSubtitles "
                  f"[{lang2}]...")
            fetched = opensubtitles.fetch_subtitle(media, cfg, force=cfg.retranscribe)
            if fetched is not None:
                raw_os_srt, os_meta = fetched
                lang3 = opensubtitles.LANG_2TO3.get(lang2, "und")
                synced_path = media.with_name(f"{media.stem}.{lang2}.opensubtitles.srt")
                label = f"OpenSubtitles ({os_meta.get('release') or os_meta.get('file_id')})"
                result = resync_external_srt(raw_os_srt, get_transcript(), lang3, OPENSUBS_TRACK_SUFFIX,
                                             synced_path, label)
                if result is not None:
                    synced_path, os_name = result
                    raw_srt = synced_path
                    chosen_subs = {"id": None, "type": "subtitles",
                                  "properties": {"language": lang3, "track_name": os_name}}
                    subs_tid = None
                    resynced_extra_srt = (synced_path, {"language": lang3, "track_name": os_name})

        if subs_enabled and chosen_subs is None and cfg.subdl:
            # Deliberately gated on chosen_subs still being None, not on WHY OpenSubtitles came
            # up empty - a missing key, no match, a quota exhaustion, and a resync-validation
            # rejection of a wrong-film match all look identical from here (chosen_subs never
            # got set), and in every one of those cases this file still has zero subtitle
            # corroboration without trying a second, independent source. See subdl.py.
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import subdl
            lang2 = (cfg.subdl_lang or "").lower() or subdl.LANG_3TO2.get(
                (cp.get("language") or "").lower(), "en")
            print(f"  subtitles: OpenSubtitles didn't provide a usable subtitle - trying SubDL "
                  f"[{lang2}]...")
            fetched = subdl.fetch_subtitle(media, cfg, force=cfg.retranscribe)
            if fetched is not None:
                raw_sdl_srt, sdl_meta = fetched
                lang3 = subdl.LANG_2TO3.get(lang2, "und")
                synced_path = media.with_name(f"{media.stem}.{lang2}.subdl.srt")
                label = f"SubDL ({sdl_meta.get('release') or sdl_meta.get('sd_id')})"
                result = resync_external_srt(raw_sdl_srt, get_transcript(), lang3, SUBDL_TRACK_SUFFIX,
                                             synced_path, label)
                if result is not None:
                    synced_path, sdl_name = result
                    raw_srt = synced_path
                    chosen_subs = {"id": None, "type": "subtitles",
                                  "properties": {"language": lang3, "track_name": sdl_name}}
                    subs_tid = None
                    resynced_extra_srt = (synced_path, {"language": lang3, "track_name": sdl_name})

        vocals_hits = None
        cached_instrumental = None   # a whole-track Instrumental stem produced "for free"
        #   alongside a Config.stem_retranscribe vocals pass below (build_vocals_stem's
        #   also_instrumental) - handed to mute_track() so mute_fill="stems" doesn't stem the
        #   SAME track a second time; only possible when the chosen track has <=2 channels
        #   (see build_vocals_stem's docstring for why a >2ch track can't reuse this)
        if cfg.method != "dialog" and (not subs_enabled or chosen_subs is not None):
            get_transcript()   # normal case: nothing below needed a transcript yet (a subtitle
            #   was already found by embedded/PGS/VobSub, or subs are deliberately disabled) -
            #   get one now, the plain single-STT-call way
        elif subs_enabled and chosen_subs is None:
            print("  subtitles: no usable text subtitle track to clean - skipping")
            print("  [warn] no text subtitle available to cross-check the transcript against - "
                  "words the transcript mis-heard or dropped entirely can't be caught "
                  "automatically for this file (only srt_backfill's safety net is affected; "
                  "muting/bleeping still covers everything the transcript did catch). If you can "
                  "find a subtitle for this movie elsewhere, it can be used to backfill "
                  "and re-run the missed spots.")

            n_ch = int(cp.get("audio_channels") or 2)
            # Tried extending this to cfg.method == "replace" too (2026-10-21) on the
            # theory that replace's own per-hit background bed could reuse this whole-
            # track stem for free instead of re-stemming each span - reverted the same
            # day: _run_separator_pair's dual-stem invocation (single_stem=None) is a
            # DIFFERENT audio-separator call than the dedicated single_stem="Vocals"
            # pass replace's own detection transcript depends on, and switching to it
            # measurably changed the Vocals stem - enough to make Whisper's VAD miss a
            # real, borderline-quiet flagged word on two consecutive runs that had
            # caught it fine before. The background-bed RMS was already confirmed
            # identical either way (see word_replace.py / AGENTS.md), so there was no
            # real quality upside being bought - not worth risking a missed word for.
            also_instrumental = cfg.method == "mute" and cfg.mute_fill == "stems" and n_ch <= 2

            if not cfg.stem_retranscribe:
                get_transcript()
            elif stem_tool is None:
                print("  [warn] no stemmer installed - can't isolate vocals for a second "
                      "transcription pass on this file with no other safety net (see README "
                      "for one-time stemmer setup)", file=sys.stderr)
                get_transcript()
            elif js is None:
                # Nothing above ever needed a transcript - no embedded/sidecar/PGS/VobSub/
                # OpenSubtitles candidate existed anywhere at all - so THIS is knowable before
                # ever running Voice_to_Text: skip transcribing the original mix entirely and
                # transcribe the isolated vocals instead, exactly once, not twice.
                print("  subtitles: no candidate found anywhere - isolating vocals from the "
                      "audio and transcribing THAT instead of the original mix, since it's the "
                      "only detection pass this file is going to get")
                vocals_wav, cached_instrumental = build_vocals_stem(
                    ffmpeg, stem_tool, media, audio_pos, tmp, cfg,
                    also_instrumental=also_instrumental)
                js = ensure_vocals_transcript(media, vocals_wav, tmp, cfg)
            else:
                # A candidate WAS found (sidecar/OpenSubtitles) and already cost one
                # transcription to try resyncing against - it just didn't line up. Try again on
                # the isolated vocals and merge in only what THAT catches which the first pass
                # missed entirely.
                print("  subtitles: every method above came up empty - isolating vocals from "
                      "the audio and re-transcribing, to give word detection its best possible "
                      "chance on a file with no other safety net")
                vocals_wav, cached_instrumental = build_vocals_stem(
                    ffmpeg, stem_tool, media, audio_pos, tmp, cfg,
                    also_instrumental=also_instrumental)
                vocals_js = ensure_vocals_transcript(media, vocals_wav, tmp, cfg)
                vocals_hits = scan_vocals_transcript(vocals_js, matchers)

        per_hit_outcomes = None  # only ever set for cfg.method == "replace" (see below) - defined
        #   here unconditionally so _build_report() can safely reference it for every method
        if cfg.method == "dialog":
            print("  method: dialog removal - stripping ALL dialogue (not just flagged words) "
                  "into a new (Wordless) track")
            if args.dry_run:
                print("  (dry run - stopping before ffmpeg / mkvmerge)")
                return 0
            spans, all_hits, total = [], [], 0.0
            clean_audio, used_center = dialog_remove_track(
                ffmpeg, ffprobe, media, audio_pos, cfg, chosen, tmp, stem_tool)
            clean_srt = None
        else:
            extra_hits = load_extra_spans(args.extra_spans) if args.extra_spans else None
            spans, all_hits = find_spans(js, cfg, matchers, raw_srt, extra_hits, vocals_hits,
                                         media=media, tools=tools, tmp=tmp)
            total = sum(e - s for s, e, _ in spans)
            print(f"  flagged: {len(all_hits)} hit(s) -> {len(spans)} span(s) to {cfg.method}, {total:.1f}s")
            for s, e, hs in spans:
                words = ", ".join(sorted({h["match"] for h in hs}))
                tag = "  [srt-only]" if hs and all(h.get("source") == "srt-backfill" for h in hs) else ""
                print(f"    {fmt_hms(s)} - {fmt_hms(e)}  {words}{tag}")

            if cfg.stt_only:
                if pgs_source_track is not None:
                    subs_source = "pgs_ocr"
                elif vobsub_source_track is not None:
                    subs_source = "vobsub_ocr"
                elif resynced_extra_srt is not None:
                    subs_source = "sidecar"
                elif chosen_subs is not None:
                    subs_source = "embedded"
                else:
                    subs_source = None
                report_path = media.with_name(f"{media.stem}.flags.json")
                report_path.write_text(json.dumps({
                    "source": str(media),
                    "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "transcript": str(js),
                    "subtitle_backfill_source": subs_source,
                    "hits": len(all_hits),
                    "hits_from_srt_backfill": sum(
                        1 for h in all_hits if h.get("source") == "srt-backfill"),
                    "spans": [{"start": round(s, 3), "end": round(e, 3),
                               "matches": sorted({h["match"] for h in hs})} for s, e, hs in spans],
                }, indent=2), encoding="utf-8")
                print(f"  stt-only: wrote {report_path.name} ({len(all_hits)} hit(s), "
                      f"subtitle backfill source: {subs_source or 'none found locally'}) - "
                      f"no audio changed, nothing replaced")
                return 0

            new_words = sorted({h["match"].lower() for s, e, hs in spans for h in hs})
            if stale_audio_ids:
                prev_report = final_dest.parent / f"{final_dest.stem}{report_tag}.bleeps.json"
                old_words = _load_prev_flagged_words(prev_report)
                if old_words is not None and old_words == new_words and not args.force:
                    shown = ", ".join(new_words) if new_words else "(none)"
                    print(f"  no change: a fresh detection pass flags the exact same "
                          f"{len(new_words)} word(s) the current (Cleaned) track already covers "
                          f"({shown}) - skipping rebuild (--force to replace anyway)")
                    return 0
                if old_words is not None and old_words != new_words:
                    added = sorted(set(new_words) - set(old_words))
                    removed = sorted(set(old_words) - set(new_words))
                    print(f"  change detected vs. the current (Cleaned) track: "
                          f"+{added or '[]'} -{removed or '[]'} - rebuilding")
                elif args.force:
                    print("  --force: rebuilding regardless of whether the flagged words changed")

            if not spans:
                if stale_audio_ids:
                    print("  nothing flagged on this pass - leaving the existing (Cleaned) track "
                          "as-is (nothing to rebuild it from)")
                elif args.record_clean:
                    report = final_dest.parent / f"{final_dest.stem}{report_tag}.bleeps.json"
                    report.write_text(json.dumps({
                        "source": str(media),
                        "output": None,
                        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "hits": len(all_hits),
                        "hits_from_srt_backfill": sum(
                            1 for h in all_hits if h.get("source") == "srt-backfill"),
                        "hits_from_vocals_stem": sum(
                            1 for h in all_hits if h.get("source") == "vocals-stem"),
                        "spans": [],
                    }, indent=2), encoding="utf-8")
                    print(f"  nothing flagged - wrote empty {report.name} (--record-clean)")
                else:
                    print("  nothing flagged - no output written")
                return 0
            if args.dry_run:
                print("  (dry run - stopping before ffmpeg / mkvmerge)")
                return 0

            src_codec = None
            if cfg.method == "cut":
                src_audio_streams = [s for s in probe_streams(ffprobe, media) if s.get("codec_type") == "audio"]
                if audio_pos < len(src_audio_streams):
                    src_codec = src_audio_streams[audio_pos].get("codec_name")

            lossless_splice = False
            used_center = None
            if cfg.method == "bleep":
                clean_audio = bleep_track(ffmpeg, media, audio_pos, spans, cfg, chosen, tmp)
            elif cfg.method == "mute":
                if cfg.mute_fill == "stems":
                    ckpt_dir, resumed = _mute_checkpoint_dir(out_dir, media, audio_pos, spans, cfg)
                    if resumed:
                        print(f"  [note] resuming from a previous interrupted attempt - reusing "
                              f"any already-stemmed span(s) found in {ckpt_dir.name}")
                    if cached_instrumental is None:
                        cached_instrumental = _reuse_existing_wordless_instrumental(
                            ffmpeg, media, tracks_all, chosen, cp, cfg, tmp)
                clean_audio, used_center = mute_track(ffmpeg, ffprobe, media, audio_pos, spans, cfg,
                                                      chosen, tmp, stem_tool, cached_instrumental,
                                                      ckpt_dir=ckpt_dir)
            elif cfg.method == "replace":
                if str(HERE) not in sys.path:
                    sys.path.insert(0, str(HERE))
                import word_replace
                clean_audio, per_hit_outcomes = word_replace.replace_track(
                    ffmpeg, ffprobe, media, audio_pos, spans, cfg, chosen, tmp, js,
                    stem_tool=stem_tool, cached_whole_instrumental=cached_instrumental,
                    stem_clip_fn=stem_clip_all_channels)
            elif src_codec == "mp3":
                clean_audio, src_dur, new_dur = mp3_splice_cut(ffmpeg, ffprobe, media, audio_pos, spans, tmp)
                lossless_splice = True
                print(f"  lossless splice (mp3, no re-encode): {src_dur:.1f}s -> {new_dur:.1f}s")
            else:
                clean_audio, _ext = cut_track(ffmpeg, ffprobe, media, audio_pos, spans, cfg, tmp)

            clean_srt = None
            if pgs_source_track is not None:
                # The source track is bitmap (PGS), not text - redact flagged
                # words DIRECTLY IN THE IMAGE (same wordlist match, same span
                # overlap test as censor_srt below) rather than muxing in a
                # text conversion. raw_srt/the OCR'd text above was only ever
                # needed for srt_backfill; the (Cleaned) track that actually
                # gets muxed in stays image-based. See pgs_ocr.censor_pgs_track.
                clean_sup = tmp / "clean.sup"
                pgs_stats = pgs_ocr.censor_pgs_track(
                    pgs_cache["sup_path"], pgs_cache["json_path"], spans, matchers,
                    clean_sup, subs_pad=cfg.subs_pad)
                clean_srt = clean_sup
                subs_stats = {"words_redacted": pgs_stats["words_redacted"]}
                print(f"  subtitles (PGS bitmap): {pgs_stats['words_redacted']} word(s) redacted "
                      f"directly in the image across {pgs_stats['display_sets_touched']} display "
                      f"set(s)")
            elif vobsub_source_track is not None:
                # Same idea as the PGS branch above, for a VobSub (DVD
                # bitmap) source - see vobsub_ocr.censor_vobsub_track.
                clean_idx = tmp / "clean.idx"
                vobsub_stats = vobsub_ocr.censor_vobsub_track(
                    vobsub_cache["idx_path"], vobsub_cache["sub_path"], vobsub_cache["json_path"],
                    spans, matchers, clean_idx, subs_pad=cfg.subs_pad)
                clean_srt = clean_idx
                subs_stats = {"words_redacted": vobsub_stats["words_redacted"]}
                print(f"  subtitles (VobSub bitmap): {vobsub_stats['words_redacted']} word(s) "
                      f"redacted directly in the image across {vobsub_stats['entries_touched']} "
                      f"entries")
            elif raw_srt is not None:
                if cfg.method == "replace":
                    # Each flagged occurrence got its own independent outcome
                    # (a real donor clip, a synthesized+voice-converted render,
                    # or a mute fallback) from word_replace.replace_track()
                    # above - the subtitle needs to show whichever word (or
                    # nothing, for a muted occurrence) actually ended up in
                    # the audio, not a single fixed mask for every match.
                    new_text, ncues, nwords = word_replace.censor_srt_with_replacements(
                        raw_srt.read_text(encoding="utf-8-sig"), spans, matchers,
                        per_hit_outcomes, cfg.subs_pad)
                    action = "replaced (or removed, where muted)"
                else:
                    # mute: audio has no audible trace of the word left, so the
                    # subtitle removes it entirely rather than visibly marking
                    # it; bleep: the word is audibly replaced by a tone, so the
                    # subtitle marks it the same way with subs_mask ("***").
                    subs_mask = "" if cfg.method == "mute" else cfg.subs_mask
                    new_text, ncues, nwords = censor_srt(
                        raw_srt.read_text(encoding="utf-8-sig"), spans, matchers,
                        subs_mask, cfg.subs_pad)
                    action = "removed" if subs_mask == "" else f"masked ({subs_mask!r})"
                clean_srt = tmp / "clean.srt"
                clean_srt.write_text(new_text, encoding="utf-8")
                subs_stats = {"cues": ncues, "words": nwords}
                print(f"  subtitles: {nwords} word(s) {action} across {ncues} cue(s)")

        report = final_dest.parent / f"{final_dest.stem}{report_tag}.bleeps.json"

        def _build_report() -> dict:
            return {
                "source": str(media),
                "output": str(final_dest),
                "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "method": cfg.method,
                "beep_hz": cfg.beep_hz if cfg.method == "bleep" else None,
                "beep_gain_db": cfg.beep_gain_db if cfg.method == "bleep" else None,
                "pad_start": cfg.pad_start if cfg.method != "dialog" else None,
                "pad_end": cfg.pad_end if cfg.method != "dialog" else None,
                "hits": len(all_hits),
                "hits_from_srt_backfill": sum(1 for h in all_hits if h.get("source") == "srt-backfill"),
                "hits_from_vocals_stem": sum(1 for h in all_hits if h.get("source") == "vocals-stem"),
                "subtitles": subs_stats,
                "lossless_splice": lossless_splice if cfg.method == "cut" else None,
                "id3_tags": id3_info if cfg.method == "cut" else None,
                "used_center_channel_trick": used_center,
                "replace_outcomes": per_hit_outcomes if cfg.method == "replace" else None,
                "spans": [{"start": round(s, 3), "end": round(e, 3),
                           "matches": sorted({h["match"] for h in hs})} for s, e, hs in spans],
            }

        # Same lineage-scoping as stale_audio_ids above (computed once chosen is known, before
        # the TemporaryDirectory block), now that chosen_subs has settled into its final value -
        # every synthetic dict assigned to it above (OpenSubtitles/sidecar/subdl/CC-608 fallback)
        # always carries "properties": {"track_name": ...}, so _own_output_base_name() works the
        # same way on it as on a real container track. Nothing to scope when this run never
        # settled on a subtitle source at all (chosen_subs still None) - any existing cleaned
        # subtitle track is left untouched, same as a different-lineage audio track.
        stale_subs_ids: list = []
        if chosen_subs is not None:
            subs_suffixes = (cfg.track_name_suffix, cfg.faith_track_suffix,
                             OPENSUBS_TRACK_SUFFIX, SIDECAR_TRACK_SUFFIX, SUBDL_TRACK_SUFFIX)
            this_subs_base = _own_output_base_name(chosen_subs)
            stale_subs_ids = [t["id"] for t in tracks_all if t["id"] in stale_ids and t["type"] == "subtitles"
                              and _stale_track_base_name(t, subs_suffixes) == this_subs_base]

        id3_info = None
        if cfg.method == "cut":
            shutil.copy2(clean_audio, build_path)
            print(f"  cut {total:.1f}s of flagged audio out of the file (no alt track - "
                  f"the duration changed)")
            if src_codec == "mp3":
                id3_info = preserve_id3_tags(media, build_path, spans)
                if id3_info.get("copied"):
                    print(f"  id3 tags: {id3_info['frames']} frame(s) carried over from the source"
                          + (f", {id3_info['chapters_remapped']} chapter mark(s) remapped"
                             if id3_info["chapters_remapped"] else ""))
                else:
                    print(f"  [warn] id3 tags NOT copied ({id3_info.get('reason')})", file=sys.stderr)
            if args.keep_temp and (tmp / "filter.txt").is_file():
                shutil.copy2(tmp / "filter.txt", out_dir / f"{media.stem}.filter.txt")
        elif cfg.method == "dialog":
            try:
                report.write_text(json.dumps(_build_report(), indent=2), encoding="utf-8")
            except OSError:
                pass
            remux(mkvmerge, media, tracks, cfg, build_path, clean_audio, chosen, None, None,
                  audio_suffix=cfg.dialog_track_suffix, audio_default=cfg.dialog_track_default,
                  exclude_audio_ids=stale_audio_ids, exclude_subs_ids=stale_subs_ids)
            if args.keep_temp:
                shutil.copy2(clean_audio, out_dir / f"{media.stem}{name_suffix}{clean_audio.suffix}")
                if (tmp / "filter.txt").is_file():
                    shutil.copy2(tmp / "filter.txt", out_dir / f"{media.stem}.filter.txt")
        else:
            try:
                report.write_text(json.dumps(_build_report(), indent=2), encoding="utf-8")
            except OSError:
                pass
            remux(mkvmerge, media, tracks, cfg, build_path,
                  clean_audio, chosen, clean_srt, chosen_subs,
                  audio_default=is_primary_audio, place_before_source=not is_primary_audio,
                  exclude_audio_ids=stale_audio_ids, exclude_subs_ids=stale_subs_ids,
                  extra_srt=resynced_extra_srt)
            if args.keep_temp:
                shutil.copy2(clean_audio, out_dir / f"{media.stem}{cfg.track_name_suffix}{clean_audio.suffix}")
                if (tmp / "filter.txt").is_file():  # not written by mute_track's stemmed-splice path
                    shutil.copy2(tmp / "filter.txt", out_dir / f"{media.stem}.filter.txt")
                if clean_srt:
                    shutil.copy2(clean_srt, out_dir / f"{media.stem}{cfg.track_name_suffix}{clean_srt.suffix}")

        # Build succeeded - now, and only now, touch the source. Stage the
        # finished build next to the destination FIRST (this can be a slow
        # cross-drive copy if out_dir's drive differs from media's - e.g. a
        # scratch dir on D: for a source on J:) while the original is still
        # completely untouched; only once that's safely on disk do we move
        # the pre-clean original to the Recycle Bin (recoverable, never a
        # hard delete) and rename staging over it - a same-drive rename,
        # about as close to atomic as this gets. Done while `tmp` is still
        # alive, before the TemporaryDirectory context below tears it down.
        staging = final_dest.with_name(final_dest.name + ".pf-staging")
        shutil.move(str(build_path), str(staging))
        print(f"  moving original to the Recycle Bin: {media}")
        send_to_recycle_bin(media)
        staging.replace(final_dest)

    report.write_text(json.dumps(_build_report(), indent=2), encoding="utf-8")

    if ckpt_dir is not None:
        # Only reached on a full, successful run - a kill/crash/exception never gets here, which
        # is exactly what leaves the checkpoint dir behind for the next attempt to resume from.
        shutil.rmtree(ckpt_dir, ignore_errors=True)

    print(f"  wrote: {final_dest}")
    print(f"         {report.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
