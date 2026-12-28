"""Tests of the policies scripts/runtime_infra.py writes. Run: python3 -I tests/runtime_infra_test.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import runtime_infra as i  # noqa: E402


class PolicyTest(unittest.TestCase):
    def test_roles_trust_only_their_environment(self):
        for env in ("runtime-publish", "runtime-promote"):
            cond = i.trust("111122223333", env)["Statement"][0]["Condition"]["StringEquals"]
            self.assertEqual(cond["token.actions.githubusercontent.com:sub"], f"repo:multi-api@215907801/arco-runtime@1419002961:environment:{env}")
            self.assertEqual(cond["token.actions.githubusercontent.com:aud"], "sts.amazonaws.com")

    def test_runtime_is_shared_through_c1_only(self):
        st = i.runtime_policy("111122223333", "us-east-1", "arco-php-85")["Statement"]
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]["Principal"], "*")
        self.assertEqual(st[0]["Action"], "lambda:AssociateRuntimeAlias")
        self.assertEqual(st[0]["Resource"], "arn:aws:lambda:us-east-1:111122223333:runtime/arco-php-85/alias/c1")

    def test_publisher_cannot_touch_c1_and_promoter_only_c1(self):
        pub = i.publisher_policy("111122223333")["Statement"]
        resources = [r for s in pub for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]
        self.assertFalse(any(r.endswith("/alias/c1") for r in resources))
        aliases = [s for s in i.promoter_policy("111122223333")["Statement"] if "Alias" in " ".join(s["Action"])]
        self.assertEqual([s["Resource"] for s in aliases], ["arn:aws:lambda:*:111122223333:runtime/arco-php-*/alias/c1"])

    def test_lambda_pulls_only_for_this_accounts_runtimes(self):
        cond = i.ecr_policy("111122223333", "eu-west-1")["Statement"][0]["Condition"]
        self.assertEqual(cond["StringEquals"]["aws:SourceAccount"], "111122223333")
        self.assertEqual(cond["ArnLike"]["aws:SourceArn"], "arn:aws:lambda:eu-west-1:111122223333:runtime/*")

    def test_reads_regions_and_runtimes_from_the_repo(self):
        self.assertIn("us-east-1", i.regions())
        self.assertNotIn("sa-west-1", i.regions())
        self.assertEqual(i.runtimes(), ["arco-php-85"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
