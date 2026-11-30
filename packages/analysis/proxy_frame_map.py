"""將轉碼器記錄的輸入與輸出時間戳轉成可查詢的對應表。"""
from fractions import Fraction
import gzip
import json
from pathlib import Path


def mux_frame_map(raw_stats: Path, destination: Path) -> None:
    pairs: dict[int, int] = {}
    with raw_stats.open() as stats:
        for line in stats:
            source, source_base, proxy, proxy_base = line.split()
            if int(source) < 0 or int(proxy) < 0:
                raise ValueError("轉碼器缺少可用的原片／代理影格對應")
            source_pts = round(int(source) * Fraction(source_base) * 1_000_000)
            proxy_pts = round(int(proxy) * Fraction(proxy_base) * 1_000_000)
            if proxy_pts in pairs and pairs[proxy_pts] != source_pts:
                raise ValueError("同一代理影格有矛盾的來源記錄")
            pairs[proxy_pts] = source_pts
    if not pairs:
        raise ValueError("代理影片沒有影格對應")
    with gzip.open(destination, "wt", encoding="utf-8") as handle:
        json.dump({"version": 1, "frames": sorted(pairs.items())}, handle, separators=(",", ":"))


def load_proxy_pts(path: Path, proxy_pts: list[int]) -> list[int | None]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        document = json.load(handle)
    if document.get("version") != 1:
        raise ValueError("代理影格對應版本不支援")
    mapping = dict(document["frames"])
    return [mapping.get(pts) for pts in proxy_pts]
