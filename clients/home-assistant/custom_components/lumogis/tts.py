# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Lumogis as a voice: an assistant that uses it sounds like Talk.

The rules are in ``speech.py``; this module is what they need from Home Assistant: the
entity, finding another voice of the household, and playing it.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from homeassistant.components import tts
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .speech import Fallback
from .speech import SpeakFailed
from .speech import Speech

if TYPE_CHECKING:
    from homeassistant.components.assist_pipeline import Pipeline

# Only a voice reached this way runs at home; an online one never gets a household's answer.
_AT_HOME = "wyoming"
# The languages of the Lumogis voice that are written in our alphabet.
_OWN_LANGUAGES = ("en", "es", "fr", "it", "pt")
# Part of the key Home Assistant stores finished sound under, and it has no other use. It
# changes whenever stored sound must not be found again.
_TAKE = "lumogis_take"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LumogisTextToSpeechEntity(entry)])


def _base(language: str) -> str:
    return language.replace("_", "-").split("-")[0].lower()


def _at_home_voices(hass: HomeAssistant) -> dict[str, tts.TextToSpeechEntity]:
    """The loaded voices of the Wyoming integration, by entity id."""
    return {
        entity.entity_id: entity
        for entity in hass.data[tts.DATA_COMPONENT].entities
        if entity.platform.platform_name == _AT_HOME
    }


def _assistants(hass: HomeAssistant) -> list[Pipeline]:
    """The household's assistants, the preferred one first."""
    if "assist_pipeline" not in hass.config.components:
        return []
    from homeassistant.components import assist_pipeline

    preferred = assist_pipeline.async_get_pipeline(hass).id
    return sorted(assist_pipeline.async_get_pipelines(hass), key=lambda p: p.id != preferred)


def _chosen_voices(hass: HomeAssistant) -> dict[str, tts.TextToSpeechEntity]:
    """The voices at home that an assistant uses, in the order of the assistants.

    A Wyoming server can itself call an online service, so one that no assistant uses is
    never given an answer: nobody chose it for that.
    """
    voices = _at_home_voices(hass)
    return {p.tts_engine: voices[p.tts_engine] for p in _assistants(hass) if p.tts_engine in voices}


def find_fallback(hass: HomeAssistant, language: str) -> Fallback | None:
    """An assistant's voice for this language, else another voice of an engine one uses."""
    wanted = _base(language)
    voices = _chosen_voices(hass)
    for pipeline in _assistants(hass):
        engine = voices.get(pipeline.tts_engine)
        code = pipeline.tts_language
        if not engine or code not in engine.supported_languages or _base(code) != wanted:
            continue
        voice = pipeline.tts_voice
        listed = engine.async_get_supported_voices(code) or []
        if voice is None or voice in [v.voice_id for v in listed]:  # else it was removed
            return Fallback(pipeline.tts_engine, code, voice)
    for entity_id, engine in voices.items():
        for code in engine.supported_languages:
            if _base(code) == wanted:
                listed = engine.async_get_supported_voices(code)
                return Fallback(entity_id, code, listed[0].voice_id if listed else None)
    return None


async def play_fallback(
    hass: HomeAssistant, fallback: Fallback, text: str, rate: int
) -> AsyncGenerator[bytes]:
    """The other engine's WAV stream, through Home Assistant's own conversion."""
    options = {
        tts.ATTR_PREFERRED_FORMAT: "wav",
        tts.ATTR_PREFERRED_SAMPLE_RATE: rate,
        tts.ATTR_PREFERRED_SAMPLE_CHANNELS: 1,
        tts.ATTR_PREFERRED_SAMPLE_BYTES: 2,
    }
    if fallback.voice:
        options[tts.ATTR_VOICE] = fallback.voice
    stream = tts.async_create_stream(hass, fallback.engine, fallback.language, options)
    # The whole answer is stored under this entity already, if the household stores sound.
    stream.use_file_cache = False
    stream.async_set_message(text)
    async for chunk in stream.async_stream_result():
        yield chunk


class LumogisTextToSpeechEntity(tts.TextToSpeechEntity):
    _attr_has_entity_name = False
    _attr_name = "Lumogis"
    _attr_supported_options = [_TAKE]

    def __init__(self, entry: ConfigEntry) -> None:
        self._attr_unique_id = entry.entry_id
        self._new_take()
        self._speech = Speech(
            make=entry.runtime_data.speak,
            find_fallback=lambda language: find_fallback(self.hass, language),
            play_fallback=lambda fallback, text, rate: play_fallback(
                self.hass, fallback, text, rate
            ),
            on_not_clean=self._new_take,
        )

    def _new_take(self) -> None:
        self._attr_default_options = {_TAKE: uuid.uuid4().hex[:8]}

    # A plain property: the Wyoming voices may arrive after this entity, or be away. A language
    # an assistant uses with this voice stays, or Home Assistant would refuse its answers.
    @property
    def supported_languages(self) -> list[str]:
        languages = set(_OWN_LANGUAGES)
        for engine in _chosen_voices(self.hass).values():
            languages.update(_base(code) for code in engine.supported_languages)
        languages.update(
            _base(p.tts_language)
            for p in _assistants(self.hass)
            if p.tts_engine == self.entity_id and p.tts_language
        )
        return sorted(languages)

    @property
    def default_language(self) -> str:
        own = _base(self.hass.config.language)
        return own if own in self.supported_languages else "en"

    async def async_stream_tts_audio(self, request: tts.TTSAudioRequest) -> tts.TTSAudioResponse:
        async def data_gen() -> AsyncGenerator[bytes]:
            text = "".join([chunk async for chunk in request.message_gen])
            try:
                async for chunk in self._speech.audio(text, request.language):
                    yield chunk
            except SpeakFailed as exc:
                raise HomeAssistantError(f"Lumogis could not speak: {exc.reason}") from None

        return tts.TTSAudioResponse("wav", data_gen())
