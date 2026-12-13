/** Voice transcription and recordings. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** Voice capabilities of the organization, also per workspace. */
export type VoiceSettings = Schemas["VoiceConfig"];

/** Edited dictation with the speech model's timed source phrases. */
export type VoiceTranscript = Schemas["VoiceTranscript"];

/** One complete, independently decodable recording. */
export type VoiceTranscribeInput = Schemas["VoiceTranscribeIn"];

/** Manifest of a pointing or app recording; frames were uploaded beforehand. */
export type VoiceRecordingInput = Schemas["VoiceRecordingIn"];
