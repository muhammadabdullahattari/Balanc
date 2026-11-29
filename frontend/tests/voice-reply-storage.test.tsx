import { expect, it } from "vitest";
import { clearSession } from "../src/api/runtime";
import {
  forgetVoiceReplies,
  loadPersistedVoiceReply,
  savePersistedVoiceReply,
  type PersistedVoiceReply,
} from "../src/components/voice-recorder";

const reply: PersistedVoiceReply = {
  recordingId: "rec_1",
  sessionId: "s1",
  locale: "en_US",
  rawTranscript: "Pay Acme 850 dollars",
  correctedTranscript: "Pay Acme 850 dollars",
  extractedIntent: "record_bill",
  extractedEntities: { party_name: "Acme", amount: "850.00" },
  uncertainFields: [],
  ttsReadbackText: "",
  status: "ok",
  savedAt: "2026-11-01T00:00:00Z",
};

it("keeps voice replies out of browser storage and drops them at sign-out", () => {
  localStorage.setItem(
    "ledgerpilot.voiceReplies.v1.biz",
    '{"old":"transcript"}',
  );
  localStorage.setItem("ledgerpilot-theme", "dark");
  forgetVoiceReplies();
  expect(localStorage.getItem("ledgerpilot.voiceReplies.v1.biz")).toBeNull();
  expect(localStorage.getItem("ledgerpilot-theme")).toBe("dark");

  savePersistedVoiceReply("biz", reply);
  expect(loadPersistedVoiceReply("biz", "rec_1")).toEqual(reply);
  expect(loadPersistedVoiceReply("other-biz", "rec_1")).toBeNull();
  expect(JSON.stringify({ ...localStorage })).not.toContain("Acme");

  clearSession();
  expect(loadPersistedVoiceReply("biz", "rec_1")).toBeNull();
});
