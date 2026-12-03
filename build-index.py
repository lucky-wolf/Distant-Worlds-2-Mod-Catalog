#!/usr/bin/env python3
"""Builds index.json: every DW2 mod release found on GitHub, newest version of each mod.

XL and any other mod released on GitLab: pointers.json "gitlab" lists projects; their newest release
is read from the public GitLab API (no manifest asset needed, the pointer carries the name and
description). GitLab keeps no public download counts, so those entries have downloads and peakDownloads null. `downloads` totals every release of a mod; `peakDownloads` is its most downloaded single release.

Discovery: repositories carrying the topic "dw2-mod", plus the repos listed in pointers.json
("repos"), minus pointers.json "blocked". Each release of those repos may carry a
<tag>.manifest.json asset; releases without one are ignored. Download counts and publish dates
come from GitHub, so nothing here is maintained by hand.

Identity: a mod is its "uid", the UUID the launcher writes into the mod's dw2modlauncher.json where the mod is made or first
published, and copies into the manifest. A release whose manifest has no valid uid or no author is rejected (reported on stderr,
never listed), as is a GitLab pointer without them. The first repo to claim a uid owns it: the index remembers each uid's repo, and a
later release of the same uid from another repo is refused. A deliberate move is approved by a line in pointers.json:
"approved": {"<uid>": "owner/repo"} (a GitLab project is "gitlab.com/group/project"). This is a guard against casual takeover, not
proof of authorship; a signature is.

Signatures (optional, opt-in by the author): a manifest may carry "signedBy" {alg, keyId, publicKey} and "signature" (the launcher's
dw2modlauncher.sig.json). The signature is checked here (ES256: ECDSA P-256, SHA-256; the statement is rebuilt exactly as the launcher builds
it) and a release whose signature does not hold is rejected. Two pins follow, both refusing rather than flagging:
  - a uid that has been signed with a key stays with that key: a later release of it that is unsigned or signed by another key is refused.
    A deliberate key change is approved by "approvedKeys": {"<uid>": "<keyId>"} in pointers.json.
  - an author name belongs to the first key that signed a listed mod under it; another key signing under the same name is refused. A
    deliberate change is "approvedAuthors": {"<author name>": "<keyId>"}. Unsigned mods are not affected (they claim nothing), which
    keeps every mod published before signing listed.
  - a Steam account belongs to the first key that signed a listed mod naming it (the key's own SteamID64, signed with everything else); another key
    naming the same account is refused, and so is a key that now names a different account than it did. A deliberate change is
    "approvedSteamIds": {"<SteamID64>": "<keyId>"}. Mods whose key names no account are not affected.
A key can hand over to another: the old key signs "K1 is replaced by K2" (a succession statement, which the new key's signatures carry in
"signedBy"."successions"). A statement that verifies lets the release move the three pins above from K1 to K2 with nobody's approval, since
the holder of K1 chose K2. The owner can also approve a move by hand, for a key that is lost: "keySuccessors": {"<old keyId>": "<new keyId>"}
in pointers.json, which counts the same here and is published in the index (the launcher only mentions it, and still asks).
The listing keeps only "signedBy" (with "steamId" when the key names one, and the successions that verify); the "signature" itself is dropped (the zip carries it, and the launcher checks the files against it).

Big zips: a manifest with "parts" (name, size, sha256 of each piece of a zip over GitHub's 2 GiB limit) is listed with "parts" holding each
piece's download address, in order; "size" and "sha256" stay those of the joined zip. Download counts come from the first part.

Usage: python build-index.py [--out index.json]   (GITHUB_TOKEN raises the API rate limit)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

TOPIC = "dw2-mod"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
API = "https://api.github.com"


def get(url: str, accept: str = "application/vnd.github+json") -> bytes:
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "dw2-mod-catalog"})
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith(API):
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def get_json(url: str):
    return json.loads(get(url))


def topic_repos() -> list[str]:
    found: list[str] = []
    page = 1
    while True:
        query = urllib.parse.urlencode({"q": f"topic:{TOPIC}", "per_page": 100, "page": page})
        items = get_json(f"{API}/search/repositories?{query}")["items"]
        found += [item["full_name"] for item in items]
        if len(items) < 100:
            return found
        page += 1


def releases(repo: str) -> list[dict]:
    result: list[dict] = []
    page = 1
    while True:
        batch = get_json(f"{API}/repos/{repo}/releases?per_page=100&page={page}")
        result += batch
        if len(batch) < 100:
            return result
        page += 1


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def identity_problem(uid: object, author: object) -> str | None:
    """Why a mod cannot be listed, or None: it needs an author and a uid that is a lower-case hyphenated UUID."""
    if not isinstance(uid, str) or not uid.strip():
        return "no uid"
    if not UUID.match(uid.strip().lower()):
        return f"uid {uid!r} is not a UUID"
    if not isinstance(author, str) or not author.strip():
        return "no author"
    return None


def norm_author(name: str) -> str:
    """An author name as the pins compare it: case-folded, whitespace collapsed."""
    return re.sub(r"\s+", " ", name.strip()).lower()


def statement(sig: dict) -> bytes:
    """The text a signature is made over, exactly as the launcher's ModSignature.Statement builds it."""
    lines = ["DW2ML-SIGNATURE-1", f"alg {sig['alg']}", f"key {sig['keyId']}", f"uid {sig['uid']}", f"author {sig['author']}"]
    if sig.get("steamId") is not None:
        lines.append(f"steam {sig['steamId']}")
    lines += [f"version {sig['modVersion']}", f"signed {sig['signedUtc']}"]
    for path in sorted(sig["files"], key=lambda p: p.encode("utf-16-be")):  # ordinal, as .NET compares
        lines.append(f"file {sig['files'][path]} {path}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def signature_problem(manifest: dict) -> str | None:
    """Why a manifest's signature does not hold, or None. A manifest without "signedBy" is unsigned (nothing to check); one with it must
    carry a "signature" whose key is the one named, for this uid, author and version, and that verifies."""
    signed_by = manifest.get("signedBy")
    if signed_by is None:
        return None
    sig = manifest.get("signature")
    try:
        import base64

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_der_public_key

        if not isinstance(signed_by, dict) or not isinstance(sig, dict):
            return "signedBy is there but the signature is not"
        if signed_by.get("alg") != "ES256" or sig.get("alg") != "ES256":
            return f"algorithm {signed_by.get('alg')!r} is not accepted (only ES256)"
        if sig.get("format") != "dw2ml-signature" or sig.get("version") != 1:
            return "not a version 1 signature"
        if signed_by.get("keyId") != sig.get("keyId") or signed_by.get("publicKey") != sig.get("publicKey"):
            return "signedBy is not the key the signature names"
        steam = sig.get("steamId")
        if steam is not None and not (isinstance(steam, str) and re.fullmatch(r"[0-9]{17}", steam)):
            return "the signature's steamId is not a SteamID64"
        if signed_by.get("steamId") != steam:
            return "signedBy names another Steam account than the signature"
        key = load_der_public_key(base64.b64decode(sig["publicKey"], validate=True))
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
            return "the key is not on curve P-256"
        if hashlib.sha256(key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()[:32] != sig["keyId"]:
            return "the key id is not the id of the public key"
        if str(sig["uid"]).strip().lower() != manifest["uid"].strip().lower():
            return "the signature is for another uid"
        if sig["author"] != manifest["author"].strip():
            return "the signature names another author"
        if sig["modVersion"] != manifest["version"]:
            return "the signature is for another version"
        raw = base64.b64decode(sig["signature"], validate=True)
        if len(raw) != 64:
            return "the signature is not 64 bytes"
        for text in (sig["author"], sig["modVersion"], sig["signedUtc"], sig["uid"], *sig["files"]):
            if any(ord(c) < 32 or ord(c) == 127 for c in text):
                return "the signature holds a control character"
        der_sig = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        try:
            key.verify(der_sig, statement(sig), ec.ECDSA(hashes.SHA256()))
        except InvalidSignature:
            return "the signature does not verify"
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return f"the signature is malformed ({error!r})"
    return None


def succession_statement(s: dict) -> bytes:
    """The text the old key signs, exactly as the launcher's KeySuccession.Statement builds it."""
    return (f"DW2ML-SUCCESSION-1\nalg {s['alg']}\nfrom {s['fromKeyId']}\nto {s['toKeyId']}\nauthor {s['author']}\nsigned {s['signedUtc']}\n").encode("utf-8")


def succession_valid(s: object) -> bool:
    """Whether a succession statement is the old key's own (ES256 on P-256, the key id is the id of the public key it carries)."""
    try:
        import base64

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_der_public_key

        if not isinstance(s, dict) or s.get("alg") != "ES256" or s["fromKeyId"] == s["toKeyId"]:
            return False
        if any(any(ord(c) < 32 or ord(c) == 127 for c in str(s[k])) for k in ("author", "signedUtc", "fromKeyId", "toKeyId")):
            return False
        key = load_der_public_key(base64.b64decode(s["fromPublicKey"], validate=True))
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
            return False
        if hashlib.sha256(key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()[:32] != s["fromKeyId"]:
            return False
        raw = base64.b64decode(s["signature"], validate=True)
        if len(raw) != 64:
            return False
        key.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), succession_statement(s), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, KeyError, TypeError, ValueError, AttributeError):
        return False


def valid_successions(signed_by: dict | None) -> list[dict]:
    """The succession statements of a signedBy that verify (the rest prove nothing and are dropped)."""
    items = (signed_by or {}).get("successions")
    return [s for s in items if succession_valid(s)] if isinstance(items, list) else []


def follows(pinned: str, key: str, edges: list[tuple[str, str]]) -> bool:
    """Whether the keys hand over, step by step, from `pinned` to `key`."""
    reached, pending = {key}, [key]
    while pending:
        current = pending.pop()
        for old, new in edges:
            if new == current and old not in reached:
                if old == pinned:
                    return True
                reached.add(old)
                pending.append(old)
    return False


def pin_problem(entry: dict, uid_pins: dict[str, str], author_pins: dict[str, str], steam_pins: dict[str, str] | None = None, key_steam: dict[str, str] | None = None, approved_moves: dict[str, str] | None = None) -> str | None:
    """Why a listing is refused by the key pins, or None. Only a signed release can claim a key; see the module docstring."""
    key = (entry.get("signedBy") or {}).get("keyId")
    # A key that handed over (its own signed statement, or a move the owner approved) may take over what its predecessor held.
    edges = [(s["fromKeyId"], s["toKeyId"]) for s in valid_successions(entry.get("signedBy"))] + list((approved_moves or {}).items())

    def holds(owner: str | None) -> bool:
        return owner is None or owner == key or (key is not None and follows(owner, key, edges))

    pinned = uid_pins.get(entry["uid"])
    if pinned and not holds(pinned):
        got = "not signed" if key is None else f"signed with key {key}"
        return f"uid {entry['uid']} is signed with key {pinned}; this release is {got} (approve a key change with \"approvedKeys\" in pointers.json)"
    if key:
        owner = author_pins.get(norm_author(entry["author"]))
        if owner and not holds(owner):
            return f"the author name {entry['author']!r} belongs to key {owner}; this release is signed with key {key} (approve with \"approvedAuthors\" in pointers.json)"
        steam = (entry.get("signedBy") or {}).get("steamId")
        if steam:
            holder = (steam_pins or {}).get(steam)
            if holder and not holds(holder):
                return f"the Steam account {steam} belongs to key {holder}; this release names it but is signed with key {key} (approve with \"approvedSteamIds\" in pointers.json)"
            earlier = (key_steam or {}).get(key)
            if earlier and earlier != steam:
                return f"key {key} named the Steam account {earlier} before; this release names {steam}"
    return None


def gitlab_entry(pointer: dict, previous: dict[str, dict]) -> dict | None:
    """The newest release of a GitLab project. The zip's hash is computed once per tag and then carried over from the last index."""
    project = pointer["project"]
    encoded = urllib.parse.quote(project, safe="")
    release = get_json(f"https://gitlab.com/api/v4/projects/{encoded}/releases?per_page=1")[0]
    link = next((l for l in release["assets"]["links"] if l["name"].endswith(".zip")), None)
    if not link:
        return None
    tag = release["tag_name"]
    version = tag.lstrip("v")
    old = previous.get(pointer["uid"].strip().lower())
    if old and old.get("tag") == tag and old.get("sha256"):
        size, digest = old["size"], old["sha256"]
    else:
        sha = hashlib.sha256()
        size = 0
        request = urllib.request.Request(link["url"], headers={"User-Agent": "dw2-mod-catalog"})
        with urllib.request.urlopen(request, timeout=300) as response:
            while chunk := response.read(1 << 20):
                sha.update(chunk)
                size += len(chunk)
        digest = sha.hexdigest()
    return {
        "schema": 1,
        "id": pointer["id"],
        "uid": pointer["uid"].strip().lower(),
        "name": pointer["name"],
        "kinds": pointer["kinds"],
        "tags": [t for t in dict.fromkeys(re.sub(r"\s+", " ", str(x).strip()).lower() for x in pointer.get("tags", [])) if t],
        "version": version,
        "tag": tag,
        "author": pointer["author"].strip(),
        "shortDescription": pointer.get("shortDescription", ""),
        "workshopId": pointer.get("workshopId"),
        "minLauncherVersion": pointer.get("minLauncherVersion", ""),
        "dependencies": pointer.get("dependencies", []),
        "zip": link["name"],
        "size": size,
        "sha256": digest,
        "publishedUtc": release["released_at"],
        "repo": f"gitlab.com/{project}",
        "releaseUrl": f"https://gitlab.com/{project}/-/releases/{tag}",
        "downloadUrl": link["url"],
        "previewUrl": pointer.get("previewUrl"),
        "publishedAt": release["released_at"],
        "latestDownloads": None,
        "downloads": None,
        "peakDownloads": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", default="index.json")
    args = parser.parse_args()

    here = Path(__file__).resolve().parent
    pointers = json.loads((here / "pointers.json").read_text(encoding="utf-8")) if (here / "pointers.json").is_file() else {}
    blocked = {r.lower() for r in pointers.get("blocked", [])}
    repos = sorted({r for r in topic_repos() + pointers.get("repos", []) if r.lower() not in blocked}, key=str.lower)

    approved = {k.strip().lower(): v for k, v in pointers.get("approved", {}).items()}

    # The keys the pins start from: what pointers.json approves, then what the last index listed (a uid or author name keeps the key it had).
    uid_pins = {k.strip().lower(): v.strip().lower() for k, v in pointers.get("approvedKeys", {}).items()}
    author_pins = {norm_author(k): v.strip().lower() for k, v in pointers.get("approvedAuthors", {}).items()}
    steam_pins = {k.strip(): v.strip().lower() for k, v in pointers.get("approvedSteamIds", {}).items()}
    approved_moves = {k.strip().lower(): v.strip().lower() for k, v in pointers.get("keySuccessors", {}).items()}
    key_steam: dict[str, str] = {}

    out_path = Path(args.out)
    previous: dict[str, dict] = {}  # the last index's entries by uid (those that have one)
    if out_path.is_file():
        previous = {m["uid"]: m for m in json.loads(out_path.read_text(encoding="utf-8")).get("mods", []) if m.get("uid")}
    for m in previous.values():
        key = (m.get("signedBy") or {}).get("keyId")
        if key:
            uid_pins.setdefault(m["uid"], key)
            author_pins.setdefault(norm_author(m["author"]), key)
            if m["signedBy"].get("steamId"):
                steam_pins.setdefault(m["signedBy"]["steamId"], key)
                key_steam.setdefault(key, m["signedBy"]["steamId"])

    # Every listing found this run: the newest release per (repo, uid) is the entry, the oldest says who claimed the uid first.
    mods: dict[tuple[str, str], dict] = {}
    for repo in repos:
        for release in releases(repo):
            if release.get("draft") or release.get("prerelease"):
                continue
            assets = {a["name"]: a for a in release.get("assets", [])}
            manifest_asset = next((a for n, a in assets.items() if n.endswith(".manifest.json")), None)
            if not manifest_asset:
                continue
            try:
                manifest = json.loads(get(manifest_asset["browser_download_url"], "application/octet-stream"))
            except Exception as error:  # a broken manifest hides one release, not the catalog
                print(f"skipped {repo} {release['tag_name']}: {error}", file=sys.stderr)
                continue
            problem = identity_problem(manifest.get("uid"), manifest.get("author"))
            if problem:
                print(f"rejected {repo} {release['tag_name']}: {problem}", file=sys.stderr)
                continue
            problem = signature_problem(manifest)
            if problem:
                print(f"rejected {repo} {release['tag_name']}: {problem}", file=sys.stderr)
                continue
            manifest.pop("signature", None)  # checked above; the zip carries it, the listing does not
            if "signedBy" in manifest:
                handovers = valid_successions(manifest["signedBy"])
                manifest["signedBy"] = {k: manifest["signedBy"][k] for k in ("alg", "keyId", "publicKey", "steamId") if k in manifest["signedBy"]}
                if handovers:
                    manifest["signedBy"]["successions"] = handovers
            uid = manifest["uid"].strip().lower()
            # A zip over GitHub's 2 GiB file limit is released in parts (<tag>.zip.001, .002 ...), listed in the manifest in order with each
            # part's size and hash; the launcher joins them. downloadUrl is then the first part (an old launcher that tries it fails its size
            # check, and the manifest's minLauncherVersion keeps it from trying), and "parts" carries every address.
            parts = manifest.get("parts")
            part_assets = None
            if parts is not None:
                part_assets = [assets.get(p.get("name", "")) if isinstance(p, dict) else None for p in parts] if isinstance(parts, list) and len(parts) >= 2 else None
                if not part_assets or any(a is None for a in part_assets) or any(a["size"] != p["size"] for a, p in zip(part_assets, parts)):
                    print(f"skipped {repo} {release['tag_name']}: its parts are not all there with the sizes the manifest lists", file=sys.stderr)
                    continue
                if sum(p["size"] for p in parts) != manifest.get("size"):
                    print(f"skipped {repo} {release['tag_name']}: its parts do not add up to the zip's size", file=sys.stderr)
                    continue
            zip_asset = part_assets[0] if part_assets else assets.get(manifest.get("zip", ""))
            if not zip_asset:
                continue
            entry = mods.setdefault((repo, uid), {"downloads": 0, "peak": 0, "latest": None, "first": release["published_at"]})
            entry["downloads"] += zip_asset["download_count"]
            entry["peak"] = max(entry["peak"], zip_asset["download_count"])
            entry["first"] = min(entry["first"], release["published_at"])
            preview_asset = next((a for n, a in assets.items() if re.search(r"\.preview\.(png|jpe?g)$", n, re.IGNORECASE)), None)
            published = release["published_at"]
            if entry["latest"] is None or published > entry["latest"]["publishedAt"]:
                entry["latest"] = {
                    **manifest,
                    "uid": uid,
                    "repo": repo,
                    "releaseUrl": release["html_url"],
                    "downloadUrl": zip_asset["browser_download_url"],
                    **({"parts": [{"url": a["browser_download_url"], "size": p["size"], "sha256": p["sha256"]} for a, p in zip(part_assets, parts)]} if part_assets else {}),
                    "previewUrl": preview_asset["browser_download_url"] if preview_asset else None,
                    "publishedAt": published,
                    "latestDownloads": zip_asset["download_count"],
                }

    # (listing, when its repo first released this uid)
    offers: list[tuple[dict, str]] = [({**e["latest"], "downloads": e["downloads"], "peakDownloads": e["peak"]}, e["first"]) for e in mods.values()]
    gitlab_count = 0
    for pointer in pointers.get("gitlab", []):
        gitlab_count += 1
        problem = identity_problem(pointer.get("uid"), pointer.get("author"))
        if problem:
            print(f"rejected gitlab {pointer.get('project')}: {problem}", file=sys.stderr)
            continue
        try:
            entry = gitlab_entry(pointer, previous)
        except Exception as error:
            print(f"skipped gitlab {pointer.get('project')}: {error}", file=sys.stderr)
            old = previous.get(pointer["uid"].strip().lower())  # keep the last good GitLab listing rather than dropping the mod
            entry = old if old and old.get("repo", "").startswith("gitlab.com/") else None
        if entry:
            offers.append((entry, entry["publishedAt"]))

    # One listing per uid, from the repo that owns it: the one approved in pointers.json, else the one the last index listed it from,
    # else the one that released it first. Another repo's release of the same uid is refused (and reported), never listed.
    chosen: dict[str, dict] = {}
    by_uid: dict[str, list[tuple[dict, str]]] = {}
    pending: list[tuple[dict, str]] = []  # (the newest release of the owning repo, when that repo first released the uid)
    for entry, first in offers:
        by_uid.setdefault(entry["uid"], []).append((entry, first))
    for uid, group in by_uid.items():
        owner = approved.get(uid) or (previous[uid]["repo"] if uid in previous else min(group, key=lambda g: parse_time(g[1]))[0]["repo"])
        mine = [e for e, _ in group if e["repo"].lower() == owner.lower()]
        for e, _ in group:
            if e["repo"].lower() != owner.lower():
                print(f"refused {e['repo']} {e.get('tag')}: uid {uid} belongs to {owner} (approve a move with \"approved\" in pointers.json)", file=sys.stderr)
        if mine:
            claimed = min(f for e, f in group if e["repo"].lower() == owner.lower())
            pending.append((max(mine, key=lambda e: parse_time(e["publishedAt"])), claimed))
        elif uid in previous:
            chosen[uid] = previous[uid]  # the owning repo gave nothing this run (an outage, say): keep its last listing

    # The key pins, oldest claim first, so the first mod to sign under an author name is the one that keeps it. A refused release is reported
    # and never listed; the mod's last listing, if it had one, stays.
    for entry, _ in sorted(pending, key=lambda p: parse_time(p[1])):
        problem = pin_problem(entry, uid_pins, author_pins, steam_pins, key_steam, approved_moves)
        if problem:
            print(f"refused {entry['repo']} {entry.get('tag')}: {problem}", file=sys.stderr)
            if entry["uid"] in previous:
                chosen[entry["uid"]] = previous[entry["uid"]]
            continue
        chosen[entry["uid"]] = entry
        key = (entry.get("signedBy") or {}).get("keyId")
        if key:
            # accepted, so either nothing was pinned or the key is the pinned one or took over from it: the pins are this key's now
            uid_pins[entry["uid"]] = key
            author_pins[norm_author(entry["author"])] = key
            if entry["signedBy"].get("steamId"):
                steam_pins[entry["signedBy"]["steamId"]] = key
                key_steam.setdefault(key, entry["signedBy"]["steamId"])

    index = {
        "schema": 1,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mods": sorted(chosen.values(), key=lambda m: m["name"].lower()),
    }
    if approved_moves:
        index["keySuccessors"] = dict(sorted(approved_moves.items()))  # the owner's approved key moves; launchers only mention them
    Path(args.out).write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(index['mods'])} mod(s) from {len(repos)} GitHub repo(s) and {gitlab_count} GitLab project(s) -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
