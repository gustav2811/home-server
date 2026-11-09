#!/usr/bin/env python3
"""Compare the running release with a registry candidate for the Lenovo."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import HTTPRedirectHandler, Request, build_opener

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def inspect(reference: str, template: str) -> dict:
    result = subprocess.run(
        ["docker", "buildx", "imagetools", "inspect", "--format", template, "--", reference],
        check=True, capture_output=True, text=True, timeout=30,
    )
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("expected a registry object")
    return value


def platform_digest(reference: str) -> tuple[str, str]:
    manifest = inspect(reference, "{{json .Manifest}}")
    root = manifest["digest"]
    if "manifests" in manifest:
        matching = [
            child["digest"] for child in manifest["manifests"]
            if child.get("platform", {}).get("os") == "linux"
            and child.get("platform", {}).get("architecture") == "amd64"
        ]
        if len(matching) != 1:
            raise ValueError("expected one linux/amd64 manifest")
        platform = matching[0]
    else:
        # Use the resolved digest so the platform check cannot race a tag change.
        repository = reference.split("@", 1)[0]
        if ":" in repository.rsplit("/", 1)[-1]:
            repository = repository.rsplit(":", 1)[0]
        config = inspect(f"{repository}@{root}", "{{json .Image}}")
        if (config.get("os"), config.get("architecture")) != ("linux", "amd64"):
            raise ValueError("manifest is not linux/amd64")
        platform = root
    if not DIGEST.fullmatch(root) or not DIGEST.fullmatch(platform):
        raise ValueError("registry returned an invalid digest")
    return root, platform


def compare(deployed: str, candidate: str) -> tuple[str, bool]:
    if not DIGEST.fullmatch(deployed.partition("@")[2]):
        raise ValueError("deployed reference must be pinned by digest")
    _, deployed_platform = platform_digest(deployed)
    candidate_root, candidate_platform = platform_digest(candidate)
    changed = deployed_platform != candidate_platform
    label = "Image change to review" if changed else "Same linux/amd64 image"
    return f"{label}: {candidate} ({candidate_root})", changed


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def publish_report(message: str) -> None:
    credential = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "ntfy-publisher"
    config = json.loads(credential.read_text())
    topic, token = config["topic"], config["token"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", topic) or not re.fullmatch(r"tk_[A-Za-z0-9_-]+", token):
        raise ValueError("invalid ntfy credential")
    payload = {"topic": topic, "title": "Home server image review", "message": message}
    request = Request(
        "https://ntfy.sh/",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with build_opener(RejectRedirects()).open(request, timeout=15) as response:
        if response.status != 200:
            raise ValueError("unexpected ntfy response")


def weekly_report(inventory: Path) -> int:
    images = json.loads(inventory.read_text())
    if not isinstance(images, list) or not images:
        raise ValueError("image inventory must contain at least one comparison")
    alert_needed = False
    incomplete = False
    for image in images:
        label = image["name"]
        try:
            result, changed = compare(image["deployed"], image["candidate"])
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            print(f"{label}: registry comparison unavailable", file=sys.stderr, flush=True)
            alert_needed = True
            incomplete = True
        else:
            print(f"{label}: {result}", flush=True)
            if changed:
                alert_needed = True
    if alert_needed:
        publish_report("Container image review needs attention. See the server journal.")
    return int(incomplete)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("deployed", nargs="?", help="registry reference pinned by digest")
    parser.add_argument("candidate", nargs="?", help="upstream tag or published release digest")
    parser.add_argument("--weekly-report", type=Path, metavar="INVENTORY")
    args = parser.parse_args()
    try:
        if args.weekly_report and not (args.deployed or args.candidate):
            return weekly_report(args.weekly_report)
        if not args.weekly_report and args.deployed and args.candidate:
            result, _ = compare(args.deployed, args.candidate)
            print(result)
            return 0
        parser.error("provide both image references or --weekly-report INVENTORY")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
        print(f"Image review failed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
