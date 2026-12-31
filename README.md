# Distant Worlds 2 mod catalog

Federated mod catalog for Distant Worlds 2. `index.json` lists every Distant Worlds 2 mod release found on GitHub (and the GitLab projects in `pointers.json`), rebuilt daily. The DW2 Mod Launcher reads it.

## Get your mod listed

1. Release your mod as a GitHub release with a zip and a `<tag>.manifest.json` asset (the DW2 Mod Launcher's Publish dialog makes both; its `ReleasePackager` defines the format). Optionally add the mod's preview image as `<tag>.preview.png` (or `.jpg`, under 8 MiB); the launcher shows it as the mod's thumbnail without downloading the zip.
2. Give your repository the topic `dw2-mod`.

That is all. If you cannot add a topic, open a pull request adding `owner/repo` to `pointers.json`. Abuse is handled by `blocked` in the same file.

## Identity

A mod is listed only with an **author** and a **uid**: a random UUID the DW2 Mod Launcher writes into the mod's `dw2modlauncher.json` when the mod is made or first published, and the launcher's Publish copies into the manifest. A release without either is rejected (the workflow log says which and why), so publish a mod once from the launcher before releasing it. A GitLab pointer needs `uid` and `author` too.

The first repository to release a uid owns it. Another repository's release of the same uid is refused, so a copy cannot take over a listing. To move a mod to another repository on purpose, add `"approved": { "<uid>": "owner/repo" }` to `pointers.json` (a GitLab project is `gitlab.com/group/project`). This stops casual takeover; it does not prove who wrote a mod.

## Signatures (optional)

An author can sign a mod from the launcher (Settings, Signing your mods). The release manifest then carries `signedBy` (the key) and the signature itself. The catalog checks the signature (ES256: ECDSA on P-256 with SHA-256) and rejects a release whose signature does not hold. Three rules then **refuse** a release, report it in the workflow log, and keep the mod's last listing:

- **A uid stays with its key.** Once a uid has been listed signed, a later release of it that is unsigned, or signed with another key, is refused. A deliberate key change: `"approvedKeys": { "<uid>": "<keyId>" }` in `pointers.json`.
- **An author name belongs to its first key.** The first key to sign a listed mod under an author name keeps that name; another key signing under the same name is refused. A deliberate change: `"approvedAuthors": { "<author name>": "<keyId>" }`. Unsigned mods are not affected by this rule (they claim nothing), so everything released before signing stays listed.
- **A Steam account belongs to the first key that names it.** A key can be linked to its author's Steam account (the launcher does it when the key is made with Steam on, or later); every signature then names the account. The first key to name an account keeps it: another key naming the same account is refused, as is a key that now names a different account than before. A deliberate change: `"approvedSteamIds": { "<SteamID64>": "<keyId>" }`. A key that names no account is not affected.

- **A key can hand over to another.** The old key signs "K1 is replaced by K2" (the launcher offers this when a key is replaced; the statement then rides in every signature of the new key). A statement that verifies lets the new key take over the uid, author name and Steam account its predecessor held, with nobody's approval. For a key that is lost, so cannot sign anything: `"keySuccessors": { "<old keyId>": "<new keyId>" }` in `pointers.json` counts the same here, and is published in the index so launchers can mention it (they still ask).

Nobody here vouches that a key belongs to a person: the catalog only makes sure one key cannot be replaced by another under the same name or mod without the owner's approval here. The launcher checks the downloaded files against the signature again before installing.

Download counts and release dates come from GitHub. The index is rebuilt every hour; a change to a mod is published by that run, while new download counts alone are published once a day.
