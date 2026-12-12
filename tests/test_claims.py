import base64
import json
from io import BytesIO
from typing import Any

import httpx
import pytest
from groq import Groq
from PIL import Image

from app.ai import Claim, ClaimCheck, GroqContentEngine, evaluate_claims
from app.config import Settings
from app.media import prepare_vision_image
from app.schemas import Brief, Content


def test_requires_evidence_for_high_risk_claim_even_if_verifier_omits_it() -> None:
    content = Content(caption="Get 50% off today.", hashtags=["#Coffee"], cta="Visit us.")
    result = evaluate_claims([], content, ClaimCheck(claims=[]))
    assert result.state == "blocked"
    assert "50%" in result.findings[0]


def test_accepts_a_discount_backed_by_matching_fact() -> None:
    content = Content(caption="Get 20% off online.", hashtags=[], cta="Shop now.")
    check = ClaimCheck(claims=[Claim(excerpt="20% off online", fact_number=1)])
    assert evaluate_claims(["20% off online this weekend."], content, check).state == "passed"


def test_checks_claims_in_cta_and_hashtags() -> None:
    content = Content(caption="An afternoon coffee break.", hashtags=["#AwardWinning"], cta="Claim your certified offer.")
    check = ClaimCheck(claims=[Claim(excerpt="#AwardWinning", fact_number=0)])
    result = evaluate_claims([], content, check)
    assert result.state == "blocked"
    assert any("#AwardWinning" in line for line in result.findings)
    assert any("certified" in line for line in result.findings)


def test_invalid_verifier_excerpt_requires_a_fresh_check() -> None:
    content = Content(caption="A fresh cup awaits.", hashtags=[], cta="Visit us.")
    check = ClaimCheck(claims=[Claim(excerpt="This sentence is absent.", fact_number=1)])
    assert evaluate_claims(["Business is open on Friday."], content, check).state == "unchecked"


@pytest.mark.parametrize("initial", [
    httpx.Response(400, json={"error": {"code": "json_validate_failed", "message": "Invalid JSON."}}),
    httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": ""}}]}),
    httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "role": "assistant", "content": '{"claims":[{"excerpt":"A made-up statement", "fact_number":0}]}',
    }}]}),
])
def test_retries_unusable_model_output_but_not_an_authentication_error(initial: httpx.Response) -> None:
    brief = Brief(business="Coffee Shop", details="Coffee shop", topic="Coffee", audience="Neighbors", tone="Friendly")
    content = Content(caption="Take a break with us.", hashtags=["#Coffee"], cta="Stop by.")
    responses = iter([
        initial,
        httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"claims":[]}'}}]}),
        httpx.Response(401, json={"error": {"code": "invalid_api_key", "message": "Invalid key."}}),
    ])

    def respond(_request: httpx.Request) -> httpx.Response:
        return next(responses)

    with Groq(api_key="fixture", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
        engine = GroqContentEngine(Settings(), client=client)
        assert engine.validate(brief, content).state == "passed"
        assert engine.validate(brief, content).state == "unchecked"


def test_image_suggestion_uses_the_vision_model_and_keeps_claim_check_text_only() -> None:
    original = BytesIO()
    image = Image.new("RGB", (1400, 650), "orange")
    exif = image.getexif()
    exif[0x010E] = "private description"
    image.save(original, "PNG", exif=exif)
    prepared = prepare_vision_image(original.getvalue())
    with Image.open(BytesIO(prepared)) as photo:
        assert photo.format == "JPEG" and photo.width == 1280
        assert photo.getexif().get(0x010E) is None

    requests: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        output: dict[str, object] = {"caption": "An orange mug for a slow morning.", "hashtags": ["#MorningCoffee"], "cta": "Drop by."}
        if len(requests) == 2:
            output = {"claims": []}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(output),
        }}]})

    settings = Settings(groq_model="text-fixture", groq_vision_model="vision-fixture")
    brief = Brief(business="Coffee Shop", details="Independent shop", topic="Weekend coffee", audience="Neighbors", tone="Warm")
    with Groq(api_key="fixture", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))) as client:
        engine = GroqContentEngine(settings, client=client)
        suggestion = engine.suggest_from_image(brief, prepared)
        assert "orange mug" in suggestion.caption
        assert engine.validate(brief, suggestion).state == "passed"

    vision, verification = requests
    assert vision["model"] == "vision-fixture" and vision["response_format"]["type"] == "json_object"
    data_url = vision["messages"][1]["content"][1]["image_url"]["url"]
    assert data_url == "data:image/jpeg;base64," + base64.b64encode(prepared).decode("ascii")
    assert verification["model"] == "text-fixture" and verification["response_format"]["type"] == "json_schema"
    assert isinstance(verification["messages"][1]["content"], str)
