from types import SimpleNamespace

import pytest

from sigbot.providers import ProviderLLM, build_llm, split


class FakeClient:
    def __init__(self, name):
        self.name, self.calls = name, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.audio = f"{name}-audio"

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.name


def test_split_only_known_provider_prefixes(cfg):
    cfg.providers = {"nim": {"base_url": "http://nim", "key_env": "K"}}
    assert split(cfg, "nim/nvidia/ultra") == ("nim", "nvidia/ultra")
    assert split(cfg, "dots-studio/dots:free") == (None, "dots-studio/dots:free")
    assert split(cfg, "nim") == (None, "nim")


async def test_requests_go_to_the_models_provider_without_the_prefix(cfg):
    cfg.providers = {"nim": {"base_url": "http://nim", "key_env": "K"}}
    default, nim = FakeClient("openrouter"), FakeClient("nim")
    llm = ProviderLLM(cfg, default, {"nim": nim})
    assert await llm.chat.completions.create(model="nim/nvidia/ultra", max_tokens=5) == "nim"
    assert await llm.chat.completions.create(model="dots/model", max_tokens=5) == "openrouter"
    assert nim.calls == [{"model": "nvidia/ultra", "max_tokens": 5}]
    assert default.calls == [{"model": "dots/model", "max_tokens": 5}]
    assert llm.audio == "openrouter-audio"  # voice stays on llm_base_url


def test_a_provider_without_its_key_is_a_config_error(cfg):
    cfg.providers = {"nim": {"base_url": "http://nim", "key_env": "NVIDIA_API_KEY"}}
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        build_llm(cfg, {})
    llm = build_llm(cfg, {"NVIDIA_API_KEY": "k"})
    assert str(llm.clients["nim"].base_url).startswith("http://nim")


def bad_request(message):
    import httpx
    from openai import BadRequestError

    response = httpx.Response(400, request=httpx.Request("POST", "http://x/chat/completions"))
    return BadRequestError(message, response=response, body={"error": {"message": message}})


OFF = {"reasoning": {"enabled": False}}


async def test_the_reasoning_field_goes_only_to_endpoints_that_understand_it(cfg):
    cfg.llm_base_url = "https://openrouter.ai/api/v1"
    cfg.providers = {"nim": {"base_url": "https://integrate.api.nvidia.com/v1", "key_env": "K"}}
    default, nim = FakeClient("openrouter"), FakeClient("nim")
    llm = ProviderLLM(cfg, default, {"nim": nim})
    await llm.chat.completions.create(model="a/b", max_tokens=5, extra_body=OFF)
    await llm.chat.completions.create(model="nim/c", max_tokens=5, extra_body={**OFF, "top_k": 3})
    assert default.calls == [{"model": "a/b", "max_tokens": 5, "extra_body": OFF}]
    assert nim.calls == [{"model": "c", "max_tokens": 5, "extra_body": {**OFF, "top_k": 3}}]  # nim keeps the toggle


async def test_the_reasoning_field_is_stripped_elsewhere(cfg):
    cfg.llm_base_url = "https://proxy.example/v1"
    default = FakeClient("proxy")
    llm = ProviderLLM(cfg, default, {})
    await llm.chat.completions.create(model="a/b", max_tokens=5, extra_body={**OFF, "top_k": 3})
    assert default.calls == [{"model": "a/b", "max_tokens": 5, "extra_body": {"top_k": 3}}]  # other fields kept


async def test_a_model_that_400s_the_reasoning_field_is_retried_without_it(cfg):
    cfg.llm_base_url = "https://integrate.api.nvidia.com/v1"
    default = FakeClient("nim")

    async def create(**kwargs):
        default.calls.append(kwargs)
        if "reasoning" in (kwargs.get("extra_body") or {}):
            raise bad_request("Unknown field: reasoning")
        return "ok"

    default.chat.completions.create = create
    llm = ProviderLLM(cfg, default, {})
    assert await llm.chat.completions.create(model="nv/x", max_tokens=5, extra_body={**OFF, "top_k": 3}) == "ok"
    assert default.calls[0]["extra_body"] == {**OFF, "top_k": 3}  # the first try carried the field
    assert default.calls[1]["extra_body"] == {"top_k": 3}  # the retry drops reasoning, keeps the rest
    assert await llm.chat.completions.create(model="nv/x", max_tokens=5, extra_body=OFF) == "ok"
    assert "extra_body" not in default.calls[2]  # memorized: later calls skip the dance entirely


async def test_a_failed_reasoning_retry_raises_the_first_error_and_is_not_memorized(cfg):
    cfg.llm_base_url = "https://integrate.api.nvidia.com/v1"
    default = FakeClient("nim")

    async def create(**kwargs):
        default.calls.append(kwargs)
        raise bad_request("something else is wrong")

    default.chat.completions.create = create
    llm = ProviderLLM(cfg, default, {})
    with pytest.raises(Exception, match="something else is wrong"):
        await llm.chat.completions.create(model="nv/x", max_tokens=5, extra_body=OFF)
    assert len(default.calls) == 2  # the retry happened but failed too
    with pytest.raises(Exception):
        await llm.chat.completions.create(model="nv/x", max_tokens=5, extra_body=OFF)
    assert default.calls[2]["extra_body"] == OFF  # not memorized: the field is still sent


async def test_openai_gets_only_fields_it_accepts(cfg):
    """OpenAI rejects unknown fields and its reasoning models refuse max_tokens."""
    cfg.llm_base_url = "https://api.openai.com/v1"
    default = FakeClient("openai")
    llm = ProviderLLM(cfg, default, {})
    await llm.chat.completions.create(model="gpt-5.5", max_tokens=30, extra_body=OFF, stream=True)
    assert default.calls == [{"model": "gpt-5.5", "max_completion_tokens": 30, "stream": True}]


async def test_an_endpoint_that_asks_for_max_completion_tokens_gets_it_from_then_on(cfg):
    cfg.llm_base_url = "https://proxy.example/v1"
    default = FakeClient("proxy")
    refused = []

    async def create(**kwargs):
        default.calls.append(kwargs)
        if "max_tokens" in kwargs:
            refused.append(kwargs["model"])
            raise bad_request("Unsupported parameter: 'max_tokens' is not supported with this model. "
                              "Use 'max_completion_tokens' instead.")
        return "ok"

    default.chat.completions.create = create
    llm = ProviderLLM(cfg, default, {})
    assert await llm.chat.completions.create(model="o9", max_tokens=7) == "ok"
    assert await llm.chat.completions.create(model="o9", max_tokens=7) == "ok"
    assert refused == ["o9"]  # asked once, remembered for the model
    assert default.calls[1:] == [{"model": "o9", "max_completion_tokens": 7}] * 2


async def test_other_bad_requests_are_not_retried(cfg):
    from openai import BadRequestError

    default = FakeClient("llm")

    async def create(**kwargs):
        default.calls.append(kwargs)
        raise bad_request("context too long")

    default.chat.completions.create = create
    llm = ProviderLLM(cfg, default, {})
    with pytest.raises(BadRequestError):
        await llm.chat.completions.create(model="m", max_tokens=7)
    assert len(default.calls) == 1


def test_an_openai_url_takes_openai_api_key_and_never_hands_it_elsewhere():
    from sigbot.config import llm_key_names

    assert llm_key_names("https://api.openai.com/v1") == ("OPENAI_API_KEY", "LLM_API_KEY")
    assert llm_key_names("https://api.openai.com.evil.example/v1") == ("LLM_API_KEY",)
