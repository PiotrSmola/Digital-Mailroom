#!/bin/sh
# Quality gate of the accounting mock (run by the php-tests service in compose.test.yaml):
# composer.json is valid, the code follows Pint (Laravel style), PHPUnit passes.
set -u

status=0

echo "composer validate"
composer validate --strict --no-check-publish --no-interaction || status=1

echo ""
echo "pint --test"
vendor/bin/pint --test || status=1

echo ""
echo "phpunit"
vendor/bin/phpunit || status=1

exit "$status"
