"""Golden wire contract with the telemetry receiver in the finance repo.

tests/fixtures/native-collector-v1.signed.json is copied byte-for-byte to
gustav2811/personal-finance apps/telemetry-cloudflare/fixtures/. If this test
fails after a protocol change, regenerate the fixture here and copy it there in
the same change.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from tapo_collector.wire import canonical_json, sign_headers

FIXTURES = Path(__file__).parent / "fixtures"


def test_wire_output_matches_receiver_golden_fixture():
    golden = json.loads((FIXTURES / "native-collector-v1.signed.json").read_text())
    body = canonical_json(json.loads((FIXTURES / "native-collector-v1.json").read_text()))
    payload = json.loads(body)
    headers = sign_headers(
        collector_id=payload["collector_id"], key_id="test", secret=golden["secret"],
        batch_id=payload["batch_id"], body=body,
        now=datetime(2026, 11, 27, 16, 0, 0, tzinfo=timezone.utc),
    ).as_http_headers()
    assert body.decode() == golden["body"]
    assert headers == golden["headers"]
