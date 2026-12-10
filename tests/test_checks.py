import httpx

from sigbot.checks import Catalogue


async def check_model(http, base_url, model):
    return (await Catalogue.fetch(http, base_url)).warnings(model)


def http_with(payload, status=200):
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload)))


MODELS = {
    "data": [
        {"id": "good/model", "supported_parameters": ["tools", "max_tokens"],
         "architecture": {"input_modalities": ["text", "image"]}},
        {"id": "text/only", "supported_parameters": ["max_tokens"],
         "architecture": {"input_modalities": ["text"]}},
        {"id": "unknown/caps"},
    ]
}


async def test_capable_model_has_no_warnings():
    assert await check_model(http_with(MODELS), "http://llm", "good/model") == []


async def test_missing_capabilities_are_reported():
    warnings = await check_model(http_with(MODELS), "http://llm", "text/only")
    assert warnings == ["text/only: no tool calling", "text/only: no image input"]


async def test_missing_model_and_unknown_capabilities():
    assert await check_model(http_with(MODELS), "http://llm", "unknown/caps") == []
    assert "not found" in (await check_model(http_with(MODELS), "http://llm", "typo/model"))[0]


async def test_endpoint_without_models_list_only_warns():
    warnings = await check_model(http_with({}, status=404), "http://llm", "x")
    assert warnings[0].startswith("couldn't check model")


async def test_inspect_model_reports_what_the_endpoint_knows():
    from sigbot.checks import Catalogue, ModelInfo

    catalogue = await Catalogue.fetch(http_with(MODELS), "http://llm")
    assert catalogue.info("good/model") == ModelInfo(True, True, True, False)
    assert catalogue.info("text/only") == ModelInfo(True, False, False, False)
    assert catalogue.info("unknown/caps") == ModelInfo(True, None, None, None)
    assert catalogue.info("typo/model").found is False
    assert catalogue.warnings("text/only", images=False) == ["text/only: no tool calling"]
    assert (await Catalogue.fetch(http_with({}, status=404), "http://llm")).info("x").found is None


def test_catalogue_entries_expose_the_facts_the_picker_shows():
    catalogue = Catalogue("http://llm", {
        "free/vision": {"id": "free/vision", "name": "Free Vision", "context_length": 128000,
                        "supported_parameters": ["tools"], "architecture": {"input_modalities": ["text", "image"]},
                        "pricing": {"prompt": "0", "completion": "0"}},
        "paid/text": {"id": "paid/text", "supported_parameters": ["tools"],
                      "architecture": {"input_modalities": ["text"]},
                      "pricing": {"prompt": "0.000001", "completion": "0.000001"}},
        "unknown/caps": {"id": "unknown/caps"},
    })

    vision, text, unknown = catalogue.entries()
    assert (vision.name, vision.tools, vision.images, vision.context_length, vision.free) == (
        "Free Vision", True, True, 128000, True)
    assert (text.tools, text.images, text.free) == (True, False, False)
    assert (unknown.tools, unknown.images, unknown.free) == (None, None, None)
    assert [entry.position for entry in catalogue.entries()] == [0, 1, 2]


def test_malformed_capability_fields_mean_unknown_rather_than_a_false_fact():
    catalogue = Catalogue("http://llm", {
        "odd/model": {"id": "odd/model", "supported_parameters": "tools",
                      "architecture": {"input_modalities": "image"}},
    })
    entry = catalogue.entries()[0]
    assert (entry.tools, entry.images) == (None, None)


async def test_malformed_models_answer_is_a_catalogue_error():
    catalogue = await Catalogue.fetch(http_with({"data": {"not": "a list"}}), "http://llm")
    assert catalogue.models is None and "data list" in catalogue.error
    assert catalogue.entries() == ()
