#!/usr/bin/env python3
"""Put the runs that games sent in onto the leaderboards.

A game sends a run by opening an issue titled "run <track> <ms>" whose text
is JSON. This script reads the open ones, checks each run, and writes

    boards/<track>.json            best time of every player, fastest first
    ghosts/<track>/<player>.json   the run itself, for Watch and Race
    names.json                     who has which name

Tracks made by players come the same way ("track <name>", and "untrack <id>"
to take one back):

    tracks/<id>.json               the track
    tracks/index.json              the list, newest first

  process.py --data DIR --issues FILE [--facts FILE] [--owner NAME]

FILE is the JSON list of issues (as the GitHub API gives it). The result is
printed as JSON: what to do with each issue. No network is used here; the
workflow fetches the issues and closes them.
"""
import argparse, base64, hashlib, json, math, os, re, shutil, struct, sys, time, zlib

TICK = 60.0
KEEP = 200                 # places kept per track
MAX_BODY = 60000
TRACK_RE = re.compile(r"^[a-z0-9_]{1,40}$")
USER_RE = re.compile(r"^[0-9a-f]{16}$")
NAME_RE = re.compile(r"^[A-Za-z0-9 _.\-]{3,16}$")
TRACK_NAME_RE = re.compile(r"^[A-Za-z0-9 _.,!?'\-]{1,32}$")
ID_RE = re.compile(r"^[0-9a-f]{10}$")
MAX_PIECES = 400
MAX_TRACKS = 500           # in the list
MAX_OWN = 30               # per player
# = the piece types of scripts/Pieces.gd (test_process.py checks that)
PIECES = {"start", "straight", "turn", "platform", "halfpipe", "pipe", "loop", "kicker", "bump", "drop", "bank", "wave",
          "bowl", "hoop", "booster", "trampoline", "mover", "disc", "spinner", "tilt", "pendulum", "wall", "rock",
          "bumper", "checkpoint", "finish", "prop"}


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
    if track.startswith("c_") and not fact:
        raise Bad("unknown track")
    odd = 0
    if fact:
        if math.dist(pts[0], fact["start"]) > 4.0 or math.dist(pts[-1], fact["end"]) > 15.0:
            raise Bad("ghost is not from this track")
        if ms < fact["author_ms"] * 0.5:
            raise Bad("time is not possible")
        if ms < fact["author_ms"] * 0.8:
            odd = 1            # shown as "unverified"
    return odd


def plain(v, depth=0):
    """True for JSON made of small, finite values only."""
    if depth > 6:
        return False
    if isinstance(v, bool) or v is None:
        return True
    if isinstance(v, (int, float)):
        return math.isfinite(v) and abs(v) < 1e7
    if isinstance(v, str):
        return len(v) <= 40000
    if isinstance(v, list):
        return len(v) <= 2000 and all(plain(x, depth + 1) for x in v)
    if isinstance(v, dict):
        return len(v) <= 40 and all(isinstance(k, str) and len(k) <= 24 and plain(x, depth + 1) for k, x in v.items())
    return False


def check_track(msg):
    """A track a player sent in. Returns the cleaned track; raises Bad."""
    if not isinstance(msg, dict) or msg.get("v") != 1:
        raise Bad("unknown format")
    user, name = msg.get("user"), msg.get("name")
    if not isinstance(user, str) or not USER_RE.match(user):
        raise Bad("bad player id")
    if not isinstance(name, str) or not NAME_RE.match(name) or name != name.strip():
        raise Bad("bad name")
    t = msg.get("track")
    if not isinstance(t, dict) or t.get("format") != 2 or not plain(t):
        raise Bad("bad track")
    title = t.get("name")
    if not isinstance(title, str) or not TRACK_NAME_RE.match(title.strip()):
        raise Bad("bad track name")
    pieces = t.get("pieces")
    if not isinstance(pieces, list) or not 3 <= len(pieces) <= MAX_PIECES:
        raise Bad("bad pieces")
    kinds = []
    for p in pieces:
        if not isinstance(p, dict) or p.get("type") not in PIECES:
            raise Bad("unknown piece")
        for k in ("x", "y", "z", "yaw"):
            if not isinstance(p.get(k, 0), (int, float)) or isinstance(p.get(k, 0), bool):
                raise Bad("bad piece")
        kinds.append(p["type"])
    if kinds.count("start") != 1 or "finish" not in kinds:
        raise Bad("a track needs one start and a finish")
    medals = t.get("medals")
    if not isinstance(medals, dict):
        raise Bad("no medal times")
    clean_medals = {}
    for k in ("author", "gold", "silver", "bronze"):
        v = medals.get(k)
        if k == "author" or v is not None:
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not 1 <= v <= 3600:
                raise Bad("bad medal times")
            clean_medals[k] = v
    g = t.get("author_ghost")
    pts = decode_ghost(g)
    if not isinstance(g.get("n"), int) or abs(g["n"] / TICK - medals["author"]) > 0.15:
        raise Bad("author time and ghost don't match")
    preview = t.get("preview")
    if not isinstance(preview, list):
        preview = []
    preview = [q for q in preview[:160] if isinstance(q, list) and len(q) == 3]
    out = {"format": 2, "name": title.strip(), "mode": "tower" if t.get("mode") == "tower" else "race",
           "medals": clean_medals, "author_ghost": g, "pieces": pieces}
    if t.get("scenery") == "arena":
        out["scenery"] = "arena"
    return out, preview, pts


def track_facts(data_dir, track):
    """Facts for the run check of a player's track (id "c_<id>")."""
    t = load(os.path.join(data_dir, "tracks", track[2:] + ".json"), None) if ID_RE.match(track[2:]) else None
    if not t:
        return None
    try:
        pts = decode_ghost(t.get("author_ghost"))
    except Bad:
        return None
    return {"author_ms": int(round(float(t["medals"]["author"]) * 1000)), "start": list(pts[0]), "end": list(pts[-1])}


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
    index_path = os.path.join(data_dir, "tracks", "index.json")
    index = load(index_path, [])
    index_before = json.dumps(index)
    for issue in sorted(issues, key=lambda i: i.get("number", 0)):
        title = str(issue.get("title", ""))
        kind = title.split(" ")[0]
        if kind not in ("run", "track", "untrack") or "pull_request" in issue:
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
            if kind == "untrack":
                tid, user = run.get("id") if isinstance(run, dict) else None, run.get("user") if isinstance(run, dict) else None
                entry = next((e for e in index if e["id"] == tid), None)
                if entry is None or entry["author_id"] != user:
                    raise Bad("not your track")
                index.remove(entry)
                for path in [os.path.join(data_dir, "tracks", tid + ".json"), os.path.join(data_dir, "boards", "c_" + tid + ".json")]:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                shutil.rmtree(os.path.join(data_dir, "ghosts", "c_" + tid), ignore_errors=True)
                boards.pop("c_" + tid, None)
                res.update(ok=True, note="removed")
                continue
            if kind == "track":
                t, preview, _pts = check_track(run)
                user, name = run["user"], run["name"]
                holder = names.get(name.lower())
                if holder is not None and holder != user:
                    raise Bad("name is taken")
                tid = hashlib.sha1(json.dumps(t, sort_keys=True).encode()).hexdigest()[:10]
                if any(e["id"] == tid for e in index):
                    res.update(ok=True, note="already there")
                    continue
                if sum(1 for e in index if e["author_id"] == user) >= MAX_OWN:
                    raise Bad("too many tracks: delete one first")
                for k in [k for k, v in names.items() if v == user]:
                    del names[k]
                names[name.lower()] = user
                t["id"] = "c_" + tid
                save(os.path.join(data_dir, "tracks", tid + ".json"), t)
                index.insert(0, {"id": tid, "name": t["name"], "author": name, "author_id": user, "created": now,
                                 "pieces": len(t["pieces"]), "author_ms": int(round(t["medals"]["author"] * 1000)),
                                 "mode": t["mode"], "preview": preview})
                del index[MAX_TRACKS:]
                res.update(ok=True, note="track " + tid)
                continue
            if isinstance(run, dict) and isinstance(run.get("track"), str) and run["track"].startswith("c_"):
                fact = track_facts(data_dir, run["track"])
                if fact:
                    facts = dict(facts, **{run["track"]: fact})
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
        if track.startswith("c_") and board["records"]:        # the record shows in the track list
            for e in index:
                if e["id"] == track[2:]:
                    best = board["records"][0]
                    e["record"] = {"time_ms": best["time_ms"], "name": best["name"], "p": best["p"]}
    if json.dumps(index) != index_before:
        save(index_path, index)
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
