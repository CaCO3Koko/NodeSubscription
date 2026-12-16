"""Fetch the pinned aggregation, checker and probe artifacts and verify hashes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import time
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / "upstream"


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def download(item: dict, archive_key: str = "archive", hash_key: str = "sha256") -> Path:
    url = item["url"]
    if not url.startswith("https://"):
        raise ValueError("upstream URL must use HTTPS")
    dest = ROOT / item[archive_key]
    expected = item[hash_key].lower()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and digest(dest) == expected:
        print("cached", dest.name)
        return dest
    partial = dest.with_name(dest.name + ".part")
    for attempt in range(1, 4):
        print("fetching", dest.name, "attempt", attempt, flush=True)
        req = urllib.request.Request(url, headers={"User-Agent": "NodeSubscription-upstream/1"})
        try:
            with urllib.request.urlopen(req, timeout=60) as response, partial.open("wb") as out:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    out.write(block)
            break
        except Exception as exc:
            partial.unlink(missing_ok=True)
            if attempt == 3:
                raise
            print("download retry after", type(exc).__name__, flush=True)
            time.sleep(3 * attempt)
    actual = digest(partial)
    if actual != expected:
        partial.unlink(missing_ok=True)
        raise RuntimeError("archive checksum mismatch: " + dest.name)
    os.replace(partial, dest)
    print("verified", dest.name, actual)
    return dest


def extract_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    base = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            raw = info.filename.replace("\\", "/")
            rel = PurePosixPath(raw)
            if rel.is_absolute() or ".." in rel.parts or ":" in raw:
                raise RuntimeError("unsafe archive member")
            target = (dest.joinpath(*rel.parts)).resolve()
            if not target.is_relative_to(base):
                raise RuntimeError("archive member escapes destination")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)


def prepare_aggregator(item: dict) -> None:
    archive = download(item)
    target = UPSTREAM / "aggregator" / "source"
    if (target / "subscribe").is_dir():
        print("present aggregator/source")
        return
    stage = UPSTREAM / "aggregator.extracting"
    if stage.exists():
        shutil.rmtree(stage)
    extract_zip(archive, stage)
    roots = [p for p in stage.iterdir() if p.is_dir()]
    if len(roots) != 1 or not (roots[0] / "subscribe").is_dir():
        raise RuntimeError("unexpected aggregator archive layout")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(roots[0], target)
    shutil.rmtree(stage)
    print("extracted aggregator/source")


def prepare_subs_check(item: dict) -> None:
    archive = download(item)
    target = UPSTREAM / "subs-check"
    exe = target / "subs-check.exe"
    if exe.is_file():
        print("present subs-check.exe")
        return
    stage = UPSTREAM / "subs-check.extracting"
    if stage.exists():
        shutil.rmtree(stage)
    extract_zip(archive, stage)
    if not (stage / "subs-check.exe").is_file():
        raise RuntimeError("unexpected subs-check archive layout")
    target.mkdir(parents=True, exist_ok=True)
    for child in stage.iterdir():
        os.replace(child, target / child.name)
    shutil.rmtree(stage)
    print("extracted subs-check.exe")


def prepare_mihomo(item: dict) -> None:
    archive = download(item, "archive", "archive_sha256")
    target = (ROOT / item["path"]).resolve()
    if not target.is_relative_to(ROOT):
        raise RuntimeError("probe path escapes project")
    expected = item["sha256"].lower()
    stage = UPSTREAM / "mihomo-probe.extracting"
    if stage.exists():
        shutil.rmtree(stage)
    extract_zip(archive, stage)
    exes = [p for p in stage.rglob("*.exe") if p.is_file()]
    if len(exes) != 1:
        raise RuntimeError("unexpected mihomo archive layout")
    actual = digest(exes[0])
    if actual != expected:
        shutil.rmtree(stage)
        raise RuntimeError("mihomo executable checksum mismatch")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(exes[0], target)
    shutil.rmtree(stage)
    print("installed verified mihomo probe", expected)


def main() -> int:
    UPSTREAM.mkdir(exist_ok=True)
    lock = json.loads((ROOT / "upstream.lock.json").read_text(encoding="utf-8"))
    prepare_aggregator(lock["aggregator"])
    prepare_subs_check(lock["subs_check"])
    prepare_mihomo(lock["mihomo_probe"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("UPSTREAM PREPARATION FAILED:", type(exc).__name__, str(exc), file=sys.stderr)
        raise SystemExit(1)
