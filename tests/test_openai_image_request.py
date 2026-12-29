# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Requests sent to OpenAI's GPT image models (GitHub #64)."""

import pytest

from nelson_mcp.modules.ai_images_openai import provider as mod


def _sent(model, width=1024, height=1024):
    captured = {}

    def fake_http_json(endpoint, method, path, body=None, headers=None,
                       timeout=None):
        captured.update(body)
        return 200, {"data": [{"b64_json": "aGk="}]}

    orig = mod.http_json
    mod.http_json = fake_http_json
    try:
        paths, err = mod.OpenAIImageProvider(
            {"api_key": "k", "model": model}).generate(
                "a cat", width=width, height=height)
    finally:
        mod.http_json = orig
    assert err is None and paths
    return captured


def test_gpt_image_request_has_no_response_format():
    body = _sent("gpt-image-2.6-flare")
    assert "response_format" not in body
    assert body["model"] == "gpt-image-2.6-flare"
    assert body["size"] == "1024x1024"


def test_other_models_keep_the_legacy_request():
    body = _sent("some-other-model", 512, 512)
    assert body["response_format"] == "url"
    assert body["size"] == "512x512"


@pytest.mark.parametrize("w,h", [(512, 512), (1024, 1024), (4000, 1000),
                                 (100, 2000), (5000, 5000), (1920, 1080)])
def test_sizes_fit_the_gpt_image_limits(w, h):
    gw, gh = mod.gpt_image_size(w, h)
    assert gw % 16 == 0 and gh % 16 == 0
    assert max(gw, gh) <= 3840
    assert 655360 <= gw * gh <= 8294400
    assert 1 / 3 <= gw / gh <= 3


def test_default_model_is_current():
    import yaml, os
    path = os.path.join(os.path.dirname(mod.__file__), "module.yaml")
    cfg = yaml.safe_load(open(path))
    model = cfg["config"]["instances"]["item_fields"]["model"]["default"]
    assert model.startswith("gpt-image-2.6")
