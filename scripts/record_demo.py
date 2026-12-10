"""Record dashboard actions with Edge neural narration and synchronized captions."""

import asyncio
import json
import subprocess
import time
import wave

from browser_acceptance import ROOT, isolate, open_browser, webserver

MEDIA = ROOT / "evidence/media"
WORK = ROOT / ".work/media"
VOICE = "en-US-AndrewNeural"


def stamp(seconds):
    millis = int(round(seconds * 1000))
    return f"{millis // 3600000:02}:{millis // 60000 % 60:02}:{millis // 1000 % 60:02},{millis % 1000:03}"


async def make_audio(parts):
    import edge_tts

    tracks = WORK / "voice"
    tracks.mkdir(exist_ok=True)
    cursor = 0.0
    captions = []
    times = []
    with wave.open(str(WORK / "narration.wav"), "wb") as out:
        for i, part in enumerate(parts):
            track = tracks / part["scene"]
            speech = edge_tts.Communicate(part["text"], VOICE, boundary="SentenceBoundary")
            await speech.save(str(track.with_suffix(".mp3")), str(track.with_suffix(".jsonl")))
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(track.with_suffix(".mp3")),
                 "-ar", "24000", "-ac", "1", str(track.with_suffix(".wav"))], check=True
            )
            cues = [json.loads(line) for line in track.with_suffix(".jsonl").read_text().splitlines()]
            if not cues:
                raise ValueError(f"Missing speech timestamps for {part['scene']}")
            with wave.open(str(track.with_suffix(".wav")), "rb") as src:
                if i == 0:
                    out.setparams(src.getparams())
                rate = src.getframerate()
                gap = round(0.45 * rate)
                out.writeframes(bytes(gap * src.getsampwidth() * src.getnchannels()))
                voice = src.readframes(src.getnframes())
                duration = src.getnframes() / rate
                start = cursor + gap / rate
                out.writeframes(voice)
                for cue in cues:
                    onset = cue["offset"] / 10_000_000
                    end = min(duration, onset + cue["duration"] / 10_000_000)
                    if captions and captions[-1][1] > start + onset:
                        previous_start, _, previous_text = captions[-1]
                        captions[-1] = previous_start, start + onset, previous_text
                    captions.append((start + onset, start + end, cue["text"]))
                pause = round(0.55 * rate)
                out.writeframes(bytes(pause * src.getsampwidth() * src.getnchannels()))
                times.append(gap / rate + duration + pause / rate)
                cursor += times[-1]
    srt = (
        "\n\n".join(
            f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}"
            for i, (a, b, text) in enumerate(captions, 1)
        )
        + "\n"
    )
    (WORK / "cp2-en.srt").write_text(srt, encoding="utf-8")
    return times, cursor


def record():
    isolate()
    from playwright.sync_api import sync_playwright

    MEDIA.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    parts = json.loads((ROOT / "demo/narration.json").read_text())
    assert parts[0]["scene"] == "pool"
    durations, total = asyncio.run(make_audio(parts))
    if total > 120:
        raise ValueError(f"Recording exceeds 120 seconds ({total:.2f})")
    with webserver() as (_, url), sync_playwright() as p, open_browser(p) as browser:
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            device_scale_factor=1,
            record_video_dir=str(WORK),
            record_video_size={"width": 1920, "height": 1080},
            reduced_motion="reduce",
        )
        page = context.new_page()
        capture_start = time.monotonic()
        video = page.video
        page.goto(url, wait_until="networkidle")
        page.locator("#stats .stat").first.wait_for()
        page.wait_for_function(
            "()=>document.querySelector('#outages').textContent.includes('69.5%')"
            " && document.querySelector('#loadError').hidden"
        )
        page.evaluate("document.body.style.zoom = '1.35'")
        page.locator("#poolCase").select_option("pool-56-138371518")
        page.locator("#pools").evaluate("e=>e.scrollIntoView({block:'start'})")
        lead_in = time.monotonic() - capture_start
        for part, duration in zip(parts, durations):
            started = time.monotonic()
            scene = part["scene"]
            if scene == "inspect":
                page.locator("#explorer").evaluate(
                    "e=>e.scrollIntoView({block:'start'})"
                )
                page.get_by_role("button", name="BNB Chain", exact=True).click()
                page.get_by_role("button", name="Inspect case 56-001").click()
            elif scene in ("verify", "fault"):
                if scene == "fault":
                    page.locator("#fault").select_option("missing-log")
                page.get_by_role("button", name="Replay evidence").click()
                expected = "UNKNOWN" if scene == "fault" else "VERIFIED"
                page.wait_for_function(
                    "s=>document.getElementById('caseStatus').textContent===s",
                    arg=expected,
                )
            elif scene == "pool":
                page.locator("#pools").evaluate("e=>e.scrollIntoView({block:'start'})")
                assert "inflow" in page.locator("#poolTitle").inner_text()
                page.get_by_role("button", name="Reconcile whole block").click()
                page.wait_for_function(
                    "document.querySelector('#poolResult').innerText.startsWith('VERIFIED')"
                )
            elif scene in ("settlement", "round"):
                page.locator("#settlement").evaluate(
                    "e=>e.scrollIntoView({block:'start'})"
                )
                if scene == "round":
                    page.locator("#rounds").select_option(index=1)
                    page.locator(".round-links a").focus()
            elif scene == "economics":
                page.locator("#outages").evaluate(
                    "e=>e.closest('article').scrollIntoView({block:'center'})"
                )
                assert "69.5%" in page.locator("#outages").inner_text()
            page.wait_for_timeout(
                max(0, int((duration - time.monotonic() + started) * 1000))
            )
        page.wait_for_timeout(800)
        context.close()
        source = video.path()
    target = WORK / "verify-subnet-cp2.mp4"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        f"{lead_in:.3f}",
        "-i",
        str(source),
        "-i",
        str(WORK / "narration.wav"),
        "-i",
        str(WORK / "cp2-en.srt"),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map",
        "2:s:0",
        "-t",
        f"{total:.3f}",
        "-vf",
        "subtitles=.work/media/cp2-en.srt:force_style='FontName=Arial,FontSize=14,Outline=1,Shadow=0,MarginV=14'",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-c:s",
        "mov_text",
        "-metadata:s:s:0",
        "language=eng",
        "-metadata:s:a:0",
        "language=eng",
        "-movflags",
        "+faststart",
        str(target),
    ]
    subprocess.run(cmd, check=True, cwd=ROOT)
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(target),
            ]
        )
    )
    types = {s["codec_type"]: s for s in probe["streams"]}
    assert types["video"]["width"] == 1920 and types["video"]["height"] == 1080
    assert {"audio", "video", "subtitle"} <= set(types) and abs(
        float(probe["format"]["duration"]) - total
    ) < 1
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(target),
            "-map",
            "0:v",
            "-map",
            "0:a",
            "-f",
            "null",
            "-",
        ],
        check=True,
    )
    (MEDIA / "recording.json").write_text(
        json.dumps(
            {
                "format": "real Playwright screen capture",
                "englishVoice": f"edge-tts / {VOICE}",
                "scenes": [
                    {"name": p["scene"], "seconds": round(t, 3)}
                    for p, t in zip(parts, durations)
                ],
                "duration": total,
                "width": 1920,
                "height": 1080,
                "startupTrimSeconds": round(lead_in, 3),
                "audioCodec": types["audio"]["codec_name"],
                "subtitleCodec": types["subtitle"]["codec_name"],
                "decodedFullVideoAndAudio": True,
                "bytes": target.stat().st_size,
            },
            indent=2,
        )
        + "\n"
    )
    (WORK / "cp2-en.srt").replace(MEDIA / "cp2-en.srt")
    target.replace(MEDIA / target.name)
    print(f"1080p recording, {total:.1f} seconds, 3 tracks, full decode passed")


if __name__ == "__main__":
    record()
