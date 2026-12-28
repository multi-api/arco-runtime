# arco-runtime

Immutable FrankenPHP runtime builds for [Arco](https://github.com/multi-api/arco), which deploys PHP/Laravel apps to AWS Lambda Web Functions. Each release mirrors the official static FrankenPHP `linux-aarch64` binary after verifying its GitHub attestation and upstream digest, then re-attests it from this repository.

## Build id scheme

`<frankenphp-version>-r<revision>`, for example `1.13.0-r1`. The release tag is `frankenphp-1.13.0-r1`. Each release contains `frankenphp-linux-aarch64`, `php-linux-aarch64` (a static PHP CLI with the same PHP version and extensions), `SHA256SUMS` and `build.json` (version, PHP version, sha256, size, origin, extensions, and `php_cli`: sha256, size, spc tag, extensions).

## Publishing a build

`spc_tag` is the static-php-cli release used to build the PHP CLI. `extensions` is the list FrankenPHP builds its static binary with, at the release tag:

- **1.13.5 and later:** the `extensions:` line of `craft.yml` (`gh api "repos/php/frankenphp/contents/craft.yml?ref=v1.13.5" --jq .content | base64 -d | grep ^extensions:`).
- **Before 1.13.5:** `defaultExtensions` in `build-static.sh` (`gh api "repos/php/frankenphp/contents/build-static.sh?ref=v1.13.0" --jq .content | base64 -d | grep ^defaultExtensions=`).

**That list can be short of what the binary really loads.** FrankenPHP builds with `with-suggests: true`, so an extension another one suggests is compiled in without being named, and `scripts/build-php.sh` builds exactly the list it is given. For `frankenphp-1.13.5-r1` (spc 2.8.5) the parity check failed until `msgpack` (suggested by `memcached`) was added by hand: the `extensions` input was the `craft.yml` list plus `msgpack`. Expect to add it again for the next build, and always start with a dry run: `scripts/parity.php` names the extensions that differ, and the binary's real list is in `build.json` of the previous release (`gh release download <tag> -p build.json -O - | jq .extensions`).

The commands below show the 1.13.0 list; take the list of the version you publish.

Dry run (builds and verifies, uploads the result as a workflow artifact only):

```bash
gh workflow run publish.yml -f frankenphp_version=1.13.0 -f revision=1 -f spc_tag=2.8.5 \
  -f extensions=amqp,apcu,ast,bcmath,brotli,bz2,calendar,ctype,curl,dba,dom,exif,fileinfo,filter,ftp,gd,gmp,gettext,iconv,igbinary,imagick,intl,ldap,lz4,mbregex,mbstring,memcached,mysqli,mysqlnd,opcache,openssl,password-argon2,parallel,pcntl,pdo,pdo_mysql,pdo_pgsql,pdo_sqlite,pgsql,phar,posix,protobuf,readline,redis,session,shmop,simplexml,soap,sockets,sodium,sqlite3,ssh2,sysvmsg,sysvsem,sysvshm,tidy,tokenizer,xlswriter,xml,xmlreader,xmlwriter,xsl,xz,zip,zlib,yaml,zstd -f publish=false
```

Publish (creates the release and attestation):

```bash
gh workflow run publish.yml -f frankenphp_version=1.13.0 -f revision=1 -f spc_tag=2.8.5 \
  -f extensions=amqp,apcu,ast,bcmath,brotli,bz2,calendar,ctype,curl,dba,dom,exif,fileinfo,filter,ftp,gd,gmp,gettext,iconv,igbinary,imagick,intl,ldap,lz4,mbregex,mbstring,memcached,mysqli,mysqlnd,opcache,openssl,password-argon2,parallel,pcntl,pdo,pdo_mysql,pdo_pgsql,pdo_sqlite,pgsql,phar,posix,protobuf,readline,redis,session,shmop,simplexml,soap,sockets,sodium,sqlite3,ssh2,sysvmsg,sysvsem,sysvshm,tidy,tokenizer,xlswriter,xml,xmlreader,xmlwriter,xsl,xz,zip,zlib,yaml,zstd -f publish=true
```

The workflow has three jobs. `build-php` runs with a read-only token: it builds the PHP CLI with `scripts/build-php.sh` (static-php-cli) and uploads only that binary. `verify` also runs with a read-only token and never runs build code: it downloads the upstream binary, verifies its attestation, smoke-tests it, then takes the PHP CLI from `build-php`, checks parity (`scripts/parity.php`, run by the runner's PHP), runs the CLI in `public.ecr.aws/lambda/provided:al2023`, enforces a 100 MB size gate, records the CLI's sha256 as a job output, and uploads both binaries, `SHA256SUMS` and `build.json` as a workflow artifact. `publish` (only when `publish=true`) holds the write and OIDC permissions but never executes the binary: it re-verifies the upstream attestation, cross-checks sha256, size, digest and build id (and the PHP CLI's sha256, size and spc tag) against `build.json`, checks the PHP CLI's sha256 against the `verify` job output, re-checks that the tag is free, then attests and creates the release. Runs for the same build id are serialized.

You can also run `scripts/mirror.sh <version> <revision> <outdir>` locally (needs `gh`, `jq`, and Docker on non-arm64-Linux hosts).

## Immutability rule

Never delete or replace a release. If anything needs to change, publish a new revision (`-r2`, ...). The workflow refuses to overwrite an existing tag.

## Verifying a download

```bash
gh attestation verify frankenphp-linux-aarch64 --repo multi-api/arco-runtime --signer-workflow multi-api/arco-runtime/.github/workflows/publish.yml
gh attestation verify php-linux-aarch64 --repo multi-api/arco-runtime --signer-workflow multi-api/arco-runtime/.github/workflows/publish.yml
```

## PHP CLI build and parity check

`scripts/build-php.sh <php-version> <spc-tag> <extensions-csv> <outdir>` builds a static PHP CLI (`<outdir>/php-linux-aarch64`) with [static-php-cli](https://github.com/crazywhalecc/static-php-cli): musl, ZTS, opcache JIT disabled. It uses static-php-cli's self-contained release binary for `<spc-tag>` (`spc-linux-aarch64.tar.gz`, checked against the release's sha256 digest), so it needs no PHP or Composer. It only runs on Linux aarch64 (needs `gh`, authenticated).

`php scripts/parity.php <frankenphp-inspect.json> <php-inspect.json>` checks that the CLI has FrankenPHP's PHP version and exactly its extensions (minus `frankenphp-cli`). Both inputs are the output of `scripts/inspect.php`.

Run the parity tests (needs `php`):

```bash
bash tests/parity-test.sh
bash tests/build-php-args-test.sh
bash tests/add-php-cli-test.sh
```

## Managed PHP runtime

Arco's classic functions (console, queue workers, `http()` functions, event-mode web) can run on a Lambda [customer-managed runtime](https://docs.aws.amazon.com/lambda/latest/dg/runtimes-customer-managed.html) that Multi API publishes, instead of carrying `bin/php` in every deploy. Customers opt in with `managed(true)` (or the Arco Cloud setting). The runtime has its own release cycle: its PHP CLI is built at its own PHP patch version, independent of the FrankenPHP builds above.

- **Account:** `multiapi-common`. **Regions:** `runtime/regions` (`sa-west-1` has no customer-managed runtimes yet).
- **Runtimes:** one per PHP minor, named in `runtime/php-<minor>.json` (`arco-php-85`): `arn:aws:lambda:<region>:<account>:runtime/arco-php-85`.
- **Alias `c1`:** what customer functions use. It names the runtime contract with the function zip: `ARCO_PHP_BINARY=/usr/local/bin/php`, `ARCO_RUNTIME_CONTRACT=c1`, the PHP minor and exactly the extensions in `runtime/php-<minor>.json`. A version that breaks the contract goes under a new alias. Functions in Auto mode start on the version `c1` points to at their next cold start.
- **Alias `canary`:** used only by the `arco-runtime-canary` function, to check a version before `c1` moves.
- **Sharing:** any AWS account may associate `c1` (resource policy principal `*`, action `lambda:AssociateRuntimeAlias`); versions and images stay private.
- **Image:** `runtime/Dockerfile`: `public.ecr.aws/lambda/provided:al2023` (pinned by digest), the PHP CLI at `/usr/local/bin/php`, and `runtime/bootstrap`, which runs the function zip's own `bootstrap`. An OCI image index, arm64 only for now. ECR repository `arco-runtime`, tags `php-<build>` (immutable).
- **Build id:** `<php-version>-r<revision>`, for example `8.5.14-r1`. Release tag `runtime-php-8.5.14-r1`, runtime version name `8.5.14-r1`. The release holds `php-linux-aarch64`, `SHA256SUMS` and `runtime.json` (PHP version, CLI sha256 and extensions, image digest, version ARN per region).

### Publishing a runtime version

Dry run (builds the CLI, checks its version and extensions against `runtime/php-<minor>.json`, builds and smoke-tests the image; uploads the result as an artifact):

```bash
gh workflow run publish-runtime.yml -f php_version=8.5.14 -f revision=1 -f spc_tag=2.8.5 -f publish=false
```

Publish (pushes the image to every region, creates the runtime versions, runs the canary, attests the CLI and the image, creates the release). It never moves `c1`:

```bash
gh workflow run publish-runtime.yml -f php_version=8.5.14 -f revision=1 -f spc_tag=2.8.5 -f publish=true
```

### Promoting a version (moves `c1`)

One region first, the rest after a soak. Every run waits for the owner's approval (`runtime-promote` environment). Rolling back is a promotion of the previous build.

```bash
gh workflow run promote-runtime.yml -f build=8.5.14-r1 -f regions=us-east-1
gh workflow run promote-runtime.yml -f build=8.5.14-r1 -f regions=all
```

### One-time setup

1. In `multiapi-common`, with admin credentials: `AWS_PROFILE=multiapi-common python3 -I scripts/runtime_infra.py plan`, then `apply`. It creates the GitHub OIDC provider, the roles `arco-runtime-publisher` (ECR push, runtime versions, canary alias and function), `arco-runtime-promoter` (alias `c1` only) and `arco-runtime-canary`, and per region the `arco-runtime` ECR repository and the shared runtimes. It needs boto3 1.45.8 or later (`pip install -r runtime/requirements.txt`).
2. In this repository's settings: environments `runtime-publish` and `runtime-promote`, both limited to `main`, `runtime-promote` with the owner as required reviewer; variables `RUNTIME_PUBLISHER_ROLE_ARN` and `RUNTIME_PROMOTER_ROLE_ARN`.

Tests (no AWS needed):

```bash
python3 -I tests/runtime_aws_test.py
python3 -I tests/runtime_infra_test.py
scripts/runtime-smoke.sh <local-image> <php-version>   # needs Docker
```
