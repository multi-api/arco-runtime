#!/usr/bin/env python3
"""AWS side of the Arco managed PHP runtime (Lambda customer-managed runtimes).

publish  Creates the runtime version <version> from the image <digest> in every region, or checks that an existing
         version with that name already uses that digest (a re-run after a partial failure). Never moves an alias.
canary   Points the `canary` alias at <version> in every region, cold-starts the canary function on it and checks
         what PHP it runs: version, extensions, architecture, runtime contract.
promote  Points <alias> (c1) at <version> in the given regions, after checking the version is ACTIVE and uses <digest>.

Usage:
  runtime_aws.py publish --runtime arco-php-85 --version 8.5.14-r1 --repository arco-runtime --digest sha256:... --regions us-east-1,...
  runtime_aws.py canary  --runtime arco-php-85 --version 8.5.14-r1 --php 8.5.14 --extensions runtime/php-8.5.json --regions ...
  runtime_aws.py promote --runtime arco-php-85 --version 8.5.14-r1 --digest sha256:... --alias c1 --regions ...

Prints one JSON object per region on stdout. Exits 1 on the first problem.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Any, Callable

RUNTIME_RE = re.compile(r"^arco-php-[0-9]{2,3}$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+-r[1-9][0-9]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-[0-9]$")
ALIASES = ("c1", "canary")
CANARY_FUNCTION = "arco-runtime-canary"
CONTRACT = "c1"


class Failure(Exception):
    pass


def check(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.fullmatch(value):
        raise Failure(f"invalid {what}: {value!r}")
    return value


def regions(value: str) -> list[str]:
    items = [r.strip() for r in value.split(",") if r.strip()]
    if not items:
        raise Failure("no regions given")
    return [check(REGION_RE, r, "region") for r in items]


def wait_for(read: Callable[[], dict[str, Any]], what: str, ready: str = "ACTIVE", timeout: float = 600, delay: float = 5,
             sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Polls read() until its State is `ready`; fails on FAILED or after timeout seconds."""
    waited = 0.0
    while True:
        state = read()
        if state.get("State") == ready:
            return state
        if state.get("State") in ("FAILED", "Failed", "PENDING_DELETION", "DELETING"):
            raise Failure(f"{what} is {state.get('State')}: {state.get('StateReason') or state}")
        if waited >= timeout:
            raise Failure(f"{what} not {ready} after {int(timeout)} s (state {state.get('State')})")
        sleep(delay)
        waited += delay


def digest_of(version: dict[str, Any]) -> str:
    uri = version.get("ResolvedUri") or ""
    return uri.rsplit("@", 1)[-1] if "@" in uri else ""


def not_found(error: Exception) -> bool:
    code = getattr(error, "response", {}).get("Error", {}).get("Code")
    return code in ("ResourceNotFoundException", "NotFoundException")


def publish(core: Any, account: str, region: str, runtime: str, version: str, repository: str, digest: str,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    try:
        existing = core.get_runtime_version(RuntimeName=runtime, Name=version)
    except Exception as error:  # noqa: BLE001 - botocore raises a client-specific class
        if not not_found(error):
            raise
        existing = None
    if existing is not None:
        if digest_of(existing) != digest:
            raise Failure(f"{region}: {runtime} version {version} exists with image {digest_of(existing) or '?'}, not {digest}")
    else:
        image = f"{account}.dkr.ecr.{region}.amazonaws.com/{repository}@{digest}"
        core.create_runtime_version(RuntimeName=runtime, Name=version, ImageUri=image,
                                    ReleaseNotes=f"PHP {version.rsplit('-r', 1)[0]}, image {digest}")
    ready = wait_for(lambda: core.get_runtime_version(RuntimeName=runtime, Name=version), f"{region}: {runtime} {version}",
                     sleep=sleep)
    architectures = ready.get("Compatibility", {}).get("Architectures", [])
    if "arm64" not in architectures:
        raise Failure(f"{region}: {runtime} {version} supports {architectures}, not arm64")
    return {"region": region, "version": version, "arn": ready.get("Arn"), "digest": digest_of(ready), "created": existing is None}


def point_alias(core: Any, region: str, runtime: str, alias: str, version: str,
                sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    if alias not in ALIASES:
        raise Failure(f"unknown alias {alias!r}")
    try:
        current = core.get_runtime_alias(RuntimeName=runtime, Name=alias)
    except Exception as error:  # noqa: BLE001
        if not not_found(error):
            raise
        current = None
    previous = current.get("RuntimeVersion") if current else None
    if current is None:
        core.create_runtime_alias(RuntimeName=runtime, Name=alias, RuntimeVersion=version)
    elif previous != version:
        core.update_runtime_alias(RuntimeName=runtime, Name=alias, RuntimeVersion=version)
    wait_for(lambda: core.get_runtime_alias(RuntimeName=runtime, Name=alias), f"{region}: alias {alias}", sleep=sleep)
    return {"region": region, "alias": alias, "version": version, "previous": previous}


def promote(core: Any, region: str, runtime: str, version: str, digest: str, alias: str,
            sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    found = core.get_runtime_version(RuntimeName=runtime, Name=version)
    if found.get("State") != "ACTIVE":
        raise Failure(f"{region}: {runtime} {version} is {found.get('State')}, not ACTIVE")
    if digest_of(found) != digest:
        raise Failure(f"{region}: {runtime} {version} uses image {digest_of(found)}, not {digest}")
    return point_alias(core, region, runtime, alias, version, sleep)


def expected_extensions(path: str) -> list[str]:
    with open(path, encoding="utf-8") as handle:
        spec = json.load(handle)
    extensions = spec.get("extensions")
    if not isinstance(extensions, list) or not all(isinstance(e, str) for e in extensions) or not extensions:
        raise Failure(f"{path}: extensions must be a non-empty list of strings")
    return extensions


def judge_probe(region: str, answer: dict[str, Any], php: str, extensions: list[str]) -> None:
    problems = []
    if answer.get("php") != php:
        problems.append(f"PHP {answer.get('php')} instead of {php}")
    loaded = answer.get("extensions") if isinstance(answer.get("extensions"), list) else []
    missing = sorted(set(extensions) - set(loaded))
    extra = sorted(set(loaded) - set(extensions))
    if missing:
        problems.append("missing extensions: " + ", ".join(missing))
    if extra:
        problems.append("extra extensions: " + ", ".join(extra))
    if answer.get("arch") != "aarch64":
        problems.append(f"architecture {answer.get('arch')}")
    if answer.get("contract") != CONTRACT:
        problems.append(f"contract {answer.get('contract')} instead of {CONTRACT}")
    if answer.get("binary") != "/usr/local/bin/php":
        problems.append(f"ARCO_PHP_BINARY {answer.get('binary')}")
    if problems:
        raise Failure(f"{region}: canary: " + "; ".join(problems))


def probe_zip(directory: str) -> bytes:
    """The canary function's code: runtime/probe/{bootstrap,probe.php}, bootstrap executable."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, mode in (("bootstrap", 0o755), ("probe.php", 0o644)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(f"{directory}/{name}", "rb") as handle:
                archive.writestr(info, handle.read())
    return buffer.getvalue()


def ensure_canary_function(lam: Any, account: str, region: str, runtime: str, code: bytes,
                           sleep: Callable[[float], None] = time.sleep) -> None:
    """Creates the canary function on the canary alias the first time (it needs an ACTIVE alias to exist)."""
    try:
        lam.get_function_configuration(FunctionName=CANARY_FUNCTION)
        return
    except Exception as error:  # noqa: BLE001
        if not not_found(error):
            raise
    lam.create_function(
        FunctionName=CANARY_FUNCTION, Runtime="custom", Handler="probe", Architectures=["arm64"], MemorySize=512, Timeout=10,
        RuntimeConfig={"RuntimeArn": f"arn:aws:lambda:{region}:{account}:runtime/{runtime}", "RuntimeAlias": "canary"},
        Role=f"arn:aws:iam::{account}:role/{CANARY_FUNCTION}", Code={"ZipFile": code},
        Tags={"purpose": "arco-runtime-canary"})
    wait_for(lambda: lam.get_function_configuration(FunctionName=CANARY_FUNCTION), f"{region}: {CANARY_FUNCTION}",
             ready="Active", sleep=sleep)


def canary(core: Any, lam: Any, region: str, runtime: str, version: str, php: str, extensions: list[str],
           sleep: Callable[[float], None] = time.sleep, account: str = "", code: bytes = b"") -> dict[str, Any]:
    point_alias(core, region, runtime, "canary", version, sleep)
    if code:
        ensure_canary_function(lam, account, region, runtime, code, sleep)
    # A configuration change forces a cold start, which starts on the version the alias now points to.
    lam.update_function_configuration(FunctionName=CANARY_FUNCTION, Environment={"Variables": {"ARCO_CANARY_VERSION": version}})
    wait_for(lambda: {"State": "ACTIVE" if lam.get_function_configuration(FunctionName=CANARY_FUNCTION).get("LastUpdateStatus") == "Successful" else "UPDATING"},
             f"{region}: {CANARY_FUNCTION} update", sleep=sleep)
    config = lam.get_function_configuration(FunctionName=CANARY_FUNCTION)
    running = (config.get("RuntimeVersionConfig") or {}).get("RuntimeVersionArn", "")
    if not running.endswith(f"/version/{version}"):
        raise Failure(f"{region}: {CANARY_FUNCTION} runs {running or '?'}, not version {version}")
    result = lam.invoke(FunctionName=CANARY_FUNCTION, Payload=b"{}")
    payload = result["Payload"].read()
    if result.get("FunctionError"):
        raise Failure(f"{region}: canary failed: {payload[:500]!r}")
    judge_probe(region, json.loads(payload), php, extensions)
    return {"region": region, "canary": "ok", "version": version, "php": php}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["publish", "canary", "promote"])
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--regions", required=True)
    parser.add_argument("--repository")
    parser.add_argument("--digest")
    parser.add_argument("--php")
    parser.add_argument("--extensions")
    parser.add_argument("--alias", default="c1")
    args = parser.parse_args(argv)
    try:
        runtime = check(RUNTIME_RE, args.runtime, "runtime name")
        version = check(VERSION_RE, args.version, "runtime version")
        targets = regions(args.regions)
        if args.command in ("publish", "promote"):
            check(DIGEST_RE, args.digest or "", "image digest")
        if args.command == "canary" and not (args.php and args.extensions):
            raise Failure("canary needs --php and --extensions")
        if args.command == "promote" and args.alias != "c1":
            raise Failure("promote only moves the c1 alias")
        import boto3  # imported late so argument errors need no AWS SDK

        account = boto3.client("sts").get_caller_identity()["Account"]
        for region in targets:
            core = boto3.client("lambda-core", region_name=region)
            if args.command == "publish":
                if not args.repository or not re.fullmatch(r"[a-z0-9][a-z0-9/_.-]*", args.repository):
                    raise Failure("publish needs a valid --repository")
                out = publish(core, account, region, runtime, version, args.repository, args.digest)
            elif args.command == "canary":
                lam = boto3.client("lambda", region_name=region)
                code = probe_zip(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "runtime", "probe"))
                out = canary(core, lam, region, runtime, version, args.php, expected_extensions(args.extensions),
                             account=account, code=code)
            else:
                out = promote(core, region, runtime, version, args.digest, args.alias)
            print(json.dumps(out), flush=True)
    except Failure as failure:
        print(str(failure), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
