<?php declare(strict_types=1);
// Runtime API loop of the canary function: replies with the PHP version, loaded extensions and runtime contract.
$api = 'http://' . getenv('AWS_LAMBDA_RUNTIME_API') . '/2018-06-01/runtime/invocation';
while (true) {
    $event = file_get_contents("$api/next", false, stream_context_create(['http' => ['timeout' => 3600]]));
    $id = null;
    foreach (http_get_last_response_headers() ?? [] as $header) {
        if (stripos($header, 'Lambda-Runtime-Aws-Request-Id:') === 0) {
            $id = trim(substr($header, strlen('Lambda-Runtime-Aws-Request-Id:')));
        }
    }
    if ($id === null || $event === false) {
        exit(1);
    }
    $body = json_encode([
        'php' => PHP_VERSION,
        'extensions' => get_loaded_extensions(),
        'arch' => php_uname('m'),
        'binary' => getenv('ARCO_PHP_BINARY'),
        'contract' => getenv('ARCO_RUNTIME_CONTRACT'),
    ], JSON_THROW_ON_ERROR);
    file_get_contents("$api/$id/response", false, stream_context_create(['http' => [
        'method' => 'POST', 'header' => 'Content-Type: application/json', 'content' => $body,
    ]]));
}
