"""Async Groq Whisper STT platform for Home Assistant."""
from __future__ import annotations
from collections.abc import AsyncIterable
import io, wave, aiohttp, voluptuous as vol
from homeassistant.components.stt import (
    PLATFORM_SCHEMA, AudioBitRates, AudioChannels, AudioCodecs,
    AudioFormats, AudioSampleRates, SpeechMetadata, SpeechResult,
    SpeechResultState, SpeechToTextEntity,
)
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

CONF_MODEL = "model"
DEFAULT_MODEL = "whisper-large-v3-turbo"
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Required(CONF_API_KEY): cv.string,
    vol.Optional(CONF_MODEL, default=DEFAULT_MODEL): cv.string,
})

async def async_setup_platform(
    hass: HomeAssistant, config: ConfigType,
    async_add_entities: AddEntitiesCallback, discovery_info: DiscoveryInfoType | None = None,
) -> None:
    async_add_entities([GroqWhisperSTTEntity(hass, config[CONF_API_KEY], config[CONF_MODEL])])

class GroqWhisperSTTEntity(SpeechToTextEntity):
    _attr_name = "Groq Whisper STT"
    _attr_unique_id = "groq_whisper_stt"

    def __init__(self, hass: HomeAssistant, api_key: str, model: str) -> None:
        self.hass = hass
        self._api_key = api_key
        self._model = model

    @property
    def supported_languages(self) -> list[str]:
        return ["ru", "ru-RU", "en", "en-US"]

    @property
    def supported_formats(self) -> list[AudioFormats]:
        return [AudioFormats.WAV, AudioFormats.OGG]

    @property
    def supported_codecs(self) -> list[AudioCodecs]:
        return [AudioCodecs.PCM, AudioCodecs.OPUS]

    @property
    def supported_bit_rates(self) -> list[AudioBitRates]:
        return [AudioBitRates.BITRATE_16]

    @property
    def supported_sample_rates(self) -> list[AudioSampleRates]:
        return [AudioSampleRates.SAMPLERATE_16000]

    @property
    def supported_channels(self) -> list[AudioChannels]:
        return [AudioChannels.CHANNEL_MONO]

    async def async_process_audio_stream(
        self, metadata: SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> SpeechResult:
        raw_audio = b"".join([chunk async for chunk in stream])
        if not raw_audio:
            return SpeechResult("", SpeechResultState.ERROR)
        if metadata.format == AudioFormats.WAV and not raw_audio.startswith(b"RIFF"):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(raw_audio)
            payload_bytes, filename, content_type = buf.getvalue(), "audio.wav", "audio/wav"
        else:
            ext = "ogg" if metadata.format == AudioFormats.OGG else "wav"
            payload_bytes, filename, content_type = raw_audio, f"audio.{ext}", f"audio/{ext}"

        form = aiohttp.FormData()
        form.add_field("file", payload_bytes, filename=filename, content_type=content_type)
        form.add_field("model", self._model)
        form.add_field("language", (metadata.language or "ru").split("-")[0].lower())
        form.add_field("response_format", "json")

        session = async_get_clientsession(self.hass)
        async with session.post(
            GROQ_STT_URL,
            headers={"Authorization": f"Bearer {self._api_key}"},
            data=form,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return SpeechResult("", SpeechResultState.ERROR)
            data = await resp.json()
            return SpeechResult((data.get("text") or "").strip(), SpeechResultState.SUCCESS)
