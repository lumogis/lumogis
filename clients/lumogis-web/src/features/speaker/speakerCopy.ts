// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Every sentence of the speaker approval page and the Speakers part of the Home Assistant page
// (LUM-907, narrowed by LUM-1120). What a request says is computed by Core; these are the words
// around it. What a speaker heard is never "You said": anyone in range of the speaker can say it.

import type { SpeakerRequestState } from "../../api/speaker";

export const SAID = (label: string): string => `Someone at the ${label} speaker said:`;

export const LINE_TEXT = "A speaker is waiting for your yes.";
export const LINE_LINK = "Look at it";

export const ACTION_INTRO = "A speaker asked Lumogis to do something. It waits for you to say yes.";
export const DO_IT = "Do it";
export const DONT = "Don't do it";
export const CLOSE = "Close";
export const READ_OUTSIDE_NOTE =
  "Lumogis had read a document or the house before asking. Only approve if this is what was said.";

export const STATE_LINES: Record<SpeakerRequestState, string> = {
  open: "",
  claimed: "This one is being done.",
  done: "This one is done.",
  declined: "This one was turned down.",
  expired: "This one has expired.",
  failed: "This one could not be sent on.",
};

export const ACTION_DONE = "Done.";

export const ADMIN_TITLE = "Speakers";
export const ADMIN_INTRO =
  "A speaker is a Home Assistant voice satellite. Give Home Assistant a speaker token and Lumogis answers what Home Assistant does not handle itself.";
export const NEEDS_SIGN_IN = "Speakers need sign-in to be on.";
export const NEEDS_MODEL = "Speakers need a model on this computer. Exact commands still work through Home Assistant; everything else gets \"I couldn't answer that just now.\"";
export const NEEDS_TOOLS = "This computer's model can't use tools, so speakers can't help with anything yet.";
export const NO_WORKING_TOKEN =
  "No speaker token works at the moment, so your speakers can't reach Lumogis. Make one below and give it to Home Assistant: Settings → Devices & services → Lumogis → Reconfigure.";
export const TOKEN_ONCE = "Copy this token now. Lumogis shows it once.";
export const OPERATE_DO = "Speakers may operate devices without asking";
export const OPERATE_ASK = "Ask on the phone first";
export const LOCAL_COMMANDS_NOTE =
  "Commands Home Assistant carries out itself never reach Lumogis, so these rules don't apply to them. Limit those in Home Assistant under Voice assistants, Expose.";
export const OFF_LIMITS_HELP = "One device id per line. Add anything else that opens or unlocks something here.";
export const ROOMS: Record<string, string> = {
  full: "Rooms: read",
  entities_only: "Rooms: partly read",
  none: "Rooms: not readable with this Home Assistant user",
};
export const REPAIRS_NOTE =
  "Home Assistant can tell anyone at a speaker who is home if people, phones, voices or motion sensors are exposed to Assist. Lumogis's component warns you about that in Home Assistant under Settings → Repairs.";
