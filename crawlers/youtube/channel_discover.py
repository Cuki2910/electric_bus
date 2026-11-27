"""Tìm video theo kênh: kênh có >=MIN video đã được nhận -> liệt kê toàn bộ uploads -> cổng lọc.
Rẻ (1 quota/lần, không dùng search.list). Chạy: python -m crawlers.youtube.channel_discover [MIN]
Video mới lưu state=accepted; worker tự crawl comment ở lượt kế tiếp."""
import sys
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from crawlers.baseline_runner import OUT_DIR
from crawlers.baseline_store import BaselineStore
from crawlers.electric_bus.config import post_in_window
from crawlers.topics import co_thanh_pho_khac, gate_electric_bus_vietnam, matched_groups
from crawlers.youtube import crawl_youtube as yt

def get(path, params):
    # ponytail: retry lỗi mạng 5 lần; quota/API error vẫn ném ra.
    for i in range(5):
        try:
            return yt._api_get(path, params)
        except OSError:
            time.sleep(5 * (i + 1))
    return yt._api_get(path, params)


MIN = int(sys.argv[1]) if len(sys.argv) > 1 else 3
store = BaselineStore(base_dir=OUT_DIR)
known = {r[0] for r in store.conn.execute("SELECT context_id FROM contexts WHERE platform='youtube'")}
accepted = [r[0] for r in store.conn.execute(
    "SELECT context_id FROM contexts WHERE platform='youtube' AND verdict='accept'")]

chan = Counter()
for i in range(0, len(accepted), 50):
    data = get("videos", {"part": "snippet", "id": ",".join(accepted[i:i + 50]), "maxResults": 50})
    chan.update(it["snippet"]["channelId"] for it in data.get("items", []))
chans = [c for c, n in chan.items() if n >= MIN]
print(f"{len(chan)} kênh; {len(chans)} kênh có >={MIN} video được nhận", flush=True)

new = acc = 0
for cid in chans:
    up = get("channels", {"part": "contentDetails", "id": cid})["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    token = None
    while True:
        p = {"part": "snippet", "playlistId": up, "maxResults": 50}
        if token:
            p["pageToken"] = token
        data = get("playlistItems", p)
        for it in data.get("items", []):
            s = it["snippet"]
            vid = s["resourceId"]["videoId"]
            if vid in known or not post_in_window(s.get("publishedAt")):
                continue
            known.add(vid)
            title, desc = s.get("title", ""), s.get("description", "")
            verdict, reason = gate_electric_bus_vietnam(title, desc)
            store.upsert_context({
                "platform": "youtube", "context_id": vid,
                "source_url": f"https://www.youtube.com/watch?v={vid}",
                "post_title": title, "post_context": f"{title}\n{desc}".strip(),
                "post_published_at_raw": s.get("publishedAt", ""), "post_published_at": s.get("publishedAt", ""),
                "verdict": verdict, "reason": reason, "metadata_resolved": 1,
                "matched_groups": ",".join(matched_groups(title + " " + desc)),
                "co_thanh_pho_khac": int(co_thanh_pho_khac(title, desc)),
                "discovery_source": "channel", "discovery_query": cid,
                "state": "accepted" if verdict == "accept" else "rejected",
                "crawled_at": datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).isoformat(),
            })
            new += 1
            acc += verdict == "accept"
        token = data.get("nextPageToken")
        if not token:
            break
    print(f"{cid}: tổng mới {new}, được nhận {acc}", flush=True)
print(f"XONG: {new} video mới, {acc} được nhận")
