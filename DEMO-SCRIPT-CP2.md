# Checkpoint 2 walkthrough

The video opens on BNB Chain block 138,371,518. A swap paid out BSC-USD, while the pool's balance increased by 0.098148765283065742 BSC-USD across the block. The recording shows the dashboard replaying the two provider captures.

| Scene | Action in the recording |
|---|---|
| Pool movement | Reconcile 121 transactions and 763 logs. Inspect the verified inflow. |
| Receipt | Choose BNB Chain receipt 56-001. Locate the transfer by transaction hash and log index. |
| Verification | Replay the archived evidence from both providers. |
| Missing evidence | Remove a log on one side. Replay and inspect the suspended settlement. |
| Settlement | Read the three miner weights from the local rehearsal. |
| Audit | Select a round and inspect its signed transcript link. |
| Economics | In 200 synthetic cases, compare three independently provisioned miners with a single-provider central runner. Verifiable replies were 69.5% versus 49% in the rate-limit scenario and 65% versus 43.5% in the operator-outage scenario. Matched access tied. |

Play the [1080p recording](evidence/media/verify-subnet-cp2.mp4) or read the [timed English captions](evidence/media/cp2-en.srt). The [narration](demo/narration.json) drives the English neural voice. Captions are both burned in and available as a selectable track.

To record it again, install FFmpeg with libass and a Chromium browser, put FFmpeg and ffprobe on PATH, and run the following command. The speech synthesis step contacts Microsoft's Edge speech service.

```sh
uv run --no-project --python 3.12 --with edge-tts --with playwright python scripts/record_demo.py
```
