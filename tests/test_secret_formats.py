import pytest

from dri.core.log_parser import mask_sensitive


@pytest.mark.parametrize("message", [
    "DB_PASSWORD=value", "POSTGRES_PASSWORD: value", "AWS_SECRET_ACCESS_KEY=value",
    "access_token=value", "redis://:value@cache:6379", "Authorization: Basic value",
    '{"token_backup":"value"}', "https://admin:value@example.org/path",
])
def test_redact_credentials(message):
    masked = mask_sensitive(message)
    assert "value" not in masked
    assert "<redacted>" in masked
    assert mask_sensitive(masked) == masked
