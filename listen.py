"""Writes down what is said in a video, on this computer (no internet, no account). server.py starts it for automatic
subtitles when the speech model is installed (pc/README.md says how).

  python listen.py <folder with faster-whisper> <model folder> <ffmpeg> <sound or video file> <threads> [translate]

"-" as the file: the video comes in through stdin, for a file that is still being uploaded.

Prints one JSON line per sentence, as soon as it is known: {"start", "end", "text", "words": [[start, end, word, how sure 0..1]]},
{"language"} once, {"at"} after each part, and {"sure"} at the end (about -0.2: heard well, under -0.65: much of it is guessed). It is a program of its own, so its memory is free again when it is done, and the server
can stop it at any time."""
import json
import os
import subprocess
import sys

RATE, PART = 16000, 150      # samples a second; seconds of sound at a time (0.4 GB of memory; 600 would need 3 GB)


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
    m = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=int(threads), local_files_only=True)
    quick = BatchedInferencePipeline(m)     # three pieces at a time: the same words in about 3/4 of the time (6 would only need more memory)
    sure = [0.0, 0.0]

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

    def write_down(sound, at, lang):
        """One part of the sound, which starts at the time `at` in the video. Gives back its language."""
        segs, info = quick.transcribe(sound, task=task, language=lang, beam_size=1, batch_size=3, vad_filter=True,
                                      vad_parameters={"min_silence_duration_ms": 400}, word_timestamps=True, condition_on_previous_text=False)
        n = 0
        for s in checked(segs, sound, lang or info.language):
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            if not n and not lang:
                say(language=info.language)
            n += 1
            sure[0] += s.avg_logprob * (s.end - s.start)
            sure[1] += s.end - s.start
            words = [[float(w.start), float(w.end), w.word, round(float(w.probability), 2)] for w in s.words or []]
            if words:
                words[0][0] = heard(sound, words[0][0], words[0][1])
            words = [[round(a + at, 2), round(b + at, 2), w, p] for a, b, w, p in words]
            say(start=words[0][0] if words else round(float(s.start) + at, 2), end=round(float(s.end) + at, 2), text=s.text.strip(), words=words)
        return lang or (info.language if n else None)

    # first_pts=0: silence is put before sound that starts late, so the times are the video's own times. In a TV recording
    # (.ts, .mpg) ffmpeg only knows that the sound is late when it reads the picture too.
    head = b""
    if not live:
        with open(src, "rb") as f:
            head = f.read(200)
    tv = live or head[:4] == b"\0\0\1\xba" or head[:1] == b"\x47" == head[188:189] or head[4:5] == b"\x47" == head[196:197]
    p = subprocess.Popen([ffmpeg, "-v", "error"] + guard + ["-i", "pipe:0" if live else src, "-map", "0:a:0", "-af", "aresample=%d:async=1:first_pts=0" % RATE,
                          "-ac", "1", "-f", "s16le", "-"] + (["-map", "0:V:0?", "-c", "copy", "-f", "null", "-"] if tv else []), stdout=subprocess.PIPE, stdin=None if live else subprocess.DEVNULL)
    # part by part, so a long film needs no more memory than a short one
    rest, at, lang, more = np.zeros(0, np.float32), 0.0, None, True
    while more:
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
