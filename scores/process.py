#!/usr/bin/env python3
"""Put the runs that games sent in onto the leaderboards.

A game sends a run by opening an issue titled "run <track> <ms>" whose text
is JSON. This script reads the open ones, checks each run, and writes

    boards/<track>.json            best time of every player, fastest first
    ghosts/<track>/<player>.json   the run itself, for Watch and Race
    names.json                     who has which name

  process.py --data DIR --issues FILE [--facts FILE] [--owner NAME]

FILE is the JSON list of issues (as the GitHub API gives it). The result is
printed as JSON: what to do with each issue. No network is used here; the
workflow fetches the issues and closes them.
"""
import argparse, base64, json, math, os, re, struct, sys, time, zlib

TICK = 60.0
KEEP = 200                 # places kept per track
MAX_BODY = 60000
TRACK_RE = re.compile(r"^[a-z0-9_]{1,40}$")
USER_RE = re.compile(r"^[0-9a-f]{16}$")
NAME_RE = re.compile(r"^[A-Za-z0-9 _.\-]{3,16}$")


class Bad(Exception):
    pass


def decode_ghost(g):
    """The positions of a ghost: [(x, y, z), ...], one every `rate` ticks."""
    if not isinstance(g, dict):
        raise Bad("no ghost")
    data, size = g.get("data"), g.get("size")
    if not isinstance(data, str) or not isinstance(size, int) or not 0 < size < 400000:
        raise Bad("ghost has no data")
    try:
        comp = base64.b64decode(data, validate=True)
        d = zlib.decompressobj()
        raw = d.decompress(comp, 400000)
        if d.unconsumed_tail:
            raise Bad("ghost too big")
    except Bad:
        raise
    except Exception:
        raise Bad("ghost data is broken")
    # Godot's var2bytes of a PoolRealArray: type (22), count, 32-bit floats
    if len(raw) != size or len(raw) < 8:
        raise Bad("ghost data is broken")
    kind, count = struct.unpack_from("<II", raw, 0)
    if kind != 22 or count % 3 != 0 or len(raw) != 8 + 4 * count or count < 6:
        raise Bad("ghost data is broken")
    f = struct.unpack_from("<%df" % count, raw, 8)
    if not all(math.isfinite(v) and abs(v) < 5000.0 for v in f):
        raise Bad("ghost has impossible positions")
    return [f[i:i + 3] for i in range(0, count, 3)]


def check(run, facts):
    """Raises Bad for a run that can't be true. Returns 1 when it only looks odd."""
    if not isinstance(run, dict) or run.get("v") != 1:
        raise Bad("unknown format")
    track, user, name, ms = run.get("track"), run.get("user"), run.get("name"), run.get("time_ms")
    if not isinstance(track, str) or not TRACK_RE.match(track):
        raise Bad("bad track")
    if not isinstance(user, str) or not USER_RE.match(user):
        raise Bad("bad player id")
    if not isinstance(name, str) or not NAME_RE.match(name) or name != name.strip():
        raise Bad("bad name")
    if not isinstance(ms, int) or isinstance(ms, bool) or not 1000 <= ms <= 3600000:
        raise Bad("bad time")
    if run.get("p") not in ("vita", "android", "pc"):
        raise Bad("bad platform")
    g = run.get("ghost")
    pts = decode_ghost(g)
    n, rate = g.get("n"), g.get("rate")
    if not isinstance(n, int) or not isinstance(rate, int) or not 1 <= rate <= 10:
        raise Bad("ghost is broken")
    # one position per tick was recorded, so the length gives the time
    if abs(n / TICK - ms / 1000.0) > 0.1:
        raise Bad("time and ghost don't match")
    if not (n - 1) // rate + 1 <= len(pts) <= (n - 1) // rate + 2:
        raise Bad("ghost has the wrong length")
    if len(json.dumps(g.get("look", {}))) > 3000 or len(json.dumps(g.get("splits", []))) > 1500:
        raise Bad("ghost is too big")
    # a ball can't go faster than this; a respawn is a jump too, so some are fine
    jumps = 0
    for a, b in zip(pts, pts[1:]):
        if math.dist(a, b) / (rate / TICK) > 90.0:
            jumps += 1
    if jumps > 40:
        raise Bad("ghost moves too fast")
    fact = facts.get(track)
    odd = 0
    if fact:
        if math.dist(pts[0], fact["start"]) > 4.0 or math.dist(pts[-1], fact["end"]) > 15.0:
            raise Bad("ghost is not from this track")
        if ms < fact["author_ms"] * 0.5:
            raise Bad("time is not possible")
        if ms < fact["author_ms"] * 0.8:
            odd = 1            # shown as "unverified"
    return odd


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, separators=(",", ":"), sort_keys=True)
        f.write("\n")


def process(issues, data_dir, facts, owner="", now=None):
    now = int(now if now is not None else time.time())
    names = load(os.path.join(data_dir, "names.json"), {})
    boards = {}
    out = []
    for issue in sorted(issues, key=lambda i: i.get("number", 0)):
        title = str(issue.get("title", ""))
        if not title.startswith("run ") or "pull_request" in issue:
            continue                       # a real issue from a person: leave it
        if owner and str((issue.get("user") or {}).get("login", "")).lower() != owner.lower():
            continue                       # not sent with the game's key
        res = {"number": issue.get("number"), "ok": False, "note": ""}
        out.append(res)
        try:
            body = issue.get("body") or ""
            if len(body) > MAX_BODY:
                raise Bad("too big")
            try:
                run = json.JSONDecoder().raw_decode(body.lstrip())[0]    # text after the run is ignored
            except ValueError:
                raise Bad("not JSON")
            odd = check(run, facts)
            track, user, name, ms = run["track"], run["user"], run["name"], run["time_ms"]
            holder = names.get(name.lower())
            if holder is not None and holder != user:
                raise Bad("name is taken")
            path = os.path.join(data_dir, "boards", track + ".json")
            if track not in boards:
                boards[track] = load(path, {"track": track, "records": []})
            recs = boards[track]["records"]
            old = next((r for r in recs if r["user"] == user), None)
            if old is not None and old["time_ms"] <= ms:
                res.update(ok=True, note="not faster")
                continue
            for k in [k for k, v in names.items() if v == user]:
                del names[k]
            names[name.lower()] = user
            if old is not None:
                recs.remove(old)
            recs.append({"user": user, "name": name, "time_ms": ms, "p": run["p"], "f": odd, "at": now})
            recs.sort(key=lambda r: (r["time_ms"], r["at"]))
            for gone in recs[KEEP:]:
                try:
                    os.remove(os.path.join(data_dir, "ghosts", track, gone["user"] + ".json"))
                except OSError:
                    pass
            del recs[KEEP:]
            if any(r["user"] == user for r in recs):
                save(os.path.join(data_dir, "ghosts", track, user + ".json"), {"name": name, "time_ms": ms, "ghost": run["ghost"]})
            res.update(ok=True, note="rank %d" % (1 + [r["user"] for r in recs].index(user)) if any(r["user"] == user for r in recs) else "too slow for the board")
        except Bad as e:
            res["note"] = str(e)
    for track, board in boards.items():
        save(os.path.join(data_dir, "boards", track + ".json"), board)
    save(os.path.join(data_dir, "names.json"), names)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--issues", required=True)
    ap.add_argument("--facts", default="")
    ap.add_argument("--owner", default="")
    a = ap.parse_args()
    facts = load(a.facts, {}) if a.facts else {}
    json.dump(process(load(a.issues, []), a.data, facts, a.owner), sys.stdout)


if __name__ == "__main__":
    main()
