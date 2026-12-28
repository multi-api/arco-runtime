"""Tests of scripts/runtime_aws.py with fake AWS clients (no boto3, no network). Run: python3 -I tests/runtime_aws_test.py"""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import runtime_aws as r  # noqa: E402

DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
NO_SLEEP = lambda _s: None  # noqa: E731


class NotFound(Exception):
    def __init__(self):
        super().__init__("not found")
        self.response = {"Error": {"Code": "ResourceNotFoundException"}}


class FakeCore:
    def __init__(self, versions=None, aliases=None, states=None):
        self.versions = versions or {}
        self.aliases = aliases or {}
        self.states = list(states or [])
        self.calls = []

    def get_runtime_version(self, RuntimeName, Name):
        if Name not in self.versions:
            raise NotFound()
        v = dict(self.versions[Name])
        if self.states:
            v["State"] = self.states.pop(0)
        return v

    def create_runtime_version(self, RuntimeName, Name, ImageUri, ReleaseNotes):
        self.calls.append(("create_version", Name, ImageUri))
        digest = ImageUri.rsplit("@", 1)[1]
        self.versions[Name] = {"State": "CREATING", "Arn": f"arn:{Name}", "ResolvedUri": f"repo@{digest}",
                               "Compatibility": {"Architectures": ["arm64"]}}
        self.states = ["CREATING", "ACTIVE"]

    def get_runtime_alias(self, RuntimeName, Name):
        if Name not in self.aliases:
            raise NotFound()
        return {"State": "ACTIVE", "RuntimeVersion": self.aliases[Name]}

    def create_runtime_alias(self, RuntimeName, Name, RuntimeVersion):
        self.calls.append(("create_alias", Name, RuntimeVersion))
        self.aliases[Name] = RuntimeVersion

    def update_runtime_alias(self, RuntimeName, Name, RuntimeVersion):
        self.calls.append(("update_alias", Name, RuntimeVersion))
        self.aliases[Name] = RuntimeVersion


class FakeLambda:
    def __init__(self, answer, running_version):
        self.answer = answer
        self.running = running_version
        self.updated = []

    def update_function_configuration(self, FunctionName, Environment):
        self.updated.append(Environment)

    def get_function_configuration(self, FunctionName):
        return {"LastUpdateStatus": "Successful",
                "RuntimeVersionConfig": {"RuntimeVersionArn": f"arn:aws:lambda:us-east-1:1:runtime/arco-php-85/version/{self.running}"}}

    def invoke(self, FunctionName, Payload):
        return {"Payload": io.BytesIO(json.dumps(self.answer).encode())}


ACTIVE = {"State": "ACTIVE", "Arn": "arn:v", "ResolvedUri": f"repo@{DIGEST}", "Compatibility": {"Architectures": ["arm64"]}}
GOOD = {"php": "8.5.14", "extensions": ["Core", "PDO"], "arch": "aarch64", "contract": "c1", "binary": "/usr/local/bin/php"}


class PublishTest(unittest.TestCase):
    def test_creates_missing_version_by_digest(self):
        core = FakeCore()
        out = r.publish(core, "123", "us-east-1", "arco-php-85", "8.5.14-r1", "arco-runtime", DIGEST, NO_SLEEP)
        self.assertEqual(core.calls, [("create_version", "8.5.14-r1", f"123.dkr.ecr.us-east-1.amazonaws.com/arco-runtime@{DIGEST}")])
        self.assertTrue(out["created"])
        self.assertEqual(out["digest"], DIGEST)

    def test_rerun_accepts_same_digest_without_creating(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE})
        out = r.publish(core, "123", "us-east-1", "arco-php-85", "8.5.14-r1", "arco-runtime", DIGEST, NO_SLEEP)
        self.assertEqual(core.calls, [])
        self.assertFalse(out["created"])

    def test_refuses_existing_version_with_other_image(self):
        core = FakeCore(versions={"8.5.14-r1": dict(ACTIVE, ResolvedUri=f"repo@{OTHER}")})
        with self.assertRaisesRegex(r.Failure, "exists with image"):
            r.publish(core, "123", "us-east-1", "arco-php-85", "8.5.14-r1", "arco-runtime", DIGEST, NO_SLEEP)

    def test_fails_when_version_fails(self):
        core = FakeCore(versions={"8.5.14-r1": dict(ACTIVE, State="FAILED")})
        with self.assertRaisesRegex(r.Failure, "is FAILED"):
            r.publish(core, "123", "us-east-1", "arco-php-85", "8.5.14-r1", "arco-runtime", DIGEST, NO_SLEEP)

    def test_refuses_version_without_arm64(self):
        core = FakeCore(versions={"8.5.14-r1": dict(ACTIVE, Compatibility={"Architectures": ["x86_64"]})})
        with self.assertRaisesRegex(r.Failure, "not arm64"):
            r.publish(core, "123", "us-east-1", "arco-php-85", "8.5.14-r1", "arco-runtime", DIGEST, NO_SLEEP)


class PromoteTest(unittest.TestCase):
    def test_moves_existing_alias(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE}, aliases={"c1": "8.5.13-r1"})
        out = r.promote(core, "us-east-1", "arco-php-85", "8.5.14-r1", DIGEST, "c1", NO_SLEEP)
        self.assertEqual(core.calls, [("update_alias", "c1", "8.5.14-r1")])
        self.assertEqual(out["previous"], "8.5.13-r1")

    def test_creates_alias_the_first_time(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE})
        r.promote(core, "us-east-1", "arco-php-85", "8.5.14-r1", DIGEST, "c1", NO_SLEEP)
        self.assertEqual(core.calls, [("create_alias", "c1", "8.5.14-r1")])

    def test_refuses_other_digest(self):
        core = FakeCore(versions={"8.5.14-r1": dict(ACTIVE, ResolvedUri=f"repo@{OTHER}")})
        with self.assertRaisesRegex(r.Failure, "uses image"):
            r.promote(core, "us-east-1", "arco-php-85", "8.5.14-r1", DIGEST, "c1", NO_SLEEP)
        self.assertEqual(core.calls, [])

    def test_refuses_inactive_version(self):
        core = FakeCore(versions={"8.5.14-r1": dict(ACTIVE, State="CREATING")})
        with self.assertRaisesRegex(r.Failure, "not ACTIVE"):
            r.promote(core, "us-east-1", "arco-php-85", "8.5.14-r1", DIGEST, "c1", NO_SLEEP)


class CanaryTest(unittest.TestCase):
    def test_passes_and_moves_only_canary_alias(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE}, aliases={"c1": "8.5.13-r1", "canary": "8.5.13-r1"})
        lam = FakeLambda(GOOD, "8.5.14-r1")
        r.canary(core, lam, "us-east-1", "arco-php-85", "8.5.14-r1", "8.5.14", ["PDO", "Core"], NO_SLEEP)
        self.assertEqual(core.aliases, {"c1": "8.5.13-r1", "canary": "8.5.14-r1"})
        self.assertEqual(lam.updated, [{"Variables": {"ARCO_CANARY_VERSION": "8.5.14-r1"}}])

    def test_reports_every_difference(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE})
        bad = dict(GOOD, php="8.5.13", extensions=["Core", "xdebug"], contract=None)
        with self.assertRaises(r.Failure) as caught:
            r.canary(core, FakeLambda(bad, "8.5.14-r1"), "us-east-1", "arco-php-85", "8.5.14-r1", "8.5.14", ["Core", "PDO"], NO_SLEEP)
        message = str(caught.exception)
        for part in ("PHP 8.5.13 instead of 8.5.14", "missing extensions: PDO", "extra extensions: xdebug", "contract None"):
            self.assertIn(part, message)

    def test_refuses_function_still_on_old_version(self):
        core = FakeCore(versions={"8.5.14-r1": ACTIVE})
        with self.assertRaisesRegex(r.Failure, "not version 8.5.14-r1"):
            r.canary(core, FakeLambda(GOOD, "8.5.13-r1"), "us-east-1", "arco-php-85", "8.5.14-r1", "8.5.14", ["Core", "PDO"], NO_SLEEP)


class CanaryFunctionTest(unittest.TestCase):
    def test_probe_zip_keeps_bootstrap_executable(self):
        import zipfile
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "runtime", "probe")
        with zipfile.ZipFile(io.BytesIO(r.probe_zip(here))) as archive:
            modes = {i.filename: (i.external_attr >> 16) & 0o777 for i in archive.infolist()}
        self.assertEqual(modes, {"bootstrap": 0o755, "probe.php": 0o644})

    def test_creates_missing_canary_function_on_canary_alias(self):
        created = []

        class Missing(FakeLambda):
            exists = False

            def get_function_configuration(self, FunctionName):
                if not self.exists:
                    raise NotFound()
                return dict(super().get_function_configuration(FunctionName), State="Active")

            def create_function(self, **kwargs):
                created.append(kwargs)
                self.exists = True

        r.ensure_canary_function(Missing(GOOD, "8.5.14-r1"), "123", "us-east-1", "arco-php-85", b"zip", NO_SLEEP)
        self.assertEqual(created[0]["RuntimeConfig"], {"RuntimeArn": "arn:aws:lambda:us-east-1:123:runtime/arco-php-85", "RuntimeAlias": "canary"})
        self.assertEqual(created[0]["Role"], "arn:aws:iam::123:role/arco-runtime-canary")


class ArgumentTest(unittest.TestCase):
    def run_main(self, *argv):
        err = io.StringIO()
        old, sys.stderr = sys.stderr, err
        try:
            code = r.main(list(argv))
        finally:
            sys.stderr = old
        return code, err.getvalue()

    def test_rejects_bad_inputs_before_aws(self):
        base = ["--runtime", "arco-php-85", "--version", "8.5.14-r1", "--regions", "us-east-1", "--digest", DIGEST]
        cases = [
            (["publish", "--runtime", "php85", "--version", "8.5.14-r1", "--regions", "us-east-1", "--digest", DIGEST], "invalid runtime name"),
            (["publish", "--runtime", "arco-php-85", "--version", "8.5.14", "--regions", "us-east-1", "--digest", DIGEST], "invalid runtime version"),
            (["publish", "--runtime", "arco-php-85", "--version", "8.5.14-r1", "--regions", "us-east-1;x", "--digest", DIGEST], "invalid region"),
            (["publish", "--runtime", "arco-php-85", "--version", "8.5.14-r1", "--regions", "us-east-1", "--digest", "abc"], "invalid image digest"),
            (["canary", *base], "canary needs --php and --extensions"),
            (["promote", *base, "--alias", "canary"], "promote only moves the c1 alias"),
        ]
        for argv, message in cases:
            code, err = self.run_main(*argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(message, err, argv)

    def test_wait_times_out(self):
        with self.assertRaisesRegex(r.Failure, "not ACTIVE after"):
            r.wait_for(lambda: {"State": "CREATING"}, "thing", timeout=10, delay=5, sleep=NO_SLEEP)


if __name__ == "__main__":
    unittest.main(verbosity=1)
