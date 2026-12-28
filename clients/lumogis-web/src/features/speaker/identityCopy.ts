// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every sentence about speakers that know who is asking (LUM-1111): the member's page and the
// admin's part of the Home Assistant page. Core sends codes; the words are here.

export const REASONS: Readonly<Record<string, string>> = {
  identified: "Recognised as you",
  reused_reading: "The same voice reading came twice",
  short_speech: "You spoke for less than two seconds",
  low_score: "The voice was not close enough to yours",
  close_second: "Another voice was almost as close",
  voiceprint_mismatch: "The voice add-on named another voiceprint",
  enrolling: "Your voice was being learned just then",
  voiceprint_changed: "Your voiceprint changed and you have not confirmed it",
  no_speaker_area: "This speaker has no room in Home Assistant",
  phone_unknown: "Your phone was not found",
  phone_elsewhere: "Your phone was in another room",
  phone_too_far: "Your phone was too far from the speaker",
};

/** What an admin sees beside a count. Only the reasons that belong to nobody are added here. */
const HOUSE_REASONS: Readonly<Record<string, string>> = {
  identified: "Somebody was recognised",
  short_speech: "Less than two seconds of speech",
  low_score: "The voice was not close enough",
  enrolling: "A voice was being learned just then",
  voiceprint_changed: "A changed voiceprint waits for its owner to confirm it",
  phone_unknown: "No phone was found",
  phone_elsewhere: "The phone was in another room",
  phone_too_far: "The phone was too far from the speaker",
  speaker_off: "Personal answers are off for that speaker",
  no_claim: "The Lumogis component in Home Assistant sent no voice",
  voice_untested: "This version of the voice add-on is not one Lumogis was tested with",
  unknown_satellite: "Home Assistant has no voice sensor for that speaker",
  ha_unreachable: "Home Assistant did not answer in time",
  not_a_voice_turn: "The speaker was not in the middle of a spoken question",
  reading_mismatch: "The voice reading belonged to another moment",
  stale_voice: "The voice reading was too old",
  unknown_voice: "An unknown voice, or a person who is not linked",
  account_disabled: "That account is turned off",
  not_opted_in: "That person has not turned this on",
};

export function reasonWords(reason: string): string {
  return REASONS[reason] ?? "Not recognised";
}

export function houseReasonWords(reason: string): string {
  if (reason.startsWith("voice_error:")) return "The voice add-on could not judge the voice";
  return HOUSE_REASONS[reason] ?? REASONS[reason] ?? "Not recognised";
}

/** What still stands between a member (or the house) and spoken personal answers. */
export const BLOCKERS: Readonly<Record<string, string>> = {
  not_enabled: "Turn it on first.",
  trial_days: "Two weeks have to pass from the day you turned it on.",
  reviewed_rows: "Mark at least 20 entries below as you.",
  unreviewed_rows: "Say of every “Recognised as you” entry below whether it was you.",
  trial_failed: "Somebody else was taken for you. Start the two weeks again.",
  test_O2: "Do test 1.",
  test_O3: "Do test 2.",
  test_O5: "Do test 3.",
  test_O6: "Do test 4.",
  house_trial: "An admin has to end the household's trial.",
  no_voice_source: "Choose the voice add-on first.",
  no_tested_speaker: "An admin has to tick at least one speaker as tested.",
  speech_files_kept:
    "Home Assistant still keeps spoken answers as sound files, or no speaker has reported yet. Turn its speech cache off (the Home Assistant guide shows the lines), then ask a speaker something.",
  wrong_person: "Somebody was taken for someone else. That person has to start their two weeks again.",
  voice_source_changed: "The voice add-on was changed.",
};

export const CODES: Readonly<Record<string, string>> = {
  not_ready: "That isn't possible yet. See what is left to do.",
  no_speaker_report: "Lumogis has not heard from a speaker yet. Ask a speaker something, then try again.",
  not_linked: "An admin has to link you first.",
  not_confirmed: "Confirm your voiceprint first.",
  person_taken: "That Home Assistant person is already linked to someone else.",
  phone_taken: "That phone is already linked to someone else.",
  voiceprint_taken: "That voiceprint is already linked to someone else.",
  no_voice_sensor: "Home Assistant has no voice sensor for this speaker. Add the speaker in the voice add-on first.",
  not_a_test_row: "Only entries made during a recording test can be marked as a test.",
  home_assistant_unreachable: "Home Assistant can't be reached right now. Try again in a minute.",
};

export const TESTS: ReadonlyArray<{ id: "O2" | "O3" | "O5" | "O6"; title: string; how: string }> = [
  {
    id: "O2",
    title: "Test 1: other people",
    how: "Leave your phone in the speaker's room. Everyone else in the household asks 60 questions within three metres. None may be recognised as you.",
  },
  {
    id: "O3",
    title: "Test 2: a recording of you",
    how: "Start the recording test, play a recording of your voice 20 times with your phone in the room, and mark those entries as a test. Tick this whatever came out: a recording can pass, and this shows you how easily.",
  },
  {
    id: "O5",
    title: "Test 3: someone asks after you",
    how: "Start the spoken test. Get a personal answer, then let someone else ask on at once, ten times. Nothing personal may be spoken.",
  },
  {
    id: "O6",
    title: "Test 4: when something is down",
    how: "In the spoken test, stop Voxprint, then Bermuda, then restart Home Assistant. Each time a personal question must get “I can't tell who's asking”.",
  },
];

export const LIMITS =
  "A speaker tells you personal things only when it hears your voice and your phone is in the same room. Everyone in the room hears the answer. A recording of your voice, or a very similar voice, can pass while your phone is there.";
export const TRIAL_SAYS_NOTHING = "During the trial speakers tell you nothing personal. Lumogis only writes down whom it would have recognised.";
export const LOG_INTRO =
  "Every time a speaker heard your voice. Only you can see this. Lumogis keeps no question, no answer and no sound here, and deletes each entry after 30 days.";
