#!/usr/bin/env python3
"""One-time, idempotent setup of the Arco managed runtime in the publishing account (multiapi-common).

Run by a person with admin credentials, never by a workflow:
  AWS_PROFILE=multiapi-common python3 -I scripts/runtime_infra.py plan    # prints what it would create or update
  AWS_PROFILE=multiapi-common python3 -I scripts/runtime_infra.py apply   # creates or updates it

Global (IAM):
  - the GitHub Actions OIDC provider (token.actions.githubusercontent.com), if missing;
  - arco-runtime-publisher: assumed only by publish-runtime.yml in the runtime-publish environment of
    multi-api/arco-runtime; pushes to the arco-runtime ECR repositories, creates runtime versions, moves the canary
    alias and runs the canary function;
  - arco-runtime-promoter: assumed only by promote-runtime.yml in the runtime-promote environment; moves c1;
  - arco-runtime-canary: execution role of the canary function.
Per region of runtime/regions:
  - ECR repository arco-runtime (immutable tags, scan on push) whose policy lets Lambda pull for this account's
    runtimes;
  - one runtime per runtime/php-*.json, shared with any AWS account: the resource policy allows
    lambda:AssociateRuntimeAlias on the c1 alias only (versions and images stay private).
"""
from __future__ import annotations

import glob
import json
import os
import sys

# The repository uses GitHub's immutable OIDC subject (owner and repository ids), so the token's sub is
# repo:multi-api@<owner-id>/arco-runtime@<repo-id>:environment:<env>. It stops matching if the repository is deleted and
# recreated under the same name. Read with: gh api repos/multi-api/arco-runtime/actions/oidc/customization/sub
REPO_SUBJECT = "multi-api@215907801/arco-runtime@1419002961"
REPOSITORY = "arco-runtime"
OIDC_HOST = "token.actions.githubusercontent.com"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def regions() -> list[str]:
    with open(os.path.join(ROOT, "runtime", "regions"), encoding="utf-8") as handle:
        return [line.strip() for line in handle if line.strip()]


def runtimes() -> list[str]:
    names = []
    for path in sorted(glob.glob(os.path.join(ROOT, "runtime", "php-*.json"))):
        with open(path, encoding="utf-8") as handle:
            names.append(json.load(handle)["runtime"])
    return names


def trust(account: str, environment: str) -> dict:
    return {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow",
        "Principal": {"Federated": f"arn:aws:iam::{account}:oidc-provider/{OIDC_HOST}"},
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Condition": {"StringEquals": {f"{OIDC_HOST}:aud": "sts.amazonaws.com",
                                       f"{OIDC_HOST}:sub": f"repo:{REPO_SUBJECT}:environment:{environment}"}},
    }]}


def publisher_policy(account: str) -> dict:
    runtime = f"arn:aws:lambda:*:{account}:runtime/arco-php-*"
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "EcrLogin", "Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
        {"Sid": "EcrPushPull", "Effect": "Allow", "Resource": f"arn:aws:ecr:*:{account}:repository/{REPOSITORY}", "Action": [
            "ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload",
            "ecr:PutImage", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:DescribeImages"]},
        {"Sid": "RuntimeVersions", "Effect": "Allow", "Resource": [runtime, f"{runtime}/version/*"], "Action": [
            "lambda:GetRuntime", "lambda:ListRuntimeVersions", "lambda:CreateRuntimeVersion", "lambda:GetRuntimeVersion"]},
        {"Sid": "CanaryAlias", "Effect": "Allow", "Resource": f"{runtime}/alias/canary", "Action": [
            "lambda:CreateRuntimeAlias", "lambda:UpdateRuntimeAlias", "lambda:GetRuntimeAlias", "lambda:AssociateRuntimeAlias"]},
        {"Sid": "CanaryFunction", "Effect": "Allow", "Resource": f"arn:aws:lambda:*:{account}:function:arco-runtime-canary", "Action": [
            "lambda:CreateFunction", "lambda:GetFunction", "lambda:GetFunctionConfiguration",
            "lambda:UpdateFunctionConfiguration", "lambda:InvokeFunction", "lambda:TagResource"]},
        {"Sid": "CanaryRole", "Effect": "Allow", "Action": "iam:PassRole", "Resource": f"arn:aws:iam::{account}:role/arco-runtime-canary",
         "Condition": {"StringEquals": {"iam:PassedToService": "lambda.amazonaws.com"}}},
    ]}


def promoter_policy(account: str) -> dict:
    runtime = f"arn:aws:lambda:*:{account}:runtime/arco-php-*"
    return {"Version": "2012-10-17", "Statement": [
        {"Sid": "ReadVersions", "Effect": "Allow", "Action": ["lambda:GetRuntimeVersion"], "Resource": f"{runtime}/version/*"},
        {"Sid": "MoveC1", "Effect": "Allow", "Resource": f"{runtime}/alias/c1",
         "Action": ["lambda:CreateRuntimeAlias", "lambda:UpdateRuntimeAlias", "lambda:GetRuntimeAlias"]},
    ]}


def ecr_policy(account: str, region: str) -> dict:
    return {"Version": "2012-10-17", "Statement": [{
        "Sid": "LambdaRuntimePull", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"},
        "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:DescribeImages"],
        "Condition": {"StringEquals": {"aws:SourceAccount": account},
                      "ArnLike": {"aws:SourceArn": f"arn:aws:lambda:{region}:{account}:runtime/*"}},
    }]}


def runtime_policy(account: str, region: str, runtime: str) -> dict:
    return {"Version": "2012-10-17", "Statement": [{
        "Sid": "AnyAccountUsesC1", "Effect": "Allow", "Principal": "*", "Action": "lambda:AssociateRuntimeAlias",
        "Resource": f"arn:aws:lambda:{region}:{account}:runtime/{runtime}/alias/c1",
    }]}


CANARY_TRUST = {"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
TAGS = [{"Key": "purpose", "Value": "arco-runtime"}]


def missing(error: Exception) -> bool:
    code = getattr(error, "response", {}).get("Error", {}).get("Code", "")
    return code in ("NoSuchEntity", "ResourceNotFoundException", "RepositoryNotFoundException",
                    "RepositoryPolicyNotFoundException", "NotFoundException")


def main(argv: list[str]) -> int:
    if argv not in (["plan"], ["apply"]):
        print(__doc__, file=sys.stderr)
        return 1
    apply = argv == ["apply"]
    import boto3

    account = boto3.client("sts").get_caller_identity()["Account"]
    print(f"account {account}, mode {'apply' if apply else 'plan'}")

    def step(what: str, action=None) -> None:
        print(("apply: " if apply else "plan:  ") + what)
        if apply and action is not None:
            action()

    iam = boto3.client("iam")
    provider = f"arn:aws:iam::{account}:oidc-provider/{OIDC_HOST}"
    try:
        iam.get_open_id_connect_provider(OpenIDConnectProviderArn=provider)
        print(f"ok:    OIDC provider {OIDC_HOST}")
    except Exception as error:  # noqa: BLE001
        if not missing(error):
            raise
        step(f"create OIDC provider {OIDC_HOST}",
             lambda: iam.create_open_id_connect_provider(Url=f"https://{OIDC_HOST}", ClientIDList=["sts.amazonaws.com"], Tags=TAGS))

    roles = [
        ("arco-runtime-publisher", trust(account, "runtime-publish"), publisher_policy(account), None),
        ("arco-runtime-promoter", trust(account, "runtime-promote"), promoter_policy(account), None),
        ("arco-runtime-canary", CANARY_TRUST, None, "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"),
    ]
    for name, trust_doc, inline, managed in roles:
        try:
            iam.get_role(RoleName=name)
            step(f"update trust policy of role {name}", lambda n=name, t=trust_doc: iam.update_assume_role_policy(RoleName=n, PolicyDocument=json.dumps(t)))
        except Exception as error:  # noqa: BLE001
            if not missing(error):
                raise
            step(f"create role {name}", lambda n=name, t=trust_doc: iam.create_role(RoleName=n, AssumeRolePolicyDocument=json.dumps(t), Tags=TAGS, MaxSessionDuration=3600))
        if inline is not None:
            step(f"put inline policy {name} on role {name}", lambda n=name, p=inline: iam.put_role_policy(RoleName=n, PolicyName=n, PolicyDocument=json.dumps(p)))
        if managed is not None:
            step(f"attach {managed.rsplit('/', 1)[1]} to role {name}", lambda n=name, m=managed: iam.attach_role_policy(RoleName=n, PolicyArn=m))

    for region in regions():
        ecr = boto3.client("ecr", region_name=region)
        core = boto3.client("lambda-core", region_name=region)
        lam = boto3.client("lambda", region_name=region)
        try:
            ecr.describe_repositories(repositoryNames=[REPOSITORY])
            print(f"ok:    {region} ECR repository {REPOSITORY}")
        except Exception as error:  # noqa: BLE001
            if not missing(error):
                raise
            step(f"{region}: create ECR repository {REPOSITORY} (immutable tags, scan on push)", lambda e=ecr: e.create_repository(
                repositoryName=REPOSITORY, imageTagMutability="IMMUTABLE", imageScanningConfiguration={"scanOnPush": True},
                tags=[{"Key": "purpose", "Value": "arco-runtime"}]))
        step(f"{region}: set ECR repository policy (Lambda pulls for this account's runtimes)",
             lambda e=ecr, r=region: e.set_repository_policy(repositoryName=REPOSITORY, policyText=json.dumps(ecr_policy(account, r))))
        for runtime in runtimes():
            try:
                core.get_runtime(RuntimeName=runtime)
                print(f"ok:    {region} runtime {runtime}")
            except Exception as error:  # noqa: BLE001
                if not missing(error):
                    raise
                step(f"{region}: create runtime {runtime}", lambda c=core, n=runtime: c.create_runtime(
                    Name=n, Description=f"Arco managed PHP runtime ({n})", Tags={"purpose": "arco-runtime"}))
            arn = f"arn:aws:lambda:{region}:{account}:runtime/{runtime}"
            step(f"{region}: share {runtime} alias c1 with any account (resource policy)",
                 lambda l=lam, a=arn, r=region, n=runtime: l.put_resource_policy(ResourceArn=a, Policy=json.dumps(runtime_policy(account, r, n))))
    print("done" if apply else "plan only: run with apply to make these changes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
