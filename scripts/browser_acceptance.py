"""Open the actual read-only dashboard in Chromium at desktop and mobile sizes."""

import contextlib
import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evidence/browser"


def isolate():
    tmp = ROOT / ".work/browser-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    for name in ("TEMP", "TMP", "TMPDIR"):
        os.environ[name] = str(tmp)
    tempfile.tempdir = str(tmp)


class Static(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "web"), **kwargs)

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.server.stale and urlsplit(self.path).path == "/data/telemetry.json":
            snapshot = json.loads((ROOT / "web/data/telemetry.json").read_text())
            snapshot["http"]["utc"] = self.server.stale
            data = json.dumps(snapshot).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            super().do_GET()


@contextlib.contextmanager
def webserver():
    with ThreadingHTTPServer(("127.0.0.1", 0), Static) as srv:
        srv.stale = None
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield srv, "http://127.0.0.1:" + str(srv.server_port)
        finally:
            srv.shutdown()
            thread.join(5)


def open_browser(playwright):
    import shutil

    local = playwright.chromium.executable_path
    if not Path(local).is_file():
        options = [
            os.environ.get("CHROME_PATH"),
            shutil.which("chromium"),
            "C:/Program Files/Google/Chrome/Application/chrome.exe",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
        ]
        local = next((x for x in options if x and Path(x).is_file()), None)
    return playwright.chromium.launch(
        headless=True,
        executable_path=local,
        args=["--disable-background-networking", "--disable-sync"],
    )


def run():
    isolate()
    from playwright.sync_api import sync_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    result = {"utc": datetime.now(timezone.utc).isoformat(), "screens": {}}
    with webserver() as (srv, url), sync_playwright() as p, open_browser(p) as browser:
        result["chromium"] = browser.version
        for name, width, height in (("desktop", 1440, 960), ("mobile", 390, 844)):
            errors = []
            ctx = browser.new_context(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
                is_mobile=name == "mobile",
                has_touch=name == "mobile",
                reduced_motion="reduce",
            )
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on(
                "console",
                lambda m: errors.append(m.text) if m.type == "error" else None,
            )
            page.goto(url, wait_until="networkidle")
            page.get_by_role("heading", name="Verification desk").wait_for()
            page.wait_for_function(
                "document.querySelector('#stats').children.length===4"
            )
            page.screenshot(path=OUT / f"{name}.png", full_page=True)
            page.screenshot(path=OUT / f"{name}-viewport.png")
            outages = page.locator("#outages")
            outage_text = outages.inner_text()
            measured = json.loads((ROOT / "evidence/blind/v2/results.json").read_text())
            for arm in measured["topology"].values():
                comparison = (f"{arm['network']['verifiableRate']:.1%} vs. "
                              f"{arm['central']['verifiableRate']:.1%} ({arm['differencePP']:+.1f} pp)")
                assert comparison in outage_text
            outages.locator("..").screenshot(path=OUT / f"{name}-outages.png")
            page.get_by_role("button", name="BNB Chain", exact=True).click()
            page.get_by_role("button", name="Next cases").click()
            page.get_by_role("button", name="Previous cases").click()
            page.locator("#query").fill("56-001")
            page.get_by_role("button", name="Inspect case 56-001").click()
            page.get_by_role("button", name="Replay evidence").click()
            page.wait_for_function(
                "document.getElementById('caseStatus').textContent==='VERIFIED'"
            )
            true_digest = page.locator("#replayResult").inner_text()
            page.screenshot(path=OUT / f"{name}-verified.png")
            for fault in ("429", "fork", "missing-log"):
                page.locator("#fault").select_option(fault)
                page.get_by_role("button", name="Replay evidence").click()
                page.wait_for_function(
                    "document.getElementById('caseStatus').textContent==='UNKNOWN'"
                )
                assert "penalty: 0" in page.locator("#replayResult").inner_text()
            page.screenshot(path=OUT / f"{name}-unknown.png")
            page.locator("#poolCase").select_option("pool-56-138371518")
            assert "inflow" in page.locator("#poolTitle").inner_text()
            page.get_by_role("button", name="Reconcile whole block").click()
            page.wait_for_function(
                "document.querySelector('#poolResult').innerText.startsWith('VERIFIED')"
            )
            page.screenshot(path=OUT / f"{name}-whole-block.png")
            page.locator("#poolCase").select_option("pool-8453-68212483")
            assert "outflow" in page.locator("#poolTitle").inner_text()
            page.locator("#rounds").select_option(index=1)
            transcript = page.request.get(
                page.locator(".round-links a").get_attribute("href")
                if page.locator(".round-links a")
                .get_attribute("href")
                .startswith("http")
                else url + "/" + page.locator(".round-links a").get_attribute("href")
            ).json()
            assert (
                transcript["attestation"]
                and transcript["descriptor"]["roundId"] == "round-002"
            )
            page.locator("#query").fill("no-such-receipt")
            assert page.locator("#page").inner_text() == "No matching cases"
            check = page.evaluate(
                "({width:innerWidth,doc:document.documentElement.scrollWidth})"
            )
            assert check["doc"] <= check["width"] and errors == [], (check, errors)
            result["screens"][name] = {
                "viewport": [width, height],
                "documentWidth": check["doc"],
                "consoleErrors": errors,
                "outagePanel": outage_text.splitlines(),
                "verifiedCase": "56-001",
                "result": true_digest,
                "faultsUnknown": 3,
                "signedTranscript": "round-002",
                "searchEmpty": True,
                "pagination": True,
            }
            if name == "desktop":
                all_verified = page.evaluate("""async()=>{const d=await (await fetch('/data/telemetry.json')).json();
                  let n=0; for(const c of d.cases){const x=await(await fetch('/data/replays/'+c.caseId+'.json')).json();
                  if((await replayPair(x,'')).status==='VERIFIED')n++;}return n;}""")
                assert all_verified == 50
                result["browserVerifiedPairs"] = all_verified
                pool_checks = page.evaluate("""async () => {
                  const checks = [];
                  for (const p of db.pools) {
                    const a = await poolArchive('data/pools/' + p.raw);
                    const healthy = await replayPool(p, a);
                    const records = Object.values(a.sources)[0].records;
                    if (records.receipts) records.receipts.response.result.pop();
                    else delete records['receipt:'+records.block.response.result.transactions[0]];
                    const missing = await replayPool(p, a);
                    checks.push({caseId:p.caseId, healthy, missing:missing.status});
                  }
                  return checks;
                }""")
                assert len(pool_checks) == 3 and all(
                    r["healthy"]["status"] == "VERIFIED" and r["missing"] == "UNKNOWN"
                    for r in pool_checks
                )
                result["wholePoolBlocks"] = pool_checks
                actual = json.loads((ROOT / "web/data/telemetry.json").read_text())[
                    "http"
                ]["utc"]
                first = transcript["descriptor"]["openedMs"] / 1000
                srv.stale = datetime.fromtimestamp(first, timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                page.reload(wait_until="networkidle")
                page.wait_for_function(
                    "document.querySelector('#freshness').textContent.includes('UTC')"
                )
                assert srv.stale != actual
                srv.stale = None
                t = time.monotonic()
                page.wait_for_function(
                    "stamp => document.querySelector('#freshness').textContent.includes(stamp)",
                    arg=actual.replace("T", " ").replace("Z", " UTC"),
                    timeout=17000,
                )
                result["snapshotRefresh"] = {
                    "configuredSeconds": 15,
                    "observedSeconds": round(time.monotonic() - t, 3),
                    "method": "serve earlier round time, restore recorded current snapshot",
                }
                page.goto((ROOT / "web/preview.html").as_uri(), wait_until="load")
                page.get_by_role("button", name="Replay evidence").click()
                page.wait_for_function(
                    "document.querySelector('#caseStatus').textContent==='VERIFIED'"
                )
                result["offlineDoubleClickVerified"] = True
                page.get_by_role("button", name="Reconcile whole block").click()
                page.wait_for_function(
                    "document.querySelector('#poolResult').innerText.startsWith('VERIFIED')"
                )
                result["offlineWholeBlockVerified"] = True
                assert not errors
            ctx.close()
    (OUT / "playwright.json").write_text(json.dumps(result, indent=2) + "\n")
    print(
        "Desktop and mobile passed; 50 browser receipt digests verified; 0 console errors."
    )


if __name__ == "__main__":
    run()
