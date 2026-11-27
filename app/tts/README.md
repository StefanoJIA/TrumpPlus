# TTS Policy

Phase 1.3 uses `LocalStubTTSProvider` by default. It does not call external APIs and writes silent WAV audio for preview rendering.

Allowed voices:

- `neutral_zh`
- `neutral_zh_female`
- `neutral_zh_male`

Blocked voice intent:

- Trump or any political figure voice
- Celebrity voice
- Voice cloning
- Impersonation
- Likeness-targeted speech

Automation may set `TRUMPPLUS_TTS_VOICE=neutral_zh_male` for a firmer Chinese news-narrator feel. The Edge TTS renderer maps this to `zh-CN-YunyangNeural` with a moderated news pace. This is not a Trump voice and must not be described as Trump speaking.

Future providers must preserve this policy.
