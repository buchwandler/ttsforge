from __future__ import annotations

import pytest

pytest.importorskip("pydantic")

from pydantic import ValidationError

from ttsforge.server.models import (
    AudiobookRequestModel,
    JobSubmissionModel,
    SpeechSynthesizeRequestModel,
)


def test_job_request_accepts_json_engine_options_and_rejects_unknown_fields() -> None:
    request = AudiobookRequestModel(
        source="/books/book.epub",
        engine_options={"seed": 7, "metadata": {"tags": ["a", "b"]}},
    )
    submission = JobSubmissionModel(
        request=request,
        explicit_fields=["engine", "voice"],
    )

    assert submission.request.engine_options["metadata"] == {"tags": ["a", "b"]}
    assert submission.explicit_fields == ["engine", "voice"]
    with pytest.raises(ValidationError):
        AudiobookRequestModel(source="/books/book.epub", unexpected=True)


def test_request_model_uses_strict_json_field_types() -> None:
    with pytest.raises(ValidationError):
        AudiobookRequestModel(source="/books/book.epub", offline="false")


@pytest.mark.parametrize("tier", [None, "sm", "md", "lg", "trf"])
def test_speech_request_accepts_optional_spacy_tiers(tier: str | None) -> None:
    request = SpeechSynthesizeRequestModel(text="Hello", spacy_model_size=tier)

    assert request.spacy_model_size == tier


def test_speech_request_defaults_spacy_tier_to_none() -> None:
    assert SpeechSynthesizeRequestModel(text="Hello").spacy_model_size is None


@pytest.mark.parametrize("tier", ["auto", "en_core_web_lg"])
def test_speech_request_rejects_non_tier_spacy_values(tier: str) -> None:
    with pytest.raises(ValidationError):
        SpeechSynthesizeRequestModel(text="Hello", spacy_model_size=tier)
