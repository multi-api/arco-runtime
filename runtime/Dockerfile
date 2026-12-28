# Arco managed PHP runtime image (a Lambda customer-managed runtime version).
# Carries only the static PHP CLI and a thin bootstrap; Arco's runtime code and the app stay in the function zip.
# Nothing goes in /opt (layers) or /tmp; /var/task stays empty (Lambda mounts the function code there).
# Pinned by digest for reproducible images; bump it with a new runtime revision to pick up base image fixes.
FROM public.ecr.aws/lambda/provided:al2023@sha256:a1413faebf7e769ee4f70e8dbb1ba45a2902add1362b230086bb3b1a6d2821fb
LABEL com.amazonaws.lambda.feature.integrationmodel="RuntimeAPI"
# --chmod: the CLI arrives from a workflow artifact, which does not keep file modes.
COPY --chmod=0755 php-linux-aarch64 /usr/local/bin/php
COPY --chmod=0755 bootstrap /var/runtime/bootstrap
ENTRYPOINT ["/var/runtime/bootstrap"]
