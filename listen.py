"""Writes down what is said in a video, on this computer (no internet, no account). server.py starts it for automatic
subtitles when the speech model is installed (pc/README.md says how).

  python listen.py <folder with faster-whisper> <model folder> <ffmpeg> <sound or video file> <threads> [translate]

"-" as the file: the video comes in through stdin, for a file that is still being uploaded.

Prints one JSON line per sentence, as soon as it is known: {"start", "end", "text", "words": [[start, end, word, how sure 0..1]]},
{"language"} when it is known (again if a later part with more speech gives a better guess), {"at"} after each part, {"missed"}
for a time where somebody seems to talk but no words were found, also when listening twice, and {"sure"} at the end (about
-0.2: heard well, under -0.65: much of it is guessed). It is a program of its own, so its memory is free again when it is
done, and the server can stop it at any time."""
import json
import os
import queue
import subprocess
import sys
import threading
import time

RATE, PART = 16000, 150      # samples a second; seconds of sound at a time (0.4 GB of memory; 600 would need 3 GB)
LEAST = 60                   # ... and at the start of a file that is still uploading already this much


def say(**k):
    sys.stdout.write(json.dumps(k) + "\n")
    sys.stdout.flush()


def main():
    lib, model, ffmpeg, src, threads = sys.argv[1:6]
    task = "translate" if sys.argv[6:7] == ["translate"] else "transcribe"
    demuxers = os.environ.get("LISTEN_DEMUXERS", "")
    live = src == "-"
    guard = ["-nostdin", "-protocol_whitelist", "pipe" if live else "file"] + (["-format_whitelist", demuxers] if demuxers else [])
    os.environ["HF_HUB_OFFLINE"] = "1"      # everything is on the disk already
    os.environ["OMP_NUM_THREADS"] = threads
    sys.path.insert(0, lib)
    import numpy as np
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=int(threads), local_files_only=True)
    quick = BatchedInferencePipeline(m)     # three pieces at a time: the same words in about 3/4 of the time (6 would only need more memory)
    sure = [0.0, 0.0]
    extra = [0.0]           # seconds of sound that were listened to twice
    basis = [0.0]           # seconds of speech that the language was guessed from
    talk = {"min_silence_duration_ms": 400}

    def heard(sound, a, b):
        """Whisper often starts a sentence a little early: move it to where the sound really begins."""
        x = sound[int(a * RATE):int(b * RATE)]
        n = len(x) // 320
        if n < 5:
            return a
        loud = np.sqrt((x[:n * 320].reshape(n, 320) ** 2).mean(1))
        first = int(np.argmax(loud > 0.12 * loud.max()))
        return min(a + max(0, first * 0.02 - 0.04), a + 1.0, b - 0.1)

    def checked(segs, sound, lang):
        """The quick way tries every piece only once. A piece where it got stuck, saying the same words again and
        again, is heard once more the slow way; if that gets stuck too, it is left out."""
        for s in segs:
            if s.compression_ratio <= 2.4:
                yield s
                continue
            a = max(0.0, s.start - 0.2)
            again, _ = m.transcribe(sound[int(a * RATE):int((s.end + 0.2) * RATE)], task=task, language=lang, beam_size=2, temperature=[0.2, 0.6],
                                    word_timestamps=True, condition_on_previous_text=False)
            for r in again:
                if r.compression_ratio <= 2.4:
                    for w in r.words or []:
                        w.start, w.end = w.start + a, w.end + a
                    r.start, r.end = r.start + a, r.end + a
                    yield r

    def again(sound, a, b, lang):
        """Somebody talks between a and b, but nothing was written there (Whisper sometimes skips half a minute): only this
        place once more, that brings the words back."""
        extra[0] += b - a
        segs, _ = m.transcribe(sound[int(a * RATE):int(b * RATE)], task=task, language=lang, beam_size=1, best_of=1, temperature=[0.0, 0.2, 0.6], vad_filter=True,
                               vad_parameters=talk, word_timestamps=True, condition_on_previous_text=False)
        for s in segs:
            words = [[a + w.start, a + w.end, w.word, w.probability] for w in s.words or [] if a + (w.start + w.end) / 2 < b]
            if words and s.compression_ratio <= 2.4 and s.avg_logprob > -1.0:
                yield words, s.avg_logprob

    def write_down(sound, at, lang):
        """One part of the sound, which starts at the time `at` in the video. Gives back its language."""
        voice = [(v["start"] / RATE, v["end"] / RATE) for v in get_speech_timestamps(sound, VadOptions(**talk))]
        much, known = sum(y - x for x, y in voice), lang
        if basis[0] < 25 and much > basis[0]:      # a few unclear words at the start must not decide the language of a whole film
            lang = None
        segs, info = quick.transcribe(sound, task=task, language=lang, beam_size=1, batch_size=3, vad_filter=True,
                                      vad_parameters=talk, word_timestamps=True, condition_on_previous_text=False)
        n = 0

        def spoken(a, b):
            return sum(max(0.0, min(b, y) - max(a, x)) for x, y in voice)

        def write(words, logprob):
            nonlocal n
            if not n and not lang:
                say(language=info.language)
            n += 1
            sure[0] += logprob * (words[-1][1] - words[0][0])
            sure[1] += words[-1][1] - words[0][0]
            words = [[float(a), float(b), w, round(float(p), 2)] for a, b, w, p in words]
            words[0][0] = heard(sound, words[0][0], words[0][1])
            words = [[round(a + at, 2), round(b + at, 2), w, p] for a, b, w, p in words]
            say(start=words[0][0], end=words[-1][1], text="".join(w[2] for w in words).strip(), words=words)

        def fill(a, b):
            """Checks the time between two written words."""
            if b - a <= 3 or spoken(a, b) < 2 or extra[0] > 60 + (at + b) / 2:
                return
            end = a
            for words, logprob in again(sound, a, b, lang or info.language):
                if spoken(end, words[0][0]) >= 4:
                    say(missed=round(end + at, 1))
                write(words, logprob)
                end = words[-1][1]
            if spoken(end, b) >= 4:
                say(missed=round(end + at, 1))

        end = 0.0
        for s in checked(segs, sound, lang or info.language):
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            words = []
            for w in [[w.start, w.end, w.word, w.probability] for w in s.words or []] or [[s.start, s.end, s.text, 0.5]]:
                if w[0] - end > 3 and spoken(end, w[0]) >= 2:
                    if words:
                        write(words, s.avg_logprob)
                        words = []
                    fill(end, w[0])
                words.append(w)
                end = max(end, w[1])
            if words:
                write(words, s.avg_logprob)
        fill(end, len(sound) / RATE)
        if n and not lang:
            basis[0] = much
        return lang or (info.language if n else known)

    # first_pts=0: silence is put before sound that starts late, so the times are the video's own times. In a TV recording
    # (.ts, .mpg) ffmpeg only knows that the sound is late when it reads the picture too.
    head = b""
    if not live:
        with open(src, "rb") as f:
            head = f.read(200)
    tv = live or head[:4] == b"\0\0\1\xba" or head[:1] == b"\x47" == head[188:189] or head[4:5] == b"\x47" == head[196:197]
    p = subprocess.Popen([ffmpeg, "-v", "error"] + guard + ["-i", "pipe:0" if live else src, "-map", "0:a:0", "-af", "aresample=%d:async=1:first_pts=0" % RATE,
                          "-ac", "1", "-f", "s16le", "-"] + (["-map", "0:V:0?", "-c", "copy", "-f", "null", "-"] if tv else []), stdout=subprocess.PIPE, stdin=None if live else subprocess.DEVNULL)
    waiting = queue.Queue(PART)

    def arrive():
        while True:
            d = p.stdout.read(2 * RATE)      # one second
            waiting.put(d)
            if len(d) < 2 * RATE:
                return

    def take(most):
        """The next `most` seconds of sound at the most, and if more can follow. From a file that is still uploading: what is
        here already, but at least a minute with what was left over, so short videos gain too; later more, up to a whole
        part (small parts have a few more wrong words: about 1 in 200)."""
        got, by = [], None
        while len(got) < most:
            if by is None and len(rest) + len(got) * RATE >= max(LEAST, at / 2) * RATE:
                by = time.monotonic() + 0.3
            try:
                d = waiting.get(timeout=None if by is None else max(0.0, by - time.monotonic()))
            except queue.Empty:
                break
            got.append(d)
            if len(d) < 2 * RATE:
                return b"".join(got), False
        return b"".join(got), True

    if live:
        threading.Thread(target=arrive, daemon=True).start()
    # part by part, so a long film needs no more memory than a short one
    rest, at, lang, more = np.zeros(0, np.float32), 0.0, None, True
    while more:
        if live:
            raw, more = take(PART - len(rest) // RATE)
        else:
            raw = p.stdout.read((PART * RATE - len(rest)) * 2)
            more = len(raw) == (PART * RATE - len(rest)) * 2
        sound = np.concatenate([rest, np.frombuffer(raw[:len(raw) // 2 * 2], np.int16).astype(np.float32) / 32768.0])
        if not len(sound):
            break
        cut = len(sound)
        if more:     # end the part where it is quietest in its last 30 seconds, not in the middle of a word
            n = 30 * RATE // 1600
            tail = np.convolve((sound[-n * 1600:].reshape(n, 1600) ** 2).mean(1), np.ones(5), "valid")
            cut = len(sound) - n * 1600 + int(np.argmin(tail)) * 1600 + 4000
        rest = sound[cut:].copy()
        lang = write_down(sound[:cut], at, lang)
        at += cut / float(RATE)
        if at > float(os.environ.get("LISTEN_MOST") or 1e9):
            p.kill()
            sys.exit(4)
        say(at=round(at, 1))
    if not at:
        sys.exit(3)
    if sure[1]:
        say(sure=round(sure[0] / sure[1], 2))


main()
