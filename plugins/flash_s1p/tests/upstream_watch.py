# SPDX-License-Identifier: GPL-2.0-only
"""Read public repository metadata only. An update never authorizes a new binary."""
import json
import os
from urllib.request import Request, urlopen

BASE = "https://api.github.com/repos/qh7574/"
LUTISTA = "s1-mod-lutista-plus"
DEVKIT = "lumix-s1-devkit"
PIN = "sha256:df79981877e6b88cb312531fd02c95ab1ea1e064224c19cc0df9046a0043339f"


def get(path):
    headers = {"Accept":"application/vnd.github+json", "User-Agent":"FLASH-compatibility-check"}
    if os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer "+os.environ["GITHUB_TOKEN"]
    with urlopen(Request(BASE+path,headers=headers),timeout=25) as response:
        return json.load(response)


def changes(get):
    release = get(LUTISTA+"/releases/latest")
    if release["tag_name"] != "v2.5.2" or not any(
            a["name"]=="LutistaPlus-v2.5.2-sd_card.zip" and a.get("digest")==PIN
            for a in release["assets"]):
        yield "Review Lutista+ release and card archive. Do not change the installer without retesting."
    for repo, expected in [(LUTISTA,"447233bfe2fcf6dc70c77f3115c5e119a62c3bf6"),
                           (DEVKIT,"9eb3839257856be7a53add0560d01e63b9113255")]:
        rev = get(repo+"/commits/HEAD")["sha"]
        if rev != expected:
            yield "Review https://github.com/qh7574/"+repo+"/compare/"+expected+"..."+rev


if __name__ == "__main__":
    updates = list(changes(get))
    for message in updates:
        print("::error::"+message)
    if updates:
        raise SystemExit(1)
    print("PASS Lutista+ v2.5.2 archive, Lutista+ HEAD and devkit HEAD unchanged")
